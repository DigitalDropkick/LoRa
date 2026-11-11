"""Part B6: Weekly/window digest, 60m-cooldown alert transitions, and stdin notification adapter."""

from __future__ import annotations

import math
import subprocess
import time
from pathlib import Path

from meshdeck.advisor import next_actions
from meshdeck.delivery import delivery_summary
from meshdeck.diagnostics import classify_rf_evidence, finite
from meshdeck.links import backbone, critical_nodes, link_summary, tester_summary
from meshdeck.presentation import _coordinates
from meshdeck.reach import confirmed_reach, lopsided_paths
from meshdeck.station_config import base_coordinates, notification_command

ALERT_COOLDOWN_SECONDS = 3600.0

SCHEMA = """
CREATE TABLE IF NOT EXISTS alert_transitions (
    scope TEXT NOT NULL,
    alert_kind TEXT NOT NULL,
    subject_id TEXT NOT NULL,
    last_fired REAL NOT NULL,
    state_value TEXT,
    PRIMARY KEY(scope, alert_kind, subject_id)
);
"""


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))


def send_notification(text: str, config: dict | None = None, path: Path | None = None) -> dict:
    """Send text via stdin to the local command configured in station.toml. Disabled until configured."""  # noqa: E501
    cmd = notification_command(config=config, path=path)
    if not cmd:
        return {"status": "disabled", "delivered": False}
    payload = (str(text).strip() + "\n").encode("utf-8", errors="replace")
    try:
        proc = subprocess.run(
            cmd,
            input=payload,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
            check=False,
            shell=False,
            close_fds=True,
        )
        return {
            "status": "sent" if proc.returncode == 0 else "failed",
            "delivered": proc.returncode == 0,
            "exit_code": proc.returncode,
        }
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"status": "failed", "delivered": False, "error": type(exc).__name__}


def build_digest(
    store,
    scope: str,
    snapshot: dict | None = None,
    *,
    days: float = 7.0,
    now: float | None = None,
) -> dict:
    """Build a bounded plain-text and structured digest without coordinates, message text, or keys."""  # noqa: E501
    now = time.time() if now is None else float(now)
    snap = snapshot or {}
    nodes = list(snap.get("nodes") or [])
    if not nodes and hasattr(store, "sync_node_archive"):
        nodes = store.sync_node_archive({"scope": scope, "nodes": []}).get("nodes", [])
    history = store.diagnostic_history(scope, now=now, limit=5000)
    obs = store.observation_history(scope, limit=5000)
    diag_obs = store.diagnostic_observations(scope)
    lks = store.link_rows(scope, since=now - float(days) * 86400.0)
    dels = store.delivery_tests(scope, limit=1000)
    reps = store.tester_reports(scope, limit=2000)

    local_id = snap.get("local_id") or (
        scope.split(":", 1)[1] if isinstance(scope, str) and ":" in scope else "!local"
    )
    node_map = {n.get("id"): n for n in nodes if isinstance(n, dict) and n.get("id")}
    local_node = node_map.get(local_id) or next(
        (n for n in nodes if isinstance(n, dict) and n.get("local")), None
    )
    base_coords = _coordinates(local_node.get("position")) if local_node else None
    if not base_coords:
        base_coords = base_coordinates()

    conf = confirmed_reach(
        nodes,
        history,
        base_coords=base_coords,
        now=now,
        window_days=days,
    )
    bb = backbone(lks, now=now, window_days=days, min_occasions=3)
    crit = critical_nodes(lks, local_id, now=now, window_days=days)
    lop = lopsided_paths(history)
    deliv = delivery_summary(
        [d for d in dels if (d.get("requested") or 0) >= now - float(days) * 86400.0]
    )
    testers = tester_summary(reps, history, nodes, now=now, days=days, privacy="generalized")
    nxt = next_actions(nodes, history, obs, diag_obs, lks, dels, scope=scope, now=now)

    # Strip any coordinates from confirmed_reach nodes for digest safety
    safe_conf_nodes = [
        {
            "id": n["id"],
            "name": n["name"],
            "distance_km": round(float(n["distance_km"]), 1)
            if finite(n.get("distance_km"))
            else None,
            "bearing": n.get("bearing"),
        }
        for n in (conf.get("confirmed_nodes") or conf.get("nodes") or [])
    ]
    farthest = safe_conf_nodes[0] if safe_conf_nodes else None
    conf_count = conf.get("node_count", len(safe_conf_nodes))

    lines = [
        f"MeshDeck Digest ({int(days)}d window, scope {scope})",
        (
            f"- Confirmed two-way RF reach: {conf_count} node(s)"
            + (
                f", farthest {farthest['name']} ({farthest['id']}) at {farthest['distance_km']} km"
                if farthest and farthest.get("distance_km") is not None
                else ""
            )
        ),
        f"- Backbone links (>=3 occasions): {len(bb)} | Critical bridge nodes: {len(crit)}",
        (
            f"- Tester reports: {len(testers)} unique sender(s) | "
            f"Delivery probes: {deliv['settled']} settled "
            f"({deliv['delivered']} delivered, {deliv['relay_ack']} relay-ack, {deliv['timed_out']} timed-out)"  # noqa: E501
        ),
        f"- Lopsided paths: {len(lop)}",
    ]
    if nxt.get("lines"):
        lines.append("Recommended next actions:")
        for act_line in nxt["lines"][:6]:
            lines.append(f"  * {act_line}")

    return {
        "scope": scope,
        "days": days,
        "generated_at": now,
        "confirmed_count": conf_count,
        "farthest": farthest,
        "backbone_count": len(bb),
        "critical_count": len(crit),
        "tester_count": len(testers),
        "lopsided_count": len(lop),
        "delivery_summary": deliv,
        "next_actions": nxt["lines"],
        "text": "\n".join(lines),
    }


