"""Monitoring read models and daemon-local alert evaluation. Never transmits."""

from __future__ import annotations

import time
from statistics import median

from meshdeck.diagnostics import SUCCESS, finite
from meshdeck.power import power_report


def reliability(node, history, observation, power, now):
    tests = sorted(
        (r for r in history if r["destination"] == node["id"]), key=lambda r: r["requested"]
    )
    recent = [r for r in tests if now - r["requested"] <= 7 * 86400]
    settled = [r for r in recent if r["state"] not in {"submitted", "acknowledged"}]
    responses = [r for r in tests if r["state"] in SUCCESS]
    recent_responses = [r for r in settled if r["state"] in SUCCESS]
    last = max(
        [x for x in (node.get("last_heard"), observation.get("observed_at")) if finite(x)],
        default=None,
    )
    fresh = last is not None and 0 <= now - last <= power["policy"]["recent_hours"] * 3600
    fraction = len(recent_responses) / len(settled) if settled else None
    if not last:
        state, reason = "unknown", "No observation timestamp available."
    elif not fresh:
        state, reason = "stale", "Observation evidence is older than the configured recent window."
    elif power["status"] in {"critical", "degraded"}:
        state, reason = "degraded", "Recent power evidence needs attention."
    elif len(settled) >= 3 and fraction < 0.5:
        state, reason = (
            "degraded",
            "Most recent tests are unconfirmed or reported failed; outage is not established.",
        )
    elif (
        len(recent_responses) >= 3
        and fraction >= 0.8
        and now - recent_responses[-1]["response_time"] <= power["policy"]["recent_hours"] * 3600
    ):
        state, reason = (
            "healthy",
            "Repeated recent exchanges observed; this is not an emergency-route guarantee.",
        )
    else:
        state, reason = (
            "unknown",
            "Recent visibility exists, but repeated current exchanges are insufficient.",
        )
    series = []
    previous = None
    changes = 0
    for r in recent:
        route = r.get("forward")
        path = route["nodes"] if route and route["reported"] and all(route["nodes"]) else None
        changed = bool(path and previous and path != previous)
        changes += changed
        if path:
            previous = path
        values = [v for v in (route or {}).get("snr_db", []) if finite(v)]
        series.append(
            dict(
                time=r["requested"],
                state=r["state"],
                min_snr=min(values) if values else None,
                hops=(route or {}).get("hops"),
                path_changed=changed,
                transport=r["transport"],
            )
        )
    rtts = [r["elapsed"] for r in recent_responses if finite(r.get("elapsed"))]
    return dict(
        node=node["id"],
        name=node.get("name", node["id"]),
        local=node.get("local", False),
        state=state,
        reason=reason,
        last_observation=last,
        last_response=responses[-1]["response_time"] if responses else None,
        attempts=len(recent),
        settled=len(settled),
        responses=len(recent_responses),
        pending=len(recent) - len(settled),
        response_fraction=fraction,
        median_seconds=median(rtts) if rtts else None,
        route_changes=changes,
        series=series,
        power_status=power["status"],
        critical=power["policy"]["critical"],
        window_days=7,
    )


