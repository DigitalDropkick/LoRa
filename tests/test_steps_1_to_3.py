import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from meshdeck.daemon import RadioDaemon
from meshdeck.diagnostics import safe_event
from meshdeck.links import (
    backbone,
    best_paths,
    critical_nodes,
    extract_traceroute_links,
    inbound_relays,
    link_summary,
    resolve_relay,
)
from meshdeck.radio import packet_event
from meshdeck.signal_report import signal_report
from meshdeck.storage import Store

SCOPE = "radio:!00000001"
LOCAL = "!00000001"
RELAY = "!00000130"  # low byte 0x30 (48)
RELAY_COLLIDE = "!00000230"  # also low byte 0x30 (48)
REMOTE = "!00000099"


def make_daemon(tmp_path, *, ch_util=1.0, tx_util=0.5):
    store = Store(tmp_path)
    daemon = object.__new__(RadioDaemon)
    daemon.store = store
    daemon.session_lock = MagicMock()
    daemon.session_lock.__enter__ = MagicMock(return_value=None)
    daemon.session_lock.__exit__ = MagicMock(return_value=None)
    daemon._responder_lock = __import__("threading").Lock()
    daemon._sender_cooldowns = {}
    daemon._last_public_reply = 0.0
    daemon._own_sent_packet_ids = set()
    daemon._followup_cooldowns = {}

    sent_calls = []
    trace_calls = []

    def fake_call(op, **kwargs):
        if op == "send":
            pkt_id = 5000 + len(sent_calls)
            sent_calls.append(dict(kwargs, packet_id=pkt_id))
            return {"packet_id": pkt_id, "status": "queued"}
        if op == "traceroute":
            trace_calls.append(kwargs)
            return {"packet_id": 9000 + len(trace_calls), "status": "requested"}
        return {}

    daemon.session = SimpleNamespace(
        connected=True,
        scope=SCOPE,
        snapshot={
            "scope": SCOPE,
            "local_id": LOCAL,
            "connected": True,
            "nodes": [
                {
                    "id": LOCAL,
                    "name": "Station",
                    "local": True,
                    "position": {"latitude": 38.0, "longitude": -84.0},
                    "metrics": {"channelUtilization": ch_util, "airUtilTx": tx_util},
                },
                {
                    "id": RELAY,
                    "name": "Solar Relay",
                    "short_name": "REL1",
                    "local": False,
                },
                {
                    "id": REMOTE,
                    "name": "Tester",
                    "local": False,
                    "position": {"latitude": 38.1, "longitude": -84.0, "time": 1000},
                },
            ],
        },
        call=fake_call,
    )
    return daemon, store, sent_calls, trace_calls


def test_step1_unknown_hops_mqtt_wording_cooldown_loop_guard_and_report(tmp_path):
    daemon, store, sent, traces = make_daemon(tmp_path)

    # 1. Unknown hops never render as direct; report row written with no text; follow-up trace queued once  # noqa: E501
    ev_unknown = {
        "kind": "message",
        "event_id": "ev-unk",
        "sender": REMOTE,
        "target": LOCAL,
        "channel": 0,
        "packet_id": 101,
        "observed_at": 1000.0,
        "transport": "TRANSPORT_LORA",
        "hop_start": None,
        "hop_limit": None,
        "snr": 4.5,
        "rssi": -80,
        "text": "ping secret payload text",
        "direction": "in",
    }
    daemon._handle_ping(ev_unknown)
    assert len(sent) == 1
    assert "hops unknown" in sent[0]["text"]
    assert "direct" not in sent[0]["text"].lower()
    assert len(sent[0]["text"].encode("utf-8")) < 200
    assert len(traces) == 1 and traces[0]["label"] == "Tester follow-up" and traces[0]["hops"] == 3

    reports = store.tester_reports(SCOPE)
    assert len(reports) == 1
    assert reports[0]["outcome"] == "replied"
    assert "secret payload text" not in json.dumps(reports)

    # 2. Per-sender cooldown (60s): second test at +20s is held and does not send or re-trace
    ev_soon = dict(ev_unknown, event_id="ev-soon", packet_id=102, observed_at=1020.0)
    daemon._handle_ping(ev_soon)
    assert len(sent) == 1
    assert len(traces) == 1
    reports = store.tester_reports(SCOPE)
    assert any(r["outcome"] == "held: sender_cooldown" for r in reports)

    # 3. Public-channel floor (10s across all senders)
    other_sender = "!00000088"
    ev_pub1 = dict(
        ev_unknown, event_id="pub1", sender=other_sender, target="^all", observed_at=1100.0
    )
    ev_pub2 = dict(
        ev_unknown, event_id="pub2", sender="!00000077", target="^all", observed_at=1105.0
    )
    daemon._handle_ping(ev_pub1)
    daemon._handle_ping(ev_pub2)
    assert len(sent) == 2  # pub1 sent, pub2 held by 10s public floor
    assert any(r["outcome"] == "held: public_floor" for r in store.tester_reports(SCOPE))

    # 4. MQTT-only wording & no follow-up trace on MQTT
    ev_mqtt = dict(
        ev_unknown,
        event_id="ev-mqtt",
        sender="!00000066",
        target=LOCAL,
        observed_at=1200.0,
        transport="TRANSPORT_MQTT",
        via_mqtt=True,
        hop_start=7,
        hop_limit=7,
    )
    daemon._handle_ping(ev_mqtt)
    assert "MQTT only, not heard over radio" in sent[-1]["text"]
    assert "direct" not in sent[-1]["text"].lower()
    assert len(traces) == 2 and all(
        t["to"] != "!00000066" for t in traces
    )  # No new trace for MQTT sender

    # 5. Loop guard: never reply to PONG, Copy , local node, or reply_id pointing to own sent packet
    before_cnt = len(sent)
    daemon._handle_ping(dict(ev_unknown, event_id="lg1", sender=LOCAL, observed_at=2000.0))
    daemon._handle_ping(
        dict(ev_unknown, event_id="lg2", text="PONG! something", observed_at=2000.0)
    )
    daemon._handle_ping(
        dict(ev_unknown, event_id="lg3", text="Copy Tester! ...", observed_at=2000.0)
    )
    daemon._handle_ping(
        dict(ev_unknown, event_id="lg4", reply_id=sent[0]["packet_id"], observed_at=2000.0)
    )
    assert len(sent) == before_cnt

    # 6. Airtime hold (>=25% ch_util or >=5% tx_util)
    daemon.session.snapshot["nodes"][0]["metrics"]["channelUtilization"] = 26.0
    daemon._handle_ping(dict(ev_unknown, event_id="air1", sender="!00000055", observed_at=3000.0))
    assert len(sent) == before_cnt
    assert any(r["outcome"] == "held: airtime" for r in store.tester_reports(SCOPE))
    store.close()


