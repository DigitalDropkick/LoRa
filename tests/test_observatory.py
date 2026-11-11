import json
import time
from types import SimpleNamespace

import pytest
from textual.widgets import DataTable

from meshdeck.connection import Session
from meshdeck.diagnostics_ui import DiagnosticsPane
from meshdeck.model import ConnectionSpec, MeshError
from meshdeck.observatory import (
    node_rows,
    power_state,
    power_text,
    safe_snapshot,
    session_comparisons,
)
from meshdeck.storage import Store
from meshdeck.sweeps import SweepController, load_sweep
from meshdeck.ui import MeshDeckApp

SRC, DEST, OTHER = "!00000001", "!00000002", "!00000003"
SCOPE = "radio:" + SRC


def test_requests_do_not_refresh_heard_age():
    row = node_rows(
        [dict(id=DEST, name="Remote", last_heard=10)],
        [dict(destination=DEST, requested=1000, state="submitted")],
        {},
        60,
        1010,
    )[0]
    assert row["age"] == 1000 and not row["recent"]
    assert row["last_tested"] == 1000 and row["reception"] == "Unknown"


def test_external_power_not_percent_and_voltage_independent():
    assert power_state({"batteryLevel": 101, "voltage": 4.12}) == {
        "battery_percent": None,
        "external_power": True,
        "voltage": 4.12,
        "reported_battery_level": 101,
    }
    assert "101%" not in power_text({"batteryLevel": 101})
    assert power_state({"batteryLevel": 100})["external_power"] is None
    assert power_state({"voltage": 3.7})["battery_percent"] is None


def test_allowlisted_history_survives_reopen_and_fanout(tmp_path):
    store = Store(tmp_path)
    event = dict(
        kind="telemetry",
        event_id="same-fanout",
        sender=DEST,
        observed_at=10,
        time=8,
        via_mqtt=True,
        data={
            "time": 7,
            "deviceMetrics": {
                "batteryLevel": 101,
                "voltage": 4.1,
                "uptimeSeconds": 30,
                "secret": "DO_NOT_STORE",
            },
            "admin": "DO_NOT_STORE",
        },
        text="DO_NOT_STORE",
    )
    store.record(SCOPE, event)
    store.record(SCOPE, event)
    store.record(
        SCOPE,
        dict(
            event,
            event_id="next",
            observed_at=20,
            data={"time": 17, "deviceMetrics": {"voltage": 4.2}},
        ),
    )
    store.close()
    store = Store(tmp_path)
    rows = store.observation_history(SCOPE)
    assert len(rows) == 2 and rows[1]["measurement_time"] == 7
    assert rows[1]["observed"] == 10 and rows[1]["ingested"] > 10
    assert rows[1]["measurements"]["deviceMetrics"]["batteryLevel"] == 101
    assert rows[1]["evidence"]["via_mqtt"] is True
    assert "DO_NOT_STORE" not in json.dumps(rows)
    store.close()


def test_snapshot_is_positive_allowlist():
    result = safe_snapshot(
        dict(
            scope=SCOPE,
            config="SECRET",
            shell_status="SECRET",
            nodes=[
                dict(
                    id=SRC,
                    name="Observer",
                    public_key="SECRET",
                    metrics={"voltage": 4.1, "key": "SECRET"},
                    position={"latitude": 0, "longitude": 0, "key": "SECRET"},
                )
            ],
        )
    )
    assert "SECRET" not in json.dumps(result)
    assert result["nodes"][0]["position"] == {"latitude": 0, "longitude": 0}


def test_comparison_denominators_and_missing_measurements():
    base = dict(
        label="baseline",
        destination=DEST,
        state="responded",
        elapsed=8,
        response_time=108,
        forward={"hops": 2, "snr_db": [1, -2]},
        back={"hops": 1},
    )
    rows = [
        base,
        dict(base, elapsed=12, response_time=112),
        dict(base, state="timed-out", elapsed=None),
        dict(base, state="acknowledged"),
    ]
    report = session_comparisons(rows)[0]
    assert (report["tests"], report["settled"], report["responses"], report["pending"]) == (
        4,
        3,
        2,
        1,
    )
    assert report["response_fraction"] == 2 / 3
    assert report["median_seconds"] == 10 and report["median_min_forward_snr"] == -2


