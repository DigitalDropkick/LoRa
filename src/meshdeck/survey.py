"""Step 7: Drive-test GPS survey breadcrumbs and silent-stretch detection."""

from __future__ import annotations

import time
import uuid
from statistics import median

from meshdeck.diagnostics import classify_rf_evidence, finite, session_label, transport
from meshdeck.links import direct_neighbors_7d, resolve_relay
from meshdeck.model import MeshError, node_id

SCHEMA = """
CREATE TABLE IF NOT EXISTS survey_nodes (
    scope TEXT NOT NULL,
    node TEXT NOT NULL,
    enrolled_at REAL NOT NULL,
    label TEXT NOT NULL,
    PRIMARY KEY(scope, node)
);

CREATE TABLE IF NOT EXISTS survey_windows (
    ident TEXT PRIMARY KEY,
    scope TEXT NOT NULL,
    label TEXT NOT NULL,
    started REAL NOT NULL,
    finished REAL
);
CREATE INDEX IF NOT EXISTS survey_windows_time ON survey_windows(scope, started);
"""


def _format_coord(pos: dict, privacy: str) -> dict | None:
    if privacy == "omit" or not isinstance(pos, dict):
        return None
    lat, lon = pos.get("latitude"), pos.get("longitude")
    if not (finite(lat) and finite(lon)):
        return None
    if privacy == "precise":
        out = {"latitude": float(lat), "longitude": float(lon)}
    else:
        out = {"latitude": round(float(lat), 2), "longitude": round(float(lon), 2)}
    if finite(pos.get("altitude")):
        out["altitude"] = float(pos["altitude"])
    return out


def breadcrumbs(
    observations: list[dict],
    node: str,
    *,
    started: float | None = None,
    finished: float | None = None,
    direct_neighbors: set[str] | None = None,
    privacy: str = "generalized",
) -> dict:
    """Build ordered survey breadcrumbs and no_reception gap segments for an enrolled GPS node."""
    target = node_id(node, broadcast=False)
    if privacy not in {"omit", "generalized", "precise"}:
        raise MeshError("Invalid survey coordinate privacy.")
    if direct_neighbors is None:
        direct_neighbors = direct_neighbors_7d(observations)

    raw_points = []
    for row in observations or []:
        if row.get("node") != target or row.get("kind") != "position":
            continue
        obs_t = row.get("observed")
        if not finite(obs_t):
            continue
        if started is not None and obs_t < started:
            continue
        if finished is not None and obs_t > finished:
            continue
        meas = row.get("measurements") or {}
        pos = meas.get("position") or {}
        if not (finite(pos.get("latitude")) and finite(pos.get("longitude"))):
            continue
        ev = row.get("evidence") or {}
        rf = classify_rf_evidence(ev)
        res = ev.get("relay_resolution") or resolve_relay(
            ev.get("relay_node"), direct_neighbors, direct_neighbors
        )
        snr = meas.get("snr") if finite(meas.get("snr")) else ev.get("snr")
        rssi = meas.get("rssi") if finite(meas.get("rssi")) else ev.get("rssi")
        raw_points.append(
            {
                "ident": row.get("ident"),
                "node": target,
                "position": _format_coord(pos, privacy),
                "_raw_pos": {
                    "latitude": float(pos["latitude"]),
                    "longitude": float(pos["longitude"]),
                },
                "source_time": row.get("measurement_time"),
                "observed_time": float(obs_t),
                "transport": transport(ev),
                "mqtt_delivered": bool(rf["mqtt_assisted"]),
                "rf_class": rf["rf_class"],
                "hops": rf["hops_traversed"],
                "snr": float(snr) if finite(snr) else None,
                "rssi": float(rssi) if finite(rssi) else None,
                "resolved_relay": res.get("node") if res.get("status") == "resolved" else None,
            }
        )

    raw_points.sort(key=lambda p: p["observed_time"])

    # Compute typical interval from consecutive positive deltas <= 3600s
    deltas = [
        raw_points[i + 1]["observed_time"] - raw_points[i]["observed_time"]
        for i in range(len(raw_points) - 1)
        if 0 < (raw_points[i + 1]["observed_time"] - raw_points[i]["observed_time"]) <= 3600
    ]
    typical_interval = float(median(deltas)) if deltas else 60.0
    gap_threshold = 3.0 * max(1.0, typical_interval)

    silent_stretches = []
    for i in range(len(raw_points) - 1):
        a, b = raw_points[i], raw_points[i + 1]
        gap = b["observed_time"] - a["observed_time"]
        if gap > gap_threshold:
            silent_stretches.append(
                {
                    "kind": "no_reception",
                    "from_observed": a["observed_time"],
                    "to_observed": b["observed_time"],
                    "gap_seconds": round(gap, 2),
                    "threshold_seconds": round(gap_threshold, 2),
                    "start": _format_coord(a["_raw_pos"], privacy),
                    "end": _format_coord(b["_raw_pos"], privacy),
                    "note": "Station received nothing from the survey node over this stretch; does not prove unreachability.",  # noqa: E501
                }
            )

    points_out = []
    for p in raw_points:
        item = dict(p)
        item.pop("_raw_pos", None)
        points_out.append(item)

    return {
        "node": target,
        "privacy": privacy,
        "typical_interval_seconds": round(typical_interval, 2),
        "silent_threshold_seconds": round(gap_threshold, 2),
        "points": points_out,
        "silent_stretches": silent_stretches,
    }