def test_responder_no_false_success_or_reply_to_another_station(tmp_path):
    daemon, store, sent, traces = make_daemon(tmp_path)
    ev = packet_event(
        {
            "from": 0x99,
            "to": 2,
            "id": 42,
            "transportMechanism": "TRANSPORT_LORA",
            "decoded": {"portnum": "TEXT_MESSAGE_APP", "text": "ping"},
        }
    )
    daemon._handle_ping(ev)
    assert not sent and not store.tester_reports(SCOPE)
    daemon.session.call = MagicMock(side_effect=TimeoutError)
    daemon._handle_ping(dict(ev, target=LOCAL))
    assert daemon.session.call.call_count == 1
    assert store.tester_reports(SCOPE)[0]["outcome"] == "submission unconfirmed"
    assert not traces
    store.close()


def paired_check(target=LOCAL):
    event = dict(
        kind="message",
        sender=REMOTE,
        direction="in",
        target=target,
        channel=0,
        packet_id=27,
        transport="TRANSPORT_LORA",
        observed_at=1200.0,
        text="radio check",
        hop_start=4,
        hop_limit=2,
        snr=7.0,
        rssi=-43,
        relay_node=48,
        event_id="main",
    )
    solar = dict(
        event,
        kind="packet",
        event_id="secondary",
        observed_at=1197.0,
        snr=-10.75,
        rssi=-108,
        hop_limit=3,
        relay_node=38,
    )
    fleet = SimpleNamespace(ids={"rook": LOCAL, "solar": RELAY}, state="connected")
    return event, solar, fleet


@pytest.mark.parametrize("target", [LOCAL, "^all"])
def test_check_uses_earlier_solar_leg_and_keeps_primary_history(tmp_path, target):
    daemon, store, sent, traces = make_daemon(tmp_path)
    event, solar, daemon.fleet = paired_check(target)
    store.record("radio:" + RELAY, solar)
    daemon._handle_ping(event)
    assert len(sent) == 1 and len(traces) == 1
    msg = sent[0]
    assert msg["to"] == (REMOTE if target == LOCAL else "^all")
    assert msg["reply_id"] == 27 and msg["channel"] == 0
    assert "Solar last hop (1 hop)" in msg["text"] and "Rook 2 hops" in msg["text"]
    assert "SNR -10.75dB" in msg["text"] and "RSSI -108dBm" in msg["text"]
    assert "via" not in msg["text"] and "-43dBm" not in msg["text"]
    assert len(msg["text"].encode()) < 200
    (report,) = store.tester_reports(SCOPE)
    assert (report["snr"], report["rssi"]) == (7.0, -43)
    assert len(store.tester_reports("radio:" + RELAY)) == 0
    store.close()


