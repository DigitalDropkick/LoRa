"""Tests for Part E: E1 (Gateway-reported links from MQTT), E2 (Second station sync), and E3 (Neighbor reports)."""  # noqa: E501

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from meshtastic.protobuf import mqtt_pb2, portnums_pb2

from meshdeck.advisor import next_actions
from meshdeck.links import GATEWAY_EVIDENCE_LABEL, source_counts
from meshdeck.radio import parse_mqtt_service_envelope
from meshdeck.storage import Store


def _make_envelope_bytes(
    gateway_id: str = "!10000030",
    sender_num: int = 0x1000001C,
    packet_id: int = 1001,
    hop_start: int = 3,
    hop_limit: int = 3,
    rx_snr: float = 6.5,
    rx_rssi: int = -70,
    relay_node: int = 0,
    via_mqtt: bool = False,
    portnum: int = int(portnums_pb2.PortNum.TEXT_MESSAGE_APP),
    payload: bytes = b"SECRET_MESSAGE_TEXT_NEVER_STORE",
) -> bytes:
    se = mqtt_pb2.ServiceEnvelope()
    se.gateway_id = gateway_id
    se.channel_id = "LongFast"
    setattr(se.packet, "from", sender_num)
    se.packet.to = 0xFFFFFFFF
    se.packet.id = packet_id
    se.packet.hop_start = hop_start
    se.packet.hop_limit = hop_limit
    se.packet.rx_snr = rx_snr
    se.packet.rx_rssi = rx_rssi
    se.packet.rx_time = 1794440000
    se.packet.relay_node = relay_node
    se.packet.via_mqtt = via_mqtt
    se.packet.decoded.portnum = portnum
    se.packet.decoded.payload = payload
    return se.SerializeToString()


def test_e1_parse_service_envelope_allowlist_and_map_report():
    raw = _make_envelope_bytes(payload=b"PRIVATE_DM_BODY_DO_NOT_READ")
    ev = parse_mqtt_service_envelope("msh/US/2/e/LongFast/!10000030", raw, observed_at=1000.0)
    assert ev is not None
    assert ev["kind"] == "mqtt_envelope"
    assert ev["gateway_id"] == "!10000030"
    assert ev["sender"] == "!1000001c"
    assert ev["packet_id"] == 1001
    assert ev["hop_start"] == 3
    assert ev["hop_limit"] == 3
    assert ev["rx_snr"] == 6.5
    assert ev["rx_rssi"] == -70
    assert ev["evidence_label"] == GATEWAY_EVIDENCE_LABEL
    assert "PRIVATE_DM_BODY_DO_NOT_READ" not in json.dumps(ev)
    assert "text" not in ev

    mr = mqtt_pb2.MapReport()
    mr.role = 2
    mr.hw_model = 43
    mr.firmware_version = "2.7.26"
    mr.latitude_i = 380000000
    mr.longitude_i = -840000000
    mr.altitude = 265
    raw_mr = _make_envelope_bytes(
        packet_id=1002,
        portnum=int(portnums_pb2.PortNum.MAP_REPORT_APP),
        payload=mr.SerializeToString(),
    )
    ev_mr = parse_mqtt_service_envelope("msh/US/2/e/LongFast/!10000030", raw_mr, observed_at=1005.0)
    assert ev_mr is not None
    assert "map_report" in ev_mr["populated_fields"]
    assert ev_mr["map_report"]["firmware_version"] == "2.7.26"
    assert ev_mr["map_report"]["source"] == "self-reported via MQTT"
    assert ev_mr["map_report"]["evidence_label"] == GATEWAY_EVIDENCE_LABEL
    assert ev_mr["map_report"]["position"]["source"] == "self-reported via MQTT"


