import base64
import json
import sys
import time
from pathlib import Path
from unittest.mock import MagicMock, Mock

from meshdeck import host_status, starter_scripts
from meshdeck.daemon import RadioDaemon
from meshdeck.digest import build_digest, evaluate_alerts, send_notification
from meshdeck.shell_bridge import DEFAULTS, ShellBridge, save_config
from meshdeck.storage import Store

SCOPE = "radio:!00000001"
LOCAL = "!00000001"
PINNED = "!00000099"
TESTER = "!000000aa"
RELAY = "!00000130"
KEY = base64.b64encode(bytes(range(32))).decode()


def test_b4_roundtrip_reply_dm_only_cooldown_and_airtime_guard(tmp_path, monkeypatch):
    store = Store(tmp_path)
    now = 10000.0
    store.record_tester_report(
        SCOPE,
        sender=TESTER,
        observed=now - 20,
        channel=0,
        transport_str="LoRa reception; full path Unknown",
        hop_start=5,
        hop_limit=3,
        snr=4.0,
        rssi=-80,
        relay_evidence={},
        position={},
        position_age=None,
        outcome="replied",
    )
    store.record_diagnostic(
        SCOPE,
        {
            "kind": "trace_submission",
            "diagnostic_id": "req-fu-1",
            "event_id": "req-fu-1",
            "sender": LOCAL,
            "target": TESTER,
            "channel": 1,
            "hop_limit": 3,
            "timeout": 120.0,
            "time": now - 10,
            "packet_id": 555,
            "label": "Tester follow-up",
        },
    )
    tr_event = {
        "kind": "traceroute",
        "ident": "ev-tr-555",
        "direction": "in",
        "sender": TESTER,
        "target": LOCAL,
        "packet_id": 556,
        "request_id": 555,
        "time": now,
        "observed_at": now,
        "transport": "TRANSPORT_LORA",
        "via_mqtt": False,
        "hop_start": 5,
        "hop_limit": 4,
        "snr": 3.5,
        "rssi": -82,
        "data": {
            "route": [int(RELAY[1:], 16)],
            "snrTowards": [16, -24],
            "routeBack": [int(RELAY[1:], 16)],
            "snrBack": [20, 12],
        },
    }
    store.record(SCOPE, tr_event)

    daemon = RadioDaemon.__new__(RadioDaemon)
    daemon.store = store
    daemon.session_lock = MagicMock()
    daemon._responder_lock = MagicMock()
    daemon._roundtrip_reply_cooldowns = {}
    daemon._own_sent_packet_ids = set()
    daemon.session = MagicMock()
    daemon.session.snapshot = {
        "scope": SCOPE,
        "local_id": LOCAL,
        "nodes": [
            {"id": LOCAL, "name": "Base", "metrics": {"channelUtilization": 5.0, "airUtilTx": 1.0}},
            {"id": TESTER, "name": "TesterNode"},
        ],
    }
    daemon.session.call.return_value = {"packet_id": 777}

    cfg = tmp_path / "station.toml"
    monkeypatch.setenv("MESHDECK_STATION_CONFIG", str(cfg))
    for switch in ("responder_enabled", "responder_roundtrip_dm_enabled"):
        cfg.write_text(f"[transmitters]\n{switch} = false\n")
        cfg.chmod(0o600)
        daemon._handle_traceroute_roundtrip_reply(tr_event)
        daemon.session.call.assert_not_called()
    cfg.write_text("")
    for transport in (None, 5, "TRANSPORT_MQTT"):
        daemon._handle_traceroute_roundtrip_reply(dict(tr_event, transport=transport))
        daemon.session.call.assert_not_called()

    daemon._handle_traceroute_roundtrip_reply(tr_event)
    assert daemon.session.call.call_count == 1
    _, kwargs = daemon.session.call.call_args
    assert kwargs["to"] == TESTER and kwargs["to"] != "^all"
    assert kwargs["channel"] == 1
    assert len(kwargs["text"].encode("utf-8")) < 200
    assert "out 2 hop(s)" in kwargs["text"] and "back 2 hop(s)" in kwargs["text"]
    assert "-6.0dB" in kwargs["text"] and "+3.0dB" in kwargs["text"]

    reps = store.tester_reports(SCOPE)
    assert reps[0]["roundtrip_outcome"] == "roundtrip_replied"

    # Second call within 6h is held by cooldown
    daemon._handle_traceroute_roundtrip_reply(tr_event)
    assert daemon.session.call.call_count == 1
    # A duplicate must not erase the durable six-hour cooldown on restart.
    assert store.tester_reports(SCOPE)[0]["roundtrip_outcome"] == "roundtrip_replied"
    daemon._roundtrip_reply_cooldowns.clear()
    daemon._handle_traceroute_roundtrip_reply(tr_event)
    assert daemon.session.call.call_count == 1

    # Airtime busy holds on a fresh report without a prior reply.
    with store.db:
        store.db.execute("UPDATE tester_reports SET roundtrip_outcome=NULL")
    daemon._roundtrip_reply_cooldowns.clear()
    daemon.session.snapshot["nodes"][0]["metrics"]["channelUtilization"] = 40.0
    daemon._handle_traceroute_roundtrip_reply(tr_event)
    assert daemon.session.call.call_count == 1
    assert store.tester_reports(SCOPE)[0]["roundtrip_outcome"] == "held: airtime"
    store.close()


