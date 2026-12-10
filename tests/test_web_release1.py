"""Tests for Web UI Redesign Release 1: ui_format.py, advisor Do-Next exclusions & hop limit, and display strings."""  # noqa: E501

from __future__ import annotations

import re
import time
from pathlib import Path

from meshdeck.advisor import eligible_do_next_frontier, next_actions
from meshdeck.observatory import recently_heard_count
from meshdeck.ui_format import (
    arrival_word,
    fmt_age,
    fmt_count_of,
    fmt_distance,
    fmt_percent,
    fmt_rssi,
    fmt_snr,
    fmt_time,
    fmt_voltage,
    message_word,
    node_display_name,
    route_summary_word,
    signal_word,
    test_word,
)


def test_ui_format_shared_rules():
    # Distance: miles >= 1.0 with 1 decimal, whole feet under 1 mile
    assert fmt_distance(36.4173) == "22.6 mi"
    assert fmt_distance(0.19507) == "640 ft"
    assert fmt_distance(None) == "—"

    # Time: main views vs detail views in America/New_York
    # 2026-11-12 12:23:04 UTC == 2026-11-12 07:23:04 EST
    ts = 1794486184.0
    now_same_day = ts + 3600
    assert fmt_time(ts, detail=False, now=now_same_day, tz_name="America/New_York") == "07:23"
    assert (
        fmt_time(ts, detail=True, now=now_same_day, tz_name="America/New_York")
        == "Nov 12 07:23:04 (12:23:04 UTC)"
    )
    assert fmt_time(
        ts - 2 * 86400, detail=False, now=now_same_day, tz_name="America/New_York"
    ).startswith("Tue ")
    assert (
        fmt_time(ts - 9 * 86400, detail=False, now=now_same_day, tz_name="America/New_York")
        == "Nov 3"
    )

    # Age: one unit
    assert fmt_age(40) == "40s"
    assert fmt_age(720) == "12m"
    assert fmt_age(3 * 3600) == "3h"
    assert fmt_age(5 * 86400) == "5d"

    # Percent: one decimal under 10, none at or above 10
    assert fmt_percent(3.412) == "3.4%"
    assert fmt_percent(31.2) == "31%"

    # SNR, RSSI, Voltage, Count of total
    assert fmt_snr(-4.04) == "-4.0 dB"
    assert fmt_rssi(-102.3) == "-102 dBm"
    assert fmt_voltage(4.321) == "4.32 V"
    assert fmt_count_of(28, 433) == "28 of 433"

    # Fixed vocabulary
    assert test_word("timed-out")["word"] == "no answer"
    assert test_word("Timed out · unconfirmed")["word"] == "no answer"
    assert test_word("responded")["word"] == "answered"
    assert test_word("Known · untested")["word"] == "not tested"
    assert test_word("OBSERVED-NORMAL")["word"] == "normal"
    assert arrival_word("Direct indication")["word"] == "heard direct"
    assert arrival_word("Relayed indication")["word"] == "heard relayed"
    assert arrival_word("RF unknown hops")["word"] == "heard over radio"
    assert route_summary_word("Simulated", {"reported": True}, {}) == "Simulated route test."
    assert "Transport unknown" in route_summary_word("Unknown", {}, {"reported": True})
    assert arrival_word("Unknown")["word"] == "not heard"
    assert arrival_word("MQTT-reported")["tone"] == "internet"
    assert message_word("delivered")["tone"] == "good"
    assert signal_word(5.0)["tone"] == "good"
    assert (
        node_display_name({"id": "!10000001", "name": "Rook Base", "short_name": "ROOK"})
        == "ROOK · Rook Base"
    )
    assert node_display_name({"id": "!10000001", "name": "!10000001"}) == "!10000001"

    # Defect #5: Route summary word
    assert (
        route_summary_word(
            "LoRa reception; full path Unknown", {"reported": True}, {"reported": True}
        )
        == "Heard over radio. Route reported in both directions."
    )
    assert (
        route_summary_word(
            "LoRa reception; full path Unknown", {"reported": True}, {"reported": False}
        )
        == "Heard over radio. Route not fully reported."
    )