def intelligence_report(store, snapshot, now=None, days=7):
    now = time.time() if now is None else now
    scope = snapshot.get("scope")
    if not scope:
        return dict(
            generated_at=now,
            scope=None,
            days=days,
            power=[],
            health=[],
            paths=[],
            critical_nodes=[],
            alerts=[],
            stations=[],
            drills=[],
            shared_packets=[],
            notification_delivery="disabled",
        )
    policies = store.monitoring_policies(scope)
    history = store.diagnostic_history(scope, now=now, limit=5000)
    # Current power/freshness must not change when a viewer selects a shorter plot window.
    samples = store.telemetry_history(scope, limit=50000)
    grouped = {}
    for sample in samples:
        grouped.setdefault(sample["node"], []).append(sample)
    observations = store.diagnostic_observations(scope)
    nodes = {n["id"]: n for n in snapshot.get("nodes", [])}
    for ident in set(policies) | {s["node"] for s in samples} | {r["destination"] for r in history}:
        nodes.setdefault(ident, dict(id=ident, name=ident, metrics={}, position={}))
    powers = []
    health = []
    for node in nodes.values():
        config = dict(policies.get(node["id"], {}))
        enrolled = config.pop("enrolled_at", now)
        rows = grouped.get(node["id"], [])
        power = power_report(node, rows, config, now)
        power["samples"] = [
            s for s in power["samples"] if s["effective_time"] >= now - days * 86400
        ]
        power["possible_restarts"] = [
            r for r in power["possible_restarts"] if r["observed"] >= now - days * 86400
        ]
        if (
            not power["last_telemetry"]
            and config.get("enabled")
            and now - enrolled > power["policy"]["silence_hours"] * 3600
        ):
            power["conditions"]["telemetry_silence"].update(
                state="active",
                detail="No device telemetry collected since monitoring began; "
                "device outage is unconfirmed.",
            )
        powers.append(power)
        health.append(reliability(node, history, observations.get(node["id"], {}), power, now))
    paths = []
    for path in store.readiness_paths(scope):
        tests = [
            r
            for r in history
            if r["source"] == path["source"] and r["destination"] == path["destination"]
        ]
        successful = [r for r in tests if r["state"] in SUCCESS]
        current = [
            r for r in successful if 0 <= now - r["response_time"] <= path["max_age_hours"] * 3600
        ]
        rf = [r for r in current if r.get("rf_verified")]
        paths.append(
            dict(
                path,
                last_success=successful[0]["response_time"] if successful else None,
                recent_responses=len(current),
                recent_rf_verified=len(rf),
                status="no current evidence"
                if not current
                else "insufficient repeated tests"
                if len(current) < path["min_tests"]
                else "RF-only unverified"
                if path["rf_required"] and len(rf) < path["min_tests"]
                else "recent exchanges observed",
                guaranteed=False,
            )
        )
    drills = []
    for drill in store.drills(scope):
        tests = [
            r
            for r in history
            if r["label"] == drill["label"]
            and drill["started"] <= r["requested"] <= (drill["finished"] or now)
        ]
        drills.append(
            dict(
                drill,
                tests=len(tests),
                responses=sum(r["state"] in SUCCESS for r in tests),
                rf_verified=sum(r.get("rf_verified", False) for r in tests),
            )
        )
    return dict(
        generated_at=now,
        scope=scope,
        days=days,
        power=powers,
        health=health,
        paths=paths,
        critical_nodes=[h for h in health if h["critical"]],
        alerts=store.monitor_alert_history(scope),
        stations=store.stations(),
        shared_packets=store.shared_packet_receipts(),
        drills=drills,
        notification_delivery="disabled",
        collection=store.collection_status(scope, now),
        sample_limit=50000,
        sample_limit_hit=len(samples) >= 50000,
        history_limit=5000,
        safety="Observations describe recorded evidence, not guaranteed availability "
        "or internet-independent reachability.",
    )


class MonitorEngine:
    def __init__(self, store):
        self.store = store

    def tick(self, snapshot, connected, now=None):
        now = time.time() if now is None else now
        self.store.station_heartbeat(snapshot, connected, now)
        report = intelligence_report(self.store, snapshot, now)
        scope = snapshot.get("scope")
        if not scope:
            return report
        health = {n["node"]: n for n in report["health"]}
        for power in report["power"]:
            conditions = power["conditions"]
            # Degradation requires an established sequence then repeated non-responses.
            series = [
                r
                for r in health[power["node"]]["series"]
                if r["state"] not in {"submitted", "acknowledged"}
            ]
            earlier = series[:-3]
            established = sum(r["state"] in SUCCESS for r in earlier) >= 3
            failed = (
                established
                and len(series) >= 6
                and all(r["state"] not in SUCCESS for r in series[-3:])
            )
            recovered = len(series) >= 3 and all(r["state"] in SUCCESS for r in series[-3:])
            conditions["route_degradation"] = dict(
                state="active" if failed else "clear" if recovered else "unknown",
                severity="warning",
                detail="Three consecutive settled tests lack responses after previous "
                "repeated successes; outage unconfirmed.",
                evidence_at=series[-1]["time"] if series else None,
            )
            self.store.record_monitor_conditions(
                scope, power["node"], conditions, power["policy"], now
            )
        return report
