"""Additive monitoring, evidence annotations and station provenance storage."""

from __future__ import annotations

import hashlib
import json
import time
import uuid

from meshdeck.diagnostics import finite, session_label
from meshdeck.model import MeshError, node_id
from meshdeck.observatory import safe_snapshot
from meshdeck.power import policy_values

SCHEMA = """
CREATE TABLE IF NOT EXISTS monitor_policies (
 scope TEXT NOT NULL, node TEXT NOT NULL, created REAL NOT NULL, updated REAL NOT NULL,
 policy TEXT NOT NULL, PRIMARY KEY(scope,node));
CREATE TABLE IF NOT EXISTS monitor_alerts (
 ident TEXT PRIMARY KEY, scope TEXT NOT NULL, node TEXT NOT NULL, rule TEXT NOT NULL,
 opened REAL NOT NULL, updated REAL NOT NULL, resolved REAL, severity TEXT NOT NULL,
 evidence TEXT NOT NULL, suppressed INTEGER NOT NULL, cooldown_until REAL NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS monitor_open_alert ON monitor_alerts(scope,node,rule)
 WHERE resolved IS NULL;
CREATE TABLE IF NOT EXISTS monitor_alert_events (
 ident TEXT PRIMARY KEY, alert_ident TEXT NOT NULL, at REAL NOT NULL,
 transition TEXT NOT NULL, notify_eligible INTEGER NOT NULL, evidence TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS monitor_stations (
 station_id TEXT PRIMARY KEY, scope TEXT NOT NULL, label TEXT NOT NULL,
 last_seen REAL NOT NULL, connected INTEGER NOT NULL, snapshot TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS station_receipts (
 scope TEXT NOT NULL, event_ident TEXT NOT NULL, station_id TEXT NOT NULL,
 packet_key TEXT, observed REAL NOT NULL, PRIMARY KEY(scope,event_ident,station_id));
CREATE INDEX IF NOT EXISTS station_packet ON station_receipts(packet_key,observed);
CREATE TABLE IF NOT EXISTS readiness_paths (
 ident TEXT PRIMARY KEY, scope TEXT NOT NULL, source TEXT NOT NULL, destination TEXT NOT NULL,
 label TEXT NOT NULL, max_age_hours REAL NOT NULL, min_tests INTEGER NOT NULL,
 rf_required INTEGER NOT NULL, UNIQUE(scope,source,destination));
CREATE TABLE IF NOT EXISTS field_tests (
 ident TEXT PRIMARY KEY, scope TEXT NOT NULL, station_id TEXT NOT NULL, destination TEXT NOT NULL,
 tested REAL NOT NULL, label TEXT NOT NULL, latitude REAL NOT NULL, longitude REAL NOT NULL,
 privacy TEXT NOT NULL, diagnostic_ident TEXT, result TEXT NOT NULL, configuration TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS outage_drills (
 ident TEXT PRIMARY KEY, scope TEXT NOT NULL, label TEXT NOT NULL,
 started REAL NOT NULL, finished REAL);
"""