def test_e1_gateway_links_dedup_rate_limit_relay_and_separation(tmp_path):
    st = Store(tmp_path)
    scope = "radio:!10000077"
    now = 1794440000.0
    st.record_link(
        scope,
        event_id="tr-1",
        from_node="!1000001c",
        to_node="!10000030",
        source_kind="traceroute",
        snr=8.0,
        observed=now - 100,
    )
    ev1 = parse_mqtt_service_envelope(
        "msh/US/2/e/LongFast/!10000030",
        _make_envelope_bytes(
            gateway_id="!10000030",
            sender_num=0x1000001C,
            packet_id=5001,
            hop_start=3,
            hop_limit=3,
            rx_snr=4.0,
        ),
        observed_at=now,
    )
    r1 = st.record_mqtt_envelope(scope, ev1)
    assert r1["recorded"] is True
    assert r1["links_added"] == 1
    r_dup = st.record_mqtt_envelope(scope, ev1)
    assert r_dup["recorded"] is False and r_dup["reason"] == "duplicate"

    ev2 = parse_mqtt_service_envelope(
        "msh/US/2/e/LongFast/!10000030",
        _make_envelope_bytes(
            gateway_id="!10000030",
            sender_num=0x1000001C,
            packet_id=5002,
            hop_start=3,
            hop_limit=3,
            rx_snr=10.0,
        ),
        observed_at=now + 120,
    )
    r2 = st.record_mqtt_envelope(scope, ev2)
    assert r2["recorded"] is True
    assert r2["links_added"] == 0

    ev_relay = parse_mqtt_service_envelope(
        "msh/US/2/e/LongFast/!10000030",
        _make_envelope_bytes(
            gateway_id="!10000030",
            sender_num=0x10000008,
            packet_id=5003,
            hop_start=3,
            hop_limit=2,
            rx_snr=5.0,
            relay_node=0x1C,
        ),
        observed_at=now + 180,
    )
    r_rel = st.record_mqtt_envelope(scope, ev_relay)
    assert r_rel["recorded"] is True
    assert r_rel["links_added"] >= 1

    rep_default = st.links_report(scope, now=now + 200)
    assert rep_default["include_gateway_reports"] is False
    assert len(rep_default["links"]) == 1
    assert rep_default["links"][0]["sources"] == ["traceroute"]
    assert rep_default["links"][0]["evidence_label"] == "measured"

    rep_incl = st.links_report(scope, now=now + 200, include_gateway_reports=True)
    assert rep_incl["include_gateway_reports"] is True
    assert len(rep_incl["links"]) >= 2
    gw_only = [lk for lk in rep_incl["links"] if lk["evidence_label"] == GATEWAY_EVIDENCE_LABEL]
    assert len(gw_only) >= 1
    assert gw_only[0]["verified"] is False

    gw_rep = st.gateways_report(scope, now=now + 200)
    assert gw_rep["gateway_count"] == 1
    assert gw_rep["duplicates_measured_count"] == 1
    assert "rx_snr" in gw_rep["populated_fields"]
    st.close()


def test_e2_second_station_scripts_and_stations_summary(tmp_path):
    db1 = tmp_path / "station_remote"
    db2 = tmp_path / "station_primary"
    sync_dir = tmp_path / "sync"
    inbox_dir = sync_dir / "inbox"
    inbox_dir.mkdir(parents=True, exist_ok=True)

    st_rem = Store(db1)
    rem_scope = "radio:!10000008"
    st_rem.record_link(
        rem_scope,
        event_id="rem-lk-1",
        from_node="!1000001c",
        to_node="!10000008",
        source_kind="direct",
        snr=7.5,
        observed=1794440000.0,
    )
    st_rem.close()

    repo_root = Path(__file__).resolve().parents[1]
    # Resolve the meshdeck entry point from the active environment (or create a clean wrapper to python -m meshdeck.cli)  # noqa: E501
    venv_meshdeck = Path(sys.executable).parent / "meshdeck"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    if (
        venv_meshdeck.is_file()
        and (Path(sys.executable).parent.parent / "pyvenv.cfg").exists()
        and "staging" not in str(venv_meshdeck)
    ):
        meshdeck_bin = str(venv_meshdeck)
    else:
        wrapper = bin_dir / "meshdeck"
        wrapper.write_text(
            f'#!/usr/bin/env bash\nexec "{sys.executable}" -m meshdeck.cli "$@"\n',
            encoding="utf-8",
        )
        wrapper.chmod(0o755)
        meshdeck_bin = str(wrapper)

    # 1. Verify missing MESHDECK_BIN fails with exit 127 and a one-line message naming MESHDECK_BIN
    bad_res = subprocess.run(
        ["bash", str(repo_root / "scripts/sync-observations.sh")],
        env={**os.environ, "MESHDECK_BIN": "/nonexistent/meshdeck-missing"},
        capture_output=True,
        text=True,
    )
    assert bad_res.returncode == 127
    assert "MESHDECK_BIN" in bad_res.stderr

    # 2. Run sync-observations.sh using the clean meshdeck entry point
    env_exp = {
        **os.environ,
        "PATH": f"{Path(meshdeck_bin).parent}:{os.environ.get('PATH', '')}",
        "MESHDECK_SYNC_DIR": str(sync_dir),
        "MESHDECK_STATION_LABEL": "remote2",
        "MESHDECK_SCOPE": rem_scope,
        "MESHDECK_DATA_DIR": str(db1),
    }
    env_exp.pop("MESHDECK_BIN", None)
    out_exp = subprocess.check_output(
        ["bash", str(repo_root / "scripts/sync-observations.sh")], env=env_exp, text=True
    )
    exp_res = json.loads(out_exp.strip())
    assert exp_res["status"] == "spooled"
    spool_file = Path(exp_res["file"])
    assert spool_file.is_file()

    dest_file = inbox_dir / spool_file.name
    spool_file.rename(dest_file)
    env_imp = {
        **os.environ,
        "PATH": f"{Path(meshdeck_bin).parent}:{os.environ.get('PATH', '')}",
        "MESHDECK_SYNC_DIR": str(sync_dir),
        "MESHDECK_DATA_DIR": str(db2),
    }
    env_imp.pop("MESHDECK_BIN", None)
    out_imp = subprocess.check_output(
        ["bash", str(repo_root / "scripts/import-observations.sh")], env=env_imp, text=True
    )
    imp_res = json.loads(out_imp.strip())
    assert imp_res["status"] == "ok" and imp_res["imported_files"] == 1
    assert not dest_file.exists()
    assert (sync_dir / "archive" / spool_file.name).is_file()

    st_pri = Store(db2)
    summary = st_pri.stations_summary(primary_scope="radio:!10000077")
    assert summary["secondary_count"] == 1
    sec = [s for s in summary["stations"] if s["scope"] == "station:remote2"][0]
    assert sec["link_count"] == 1
    st_pri.close()