@pytest.fixture
def sweep(tmp_path):
    store = Store(tmp_path)
    clock = [1000.0]
    calls = []
    session = SimpleNamespace(
        scope=SCOPE,
        connected=True,
        snapshot={
            "nodes": [
                dict(id=SRC, name="base", local=True, metrics={}),
                dict(id=DEST, name="first", last_heard=1000, hops=0),
                dict(id=OTHER, name="next", last_heard=900, hops=1),
            ]
        },
    )

    def send(op, **args):
        calls.append(args)
        ident = str(len(calls))
        store.record(
            SCOPE,
            dict(
                kind="trace_request",
                diagnostic_id=ident,
                packet_id=len(calls),
                sender=SRC,
                target=args["to"],
                time=clock[0],
                timeout=60,
                label=args["label"],
            ),
        )
        return dict(diagnostic_id=ident)

    session.call = send
    controller = SweepController(store, lambda: session, clock=lambda: clock[0])
    yield store, clock, calls, session, controller
    controller.close()
    store.close()


def test_sweep_preview_and_freshness_send_nothing(sweep):
    store, clock, calls, session, c = sweep
    preview = c.command("preview", max_age_minutes=1)
    assert [t["node"] for t in preview["targets"]] == [DEST]
    assert preview["options"]["interval"] == 60
    c.step()
    assert calls == [] and load_sweep(store, SCOPE)["state"] == "idle"


def test_sweep_pacing_ack_timeout_late_and_cancel(sweep):
    store, clock, calls, session, c = sweep
    c.command("start", interval=35)
    c.step()
    assert len(calls) == 1
    store.record(
        SCOPE,
        dict(
            kind="ack",
            event_id="ack",
            request_id=1,
            sender=SRC,
            target=SRC,
            time=1001,
            observed_at=1001,
            error="NONE",
        ),
    )
    clock[0] = 1059
    c.step()
    assert len(calls) == 1 and load_sweep(store, SCOPE)["completed"] == 0
    clock[0] = 1060
    c.step()
    assert len(calls) == 2 and load_sweep(store, SCOPE)["completed"] == 1
    c.command("cancel")
    clock[0] = 1300
    c.step()
    assert len(calls) == 2 and load_sweep(store, SCOPE)["state"] == "cancelled"
    store.record(
        SCOPE,
        dict(
            kind="traceroute",
            event_id="late",
            request_id=1,
            sender=DEST,
            target=SRC,
            time=1200,
            observed_at=1200,
            data={"snrTowards": [4]},
        ),
    )
    assert (
        next(r for r in store.diagnostic_history(SCOPE, now=1300) if r["ident"] == "1")["state"]
        == "late-response"
    )


def test_sweep_restart_pauses_no_retry_of_ambiguous_submission(sweep):
    store, clock, calls, session, c = sweep
    c.command("start")
    c.step()
    restored = SweepController(store, lambda: session, clock=lambda: clock[0])
    assert restored.command("status")["state"] == "paused"
    clock[0] = 1100
    restored.step()
    assert len(calls) == 1
    restored.command("resume")
    restored.step()
    assert len(calls) == 2 and calls[1]["to"] == OTHER
    with pytest.raises(MeshError, match="already exists"):
        restored.command("start")


def test_sweep_airtime_hold_pause_and_disconnect(sweep):
    store, clock, calls, session, c = sweep
    session.snapshot["nodes"][0]["metrics"] = {"channelUtilization": 25}
    c.command("start")
    c.step()
    assert not calls and "Airtime hold" in c.command("status")["phase"]
    session.snapshot["nodes"][0]["metrics"] = {}
    c.command("pause")
    c.step()
    assert not calls
    c.command("resume")
    session.connected = False
    c.step()
    assert c.command("status")["state"] == "paused" and not calls


