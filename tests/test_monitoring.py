"""Passive monitoring tests: no radio connection, network or notifications."""

import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from meshdeck.intelligence import MonitorEngine, intelligence_report
from meshdeck.model import MeshError
from meshdeck.power import device_samples, policy_values, power_report
from meshdeck.storage import Store

SRC, DEST = "!00000001", "!00000002"
SCOPE = "radio:" + SRC
NOW = 1_800_000_000
NODE = dict(id=DEST, name="Solar", hardware="THINKNODE_M6", metrics={})
POLICY = dict(enabled=True, critical=True, profile="thinknode-m6")


def sample(t=NOW, ident="a", measured=None, **metrics):
    return dict(
        ident=ident,
        node=DEST,
        observed=t,
        ingested=t + 1,
        measurement_time=t if measured is None else measured,
        measurements=dict(deviceMetrics=metrics),
        evidence={"via_mqtt": True},
    )


def telemetry(store, t=NOW, ident="a", **metrics):
    store.record(
        SCOPE,
        dict(
            kind="telemetry",
            event_id=ident,
            sender=DEST,
            observed_at=t,
            data=dict(time=t, deviceMetrics=metrics),
        ),
    )


def snapshot():
    return dict(scope=SCOPE, local_id=SRC, nodes=[dict(NODE, last_heard=NOW)])


def test_power_101_100_low_voltage_and_missing_values():
    r = power_report(NODE, [sample(batteryLevel=101, voltage=3.41)], POLICY, NOW)
    assert r["external_power"] is True and r["reported_percent"] is None
    assert r["charging"] is None and r["charge_estimate"] == "unknown"
    assert r["status"] == "critical"
    r = power_report(NODE, [sample(batteryLevel=100, voltage=3.41)], POLICY, NOW)
    assert r["reported_percent"] == 100 and r["external_power"] is None
    assert r["conditions"]["power_reporting_conflict"]["state"] == "active"
    for metrics in ({}, {"voltage": 0}, {"voltage": float("nan")}, {"batteryLevel": 102}):
        r = power_report(NODE, [sample(**metrics)], POLICY, NOW)
        assert r["conditions"]["critical_voltage"]["state"] == "unknown"
        assert r["conditions"]["low_battery"]["state"] == "unknown"


def test_cache_is_not_current_telemetry_unknown_profile_has_no_voltage_threshold():
    r = power_report(dict(NODE, metrics={"voltage": 3.3}), [], POLICY, NOW)
    assert r["voltage"] == 3.3 and r["status"] == "unknown"
    assert r["conditions"]["critical_voltage"]["state"] == "unknown"
    assert power_report(NODE, [sample(uptimeSeconds=100)], POLICY, NOW)["status"] == "unknown"
    assert power_report(NODE, [sample(batteryLevel=101)], POLICY, NOW)["status"] == "unknown"
    r = power_report(NODE, [sample(voltage=3.3)], {}, NOW)
    assert r["conditions"]["critical_voltage"]["state"] == "unknown"


def test_old_replay_does_not_replace_current_power_or_refresh_freshness():
    current = sample(NOW - 10, "current", voltage=3.8, uptimeSeconds=1000)
    replay = sample(NOW, "old", measured=NOW - 86400, voltage=3.3, uptimeSeconds=10)
    r = power_report(NODE, [replay, current], POLICY, NOW)
    assert r["voltage"] == 3.8 and r["last_telemetry"] == NOW - 10
    assert not r["possible_restarts"]
    r = power_report(NODE, [replay], POLICY, NOW)
    assert r["status"] == "stale" and r["telemetry_age"] == 86400
    assert r["conditions"]["critical_voltage"]["state"] == "unknown"
    assert r["conditions"]["telemetry_silence"]["state"] == "active"


def test_duplicates_future_clock_and_possible_resets():
    rows = [
        sample(NOW - 60, "a", voltage=3.8, uptimeSeconds=1000),
        sample(NOW - 59, "dup", measured=NOW - 60, voltage=3.8, uptimeSeconds=1000),
        sample(NOW, "b", voltage=3.7, uptimeSeconds=10),
    ]
    assert len(device_samples(rows)) == 2
    r = power_report(NODE, rows, POLICY, NOW)
    assert len(r["possible_restarts"]) == 1
    assert "cause unknown" in r["possible_restarts"][0]["certainty"]
    r = power_report(NODE, [sample(measured=NOW + 86400, voltage=3.3)], POLICY, NOW)
    assert r["conditions"]["critical_voltage"]["state"] == "unknown"
    assert any("timestamp" in s for s in r["warnings"])