@pytest.mark.parametrize(
    "change",
    [
        {"observed_at": 1189},
        {"observed_at": 1200.1},
        {"packet_id": 28},
        {"sender": RELAY},
        {"target": "^all"},
        {"channel": 1},
        {"hop_start": 5},
        {"hop_limit": 2},
        {"hop_limit": 1},
        {"hop_limit": None},
        {"via_mqtt": True},
        {"transport": "TRANSPORT_MQTT"},
        {"simulated": True},
        {"transport": None},
        {"snr": None, "rssi": None},
        {"direction": "out"},
        {"kind": "telemetry"},
    ],
)
def test_unmatched_or_downstream_solar_never_replaces_local(tmp_path, change):
    event, solar, fleet = paired_check()
    store = Store(tmp_path)
    store.record("radio:" + RELAY, dict(solar, **change))
    result = signal_report(store, fleet, SCOPE, event)
    assert "Rook last hop" in result and "RSSI -43dBm" in result and "Solar unavailable" in result
    assert "via" not in result and "-108" not in result
    store.close()


def test_same_byte_is_not_a_receiver_and_ambiguous_levels_never_mix(tmp_path):
    event, solar, fleet = paired_check()
    store = Store(tmp_path)
    store.record("radio:" + RELAY_COLLIDE, solar)
    assert "Solar unavailable" in signal_report(store, fleet, SCOPE, event)
    store.record("radio:" + RELAY, dict(solar, hop_limit=4, snr=None))
    result = signal_report(store, fleet, SCOPE, event)
    assert "Solar RF direct" in result and "RSSI -108dBm" in result and "SNR" not in result
    assert "Rook RF direct" in signal_report(store, fleet, SCOPE, dict(event, hop_limit=4))
    assert "RSSI" not in signal_report(store, fleet, SCOPE, dict(event, via_mqtt=True))
    fleet.state = "unavailable"
    assert "Solar unavailable" in signal_report(store, fleet, SCOPE, event)
    fleet.state = "connected"
    store.record("radio:" + RELAY, dict(solar, event_id="conflicting"))
    assert "Solar unavailable" in signal_report(store, fleet, SCOPE, event)
    store.close()


def test_relay_lookup_requires_recent_matching_direct_evidence(tmp_path):
    store = Store(tmp_path)
    now = 900000
    direct = dict(kind="packet", sender=RELAY, transport=1, hop_start=3, hop_limit=3)
    sql = []
    store.db.set_trace_callback(sql.append)
    store.record(SCOPE, dict(direct, observed_at=now - 1))
    assert not any("SELECT node, observed, evidence" in q for q in sql)
    store.record(SCOPE, dict(direct, sender=RELAY_COLLIDE, observed_at=now - 8 * 86400))
    store.record(SCOPE, dict(direct, sender=RELAY_COLLIDE, via_mqtt=True, observed_at=now - 2))
    via = dict(direct, sender=REMOTE, relay_node=0x30, hop_limit=2)
    store.record(SCOPE, dict(via, observed_at=now))
    assert store.observation_history(SCOPE)[0]["evidence"]["relay_resolution"]["node"] == RELAY
    store.record(SCOPE, dict(direct, sender=RELAY_COLLIDE, observed_at=now + 1))
    store.record(SCOPE, dict(via, observed_at=now + 2))
    res = store.observation_history(SCOPE)[0]["evidence"]["relay_resolution"]
    assert res["status"] == "ambiguous"
    store.close()


def test_step2_relay_capture_and_resolution(tmp_path):
    # 1. packet_event & safe_event extract relayNode and nextHop (0 or missing -> None)
    pkt_zero = {
        "from": 2,
        "to": 1,
        "relayNode": 0,
        "nextHop": 0,
        "decoded": {"portnum": "POSITION_APP"},
    }
    ev0 = packet_event(pkt_zero)
    assert ev0["relay_node"] is None and ev0["next_hop"] is None

    pkt_valid = {
        "from": 0x99,
        "to": 1,
        "relayNode": 0x30,
        "nextHop": 0x12,
        "decoded": {"portnum": "POSITION_APP"},
    }
    ev1 = safe_event(packet_event(pkt_valid))
    assert ev1["relay_node"] == 0x30 and ev1["next_hop"] == 0x12

    # 2. resolve_relay: single match in direct_neighbors -> resolved
    nodes = [{"id": RELAY}, {"id": REMOTE}, {"id": "!00000330"}]
    res_single = resolve_relay(0x30, nodes, {RELAY})
    assert res_single["status"] == "resolved" and res_single["node"] == RELAY

    # 3. Two-candidate collision in direct_neighbors -> ambiguous
    res_ambig = resolve_relay(0x30, nodes + [{"id": RELAY_COLLIDE}], {RELAY, RELAY_COLLIDE})
    assert res_ambig["status"] == "ambiguous" and res_ambig["candidates"] == [RELAY, RELAY_COLLIDE]

    # 4. Match in full node DB that is NOT a 0-hop direct neighbor stays unknown
    res_not_direct = resolve_relay(0x30, nodes, set())
    assert res_not_direct["status"] == "unknown" and res_not_direct["node"] is None