def test_ambiguous_send_pauses_without_resend(sweep):
    store, clock, calls, session, c = sweep

    def broken(*args, **kwargs):
        calls.append(kwargs)
        raise MeshError("Outcome unknown")

    session.call = broken
    c.command("start")
    c.step()
    assert c.command("status")["state"] == "paused"
    clock[0] += 100
    c.step()
    assert len(calls) == 1
    c.command("resume")
    c.step()
    assert len(calls) == 2 and calls[1]["to"] == OTHER


@pytest.mark.parametrize("size", [(80, 24), (140, 45), (200, 70)])
async def test_panels_expand_fill_and_keep_cursor(tmp_path, size):
    store = Store(tmp_path)
    app = MeshDeckApp(store)
    async with app.run_test(size=size) as pilot:
        app.session = Session(ConnectionSpec("demo"), store)
        app.session.scope, app.session.connected = SCOPE, True
        app.snap = {
            "nodes": [
                dict(id=f"!{i:08x}", name=f"Node {i:03}", last_heard=time.time())
                for i in range(1, 60)
            ]
        }
        app.activate_tab("diagnostics-tab")
        await pilot.pause()
        pane = app.query_one(DiagnosticsPane)
        pane.refresh_data()
        await pilot.pause()
        table = app.query_one("#diag-nodes", DataTable)
        table.move_cursor(row=30)
        await pilot.pause()
        key = table.ordered_rows[table.cursor_row].key.value
        app.snap["nodes"].insert(0, dict(id="!000000ff", name="A new node"))
        pane.refresh_data()
        await pilot.pause()
        assert table.ordered_rows[table.cursor_row].key.value == key
        pane.expand_panel("node")
        await pilot.pause()
        assert table.size.height >= size[1] - 16
        pane.action_restore()
        await pilot.pause()
        assert not pane.has_class("expanded")
        if size[1] >= 45:
            assert pane.query_one("#diag-panels").region.bottom >= pane.region.bottom - 2
    store.close()