def evaluate_alerts(
    store,
    scope: str,
    snapshot: dict | None = None,
    *,
    now: float | None = None,
    cooldown_seconds: float = ALERT_COOLDOWN_SECONDS,
    notify: bool = True,
    config: dict | None = None,
) -> list[dict]:
    """Evaluate the 4 alert transitions with a 60m cooldown per transition."""
    now = time.time() if now is None else float(now)
    snap = snapshot or {}
    nodes = list(snap.get("nodes") or [])
    if not nodes and hasattr(store, "sync_node_archive"):
        nodes = store.sync_node_archive({"scope": scope, "nodes": []}).get("nodes", [])
    node_map = {n.get("id"): n for n in nodes if isinstance(n, dict) and n.get("id")}
    local_id = snap.get("local_id") or (
        scope.split(":", 1)[1] if isinstance(scope, str) and ":" in scope else "!local"
    )
    local_node = node_map.get(local_id) or next(
        (n for n in nodes if isinstance(n, dict) and n.get("local")), None
    )
    base_coords = _coordinates(local_node.get("position")) if local_node else None
    if not base_coords:
        base_coords = base_coordinates(config)

    history = store.diagnostic_history(scope, now=now, limit=5000)
    obs = store.observation_history(scope, limit=5000)
    diag_obs = store.diagnostic_observations(scope)
    lks = store.link_rows(scope, since=now - 7 * 86400.0)

    fired: list[dict] = []

    def _label(nid: str) -> str:
        n = node_map.get(nid) or {}
        name = n.get("short_name") or n.get("name") or nid
        return f"{name} ({nid})" if name != nid else nid

    def _try_fire(kind: str, subject: str, message: str, state_val: str = "active"):
        prev = store.get_alert_transition(scope, kind, subject)
        if prev and (now - float(prev["last_fired"])) < cooldown_seconds:
            if kind != "new_farthest_round_trip" or prev.get("state_value") == state_val:
                return
        store.record_alert_transition(scope, kind, subject, now=now, state_value=state_val)
        item = {
            "scope": scope,
            "alert_kind": kind,
            "subject_id": subject,
            "fired_at": now,
            "message": message,
        }
        if notify:
            item["notification"] = send_notification(message, config=config)
        fired.append(item)

    # 1. Critical node silent (> 6 hours since last observation)
    crits = critical_nodes(lks, local_id, now=now, window_days=7.0)
    for c in crits:
        nid = c["node"]
        n_rec = node_map.get(nid) or {}
        d_rec = diag_obs.get(nid) or {}
        last_seen = max(
            [float(x) for x in (n_rec.get("last_heard"), d_rec.get("observed_at")) if finite(x)],
            default=None,
        )
        if last_seen is not None and (now - last_seen) > 6 * 3600.0:
            hrs = round((now - last_seen) / 3600.0, 1)
            _try_fire(
                "critical_node_silent",
                nid,
                f"Alert: critical bridge node {_label(nid)} silent for {hrs}h ({c['dependent_count']} dependent node(s))",  # noqa: E501
            )

    # 2. Backbone link unseen 48h
    for lk in link_summary(lks, now=now, window_days=7.0):
        if lk["occasion_count"] >= 3 and (now - float(lk["last_seen"])) > 48 * 3600.0:
            subj = f"{lk['node_a']}<->{lk['node_b']}"
            hrs = round((now - float(lk["last_seen"])) / 3600.0, 1)
            _try_fire(
                "backbone_link_unseen_48h",
                subj,
                f"Alert: backbone link {_label(lk['node_a'])} ↔ {_label(lk['node_b'])} unseen for {hrs}h",  # noqa: E501
            )

    # 3. New farthest round trip
    conf = confirmed_reach(
        nodes,
        history,
        base_coords=base_coords,
        now=now,
        window_days=30.0,
    )
    c_nodes = conf.get("confirmed_nodes") or conf.get("nodes") or []
    if c_nodes and finite(conf.get("max_distance_km")) and float(conf["max_distance_km"]) > 0:
        far = c_nodes[0]
        dist_km = round(float(far["distance_km"]), 2)
        prev = store.get_alert_transition(scope, "new_farthest_round_trip", "station_max")
        prev_km = (
            float(prev["state_value"])
            if (prev and finite(_to_float(prev.get("state_value"))))
            else 0.0
        )
        if dist_km > prev_km + 0.05:
            if not prev or (now - float(prev["last_fired"])) >= cooldown_seconds:
                store.record_alert_transition(
                    scope,
                    "new_farthest_round_trip",
                    "station_max",
                    now=now,
                    state_value=str(dist_km),
                )
                msg = f"Alert: new farthest confirmed two-way RF reach {_label(far['id'])} at {round(dist_km, 1)} km"  # noqa: E501
                item = {
                    "scope": scope,
                    "alert_kind": "new_farthest_round_trip",
                    "subject_id": far["id"],
                    "fired_at": now,
                    "message": msg,
                }
                if notify:
                    item["notification"] = send_notification(msg, config=config)
                fired.append(item)

    # 4. First-time RF node > 15 km
    if base_coords:
        rf_nodes_seen: dict[str, float] = {}
        for row in obs:
            ev = row.get("evidence") or row
            rf = classify_rf_evidence(ev)
            if rf["rf_reception"] and not rf["mqtt_assisted"]:
                nid = row.get("node") or ev.get("sender")
                if isinstance(nid, str) and nid.startswith("!") and nid != local_id:
                    rf_nodes_seen.setdefault(nid, float(row.get("observed") or now))
        for nid, ev in diag_obs.items():
            rf = classify_rf_evidence(ev)
            if rf["rf_reception"] and not rf["mqtt_assisted"] and nid != local_id:
                rf_nodes_seen.setdefault(nid, float(ev.get("observed_at") or now))
        for nid in sorted(rf_nodes_seen):
            if store.get_alert_transition(scope, "first_time_rf_node_over_15km", nid):
                continue
            n_rec = node_map.get(nid) or {}
            c_pos = _coordinates(n_rec.get("position"))
            if not c_pos:
                continue
            d_km = _haversine_km(
                base_coords[0],
                base_coords[1],
                c_pos[0],
                c_pos[1],
            )
            if d_km > 15.0:
                _try_fire(
                    "first_time_rf_node_over_15km",
                    nid,
                    f"Alert: first-time pure-RF node >15 km heard: {_label(nid)} at {round(d_km, 1)} km",  # noqa: E501
                    state_val=f"{round(d_km, 1)}",
                )

    return fired


def _to_float(val) -> float | None:
    try:
        v = float(val)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


class DigestStore:
    def get_alert_transition(self, scope: str, alert_kind: str, subject_id: str) -> dict | None:
        with self.lock:
            row = self.db.execute(
                "SELECT * FROM alert_transitions WHERE scope=? AND alert_kind=? AND subject_id=?",
                (scope, alert_kind, subject_id),
            ).fetchone()
            return dict(row) if row else None

    def record_alert_transition(
        self,
        scope: str,
        alert_kind: str,
        subject_id: str,
        *,
        now: float | None = None,
        state_value: str | None = None,
    ) -> None:
        ts = time.time() if now is None else float(now)
        with self.lock, self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO alert_transitions VALUES (?,?,?,?,?)",
                (scope, alert_kind, subject_id, ts, state_value),
            )

    def alert_transitions(self, scope: str) -> list[dict]:
        with self.lock:
            rows = self.db.execute(
                "SELECT * FROM alert_transitions WHERE scope=? ORDER BY last_fired DESC",
                (scope,),
            ).fetchall()
            return [dict(r) for r in rows]