def test_step3_link_table_read_models_and_idempotent_backfill(tmp_path):
    store = Store(tmp_path)
    now = 10000.0

    # 1. SNR array length mismatch yields no links; MQTT traces excluded
    req = {
        "ident": "t1",
        "packet_id": 10,
        "source": LOCAL,
        "destination": REMOTE,
        "requested": now - 100,
    }
    bad_snr_resp = {
        "kind": "traceroute",
        "event_id": "e-bad",
        "request_id": 10,
        "sender": REMOTE,
        "target": LOCAL,
        "observed_at": now - 90,
        "transport": "TRANSPORT_LORA",
        "data": {
            "route": [int(RELAY[1:], 16)],
            "snrTowards": [24],
            "routeBack": [],
            "snrBack": [20],
        },
    }
    assert extract_traceroute_links(req, bad_snr_resp) == []

    mqtt_resp = dict(
        bad_snr_resp,
        transport="TRANSPORT_MQTT",
        via_mqtt=True,
        data={"route": [], "snrTowards": [24], "routeBack": [], "snrBack": [20]},
    )
    assert extract_traceroute_links(req, mqtt_resp) == []

    # 2. Record valid 2-hop traceroute (LOCAL -> RELAY -> REMOTE and back) on 3 occasions for backbone & critical node  # noqa: E501
    for i in range(3):
        tid = f"tr-{i}"
        pid = 200 + i
        store.record(
            SCOPE,
            {
                "kind": "trace_request",
                "event_id": tid,
                "diagnostic_id": tid,
                "packet_id": pid,
                "sender": LOCAL,
                "target": REMOTE,
                "time": now - 500 + i * 60,
                "timeout": 60,
                "label": "Step3",
            },
        )
        store.record(
            SCOPE,
            {
                "kind": "traceroute",
                "event_id": f"resp-{i}",
                "request_id": pid,
                "sender": REMOTE,
                "target": LOCAL,
                "observed_at": now - 490 + i * 60,
                "transport": "TRANSPORT_LORA",
                "hop_start": 3,
                "hop_limit": 2,
                "data": {
                    "route": [int(RELAY[1:], 16)],
                    "snrTowards": [28, -20],
                    "routeBack": [int(RELAY[1:], 16)],
                    "snrBack": [-16, 24],
                },
            },
        )

    # 3. Record 0-hop direct observation from RELAY so RELAY is in direct_neighbors_7d, then relayed packet with relay_node=0x30  # noqa: E501
    store.record(
        SCOPE,
        {
            "kind": "position",
            "event_id": "dir-rel",
            "sender": RELAY,
            "observed_at": now - 200,
            "transport": "TRANSPORT_LORA",
            "hop_start": 3,
            "hop_limit": 3,
            "snr": 7.0,
            "rssi": -70,
            "data": {},
        },
    )
    store.record(
        SCOPE,
        {
            "kind": "position",
            "event_id": "rel-pkt",
            "sender": REMOTE,
            "observed_at": now - 100,
            "transport": "TRANSPORT_LORA",
            "hop_start": 3,
            "hop_limit": 2,
            "relay_node": 0x30,
            "snr": 6.5,
            "rssi": -72,
            "data": {},
        },
    )

    # 4. Backfill is idempotent
    store.backfill_links(SCOPE)
    added_second = store.backfill_links(SCOPE)
    assert added_second == 0

    rows = store.link_rows(SCOPE)
    summary = link_summary(rows, now=now)
    pair_map = {(s["node_a"], s["node_b"]): s for s in summary}
    assert pair_map[(LOCAL, RELAY)]["directionality"] == "two-way"
    assert pair_map[(REMOTE, RELAY)]["directionality"] == "two-way"

    bb = backbone(rows, now=now)
    assert len(bb) == 2

    # RELAY is the bridge node between LOCAL and REMOTE -> reported as critical
    crit = critical_nodes(rows, LOCAL, now=now)
    assert len(crit) == 1 and crit[0]["node"] == RELAY and REMOTE in crit[0]["dependent_nodes"]

    bp = best_paths(store.diagnostic_history(SCOPE, now=now), REMOTE, now=now)
    assert bp["most_frequent"]["path"] == [LOCAL, RELAY, REMOTE]
    assert bp["most_frequent"]["count"] == 3

    in_rel = inbound_relays(store.observation_history(SCOPE), now=now)
    assert len(in_rel) == 1 and in_rel[0]["relay_node"] == RELAY and in_rel[0]["share"] == 1.0
    store.close()