def test_phase2_rf_evidence_and_historical_records_never_misclassified(tmp_path):

    from meshdeck.coverage import actual_vs_predicted_coverage
    from meshdeck.diagnostics import classify_rf_evidence
    from meshdeck.observatory import (
        connection_topology_analysis,
        per_radio_statistics,
        snr_rssi_history,
    )

    # 1. Incomplete historical LoRa record lacking hop_start/hop_limit must NOT be classified as direct_rf  # noqa: E501
    incomplete = classify_rf_evidence({"transport": "TRANSPORT_LORA", "snr": 6.0})
    assert incomplete["rf_class"] == "lora_hop_unknown"
    assert not incomplete["direct_rf"] and not incomplete["relayed_rf"]
    assert incomplete["rf_reception"] is True and not incomplete["mqtt_assisted"]

    # 2. MQTT-assisted record with hop_start == hop_limit must NEVER be counted as RF
    mqtt_ev = classify_rf_evidence(
        {"transport": "TRANSPORT_LORA", "via_mqtt": True, "hop_start": 3, "hop_limit": 3}
    )
    assert mqtt_ev["rf_class"] == "mqtt_assisted"
    assert mqtt_ev["mqtt_assisted"] is True
    assert not mqtt_ev["rf_reception"] and not mqtt_ev["direct_rf"]

    # 3. Direct 0-hop LoRa and Relayed multi-hop LoRa
    direct_ev = classify_rf_evidence(
        {"transport": "TRANSPORT_LORA", "hop_start": 3, "hop_limit": 3}
    )
    assert (
        direct_ev["rf_class"] == "direct_rf"
        and direct_ev["direct_rf"]
        and direct_ev["hops_traversed"] == 0
    )
    relayed_ev = classify_rf_evidence(
        {"transport": "TRANSPORT_LORA", "hop_start": 7, "hop_limit": 4}
    )
    assert (
        relayed_ev["rf_class"] == "relayed_rf"
        and relayed_ev["relayed_rf"]
        and relayed_ev["hops_traversed"] == 3
    )

    # 4. Timestamp skew detection & self-ACK filtering in snr_rssi_history
    obs_rows = [
        {
            "node": DEST,
            "kind": "telemetry",
            "observed": 1000.0,
            "ingested": 1000.1,
            "measurement_time": 100.0,  # 900s skew -> clock_uncertain=True
            "measurements": {"snr": 5.5, "rssi": -70},
            "evidence": {
                "transport": "TRANSPORT_LORA",
                "hop_start": 3,
                "hop_limit": 3,
                "snr": 5.5,
                "rssi": -70,
            },
        },
        {
            "node": OTHER,
            "kind": "position",
            "observed": 1010.0,
            "ingested": 1010.1,
            "measurement_time": 1008.0,  # 2s skew -> clock_uncertain=False
            "measurements": {"snr": -4.0, "rssi": -95},
            "evidence": {
                "transport": "TRANSPORT_LORA",
                "hop_start": 5,
                "hop_limit": 3,
                "snr": -4.0,
                "rssi": -95,
            },
        },
        {
            "node": SRC,
            "kind": "ack",
            "observed": 1015.0,
            "ingested": 1015.1,
            "measurement_time": None,
            "measurements": {},
            "evidence": {
                "kind": "ack",
                "sender": SRC,
                "target": SRC,
                "transport": "TRANSPORT_MQTT",
            },
        },
    ]
    series = snr_rssi_history(obs_rows)
    assert len(series) == 2
    assert series[0]["clock_uncertain"] is True and series[0]["rf_class"] == "direct_rf"
    assert (
        series[1]["clock_uncertain"] is False
        and series[1]["rf_class"] == "relayed_rf"
        and series[1]["hops_traversed"] == 2
    )

    # 5. Per-radio stats, topology analysis, antenna comparisons, and actual vs predicted coverage
    nodes = [
        {
            "id": SRC,
            "name": "Base",
            "local": True,
            "position": {"latitude": 38.2133, "longitude": -84.5499},
        },
        {
            "id": DEST,
            "name": "DirectNode",
            "local": False,
            "distance": 1.2,
            "position": {"latitude": 38.2200, "longitude": -84.5499},
        },
        {
            "id": OTHER,
            "name": "RelayedNode",
            "local": False,
            "distance": 12.5,
            "position": {"latitude": 38.0400, "longitude": -84.5000},
        },
        {
            "id": "!00000004",
            "name": "MqttNode",
            "local": False,
            "distance": 25.0,
            "position": {"latitude": 37.9000, "longitude": -84.5000},
        },
        {
            "id": "!00000005",
            "name": "LegacyIncomplete",
            "local": False,
            "distance": 3.0,
            "position": {"latitude": 38.2300, "longitude": -84.5200},
        },
    ]
    diag_obs = {
        DEST: {
            "transport": "TRANSPORT_LORA",
            "hop_start": 3,
            "hop_limit": 3,
            "snr": 6.0,
            "rssi": -65,
        },
        OTHER: {
            "transport": "TRANSPORT_LORA",
            "hop_start": 5,
            "hop_limit": 3,
            "snr": 4.0,
            "rssi": -75,
        },
        "!00000004": {
            "transport": "TRANSPORT_MQTT",
            "via_mqtt": True,
            "hop_start": 3,
            "hop_limit": 3,
        },
        "!00000005": {"transport": "TRANSPORT_LORA", "snr": -10.0},
    }
    r_stats = per_radio_statistics(SCOPE, nodes, obs_rows, diag_obs)
    assert r_stats[0]["unique_direct_rf_nodes"] == 1
    assert r_stats[0]["unique_relayed_rf_nodes"] == 1
    assert r_stats[0]["unique_lora_unknown_hop_nodes"] == 1
    assert r_stats[0]["unique_mqtt_nodes"] == 1

    topo = connection_topology_analysis(nodes, [], diag_obs)
    assert topo["direct_0hop_count"] == 1
    assert topo["multihop_relayed_count"] == 1
    assert topo["mqtt_only_count"] == 1
    assert topo["unconfirmed_or_incomplete_count"] == 1

    avp = actual_vs_predicted_coverage(nodes, [], diag_obs)
    assert avp["distance_rings"][0]["direct_rf"] == 1
    assert avp["distance_rings"][3]["relayed_rf"] == 1
    assert avp["distance_rings"][4]["mqtt_only"] == 1