def test_defect1_do_next_frontier_exclusions_and_hop_limits():
    now = 1794440000.0
    base_pos = {"latitude": 38.2000, "longitude": -84.5000}
    nodes = [
        {"id": "!10000001", "name": "Base", "local": True, "position": base_pos},
        # 1. Eligible 0-hop node (~2 km away) -> recommended_hops = 3 (min 3)
        {
            "id": "!10000002",
            "name": "NearZeroHop",
            "position": {"latitude": 38.2150, "longitude": -84.5000},
        },
        # 2. Eligible 3-hop node (~5 km away) -> recommended_hops = 4 (3 + 1)
        {
            "id": "!10000003",
            "name": "NearThreeHop",
            "position": {"latitude": 38.2450, "longitude": -84.5000},
        },
        # 3. Excluded: heard at 6 hops (> 3 hops)
        {
            "id": "!10000004",
            "name": "SixHopNode",
            "position": {"latitude": 38.2200, "longitude": -84.5000},
        },
        # 4. Excluded: 228 km away (> max(30 mi, 3x confirmed RT))
        {
            "id": "!10000005",
            "name": "WayTooFar228km",
            "position": {"latitude": 40.2500, "longitude": -84.5000},
        },
        # 5. Excluded: position comes only from internet self-report
        {
            "id": "!10000006",
            "name": "MqttSelfReportPos",
            "position": {
                "latitude": 38.2100,
                "longitude": -84.5000,
                "source": "self-reported via MQTT",
            },
        },
        # 6. Excluded: heard 10 days ago (> 7 days)
        {
            "id": "!10000007",
            "name": "StaleTenDays",
            "position": {"latitude": 38.2120, "longitude": -84.5000},
        },
    ]
    diag_obs = {
        "!10000002": {
            "transport": "TRANSPORT_LORA",
            "hop_start": 3,
            "hop_limit": 3,
            "observed_at": now - 600,
        },
        "!10000003": {
            "transport": "TRANSPORT_LORA",
            "hop_start": 3,
            "hop_limit": 0,
            "observed_at": now - 600,
        },
        "!10000004": {
            "transport": "TRANSPORT_LORA",
            "hop_start": 7,
            "hop_limit": 1,
            "observed_at": now - 600,
        },
        "!10000005": {
            "transport": "TRANSPORT_LORA",
            "hop_start": 3,
            "hop_limit": 2,
            "observed_at": now - 600,
        },
        "!10000006": {
            "transport": "TRANSPORT_LORA",
            "hop_start": 3,
            "hop_limit": 3,
            "observed_at": now - 600,
        },
        "!10000007": {
            "transport": "TRANSPORT_LORA",
            "hop_start": 3,
            "hop_limit": 3,
            "observed_at": now - 10 * 86400,
        },
    }
    cands, worth_ids = eligible_do_next_frontier(nodes, [], [], diag_obs, now=now)
    assert [c["node"] for c in cands] == ["!10000002", "!10000003"]
    assert worth_ids == {"!10000002", "!10000003"}

    res = next_actions(nodes, [], [], diag_obs, [], [], scope="radio:!10000001", now=now)
    f_acts = [a for a in res["actions"] if a["category"] == "frontier"]
    assert [a["target"] for a in f_acts] == ["!10000002", "!10000003"]
    assert "--hops 3" in f_acts[0]["command"]
    assert "--hops 4" in f_acts[1]["command"]
    assert all(
        k in f_acts[0]
        for k in ("severity", "title", "reason", "command", "target_view", "target_id")
    )


def test_defect2_unified_recently_heard_count():
    now = 10000.0
    nodes = [
        {"id": "!10000001", "last_heard": 9500.0},
        {"id": "!10000002", "last_heard": 1000.0},
    ]
    obs = {"!10000002": {"observed_at": 9800.0}}
    assert recently_heard_count(nodes, obs, window=3600, now=now) == 2


