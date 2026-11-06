"""Evidence-based power interpretation. No radio requests or charge-curve estimation."""

from __future__ import annotations

from statistics import median

from meshdeck.diagnostics import finite
from meshdeck.model import MeshError

DEFAULTS = dict(
    enabled=False,
    critical=False,
    solar=False,
    profile="unknown",
    sensitive_location=True,
    low_percent=20,
    warning_voltage=None,
    critical_voltage=None,
    decline_v_per_hour=0.20,
    silence_hours=6,
    recent_hours=3,
    reboot_count=2,
    cooldown_minutes=60,
    maintenance_until=0,
)
PROFILES = {
    "unknown": {"warning_voltage": None, "critical_voltage": None},
    "thinknode-m6": {"warning_voltage": 3.60, "critical_voltage": 3.50},
    "single-cell-li-ion": {"warning_voltage": 3.60, "critical_voltage": 3.50},
}


def policy_values(value=None):
    value = value or {}
    if not isinstance(value, dict) or set(value) - set(DEFAULTS):
        raise MeshError("Unknown monitoring preference.")
    result = dict(DEFAULTS)
    profile = value.get("profile", "unknown")
    if profile not in PROFILES:
        raise MeshError("Unknown power profile.")
    result.update(PROFILES[profile])
    result.update(value)
    for k in ("enabled", "critical", "solar", "sensitive_location"):
        if type(result[k]) is not bool:
            raise MeshError(f"{k} must be true or false.")
    limits = dict(
        low_percent=(0, 100),
        warning_voltage=(0, 100),
        critical_voltage=(0, 100),
        decline_v_per_hour=(0.01, 10),
        silence_hours=(0.25, 720),
        recent_hours=(0.25, 168),
        reboot_count=(1, 100),
        cooldown_minutes=(1, 10080),
        maintenance_until=(0, 1e12),
    )
    for k, (lo, hi) in limits.items():
        if k in {"warning_voltage", "critical_voltage"} and result[k] is None:
            continue
        if not finite(result[k]) or not lo <= result[k] <= hi:
            raise MeshError(f"Invalid monitoring value for {k}.")
    if (
        result["warning_voltage"] is not None
        and result["critical_voltage"] is not None
        and result["critical_voltage"] >= result["warning_voltage"]
    ):
        raise MeshError("Critical voltage must be lower than warning voltage.")
    return result


def device_samples(rows):
    """Keep independent receptions in storage; graphs exclude duplicate measurement reports."""
    result, seen = [], set()
    for row in sorted(rows, key=lambda r: (r["observed"], r["ident"])):
        metrics = row.get("measurements", {}).get("deviceMetrics", {})
        if not metrics:
            continue
        measured = row.get("measurement_time")
        # Exact payload/source-time duplicates are one measurement, even after MQTT replay.
        key = (measured, tuple(sorted(metrics.items()))) if measured else (row["ident"],)
        if key in seen:
            continue
        seen.add(key)
        result.append(
            dict(
                ident=row["ident"],
                observed=row["observed"],
                ingested=row["ingested"],
                measurement_time=measured,
                metrics=metrics,
                evidence=row.get("evidence", {}),
                effective_time=min(measured, row["observed"])
                if finite(measured) and 0 < measured <= row["observed"] + 300
                else row["observed"],
                clock_uncertain=bool(measured and measured > row["observed"] + 300),
            )
        )
    return sorted(result, key=lambda r: (r["effective_time"], r["observed"], r["ident"]))