def test_voltage_decline_requires_series_and_is_not_charge_estimate():
    rows = [
        sample(NOW - 3600, "a", voltage=4.0),
        sample(NOW - 1800, "b", voltage=3.8),
        sample(NOW, "c", voltage=3.6),
    ]
    r = power_report(NODE, rows, POLICY, NOW)
    assert r["voltage_slope_v_per_hour"] == pytest.approx(-0.4)
    assert r["conditions"]["voltage_decline"]["state"] == "active"
    assert power_report(NODE, rows[-1:], POLICY, NOW)["voltage_slope_v_per_hour"] is None


def test_alerts_persist_deduplicate_and_missing_data_cannot_recover(tmp_path):
    store = Store(tmp_path)
    store.set_monitoring_policy(SCOPE, DEST, POLICY)
    telemetry(store, voltage=3.3, batteryLevel=0)
    engine = MonitorEngine(store)
    engine.tick(snapshot(), True, NOW)
    alerts = store.monitor_alert_history(SCOPE)
    assert {a["rule"] for a in alerts} >= {"critical_voltage", "low_battery"}
    count = store.db.execute("SELECT count(*) FROM monitor_alert_events").fetchone()[0]
    engine.tick(snapshot(), True, NOW + 30)
    assert store.db.execute("SELECT count(*) FROM monitor_alert_events").fetchone()[0] == count
    store.close()

    store = Store(tmp_path)
    engine = MonitorEngine(store)
    telemetry(store, NOW + 60, "partial", uptimeSeconds=1000)
    engine.tick(snapshot(), True, NOW + 60)
    assert (
        next(a for a in store.monitor_alert_history(SCOPE) if a["rule"] == "critical_voltage")[
            "resolved"
        ]
        is None
    )
    telemetry(store, NOW + 90, "hysteresis", voltage=3.55, batteryLevel=22)
    engine.tick(snapshot(), True, NOW + 90)
    assert (
        next(a for a in store.monitor_alert_history(SCOPE) if a["rule"] == "critical_voltage")[
            "resolved"
        ]
        is None
    )
    telemetry(store, NOW + 120, "recover", voltage=3.8, batteryLevel=60)
    engine.tick(snapshot(), True, NOW + 120)
    assert (
        next(a for a in store.monitor_alert_history(SCOPE) if a["rule"] == "critical_voltage")[
            "resolved"
        ]
        == NOW + 120
    )
    assert (
        store.db.execute(
            "SELECT count(*) FROM monitor_alert_events WHERE transition='recovered'"
        ).fetchone()[0]
        >= 2
    )
    store.close()


def test_history_window_does_not_change_current_freshness(tmp_path):
    store = Store(tmp_path)
    store.set_monitoring_policy(SCOPE, DEST, POLICY)
    telemetry(store, NOW - 2 * 86400, voltage=3.3)
    day = intelligence_report(store, snapshot(), NOW, days=1)["power"][0]
    week = intelligence_report(store, snapshot(), NOW, days=7)["power"][0]
    assert day["status"] == week["status"] == "stale"
    assert day["last_telemetry"] == week["last_telemetry"] == NOW - 2 * 86400
    assert day["samples"] == [] and len(week["samples"]) == 1
    store.close()


def test_maintenance_cooldown_and_concurrent_idempotence(tmp_path):
    store = Store(tmp_path)
    p = policy_values(dict(POLICY, maintenance_until=NOW + 60))
    active = {"critical_voltage": dict(state="active", severity="critical", detail="Low")}
    clear = {"critical_voltage": dict(state="clear", severity="critical", detail="Recovered")}
    with ThreadPoolExecutor(4) as pool:
        list(
            pool.map(
                lambda _: store.record_monitor_conditions(SCOPE, DEST, active, p, NOW), range(10)
            )
        )
    assert len(store.monitor_alert_history(SCOPE)) == 1
    assert (
        store.db.execute("SELECT sum(notify_eligible) FROM monitor_alert_events").fetchone()[0] == 0
    )
    store.record_monitor_conditions(SCOPE, DEST, clear, p, NOW + 100)
    store.record_monitor_conditions(SCOPE, DEST, active, p, NOW + 101)
    assert (
        store.db.execute("SELECT sum(notify_eligible) FROM monitor_alert_events").fetchone()[0] == 0
    )
    store.close()