def test_web_assets_contain_no_external_urls():
    assets_dir = Path(__file__).resolve().parents[1] / "src" / "meshdeck" / "web_assets"
    violations = []
    for f in sorted(assets_dir.glob("*")):
        if not f.is_file():
            continue
        text = f.read_text(encoding="utf-8")
        for m in re.finditer(r'https?://[^\s"\'<>)]+', text):
            url = m.group(0)
            if url.startswith("http://www.w3.org/2000/svg"):
                continue
            violations.append(f"{f.name}: {url}")
    assert violations == []


def test_release2_and_3_app_shell_and_overview_payload(tmp_path):
    from meshdeck.storage import Store
    from meshdeck.web_data import ObservatoryData

    assets_dir = Path(__file__).resolve().parents[1] / "src" / "meshdeck" / "web_assets"
    html = (assets_dir / "index.html").read_text(encoding="utf-8")
    for view in ("overview", "map", "nodes", "network", "tests", "power", "readiness", "planning"):
        assert f'data-view="{view}"' in html
        assert f'data-nav="{view}"' in html
    assert 'id="help-panel"' in html
    assert 'id="exports"' in html
    assert "See the network." not in html
    assert "01 / AT A GLANCE" not in html
    assert "Private · Tailscale" in html

    db_path = tmp_path / "history.sqlite3"
    st = Store(tmp_path)
    scope = "radio:!10000001"
    st.record(
        scope,
        {
            "kind": "message",
            "packet_id": 77,
            "sender": "!10000002",
            "target": "!10000001",
            "channel": 0,
            "text": "SECRET_DM_TEXT_DO_NOT_LEAK",
            "direction": "in",
            "status": "received",
            "time": 1794440000.0,
            "snr": 6.0,
        },
    )
    st.close()

    snap = {
        "observatory_version": 1,
        "scope": scope,
        "local_id": "!10000001",
        "connected": True,
        "snapshot_at": 1794440010.0,
        "nodes": [
            {
                "id": "!10000001",
                "name": "Rook Base",
                "short_name": "ROOK",
                "local": True,
                "hardware": "HELTEC_MESH_NODE_T114",
                "metrics": {
                    "voltage": 4.41,
                    "batteryLevel": 49,
                    "channelUtilization": 3.4,
                    "airUtilTx": 0.7,
                    "uptimeSeconds": 7200,
                },
            },
            {
                "id": "!10000002",
                "name": "Mobile One",
                "short_name": "DDM1",
                "last_heard": 1794440005.0,
            },
        ],
    }
    data = ObservatoryData(db_path, tmp_path / "sock", snapshot_reader=lambda _p: snap)
    state = data.state()
    data.close()
    local = next(n for n in state["nodes"] if n["local"])
    assert local["power_display"] == "49%"
    assert local["uptime_display"] == "2h"
    tile = next(t for t in state["overview_tiles"] if t["id"] == "tile-power")
    assert tile["qualifier"] == "49%"
    messages = [ev for ev in state["recent_events"] if ev["kind"] == "message"]
    assert len(messages) == 1 and messages[0]["text"] == "Message from DDM1 · Mobile One"
    assert len(state["overview_tiles"]) == 8
    assert "ROOK online" in state["station_pill_display"]
    assert "SECRET_DM_TEXT_DO_NOT_LEAK" not in str(state["recent_events"])
    assert any("Message from" in ev["text"] for ev in state["recent_events"])


