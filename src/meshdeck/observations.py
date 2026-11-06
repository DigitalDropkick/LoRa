"""Append-only, allowlisted observation history; separate from chat/admin payloads."""

from __future__ import annotations

import json
import time
import uuid

from meshdeck.diagnostics import finite, safe_event
from meshdeck.observatory import DEVICE_METRICS
from meshdeck.presentation import _coordinates

SCHEMA = """
CREATE TABLE IF NOT EXISTS network_observations (
 scope TEXT NOT NULL, ident TEXT NOT NULL, node TEXT NOT NULL, kind TEXT NOT NULL,
 observed REAL NOT NULL, ingested REAL NOT NULL, measurement_time REAL,
 measurements TEXT NOT NULL, evidence TEXT NOT NULL, PRIMARY KEY(scope, ident));
CREATE INDEX IF NOT EXISTS network_observation_time ON network_observations(scope, observed);
CREATE INDEX IF NOT EXISTS network_observation_node ON network_observations(scope, node, observed);
"""
KINDS = {"traceroute", "ack", "telemetry", "position", "user", "message", "packet", "neighborinfo"}


def observation_values(event):
    """Retain numeric device/environment/power values, never arbitrary payload members."""
    data = event.get("data") if isinstance(event.get("data"), dict) else {}
    values = {k: event[k] for k in ("snr", "rssi") if finite(event.get(k))}
    if event.get("kind") == "telemetry":
        groups = {
            "deviceMetrics": DEVICE_METRICS,
            "environmentMetrics": (
                "temperature",
                "relativeHumidity",
                "barometricPressure",
                "voltage",
                "current",
                "lux",
            ),
            "powerMetrics": tuple(f"ch{i}{k}" for i in range(1, 9) for k in ("Voltage", "Current")),
        }
        for name, fields in groups.items():
            metrics = data.get(name)
            if isinstance(metrics, dict):
                values[name] = {k: metrics[k] for k in fields if finite(metrics.get(k))}
    elif event.get("kind") == "position":
        coords = _coordinates(data)
        if coords:
            values["position"] = dict(latitude=coords[0], longitude=coords[1])
            if finite(data.get("altitude")):
                values["position"]["altitude"] = data["altitude"]
    measured = data.get("time")
    return values, measured if finite(measured) and measured > 0 else None


class ObservationStore:
    def record_observation(self, scope, event):
        if (
            event.get("kind") not in KINDS
            or not event.get("sender")
            or event.get("direction") == "out"
        ):
            return
        ingested = time.time()
        observed = event.get("observed_at")
        if not finite(observed):
            observed = ingested
        values, measured = observation_values(event)
        evidence = safe_event(event)
        evidence.pop("data", None)
        self.db.execute(
            "INSERT OR IGNORE INTO network_observations VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                scope,
                event.get("event_id") or uuid.uuid4().hex,
                event["sender"],
                event["kind"],
                observed,
                ingested,
                measured,
                json.dumps(values),
                json.dumps(evidence),
            ),
        )

    def observation_history(self, scope, node=None, limit=2000):
        with self.lock:
            rows = self.db.execute(
                "SELECT * FROM network_observations WHERE scope=? "
                "AND (? IS NULL OR node=?) ORDER BY observed DESC LIMIT ?",
                (scope, node, node, max(1, min(limit, 10000))),
            ).fetchall()
        return [
            dict(r, measurements=json.loads(r["measurements"]), evidence=json.loads(r["evidence"]))
            for r in rows
        ]