def test_e3_neighbor_reports_do_next_and_source_counts(tmp_path, monkeypatch):
    cfg_file = tmp_path / "station.toml"
    cfg_file.write_text(
        'local_node_id = "!10000077"\nown_node_ids = ["!10000077", "!10000030"]\n',
        encoding="utf-8",
    )
    cfg_file.chmod(0o600)
    monkeypatch.setenv("MESHDECK_STATION_CONFIG", str(cfg_file))
    now = 1794440000.0
    nodes = [
        {"id": "!10000077", "name": "Base Station", "local": True},
        {"id": "!10000030", "name": "Relay Node"},
    ]
    obs = [{"kind": "neighborinfo", "node": "!10000077", "observed": now - 3600}]
    res = next_actions(nodes, [], observations=obs, link_rows=[], scope="radio:!10000077", now=now)
    nb_actions = [a for a in res["actions"] if a["category"] == "neighbor_info"]
    assert len(nb_actions) == 1
    assert nb_actions[0]["target"] == "!10000030"
    assert "Neighbor Info appears off on Relay Node (!10000030)" in nb_actions[0]["summary"]

    rows = [
        {
            "scope": "radio:!10000077",
            "from_node": "!a",
            "to_node": "!b",
            "source_kind": "traceroute",
            "observed": now - 10,
        },
        {
            "scope": "radio:!10000077",
            "from_node": "!a",
            "to_node": "!b",
            "source_kind": "neighborinfo",
            "observed": now - 10,
        },
        {
            "scope": "station:remote2",
            "from_node": "!c",
            "to_node": "!d",
            "source_kind": "direct",
            "observed": now - 10,
        },
        {
            "scope": "radio:!10000077",
            "from_node": "!e",
            "to_node": "!f",
            "source_kind": "gateway-report",
            "observed": now - 10,
        },
    ]
    sc = source_counts(rows, now=now)
    assert sc["traceroute"]["observations"] == 1
    assert sc["neighborinfo"]["observations"] == 1
    assert sc["second_station"]["observations"] == 1
    assert sc["gateway-report"]["observations"] == 1
    assert sc["gateway-report"]["evidence_label"] == GATEWAY_EVIDENCE_LABEL


def test_d1_transmitters_doc_matches_code_constants():
    from meshdeck.daemon import FOLLOWUP_COOLDOWN, RESPONDER_PUBLIC_FLOOR, RESPONDER_SENDER_COOLDOWN
    from meshdeck.delivery import MIN_ATTEMPT_INTERVAL
    from meshdeck.diagnostics import COOLDOWN
    from meshdeck.sweeps import CHANNEL_HOLD, MIN_INTERVAL, TX_HOLD

    doc_path = Path(__file__).resolve().parents[1] / "docs" / "transmitters.md"
    text = doc_path.read_text(encoding="utf-8")
    assert f"COOLDOWN = {COOLDOWN}" in text
    assert f"{COOLDOWN}s" in text and "station trace cooldown" in text
    assert f"CHANNEL_HOLD = {CHANNEL_HOLD}" in text
    assert f"channelUtilization >= {CHANNEL_HOLD}%" in text
    assert f"TX_HOLD = {TX_HOLD}" in text
    assert f"airUtilTx >= {TX_HOLD}%" in text
    assert f"MIN_INTERVAL = {MIN_INTERVAL}" in text
    assert f"MIN_ATTEMPT_INTERVAL = {MIN_ATTEMPT_INTERVAL}" in text
    assert f"RESPONDER_SENDER_COOLDOWN = {RESPONDER_SENDER_COOLDOWN}" in text
    assert f"RESPONDER_PUBLIC_FLOOR = {RESPONDER_PUBLIC_FLOOR}" in text
    assert f"FOLLOWUP_COOLDOWN = {FOLLOWUP_COOLDOWN}" in text
    assert "airUtilTx >= 8%" not in text
    assert "(60s station" not in text