def test_all_view_endpoints_with_demo_fixture_and_display_strings(tmp_path):
    from fastapi.testclient import TestClient

    from meshdeck.storage import Store
    from meshdeck.web import create_app
    from meshdeck.web_data import ObservatoryData

    class _AllowLocal:
        def allowed(self, _req):
            return True

    db_path = tmp_path / "history.sqlite3"
    st = Store(tmp_path)
    scope = "demo:frankenstein"
    now = time.time()
    st.record_link(
        scope,
        event_id="lk1",
        from_node="!12340002",
        to_node="!12340001",
        source_kind="direct",
        snr=6.5,
        observed=now - 60,
    )
    st.record_tester_report(
        scope,
        ident="rep1",
        sender="!12340002",
        observed=now - 30,
        channel=0,
        transport_str="LoRa reception; full path Unknown",
        hop_start=3,
        hop_limit=3,
        snr=6.5,
        rssi=-70.0,
        relay_evidence={"status": "resolved", "node": "!12340002"},
        position={"latitude": 0.11, "longitude": 0.11},
        position_age=10.0,
        outcome="replied",
    )
    st.save_site(scope, "demo-hill", 0.105, 0.105, height_m=10.0, status="idea", notes="test")
    snap = {
        "observatory_version": 1,
        "scope": scope,
        "local_id": "!12340001",
        "demo": True,
        "connected": True,
        "snapshot_at": now,
        "nodes": [
            {
                "id": "!12340001",
                "name": "Frankenstein (demo)",
                "short_name": "FRNK",
                "local": True,
                "hardware": "SIMULATED",
                "position": {"latitude": 0.10, "longitude": 0.10},
                "metrics": {
                    "voltage": 4.32,
                    "batteryLevel": 101,
                    "channelUtilization": 3.4,
                    "airUtilTx": 0.7,
                    "uptimeSeconds": 3600,
                },
            },
            {
                "id": "!12340002",
                "name": "Trail node (demo)",
                "short_name": "TRL",
                "local": False,
                "last_heard": now - 40,
                "snr": -4.0,
                "rssi": -102,
                "hops": 0,
                "position": {"latitude": 0.11, "longitude": 0.11},
                "metrics": {"voltage": 3.98, "batteryLevel": 74},
            },
        ],
    }
    st.station_heartbeat(snap, True, now)
    st.close()
    data = ObservatoryData(db_path, tmp_path / "sock", snapshot_reader=lambda _p: snap)
    client = TestClient(create_app(data, _AllowLocal(), maps_dir=tmp_path / "maps"))

    for ep in (
        "/api/state",
        "/api/intelligence",
        "/api/next",
        "/api/reach",
        "/api/links",
        "/api/hours",
        "/api/testers",
        "/api/survey",
        "/api/stations",
        "/api/gateways",
        "/api/sites",
        "/api/sites/what-if?names=demo-hill",
        "/api/gaps",
        "/api/census",
    ):
        resp = client.get(ep)
        assert resp.status_code == 200, f"{ep} returned {resp.status_code}"

    st_json = client.get("/api/state").json()
    n_base = next(n for n in st_json["nodes"] if n["local"])
    n_rem = next(n for n in st_json["nodes"] if not n["local"])
    assert n_base["voltage_display"] == "4.32 V"
    assert n_base["channel_utilization_display"] == "3.4%"
    assert n_base["power_display"] == "On external power"
    assert n_rem["snr_display"] == "-4.0 dB"
    assert n_rem["rssi_display"] == "-102 dBm"
    assert n_rem["distance_display"].endswith((" mi", " ft"))

    short = client.get("/api/state?window_minutes=15").json()
    assert next(t for t in short["overview_tiles"] if t["id"] == "tile-heard")["label"] == "Heard 15m"
    assert "in 15m" in short["station_pill_display"]
    query = {"lat": 0.105, "lon": 0.105, "height_m": 10, "target": n_rem["id"]}
    model = client.get("/api/site", params=query)
    assert model.status_code == 200
    paths = [p for group in model.json()["nodes_by_verdict"].values() for p in group]
    assert {p["node"] for p in paths} == {n_base["id"], n_rem["id"]}
    assert all(p["profile_km_ground_m_sight_m"] == [] for p in paths)
    assert all(p["verdict"] == "unknown" for p in paths)  # This fixture has no elevation tiles.
    assert client.get("/api/site", params={**query, "target": "!00000000"}).status_code == 422

    int_json = client.get("/api/intelligence").json()
    p_base = next(p for p in int_json["power"] if p["node"] == "!12340001")
    assert p_base["status_display"] == "On external power"

    tst_json = client.get("/api/testers").json()
    assert tst_json["testers"][0]["arrival_display"] == "heard direct"
    data.close()