class SurveyStore:
    """Mixin for Store managing survey_nodes and survey_windows."""

    def enroll_survey_node(
        self, scope: str, node: str, label: str = "", now: float | None = None
    ) -> dict:
        target = node_id(node, broadcast=False)
        now = time.time() if now is None else float(now)
        clean_label = session_label(label) if label else ""
        with self.lock, self.db:
            self.db.execute(
                "INSERT INTO survey_nodes VALUES (?,?,?,?) ON CONFLICT(scope,node) "
                "DO UPDATE SET label=excluded.label",
                (scope, target, now, clean_label),
            )
        return {"scope": scope, "node": target, "enrolled_at": now, "label": clean_label}

    def survey_nodes(self, scope: str) -> list[dict]:
        with self.lock:
            if not self.db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='survey_nodes'"
            ).fetchone():
                return []
            return [
                dict(r)
                for r in self.db.execute(
                    "SELECT * FROM survey_nodes WHERE scope=? ORDER BY node", (scope,)
                ).fetchall()
            ]

    def start_survey(self, scope: str, label: str, now: float | None = None) -> dict:
        clean = session_label(label)
        if not clean:
            raise MeshError("Give the survey a distinct label.")
        now = time.time() if now is None else float(now)
        ident = uuid.uuid4().hex
        with self.lock, self.db:
            self.db.execute(
                "INSERT INTO survey_windows VALUES (?,?,?,?,NULL)",
                (ident, scope, clean, now),
            )
        return {"ident": ident, "scope": scope, "label": clean, "started": now, "finished": None}

    def finish_survey(
        self,
        scope: str,
        ident: str | None = None,
        label: str | None = None,
        now: float | None = None,
    ) -> dict:
        now = time.time() if now is None else float(now)
        with self.lock, self.db:
            if ident:
                row = self.db.execute(
                    "SELECT * FROM survey_windows WHERE scope=? AND ident=? AND finished IS NULL",
                    (scope, ident),
                ).fetchone()
            elif label:
                row = self.db.execute(
                    "SELECT * FROM survey_windows WHERE scope=? AND label=? AND finished IS NULL ORDER BY started DESC LIMIT 1",  # noqa: E501
                    (scope, session_label(label)),
                ).fetchone()
            else:
                row = self.db.execute(
                    "SELECT * FROM survey_windows WHERE scope=? AND finished IS NULL ORDER BY started DESC LIMIT 1",  # noqa: E501
                    (scope,),
                ).fetchone()
            if not row:
                raise MeshError("No matching open survey window.")
            self.db.execute(
                "UPDATE survey_windows SET finished=? WHERE ident=?",
                (now, row["ident"]),
            )
            updated = dict(row, finished=now)
        return updated

    def survey_windows(self, scope: str) -> list[dict]:
        with self.lock:
            if not self.db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='survey_windows'"
            ).fetchone():
                return []
            return [
                dict(r)
                for r in self.db.execute(
                    "SELECT * FROM survey_windows WHERE scope=? ORDER BY started DESC LIMIT 200",
                    (scope,),
                ).fetchall()
            ]

    def survey_report(
        self,
        scope: str,
        *,
        node: str | None = None,
        label: str | None = None,
        privacy: str = "generalized",
    ) -> dict:
        enrolled = self.survey_nodes(scope)
        windows = self.survey_windows(scope)
        started, finished = None, None
        if label:
            win = next((w for w in windows if w["label"] == label), None)
            if win:
                started = win["started"]
                finished = win["finished"]
            else:
                return {
                    "scope": scope,
                    "enrolled_nodes": enrolled,
                    "windows": windows,
                    "surveys": [],
                }
        targets = [node_id(node, broadcast=False)] if node else [e["node"] for e in enrolled]
        obs = (
            self.observation_history(scope, limit=10000)
            if hasattr(self, "observation_history")
            else []
        )
        direct_set = direct_neighbors_7d(obs)
        surveys = [
            breadcrumbs(
                obs,
                t,
                started=started,
                finished=finished,
                direct_neighbors=direct_set,
                privacy=privacy,
            )
            for t in targets
        ]
        return {
            "scope": scope,
            "label": label,
            "privacy": privacy,
            "enrolled_nodes": enrolled,
            "windows": windows,
            "surveys": surveys,
        }