def power_report(node, rows, policy, now):
    p = policy_values(policy)
    samples = [r for r in device_samples(rows) if r["observed"] <= now + 60]
    latest = samples[-1] if samples else None
    metrics = latest["metrics"] if latest else node.get("metrics", {})
    observed = latest["observed"] if latest else None
    measured_at = latest["effective_time"] if latest else None
    age = max(0, now - measured_at) if measured_at is not None else None
    fresh = bool(latest and not latest["clock_uncertain"] and age <= p["silence_hours"] * 3600)
    level = metrics.get("batteryLevel")
    percent = level if finite(level) and 0 <= level <= 100 else None
    voltage = metrics.get("voltage")
    voltage = voltage if finite(voltage) and 0 < voltage <= 100 else None
    powered = True if level == 101 else None
    warnings = ["Percentage is the device's estimate; voltage is not converted to charge percent."]
    if level == 101:
        warnings.append(
            "101 reports external/powered status; charge and solar charging remain unknown."
        )
    if node.get("hardware") == "THINKNODE_M6" or p["profile"] == "thinknode-m6":
        warnings.append(
            "M6 power reporting depends on firmware; 100% alone does not prove full charge "
            "or USB absence."
        )
    if not latest:
        warnings.append(
            "No retained device telemetry. Any displayed values are un-timestamped cache values."
        )
    elif not fresh:
        warnings.append(
            "Telemetry is stale; old power readings cannot establish current battery condition."
        )
    if latest and latest["clock_uncertain"]:
        warnings.append("Source timestamp is ahead of reception; current power state is uncertain.")
    resets, previous = [], None
    for sample in samples:
        uptime = sample["metrics"].get("uptimeSeconds")
        if not finite(uptime) or uptime < 0 or sample["clock_uncertain"]:
            continue
        stamp = sample.get("measurement_time")
        if previous:
            old_stamp = previous.get("measurement_time")
            if stamp and old_stamp and stamp <= old_stamp:
                continue
            if sample["observed"] <= previous["observed"]:
                continue
            if uptime + 30 < previous["metrics"]["uptimeSeconds"]:
                resets.append(
                    dict(
                        observed=sample["observed"],
                        measurement_time=stamp,
                        previous_uptime=previous["metrics"]["uptimeSeconds"],
                        uptime=uptime,
                        certainty="possible restart; cause unknown",
                    )
                )
        previous = sample
    volts = [
        s
        for s in samples
        if now - 3 * 3600 <= s["effective_time"] <= now
        and not s["clock_uncertain"]
        and finite(s["metrics"].get("voltage"))
        and s["metrics"]["voltage"] > 0
    ]
    decline = None
    if len(volts) >= 3 and volts[-1]["effective_time"] - volts[0]["effective_time"] >= 1800:
        # Robust pairwise median slope, bounded to the last 30 measurements.
        points = volts[-30:]
        slopes = [
            (b["metrics"]["voltage"] - a["metrics"]["voltage"])
            * 3600
            / (b["effective_time"] - a["effective_time"])
            for i, a in enumerate(points)
            for b in points[i + 1 :]
            if b["effective_time"] - a["effective_time"] >= 600
        ]
        if slopes:
            decline = median(slopes)
    low_events = []
    for sample in samples:
        m = sample["metrics"]
        v, b = m.get("voltage"), m.get("batteryLevel")
        if (finite(b) and 0 <= b <= p["low_percent"]) or (
            finite(v) and p["warning_voltage"] is not None and 0 < v <= p["warning_voltage"]
        ):
            low_events.append(dict(observed=sample["observed"], voltage=v, reported_percent=b))
    recent_resets = [r for r in resets if now - r["observed"] <= 86400]
    conditions = {}

    def condition(key, active, clear, severity, detail):
        conditions[key] = dict(
            state="active" if active else "clear" if clear else "unknown",
            severity=severity,
            detail=detail,
            evidence_at=observed,
        )

    v = voltage
    for key, threshold, severity in (
        ("low_voltage", p["warning_voltage"], "warning"),
        ("critical_voltage", p["critical_voltage"], "critical"),
    ):
        valid = fresh and v is not None and threshold is not None
        condition(
            key,
            valid and v <= threshold,
            valid and v >= threshold + 0.10,
            severity,
            f"Reported voltage {v} V; policy threshold {threshold} V.",
        )
    valid = fresh and percent is not None
    condition(
        "low_battery",
        valid and percent <= p["low_percent"],
        valid and percent >= p["low_percent"] + 5,
        "warning",
        f"Device reports {percent}%.",
    )
    conflict = (
        fresh
        and percent is not None
        and percent >= 95
        and v is not None
        and p["warning_voltage"] is not None
        and v <= p["warning_voltage"]
    )
    condition(
        "power_reporting_conflict",
        conflict,
        fresh and not conflict and v is not None and percent is not None,
        "warning",
        "High reported percentage conflicts with low voltage; actual charge is unknown.",
    )
    condition(
        "voltage_decline",
        fresh and decline is not None and decline <= -p["decline_v_per_hour"],
        fresh and decline is not None and decline > -p["decline_v_per_hour"] / 2,
        "warning",
        f"Observed voltage slope {round(decline, 3) if decline is not None else None} "
        "V/hour; no cause inferred.",
    )
    condition(
        "possible_restart",
        bool(recent_resets),
        bool(fresh and not recent_resets),
        "warning",
        f"{len(recent_resets)} uptime decrease(s) in 24h; possible restart, cause unknown.",
    )
    condition(
        "repeated_restarts",
        len(recent_resets) >= p["reboot_count"],
        bool(fresh and not recent_resets),
        "warning",
        "Repeated uptime decreases; power loss is one possible cause, not established.",
    )
    conditions["telemetry_silence"] = dict(
        state="active" if age is not None and not fresh else "clear" if fresh else "unknown",
        severity="warning",
        detail="Expected device telemetry is missing; outage is unconfirmed.",
        evidence_at=observed,
    )
    active = [k for k, c in conditions.items() if c["state"] == "active"]
    status = (
        "unknown"
        if not latest
        else "stale"
        if not fresh
        else "critical"
        if "critical_voltage" in active
        else "degraded"
        if active
        else "unknown"
        if percent is None and (v is None or p["warning_voltage"] is None)
        else "observed-normal"
    )
    return dict(
        node=node["id"],
        name=node.get("name", node["id"]),
        hardware=node.get("hardware", "Unknown"),
        policy=p,
        status=status,
        last_telemetry=observed,
        measurement_at=measured_at,
        telemetry_age=age,
        reported_percent=percent,
        reported_battery_level=level,
        voltage=v,
        external_power=powered,
        charging=None,
        charge_estimate="unknown",
        uptime_seconds=metrics.get("uptimeSeconds"),
        voltage_slope_v_per_hour=decline,
        latest_low_event=low_events[-1] if low_events else None,
        possible_restarts=resets,
        samples=samples,
        conditions=conditions,
        warnings=warnings,
        measurement_source="retained telemetry" if latest else "node cache",
    )