def test_critical_nodes_paths_and_drill_are_local_metadata(tmp_path):
    store = Store(tmp_path)
    store.set_monitoring_policy(SCOPE, DEST, POLICY)
    store.set_readiness_path(SCOPE, SRC, DEST, "Emergency", rf_required=True)
    ident = store.drill(SCOPE, "Test drill")
    report = intelligence_report(store, snapshot(), NOW)
    assert report["critical_nodes"][0]["node"] == DEST
    assert report["paths"][0]["status"] == "no current evidence"
    assert report["notification_delivery"] == "disabled"
    assert report["drills"][0]["tests"] == 0
    assert store.diagnostic_history(SCOPE) == []
    store.drill(SCOPE, ident=ident, finish=True)
    with pytest.raises(MeshError):
        store.drill(SCOPE, ident=ident, finish=True)
    store.close()


def test_field_location_consent_and_identity_not_latest_fallback(tmp_path):
    store = Store(tmp_path)
    with pytest.raises(MeshError, match="consent"):
        store.save_field_test(SCOPE, DEST, 0, 0)
    with pytest.raises(MeshError, match="does not match"):
        store.save_field_test(SCOPE, DEST, 0, 0, consent=True, diagnostic_ident="absent")
    ident = store.save_field_test(SCOPE, DEST, 0, 0, consent=True)
    assert store.field_tests(SCOPE)[0]["ident"] == ident
    assert store.field_tests(SCOPE)[0]["privacy"] == "private"
    store.close()


def test_migration_idempotent_provenance_and_no_secret_snapshots(tmp_path):
    store = Store(tmp_path)
    event = dict(
        kind="telemetry",
        sender=DEST,
        event_id="one",
        observed_at=NOW,
        packet_id=22,
        data=dict(deviceMetrics={"voltage": 3.8, "secret": "SECRET"}),
    )
    for scope in (SCOPE, "radio:!00000003"):
        store.record(scope, event)
        store.record(scope, event)
    store.station_heartbeat(dict(snapshot(), admin="SECRET", shell_status="SECRET"), True, NOW)
    assert "SECRET" not in json.dumps(store.stations())
    receipts = store.shared_packet_receipts()
    assert len(receipts) == 1 and len(receipts[0]["receipts"]) == 2
    store.close()
    for _ in range(2):
        store = Store(tmp_path)
        assert len(store.telemetry_history(SCOPE)) == 1
        assert store.db.execute("SELECT count(*) FROM station_receipts").fetchone()[0] == 2
        store.close()


@pytest.mark.parametrize(
    "value",
    [
        {"profile": "invalid"},
        {"silence_hours": 0},
        {"critical_voltage": 4, "warning_voltage": 3},
        {"enabled": "yes"},
        {"unknown_key": 1},
    ],
)
def test_invalid_policies(value):
    with pytest.raises(MeshError):
        policy_values(value)


def test_coverage_never_joins_missing_positions_or_substitutes_cache(tmp_path):
    from meshdeck.coverage import coverage_report

    store = Store(tmp_path)
    store.record(
        SCOPE,
        dict(
            kind="trace_request",
            diagnostic_id="test",
            packet_id=123,
            sender=SRC,
            target=DEST,
            time=NOW,
            timeout=60,
            label="field",
        ),
    )
    store.record(
        SCOPE,
        dict(
            kind="traceroute",
            event_id="response",
            request_id=123,
            sender=DEST,
            target=SRC,
            observed_at=NOW + 10,
            data={"route": [3], "snrTowards": [4, 8], "snrBack": [4]},
        ),
    )
    for node, lat in [(SRC, 38), (DEST, 38.1)]:
        store.record(
            SCOPE,
            dict(
                kind="position",
                event_id=node,
                sender=node,
                observed_at=NOW - 10,
                data={"latitude": lat, "longitude": -84},
            ),
        )
    report = coverage_report(store, snapshot(), NOW + 20)
    # Unknown intermediate position prevents both forward segments; only return has endpoints.
    assert len(report["links"]) == 1 and report["links"][0]["direction"] == "back"
    assert report["omitted_segments"] == 2
    assert not report["links"][0]["rf_verified"]
    for _ in range(3):
        store.save_field_test(SCOPE, DEST, 38, -84, consent=True, label="field")
    report = coverage_report(store, snapshot(), NOW + 20, label="field")
    assert len(report["measurement_gaps"]) == 1
    assert not any(f["rf_verified"] for f in report["field_tests"])
    assert coverage_report(store, snapshot(), NOW + 20, label="other")["links"] == []
    store.close()