class MonitoringStore:
    def monitoring_policies(self, scope):
        with self.lock:
            return {
                r["node"]: dict(json.loads(r["policy"]), enrolled_at=r["created"])
                for r in self.db.execute("SELECT * FROM monitor_policies WHERE scope=?", (scope,))
            }

    def set_monitoring_policy(self, scope, node, changes):
        node = node_id(node, broadcast=False)
        with self.lock, self.db:
            old = self.db.execute(
                "SELECT policy FROM monitor_policies WHERE scope=? AND node=?", (scope, node)
            ).fetchone()
            previous = json.loads(old[0]) if old else {}
            # A changed profile resets voltage defaults unless explicitly supplied.
            if "profile" in changes and changes["profile"] != previous.get("profile"):
                previous.pop("warning_voltage", None)
                previous.pop("critical_voltage", None)
            policy = policy_values(dict(previous, **changes))
            now = time.time()
            self.db.execute(
                "INSERT INTO monitor_policies VALUES (?,?,?,?,?) "
                "ON CONFLICT(scope,node) DO UPDATE SET "
                "updated=excluded.updated,policy=excluded.policy",
                (scope, node, now, now, json.dumps(policy)),
            )
        return policy

    def telemetry_history(self, scope, *, since=0, node=None, limit=20000):
        with self.lock:
            rows = self.db.execute(
                "SELECT * FROM network_observations WHERE scope=? AND kind='telemetry' "
                "AND observed>=? AND (? IS NULL OR node=?) ORDER BY observed DESC LIMIT ?",
                (scope, since, node, node, max(1, min(int(limit), 50000))),
            ).fetchall()
        return [
            dict(r, measurements=json.loads(r["measurements"]), evidence=json.loads(r["evidence"]))
            for r in reversed(rows)
        ]

    def station_receipt(self, scope, event):
        if event.get("direction") == "out" or not event.get("event_id") or not event.get("sender"):
            return
        if event.get("kind") not in {
            "packet",
            "message",
            "telemetry",
            "position",
            "user",
            "neighborinfo",
            "ack",
            "traceroute",
        }:
            return
        packet_id = event.get("packet_id")
        key = None
        if type(packet_id) is int and 0 < packet_id < 2**32:
            value = [event["sender"], packet_id, event.get("target"), event["kind"]]
            key = hashlib.sha256(json.dumps(value).encode()).hexdigest()
        self.db.execute(
            "INSERT OR IGNORE INTO station_receipts VALUES (?,?,?,?,?)",
            (scope, event["event_id"], scope, key, event.get("observed_at", time.time())),
        )

    def station_heartbeat(self, snapshot, connected, now):
        scope = snapshot.get("scope")
        if not scope:
            return
        safe = safe_snapshot(snapshot, connected)
        local = next((n for n in safe["nodes"] if n.get("local")), {})
        with self.lock, self.db:
            self.db.execute(
                "INSERT INTO monitor_stations VALUES (?,?,?,?,?,?) ON CONFLICT(station_id) "
                "DO UPDATE SET last_seen=excluded.last_seen,connected=excluded.connected,"
                "snapshot=excluded.snapshot,label=excluded.label",
                (scope, scope, local.get("name", scope), now, int(connected), json.dumps(safe)),
            )

    def stations(self):
        with self.lock:
            return [
                dict(r, snapshot=json.loads(r["snapshot"]))
                for r in self.db.execute("SELECT * FROM monitor_stations ORDER BY label")
            ]

    def shared_packet_receipts(self, limit=100):
        """Candidate packet identities only; retain all station-specific observations."""
        with self.lock:
            rows = self.db.execute(
                "SELECT r.station_id,r.packet_key,r.observed,o.node,o.measurements "
                "FROM station_receipts r JOIN network_observations o "
                "ON o.scope=r.scope AND o.ident=r.event_ident WHERE r.packet_key IS NOT NULL "
                "ORDER BY r.observed DESC LIMIT ?",
                (max(1, min(limit, 1000)),),
            ).fetchall()
        groups = []
        for row in rows:
            group = next(
                (
                    g
                    for g in groups
                    if g["packet_key"] == row["packet_key"]
                    and abs(g["observed"] - row["observed"]) <= 120
                ),
                None,
            )
            if group is None:
                group = dict(
                    packet_key=row["packet_key"],
                    observed=row["observed"],
                    node=row["node"],
                    receipts=[],
                )
                groups.append(group)
            metrics = json.loads(row["measurements"])
            group["receipts"].append(
                dict(
                    station_id=row["station_id"],
                    observed=row["observed"],
                    snr=metrics.get("snr"),
                    rssi=metrics.get("rssi"),
                )
            )
        return groups

    def record_monitor_conditions(self, scope, node, conditions, policy, now):
        if not policy["enabled"]:
            return
        maintenance = policy["maintenance_until"] > now
        with self.lock, self.db:
            for rule, condition in conditions.items():
                opened = self.db.execute(
                    "SELECT * FROM monitor_alerts WHERE scope=? AND node=? AND rule=? "
                    "AND resolved IS NULL",
                    (scope, node, rule),
                ).fetchone()
                if condition["state"] == "unknown":
                    continue  # Missing evidence NEVER resolves an existing low-power condition.
                transition = None
                if condition["state"] == "active":
                    if opened:
                        self.db.execute(
                            "UPDATE monitor_alerts SET updated=?,evidence=?,suppressed=? "
                            "WHERE ident=?",
                            (now, json.dumps(condition), int(maintenance), opened["ident"]),
                        )
                        continue
                    latest = self.db.execute(
                        "SELECT cooldown_until FROM monitor_alerts WHERE scope=? "
                        "AND node=? AND rule=? ORDER BY opened DESC LIMIT 1",
                        (scope, node, rule),
                    ).fetchone()
                    eligible = not maintenance and (not latest or latest[0] <= now)
                    ident = uuid.uuid4().hex
                    self.db.execute(
                        "INSERT INTO monitor_alerts VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                        (
                            ident,
                            scope,
                            node,
                            rule,
                            now,
                            now,
                            None,
                            condition["severity"],
                            json.dumps(condition),
                            int(maintenance),
                            now + policy["cooldown_minutes"] * 60,
                        ),
                    )
                    transition = "opened"
                elif opened:
                    ident = opened["ident"]
                    eligible = not maintenance and not opened["suppressed"]
                    self.db.execute(
                        "UPDATE monitor_alerts SET resolved=?,updated=? WHERE ident=?",
                        (now, now, ident),
                    )
                    transition = "recovered"
                if transition:
                    self.db.execute(
                        "INSERT INTO monitor_alert_events VALUES (?,?,?,?,?,?)",
                        (
                            uuid.uuid4().hex,
                            ident,
                            now,
                            transition,
                            int(eligible),
                            json.dumps(condition),
                        ),
                    )

    def monitor_alert_history(self, scope, limit=200):
        with self.lock:
            return [
                dict(r, evidence=json.loads(r["evidence"]))
                for r in self.db.execute(
                    "SELECT * FROM monitor_alerts WHERE scope=? ORDER BY opened DESC LIMIT ?",
                    (scope, max(1, min(limit, 1000))),
                )
            ]

    def set_readiness_path(
        self, scope, source, destination, label, max_age_hours=24, min_tests=3, rf_required=False
    ):
        source, destination = (
            node_id(source, broadcast=False),
            node_id(destination, broadcast=False),
        )
        if (
            not finite(max_age_hours)
            or not 0.25 <= max_age_hours <= 720
            or type(min_tests) is not int
            or not 1 <= min_tests <= 100
        ):
            raise MeshError("Invalid readiness window or minimum test count.")
        if source == destination:
            raise MeshError("Readiness paths need different endpoints.")
        label = session_label(label)
        ident = hashlib.sha256(f"{scope}:{source}:{destination}".encode()).hexdigest()[:32]
        with self.lock, self.db:
            self.db.execute(
                "INSERT INTO readiness_paths VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(ident) "
                "DO UPDATE SET label=excluded.label,max_age_hours=excluded.max_age_hours,"
                "min_tests=excluded.min_tests,rf_required=excluded.rf_required",
                (
                    ident,
                    scope,
                    source,
                    destination,
                    label,
                    max_age_hours,
                    min_tests,
                    int(rf_required),
                ),
            )
        return ident

    def readiness_paths(self, scope):
        with self.lock:
            return [
                dict(r)
                for r in self.db.execute("SELECT * FROM readiness_paths WHERE scope=?", (scope,))
            ]

    def save_field_test(
        self,
        scope,
        destination,
        latitude,
        longitude,
        *,
        consent=False,
        diagnostic_ident=None,
        label="",
        privacy="private",
        result="unconfirmed",
        configuration="",
    ):
        if not consent:
            raise MeshError("Recording a precise field location requires --consent-location.")
        if (
            not finite(latitude)
            or not finite(longitude)
            or not -90 <= latitude <= 90
            or not -180 <= longitude <= 180
        ):
            raise MeshError("Invalid field-test coordinates.")
        if privacy not in {"private", "generalized"}:
            raise MeshError("Invalid location privacy.")
        if result not in {"operator-reported-response", "unconfirmed"}:
            raise MeshError("Unsupported operator outcome.")
        destination = node_id(destination, broadcast=False)
        tested = time.time()
        if diagnostic_ident:
            rows = self.diagnostic_history(scope, ident=diagnostic_ident, limit=1)
            if not rows or rows[0]["destination"] != destination:
                raise MeshError("Trace identity/destination does not match this radio scope.")
            tested = rows[0]["requested"]
            result = "linked-traceroute"
            label = label or rows[0]["label"]
        ident = uuid.uuid4().hex
        with self.lock, self.db:
            self.db.execute(
                "INSERT INTO field_tests VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    ident,
                    scope,
                    scope,
                    destination,
                    tested,
                    session_label(label),
                    latitude,
                    longitude,
                    privacy,
                    diagnostic_ident,
                    result,
                    session_label(configuration),
                ),
            )
        return ident

    def field_tests(self, scope):
        with self.lock:
            return [
                dict(r)
                for r in self.db.execute(
                    "SELECT * FROM field_tests WHERE scope=? ORDER BY tested DESC LIMIT 5000",
                    (scope,),
                )
            ]

    def drill(self, scope, label="", ident=None, finish=False):
        with self.lock, self.db:
            if finish:
                cur = self.db.execute(
                    "UPDATE outage_drills SET finished=? WHERE scope=? AND ident=? "
                    "AND finished IS NULL",
                    (time.time(), scope, ident),
                )
                if not cur.rowcount:
                    raise MeshError("No matching open drill.")
                return ident
            label = session_label(label)
            if not label:
                raise MeshError("Give the drill a distinct diagnostic session label.")
            ident = uuid.uuid4().hex
            self.db.execute(
                "INSERT INTO outage_drills VALUES (?,?,?,?,?)",
                (ident, scope, label, time.time(), None),
            )
        return ident

    def drills(self, scope):
        with self.lock:
            return [
                dict(r)
                for r in self.db.execute(
                    "SELECT * FROM outage_drills WHERE scope=? ORDER BY started DESC LIMIT 100",
                    (scope,),
                )
            ]