def test_b5_host_status_reach_starter_scripts_and_survey_control(tmp_path):
    raw = {
        "reach": {
            "confirmed": {
                "count": 3,
                "max_distance_km": 24.567,
                "farthest_name": "RichNode",
                "farthest_id": "!435a2b34",
                "latitude": 38.21,
                "longitude": -84.55,
            },
            "frontier": [
                {
                    "id": "!0190231d",
                    "name": "FrontA",
                    "distance_km": 42.19,
                    "bearing": "S",
                    "hops": 3,
                    "position": {"latitude": 38.0, "longitude": -84.5},
                }
            ],
            "relays": [{"id": RELAY, "name": "DDS1", "dependents": 5, "backbone_links": 4}],
            "next": ["Test frontier node FrontA — run: mesh traceroute !0190231d"],
            "paths": {
                "!435a2b34": {
                    "name": "RichNode",
                    "path": ["ROOK", "DDS1", "RichNode"],
                    "hops": 2,
                    "min_snr_db": -4.25,
                    "count": 6,
                }
            },
        }
    }
    encoded = host_status.encode(raw)
    assert len(encoded) < 8192
    txt = encoded.decode("utf-8")
    assert "latitude" not in txt and "longitude" not in txt and "38.21" not in txt
    parsed = json.loads(txt)
    assert parsed["reach"]["confirmed"]["max_distance_km"] == 24.6
    assert parsed["reach"]["paths"]["!435a2b34"]["hops"] == 2

    # Verify starter words exist
    for word in ("reach", "frontier", "relays", "next", "path"):
        assert word in starter_scripts.SOURCES

    # Verify !sh survey start LABEL and !sh survey finish from pinned node
    st_toml = tmp_path / "config/station.toml"
    st_toml.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    st_toml.write_text(f'[station]\nlocal_node_id = "{LOCAL}"\npinned_node_id = "{PINNED}"\n')
    st_toml.chmod(0o600)
    save_config(
        tmp_path / "config/shell-bridge.json",
        dict(DEFAULTS, public_key=KEY, enabled=True, rate_seconds=1),
    )
    store = Store(tmp_path / "data")
    send = Mock()

    def survey_cb(action, label, sender):
        if action == "start":
            store.enroll_survey_node(SCOPE, sender, label=label, now=1000.0)
            return store.start_survey(SCOPE, label=label, now=1000.0)
        return store.finish_survey(SCOPE, now=1060.0)

    bridge = ShellBridge(
        send,
        tmp_path / "config",
        Mock(),
        tmp_path / "state",
        survey_handler=survey_cb,
    )
    bridge._reply = lambda text, e, c: send(text, e["sender"], c["public_key"], e["packet_id"])
    try:
        ev1 = {
            "text": "!sh survey start I75-Test",
            "sender": PINNED,
            "target": LOCAL,
            "packet_id": 10,
            "pki_encrypted": True,
            "public_key": KEY,
            "rx_time": time.time(),
            "via_mqtt": False,
            "transport_mechanism": 1,
            "firmware_verified": True,
            "reply_policy_safe": True,
            "port": "TEXT_MESSAGE_APP",
        }
        assert bridge.consume(ev1, LOCAL)
        bridge.queue.join()
        assert "Survey started: I75-Test" in send.call_args.args[0]

        time.sleep(1.1)
        ev2 = dict(ev1, packet_id=11, text="!sh survey finish", rx_time=time.time())
        assert bridge.consume(ev2, LOCAL)
        bridge.queue.join()
        assert "Survey finished: I75-Test" in send.call_args.args[0]
    finally:
        bridge.close()
        store.close()


