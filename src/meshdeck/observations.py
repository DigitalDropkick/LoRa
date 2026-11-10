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
CREATE TABLE IF NOT EXISTS node_archive (
 scope TEXT NOT NULL, node TEXT NOT NULL, record TEXT NOT NULL, updated REAL NOT NULL,
 PRIMARY KEY(scope, node));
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
    elif event.get("kind") == "neighborinfo":
        raw_neighbors = data.get("neighbors")
        if isinstance(raw_neighbors, list):
            parsed = []
            for nb in raw_neighbors[:64]:
                if not isinstance(nb, dict):
                    continue
                nid = nb.get("nodeId") or nb.get("node_id")
                if isinstance(nid, int) and 0 < nid < 2**32:
                    nid = f"!{nid:08x}"
                if isinstance(nid, str) and nid.startswith("!"):
                    entry = {"node_id": nid}
                    if finite(nb.get("snr")):
                        entry["snr"] = nb["snr"]
                    parsed.append(entry)
            if parsed:
                values["neighbors"] = parsed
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
        # If a relay/router node (like DDropkick Solar !b4cb0e30) reports its 0-hop neighbors
        # via NEIGHBORINFO_APP, ingest each reported neighbor into node_archive & observations
        # so 0-hop edge nodes heard by the Swiffer mast are captured even if they didn't reach the window directly.
        if event.get("kind") == "neighborinfo" and isinstance(values.get("neighbors"), list):
            via_router = event["sender"]
            for nb in values["neighbors"]:
                nb_id = nb.get("node_id")
                if not isinstance(nb_id, str) or not nb_id.startswith("!"):
                    continue
                nb_snr = nb.get("snr")
                nb_vals = {"reported_by": via_router, "zero_hop_to_router": True}
                if finite(nb_snr):
                    nb_vals["snr"] = nb_snr
                nb_ev = {
                    "kind": "neighborinfo_edge",
                    "sender": nb_id,
                    "via_router": via_router,
                    "snr": nb_snr,
                    "observed_at": observed,
                    "transport": "TRANSPORT_LORA",
                    "hop_start": 1,
                    "hop_limit": 0,
                }
                self.db.execute(
                    "INSERT OR IGNORE INTO network_observations VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        scope,
                        uuid.uuid4().hex,
                        nb_id,
                        "neighborinfo",
                        observed,
                        ingested,
                        measured,
                        json.dumps(nb_vals),
                        json.dumps(nb_ev),
                    ),
                )
                row = self.db.execute(
                    "SELECT record FROM node_archive WHERE scope=? AND node=?", (scope, nb_id)
                ).fetchone()
                rec = json.loads(row[0]) if row else {
                    "id": nb_id,
                    "name": nb_id,
                    "short_name": nb_id[-4:],
                    "hardware": "",
                    "favorite": False,
                    "ignored": False,
                    "position": {},
                    "metrics": {},
                    "local": False,
                    "archived": True,
                }
                rec["last_heard"] = max(rec.get("last_heard") or 0, int(observed))
                if finite(nb_snr):
                    rec["snr"] = nb_snr
                rec["hops"] = 1
                self.db.execute(
                    "INSERT INTO node_archive VALUES (?,?,?,?) ON CONFLICT(scope,node) "
                    "DO UPDATE SET record=excluded.record, updated=excluded.updated",
                    (scope, nb_id, json.dumps(rec, default=str), ingested),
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

    def sync_node_archive(self, snapshot: dict | None) -> dict:
        if not isinstance(snapshot, dict):
            return {}
        scope = snapshot.get("scope")
        if not scope:
            return snapshot
        now = time.time()
        live_nodes = [n for n in snapshot.get("nodes", []) if isinstance(n, dict) and n.get("id")]
        live_by_id = {n["id"]: dict(n) for n in live_nodes}
        with self.lock, self.db:
            archived_rows = {
                r["node"]: json.loads(r["record"])
                for r in self.db.execute("SELECT node, record FROM node_archive WHERE scope=?", (scope,))
            }
            for nid, live in live_by_id.items():
                prev = archived_rows.get(nid, {})
                merged = dict(prev)
                for k, v in live.items():
                    if v is not None and v != "" and v != {}:
                        merged[k] = v
                    elif k not in merged:
                        merged[k] = v
                archived_rows[nid] = merged
                self.db.execute(
                    "INSERT INTO node_archive VALUES (?,?,?,?) ON CONFLICT(scope,node) "
                    "DO UPDATE SET record=excluded.record, updated=excluded.updated",
                    (scope, nid, json.dumps(merged, default=str), now),
                )
            # Backfill any historical nodes from observations/diagnostics not yet in node_archive
            extra_ids = set()
            for (nid,) in self.db.execute("SELECT DISTINCT node FROM network_observations WHERE scope=?", (scope,)):
                if isinstance(nid, str) and nid.startswith("!"):
                    extra_ids.add(nid)
            for (nid,) in self.db.execute("SELECT DISTINCT node FROM diagnostic_observations WHERE scope=?", (scope,)):
                if isinstance(nid, str) and nid.startswith("!"):
                    extra_ids.add(nid)
            for (nid,) in self.db.execute("SELECT DISTINCT destination FROM diagnostic_requests WHERE scope=?", (scope,)):
                if isinstance(nid, str) and nid.startswith("!"):
                    extra_ids.add(nid)
            for nid in extra_ids - set(archived_rows):
                stub = {
                    "id": nid,
                    "name": nid,
                    "short_name": nid[-4:],
                    "hardware": "",
                    "last_heard": None,
                    "snr": None,
                    "hops": None,
                    "favorite": False,
                    "ignored": False,
                    "position": {},
                    "metrics": {},
                    "local": False,
                    "archived": True,
                }
                archived_rows[nid] = stub
                self.db.execute(
                    "INSERT OR IGNORE INTO node_archive VALUES (?,?,?,?)",
                    (scope, nid, json.dumps(stub, default=str), now),
                )
            # Also enrich from monitor_stations snapshot if present
            for (st_snap,) in self.db.execute("SELECT snapshot FROM monitor_stations WHERE scope=?", (scope,)):
                try:
                    st_nodes = json.loads(st_snap).get("nodes", [])
                except Exception:
                    st_nodes = []
                for sn in st_nodes:
                    nid = sn.get("id")
                    if not nid or nid not in archived_rows:
                        continue
                    cur = archived_rows[nid]
                    if (not cur.get("name") or cur.get("name") == nid) and sn.get("name") and sn.get("name") != nid:
                        cur["name"] = sn["name"]
                    if not cur.get("short_name") and sn.get("short_name"):
                        cur["short_name"] = sn["short_name"]
                    if not cur.get("position") and sn.get("position"):
                        cur["position"] = sn["position"]
                    if not cur.get("last_heard") and sn.get("last_heard"):
                        cur["last_heard"] = sn["last_heard"]
                    self.db.execute(
                        "UPDATE node_archive SET record=?, updated=? WHERE scope=? AND node=?",
                        (json.dumps(cur, default=str), now, scope, nid),
                    )
        combined = []
        for nid, live in live_by_id.items():
            combined.append(archived_rows.get(nid, live))
        for nid, rec in archived_rows.items():
            if nid not in live_by_id:
                item = dict(rec, archived=True, local=False)
                combined.append(item)
        combined.sort(
            key=lambda n: (
                0 if n.get("local") else 1,
                1 if (n.get("name") or "").startswith("!") else 0,
                (n.get("name") or n.get("id") or "").lower(),
            )
        )
        result = dict(snapshot)
        result["nodes"] = combined
        return result
