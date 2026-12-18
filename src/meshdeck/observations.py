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
            "airQualityMetrics": (
                "pm10Standard",
                "pm25Standard",
                "pm100Standard",
                "pm10Environmental",
                "pm25Environmental",
                "pm100Environmental",
                "co2",
                "temperature",
                "humidity",
            ),
            "localStats": (
                "uptimeSeconds",
                "channelUtilization",
                "airUtilTx",
                "numPacketsTx",
                "numPacketsRx",
                "numPacketsRxBad",
                "numOnlineNodes",
                "numTotalNodes",
                "numRxDupe",
                "numTxRelay",
                "numTxRelayCanceled",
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
        from meshdeck.links import direct_neighbors_7d, resolve_relay

        values, measured = observation_values(event)
        evidence = safe_event(event)
        evidence.pop("data", None)
        # Only decode history that could match this packet's one-byte relay hint.
        relay = evidence.get("relay_node")
        direct_set = set()
        if type(relay) is int and 0 < relay <= 255:
            candidates = self.db.execute(
                "SELECT node, observed, evidence FROM network_observations "
                "WHERE scope=? AND observed BETWEEN ? AND ? AND lower(substr(node,-2))=?",
                (scope, observed - 7 * 86400, observed, f"{relay:02x}"),
            )
            direct_set = direct_neighbors_7d(
                [
                    {"node": r[0], "observed": r[1], "evidence": json.loads(r[2])}
                    for r in candidates
                ],
                now=observed,
            )
        relay_res = resolve_relay(relay, direct_set, direct_set)
        evidence["relay_resolution"] = relay_res
        ev_ident = event.get("event_id") or uuid.uuid4().hex
        self.db.execute(
            "INSERT OR IGNORE INTO network_observations VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                scope,
                ev_ident,
                event["sender"],
                event["kind"],
                observed,
                ingested,
                measured,
                json.dumps(values),
                json.dumps(evidence),
            ),
        )
        if hasattr(self, "record_event_links"):
            ev_copy = dict(event, event_id=ev_ident, observed_at=observed)
            self.record_event_links(scope, ev_copy, relay_res)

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
        return self.merged_node_archive(snapshot, persist=True)

    def merged_node_archive(self, snapshot: dict | None, *, persist: bool = False) -> dict:
        """Combine live, archived and historical nodes, optionally recording the merge."""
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
                for r in self.db.execute(
                    "SELECT node, record FROM node_archive WHERE scope=?", (scope,)
                )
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
                if persist:
                    self.db.execute(
                        "INSERT INTO node_archive VALUES (?,?,?,?) ON CONFLICT(scope,node) "
                        "DO UPDATE SET record=excluded.record, updated=excluded.updated",
                        (scope, nid, json.dumps(merged, default=str), now),
                    )
            # Backfill any historical nodes from observations/diagnostics not yet in node_archive
            extra_ids = set()
            for (nid,) in self.db.execute(
                "SELECT DISTINCT node FROM network_observations WHERE scope=?", (scope,)
            ):
                if isinstance(nid, str) and nid.startswith("!"):
                    extra_ids.add(nid)
            for (nid,) in self.db.execute(
                "SELECT DISTINCT node FROM diagnostic_observations WHERE scope=?", (scope,)
            ):
                if isinstance(nid, str) and nid.startswith("!"):
                    extra_ids.add(nid)
            for (nid,) in self.db.execute(
                "SELECT DISTINCT destination FROM diagnostic_requests WHERE scope=?", (scope,)
            ):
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
                if persist:
                    self.db.execute(
                        "INSERT OR IGNORE INTO node_archive VALUES (?,?,?,?)",
                        (scope, nid, json.dumps(stub, default=str), now),
                    )
            # Also enrich from monitor_stations snapshot if present
            for (st_snap,) in self.db.execute(
                "SELECT snapshot FROM monitor_stations WHERE scope=?", (scope,)
            ):
                try:
                    st_nodes = json.loads(st_snap).get("nodes", [])
                except (ValueError, TypeError):
                    st_nodes = []
                for sn in st_nodes:
                    nid = sn.get("id")
                    if not nid or nid not in archived_rows:
                        continue
                    cur = archived_rows[nid]
                    if (
                        (not cur.get("name") or cur.get("name") == nid)
                        and sn.get("name")
                        and sn.get("name") != nid
                    ):
                        cur["name"] = sn["name"]
                    if not cur.get("short_name") and sn.get("short_name"):
                        cur["short_name"] = sn["short_name"]
                    if not cur.get("position") and sn.get("position"):
                        cur["position"] = sn["position"]
                    if not cur.get("last_heard") and sn.get("last_heard"):
                        cur["last_heard"] = sn["last_heard"]
                    if persist:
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

    def export_observations_jsonl(self, scope: str, *, since: float = 0.0) -> str:
        """C6: Export allowlisted JSONL observations and links (no message text/shell data, coordinates only for already-positioned nodes)."""  # noqa: E501
        since = float(since) if finite(since) else 0.0
        merged = self.sync_node_archive({"scope": scope, "nodes": []})
        positioned_ids = {
            n["id"]
            for n in merged.get("nodes", [])
            if isinstance(n, dict) and n.get("id") and _coordinates(n.get("position"))
        }
        with self.lock:
            obs_rows = self.db.execute(
                "SELECT ident, node, kind, observed, measurement_time, measurements, evidence "
                "FROM network_observations WHERE scope=? AND observed>=? ORDER BY observed ASC",
                (scope, since),
            ).fetchall()
            lk_rows = self.db.execute(
                "SELECT event_id, from_node, to_node, source_kind, snr, rssi, observed "
                "FROM mesh_links WHERE scope=? AND observed>=? ORDER BY observed ASC",
                (scope, since),
            ).fetchall()

        lines = []
        for r in obs_rows:
            if r["kind"] not in {
                "traceroute",
                "ack",
                "telemetry",
                "position",
                "user",
                "neighborinfo",
                "packet",
                "message",
            }:
                continue
            meas = json.loads(r["measurements"] or "{}")
            if "position" in meas and r["node"] not in positioned_ids:
                meas = dict(meas)
                meas.pop("position", None)
            ev = safe_event(json.loads(r["evidence"] or "{}"))
            ev.pop("data", None)
            ev.pop("text", None)
            record = {
                "record_type": "observation",
                "ident": r["ident"],
                "node": r["node"],
                "kind": r["kind"],
                "observed": r["observed"],
                "measurement_time": r["measurement_time"],
                "measurements": meas,
                "evidence": ev,
            }
            lines.append(json.dumps(record, separators=(",", ":"), sort_keys=True))

        for lk in lk_rows:
            record = {
                "record_type": "link",
                "event_id": lk["event_id"],
                "from_node": lk["from_node"],
                "to_node": lk["to_node"],
                "source_kind": lk["source_kind"],
                "snr": lk["snr"],
                "rssi": lk["rssi"],
                "observed": lk["observed"],
            }
            lines.append(json.dumps(record, separators=(",", ":"), sort_keys=True))

        return ("\n".join(lines) + "\n") if lines else ""

    def import_observations_jsonl(self, content: str, *, station_label: str) -> dict:
        """C6: Idempotently import allowlisted JSONL records under scope station:<LABEL>."""
        import re

        from meshdeck.model import MeshError

        clean_lbl = re.sub(r"[^A-Za-z0-9_.-]", "", (station_label or "").strip())[:32]
        if not clean_lbl:
            raise MeshError("Provide a valid --station label (letters, digits, _, ., -).")
        station_scope = f"station:{clean_lbl}"
        now = time.time()
        imported_obs = 0
        imported_links = 0
        with self.lock, self.db:
            before_obs = self.db.execute(
                "SELECT count(*) FROM network_observations WHERE scope=?", (station_scope,)
            ).fetchone()[0]
            before_lks = self.db.execute(
                "SELECT count(*) FROM mesh_links WHERE scope=?", (station_scope,)
            ).fetchone()[0]

            for raw_line in (content or "").splitlines():
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError as exc:
                    raise MeshError("Invalid JSONL line in import file.") from exc
                if not isinstance(rec, dict):
                    continue
                rtype = rec.get("record_type")
                if rtype == "observation":
                    ident = str(rec.get("ident") or "").strip()
                    node = str(rec.get("node") or "").strip()
                    kind = str(rec.get("kind") or "").strip()
                    obs_t = rec.get("observed")
                    if (
                        not ident
                        or not node.startswith("!")
                        or kind not in KINDS
                        or not finite(obs_t)
                    ):
                        continue
                    meas = (
                        rec.get("measurements") if isinstance(rec.get("measurements"), dict) else {}
                    )
                    meas.pop("text", None)
                    ev = safe_event(
                        rec.get("evidence") if isinstance(rec.get("evidence"), dict) else {}
                    )
                    ev.pop("data", None)
                    ev.pop("text", None)
                    self.db.execute(
                        "INSERT OR IGNORE INTO network_observations VALUES (?,?,?,?,?,?,?,?,?)",
                        (
                            station_scope,
                            ident,
                            node,
                            kind,
                            float(obs_t),
                            now,
                            rec.get("measurement_time")
                            if finite(rec.get("measurement_time"))
                            else None,
                            json.dumps(meas),
                            json.dumps(ev),
                        ),
                    )
                    self.db.execute(
                        "INSERT OR IGNORE INTO station_receipts VALUES (?,?,?,NULL,?)",
                        (station_scope, ident, station_scope, float(obs_t)),
                    )
                elif rtype == "link":
                    ev_id = str(rec.get("event_id") or "").strip()
                    u = str(rec.get("from_node") or "").strip()
                    v = str(rec.get("to_node") or "").strip()
                    sk = str(rec.get("source_kind") or "imported").strip()
                    obs_t = rec.get("observed")
                    if (
                        not ev_id
                        or not u.startswith("!")
                        or not v.startswith("!")
                        or u == v
                        or not finite(obs_t)
                    ):
                        continue
                    self.db.execute(
                        "INSERT OR IGNORE INTO mesh_links VALUES (?,?,?,?,?,?,?,?)",
                        (
                            station_scope,
                            ev_id,
                            u,
                            v,
                            sk,
                            float(rec["snr"]) if finite(rec.get("snr")) else None,
                            float(rec["rssi"]) if finite(rec.get("rssi")) else None,
                            float(obs_t),
                        ),
                    )

            after_obs = self.db.execute(
                "SELECT count(*) FROM network_observations WHERE scope=?", (station_scope,)
            ).fetchone()[0]
            after_lks = self.db.execute(
                "SELECT count(*) FROM mesh_links WHERE scope=?", (station_scope,)
            ).fetchone()[0]
            imported_obs = after_obs - before_obs
            imported_links = after_lks - before_lks

        return {
            "station_scope": station_scope,
            "imported_observations": imported_obs,
            "imported_links": imported_links,
            "total_observations": after_obs,
            "total_links": after_lks,
        }

    def stations_summary(self, primary_scope: str | None = None) -> dict:
        """E2: Summarize the primary radio scope and all imported secondary stations."""
        from meshdeck.station_config import local_station_id

        loc = local_station_id()
        prim = primary_scope or (f"radio:{loc}" if loc else "radio:local")
        with self.lock:
            obs_scopes = [
                dict(r)
                for r in self.db.execute(
                    "SELECT scope, count(*) AS observation_count, min(observed) AS first_observed, "
                    "max(observed) AS last_observed, max(ingested) AS last_ingested "
                    "FROM network_observations GROUP BY scope ORDER BY scope ASC"
                ).fetchall()
            ]
            lk_scopes = {
                r["scope"]: int(r["cnt"])
                for r in self.db.execute(
                    "SELECT scope, count(*) AS cnt FROM mesh_links GROUP BY scope"
                ).fetchall()
            }
        by_scope = {r["scope"]: r for r in obs_scopes}
        all_scopes = sorted(set(by_scope.keys()) | set(lk_scopes.keys()) | {prim})
        stations = []
        for sc in all_scopes:
            if not (sc == prim or sc.startswith("station:") or sc.startswith("radio:")):
                continue
            info = by_scope.get(sc, {})
            stations.append(
                {
                    "scope": sc,
                    "role": "primary"
                    if sc == prim
                    else ("secondary" if sc.startswith("station:") else "radio"),
                    "label": sc.split(":", 1)[1] if ":" in sc else sc,
                    "observation_count": int(info.get("observation_count") or 0),
                    "link_count": int(lk_scopes.get(sc, 0)),
                    "first_observed": info.get("first_observed"),
                    "last_observed": info.get("last_observed"),
                    "last_ingested": info.get("last_ingested"),
                }
            )
        return {
            "primary_scope": prim,
            "station_count": len(stations),
            "secondary_count": sum(1 for s in stations if s["role"] == "secondary"),
            "stations": stations,
        }