def test_b6_digest_alerts_60m_cooldown_and_stdin_adapter(tmp_path):
    store = Store(tmp_path)
    now = 200000.0
    for i in range(3):
        store.record_link(
            SCOPE,
            event_id=f"lk1-{i}",
            from_node=LOCAL,
            to_node=RELAY,
            source_kind="traceroute",
            snr=5.0,
            observed=now - 100,
        )
        store.record_link(
            SCOPE,
            event_id=f"lk2-{i}",
            from_node=RELAY,
            to_node=TESTER,
            source_kind="traceroute",
            snr=2.0,
            observed=now - 50 * 3600,
        )

    snap = {
        "scope": SCOPE,
        "local_id": LOCAL,
        "nodes": [
            {
                "id": LOCAL,
                "name": "Base",
                "local": True,
                "position": {"latitude": 38.2133, "longitude": -84.5499},
            },
            {
                "id": RELAY,
                "name": "SolarHub",
                "last_heard": now - 8 * 3600,
                "position": {"latitude": 38.2100, "longitude": -84.5400},
            },
            {
                "id": TESTER,
                "name": "FarNode",
                "last_heard": now - 60,
                "position": {"latitude": 38.0100, "longitude": -84.5000},
            },
        ],
    }
    store.record_observation(
        SCOPE,
        {
            "kind": "message",
            "direction": "in",
            "sender": TESTER,
            "observed_at": now - 60,
            "transport": "TRANSPORT_LORA",
            "via_mqtt": False,
            "hop_start": 5,
            "hop_limit": 3,
            "snr": 1.5,
            "rssi": -95,
        },
    )

    dg = build_digest(store, SCOPE, snap, days=7.0, now=now)
    assert "MeshDeck Digest" in dg["text"]
    assert "38.2133" not in dg["text"] and "-84.5499" not in dg["text"]

    sink_file = tmp_path / "notif_out.txt"
    cfg = {
        "notifications": {
            "enabled": True,
            "command": [
                sys.executable,
                "-c",
                f"import sys, pathlib; pathlib.Path({str(sink_file)!r}).write_text(sys.stdin.read())",  # noqa: E501
            ],
        }
    }
    res_n = send_notification("Test stdin alert", config=cfg)
    assert res_n["delivered"] is True
    assert sink_file.read_text().strip() == "Test stdin alert"
    assert send_notification("Disabled check", config={})["status"] == "disabled"

    alerts1 = evaluate_alerts(store, SCOPE, snap, now=now, notify=True, config=cfg)
    kinds1 = {a["alert_kind"] for a in alerts1}
    assert "critical_node_silent" in kinds1
    assert "backbone_link_unseen_48h" in kinds1
    assert "first_time_rf_node_over_15km" in kinds1

    # Immediate re-evaluation within 60m cooldown must not refire
    alerts2 = evaluate_alerts(store, SCOPE, snap, now=now + 600, notify=False, config=cfg)
    assert alerts2 == []

    # Verify systemd timer/service files exist
    root = Path(__file__).resolve().parents[1]
    assert (root / "systemd/meshdeck-digest.service").is_file()
    assert (root / "systemd/meshdeck-digest.timer").is_file()
    store.close()
