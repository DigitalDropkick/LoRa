"""Explicit, durable, sequential sweeps owned by the existing radio daemon.

No startup/resume transmissions without a user action. Interrupted submissions
are never retried. Only this controller may advance a running job.
"""

from __future__ import annotations

import json
import threading
import time
import uuid

from meshdeck.diagnostics import SUCCESS, finite, session_label, timeout_value
from meshdeck.model import MeshError, channel_index, node_id

SCHEMA = """
CREATE TABLE IF NOT EXISTS diagnostic_sweeps (
 ident TEXT PRIMARY KEY, scope TEXT NOT NULL, state TEXT NOT NULL,
 created REAL NOT NULL, updated REAL NOT NULL, data TEXT NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS one_active_sweep ON diagnostic_sweeps(scope)
 WHERE state IN ('running', 'paused');
"""
MIN_INTERVAL = 60  # App pacing policy, not a firmware/regulatory limit.
CHANNEL_HOLD = 25
TX_HOLD = 5


def load_sweep(store, scope):
    with store.lock:
        row = store.db.execute(
            "SELECT data FROM diagnostic_sweeps WHERE scope=? ORDER BY created DESC LIMIT 1",
            (scope,),
        ).fetchone()
    if not row:
        return {"state": "idle", "targets": [], "completed": 0, "remaining": 0, "skipped": 0}
    job = json.loads(row[0])
    targets = job["targets"]
    job.update(
        completed=sum(t["state"] == "done" for t in targets),
        remaining=sum(t["state"] in {"queued", "waiting"} for t in targets),
        skipped=sum(t["state"] == "skipped" for t in targets),
        total=len(targets),
    )
    job["current"] = next((t["node"] for t in targets if t["state"] == "waiting"), None)
    return job


def lora_heard_nodes_30d(
    raw_observations: list[dict] | None,
    diag_observations: dict | None,
    history: list[dict] | None = None,
    *,
    now: float | None = None,
    window_days: float = 30.0,
) -> set[str]:
    """Return node IDs with non-MQTT LoRa reception evidence within window_days."""
    from meshdeck.diagnostics import classify_rf_evidence

    now = time.time() if now is None else float(now)
    cutoff = now - float(window_days) * 86400.0
    heard: set[str] = set()
    for r in raw_observations or []:
        obs_t = r.get("observed")
        nid = r.get("node")
        if (
            isinstance(nid, str)
            and nid.startswith("!")
            and finite(obs_t)
            and float(obs_t) >= cutoff
        ):
            rf = classify_rf_evidence(r.get("evidence") or {})
            if rf["rf_reception"] and not rf["mqtt_assisted"]:
                heard.add(nid)
    for nid, ev in (diag_observations or {}).items():
        obs_t = (ev.get("observed_at") or ev.get("time") or 0) if isinstance(ev, dict) else 0
        if (
            isinstance(nid, str)
            and nid.startswith("!")
            and finite(obs_t)
            and float(obs_t) >= cutoff
        ):
            rf = classify_rf_evidence(ev)
            if rf["rf_reception"] and not rf["mqtt_assisted"]:
                heard.add(nid)
    for h in history or []:
        dest = h.get("destination")
        req_t = h.get("response_time") or h.get("requested") or 0
        if (
            isinstance(dest, str)
            and dest.startswith("!")
            and h.get("state") in SUCCESS
            and finite(req_t)
            and float(req_t) >= cutoff
            and h.get("transport") != "MQTT-assisted"
        ):
            heard.add(dest)
    return heard


def preview_targets(
    snapshot,
    observations,
    options,
    now,
    *,
    history=None,
    raw_observations=None,
    previous_job=None,
):
    from meshdeck.reach import frontier_list
    from meshdeck.trace_sweep import sort_nodes_closest_out

    label = session_label(options.get("label", "Sweep (closest-out)"))
    interval = options.get("interval", MIN_INTERVAL)
    if not finite(interval) or not 1 <= interval <= 86400:
        raise MeshError("Sweep interval must be 1–86400 seconds (minimum effective interval 60s).")
    escalate = bool(options.get("escalate"))
    default_hops = 5 if escalate else 3
    hops = options.get("hops")
    if hops is None:
        hops = default_hops
    channel = options.get("channel", 0)
    if type(hops) is not int or not 0 <= hops <= 7:
        raise MeshError("Hop limit must be 0–7.")
    channel = channel_index(channel)
    limit = options.get("limit", 250)
    if limit is None:
        limit = 250
    if type(limit) is not int or not 1 <= limit <= 250:
        raise MeshError("A sweep must contain at most 250 targets.")
    age = options.get("max_age_minutes")
    if age is not None and (not finite(age) or age <= 0):
        raise MeshError("Freshness must be positive minutes.")
    requested = options.get("targets")
    if requested is not None:
        if not isinstance(requested, list) or len(requested) > 250:
            raise MeshError("Supply a bounded list of node IDs.")
        requested = {node_id(n, broadcast=False) for n in requested}
    frontier_n = options.get("frontier")
    if escalate:
        prev_targets = (previous_job or {}).get("targets", [])
        non_resp_ids = [
            t["node"] for t in prev_targets if t.get("result") not in SUCCESS and t.get("node")
        ]
        if not non_resp_ids and history:
            responded_set = {r["destination"] for r in history if r.get("state") in SUCCESS}
            tested_set = [r["destination"] for r in history if r.get("destination")]
            seen_d = set()
            for d in tested_set:
                if d not in responded_set and d not in seen_d:
                    seen_d.add(d)
                    non_resp_ids.append(d)
        node_map = {
            n["id"]: n for n in snapshot.get("nodes", []) if isinstance(n, dict) and n.get("id")
        }
        targets = [node_map.get(nid, {"id": nid, "name": nid}) for nid in non_resp_ids][:limit]
    elif frontier_n is not None:
        if type(frontier_n) is not int or not 1 <= frontier_n <= 250:
            raise MeshError("Frontier count must be 1–250.")
        f_rows = frontier_list(
            snapshot.get("nodes", []),
            history or [],
            raw_observations or [],
            observations or {},
            now=now,
        )
        eligible_frontier = [
            f for f in f_rows if f.get("last_tested") is None or (now - f["last_tested"]) >= 86400
        ][:frontier_n]
        node_map = {
            n["id"]: n for n in snapshot.get("nodes", []) if isinstance(n, dict) and n.get("id")
        }
        targets = [
            node_map.get(f["node"], {"id": f["node"], "name": f["name"]}) for f in eligible_frontier
        ][:limit]
    include_mqtt_only = bool(options.get("include_mqtt_only", False))
    excluded_count = 0
    exclusion_reason = ""
    if escalate or frontier_n is not None:
        pass
    else:
        nodes = sort_nodes_closest_out(snapshot.get("nodes", []), observations)
        lora_30d = lora_heard_nodes_30d(
            raw_observations, observations, history, now=now, window_days=30.0
        )
        has_obs_tables = bool(raw_observations or observations)
        cutoff_30d = float(now) - 30.0 * 86400.0
        candidates = [
            n
            for n in nodes
            if not n.get("ignored")
            and (requested is None or n["id"] in requested)
            and (age is None or 0 <= now - n["_last_heard"] <= age * 60)
        ]
        if include_mqtt_only:
            targets = candidates[:limit]
            exclusion_reason = (
                "Included nodes without 30-day LoRa reception evidence (--include-mqtt-only)."
            )
        else:
            filtered = []
            for n in candidates:
                nid = n["id"]
                if requested is not None and nid in requested:
                    filtered.append(n)
                    continue
                explicit_mqtt = (
                    n.get("via_mqtt") is True
                    or n.get("mqtt_only") is True
                    or str((n.get("reception") or {}).get("transport") or n.get("transport") or "")
                    == "MQTT-assisted"
                )
                if explicit_mqtt:
                    excluded_count += 1
                    continue
                if has_obs_tables:
                    if nid in lora_30d:
                        filtered.append(n)
                    else:
                        excluded_count += 1
                else:
                    if n.get("_last_heard", 0) == 0 or float(n["_last_heard"]) >= cutoff_30d:
                        filtered.append(n)
                    else:
                        excluded_count += 1
            targets = filtered[:limit]
            exclusion_reason = (
                f"Excluded {excluded_count} node(s) with no LoRa reception evidence in the last 30 days (use --include-mqtt-only to include)."  # noqa: E501
                if excluded_count > 0
                else "0 nodes excluded (all candidates have LoRa reception evidence in the last 30 days)."  # noqa: E501
            )
    clean = dict(
        label=label,
        interval=max(MIN_INTERVAL, interval),
        hops=hops,
        channel=channel,
        trace_timeout=timeout_value(options.get("trace_timeout", 120)),
        max_age_minutes=age,
        limit=limit,
        include_mqtt_only=include_mqtt_only,
        excluded_count=excluded_count,
        exclusion_reason=exclusion_reason,
    )
    return clean, [dict(node=n["id"], name=n.get("name", n["id"]), state="queued") for n in targets]


class SweepController:
    def __init__(self, store, session_provider, *, clock=time.time, recover=True):
        self.store, self.session_provider, self.clock = store, session_provider, clock
        self.lock = threading.RLock()
        self.step_lock = threading.Lock()
        self.stop_event = threading.Event()
        self.thread = None
        self.peer_scope = None
        if not recover:
            return
        # Recovery changes only scheduler state, never diagnostic history.
        with store.lock, store.db:
            rows = store.db.execute(
                "SELECT data FROM diagnostic_sweeps WHERE state='running'"
            ).fetchall()
            for row in rows:
                job = json.loads(row[0])
                job.update(state="paused", phase="Daemon restarted; explicit resume required.")
                self._save(job)

    def _save(self, job):
        job["updated"] = self.clock()
        with self.store.lock, self.store.db:
            self.store.db.execute(
                "INSERT INTO diagnostic_sweeps VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(ident) DO UPDATE SET state=excluded.state, updated=excluded.updated, "
                "data=excluded.data",
                (
                    job["ident"],
                    job["scope"],
                    job["state"],
                    job["created"],
                    job["updated"],
                    json.dumps(job),
                ),
            )

    def command(self, action, **options):
        with self.lock:
            session = self.session_provider()
            if not session.scope:
                raise MeshError("No radio scope is available.")
            job = load_sweep(self.store, session.scope)
            if action == "status":
                return job
            if action in {"preview", "start"}:
                clean, targets = preview_targets(
                    session.snapshot,
                    self.store.diagnostic_observations(session.scope),
                    options,
                    self.clock(),
                    history=self.store.diagnostic_history(session.scope, limit=5000),
                    raw_observations=self.store.observation_history(session.scope, limit=5000),
                    previous_job=job,
                )
                if action == "preview":
                    return dict(
                        state="preview",
                        options=clean,
                        targets=targets,
                        total=len(targets),
                        excluded_count=clean.get("excluded_count", 0),
                        exclusion_reason=clean.get("exclusion_reason", ""),
                    )
                if not session.connected:
                    raise MeshError("Connect before starting a sweep.")
                if job["state"] in {"running", "paused"}:
                    raise MeshError(
                        "A sweep already exists. Resume or cancel it before starting another."
                    )
                if not targets:
                    raise MeshError("No eligible targets. Adjust selection or freshness filters.")
                job = dict(
                    ident=uuid.uuid4().hex,
                    scope=session.scope,
                    state="running",
                    created=self.clock(),
                    options=clean,
                    targets=targets,
                    next_at=0,
                    phase="Queued by user; waiting for a safe send slot.",
                )
            elif action in {"pause", "resume", "cancel"}:
                if job["state"] not in {"running", "paused"}:
                    raise MeshError(
                        "No active sweep. Finished jobs cannot be restarted or replayed."
                    )
                if options.get("ident") and options["ident"] != job["ident"]:
                    raise MeshError("Sweep identity changed; refresh before controlling it.")
                if action == "resume" and not session.connected:
                    raise MeshError("Connect before resuming a sweep.")
                job["state"] = {"pause": "paused", "resume": "running", "cancel": "cancelled"}[
                    action
                ]
                job["phase"] = "User " + action + "; an in-flight exchange may still finish."
                if action == "cancel":
                    for target in job["targets"]:
                        if target["state"] == "queued":
                            target.update(state="skipped", result="cancelled before submission")
            else:
                raise MeshError("Unknown sweep action.")
            self._save(job)
            return load_sweep(self.store, session.scope)

    def start_thread(self):
        self.thread = threading.Thread(target=self._loop, daemon=True, name="meshdeck-sweep")
        self.thread.start()

    def _loop(self):
        while not self.stop_event.wait(1):
            try:
                self.step()
            except Exception:
                # Fail closed; no automatic retry on database/unknown controller errors.
                with self.lock:
                    scope = self.session_provider().scope
                    job = load_sweep(self.store, scope)
                    if job["state"] == "running":
                        job.update(
                            state="paused", phase="Controller error; inspect before resuming."
                        )
                        self._save(job)

    def step(self):
        if not self.step_lock.acquire(blocking=False):
            return
        try:
            self._step()
        finally:
            self.step_lock.release()

    def _step(self):
        with self.lock:
            session = self.session_provider()
            job = load_sweep(self.store, session.scope)
            if job["state"] not in {"running", "paused", "cancelled"}:
                return
            now = self.clock()
            target = next((t for t in job["targets"] if t["state"] == "waiting"), None)
            if target:
                history = self.store.diagnostic_history(session.scope, now=now, limit=5000)
                result = next(
                    (r for r in history if r["ident"] == target.get("request_ident")), None
                )
                if result and result["state"] in SUCCESS | {"failed", "timed-out"}:
                    target.update(state="done", result=result["state"])
                    self._save(job)
                elif now >= target["deadline"]:
                    target.update(state="done", result="unconfirmed")
                    self._save(job)
                else:
                    return
            if job["state"] != "running":
                return
            if not session.connected:
                job.update(state="paused", phase="Radio disconnected; explicit resume required.")
                self._save(job)
                return
            if now < job["next_at"]:
                return
            local = next((n for n in session.snapshot.get("nodes", []) if n.get("local")), {})
            metrics = local.get("metrics") or {}
            if any(
                finite(metrics.get(k)) and metrics[k] >= bound
                for k, bound in (("channelUtilization", CHANNEL_HOLD), ("airUtilTx", TX_HOLD))
            ):
                job.update(phase="Airtime hold: channel ≥25% or TX ≥5% in cached telemetry.")
                self._save(job)
                return
            # Check the shared cooldown before claiming a target. No automatic resend.
            with self.store.lock:
                sent = self.store.db.execute(
                    "SELECT max(sent) FROM diagnostic_cooldowns WHERE scope IN (?,?)",
                    (session.scope, self.peer_scope),
                ).fetchone()
            if sent[0] is not None and now < sent[0] + MIN_INTERVAL:
                return
            target = next((t for t in job["targets"] if t["state"] == "queued"), None)
            if not target:
                job.update(
                    state="completed", phase="Completed; late responses still update history."
                )
                self._save(job)
                return
            target.update(
                state="waiting", submitted=now, deadline=now + job["options"]["trace_timeout"]
            )
            job.update(
                next_at=now + job["options"]["interval"],
                phase="Submitting RF request; awaiting response (ACK is not completion).",
            )
            self._save(job)  # Claim durably BEFORE calling the radio.
            ident, destination = job["ident"], target["node"]
            args = {k: job["options"][k] for k in ("channel", "hops", "trace_timeout", "label")}
        try:
            result = session.call("traceroute", to=destination, **args)
            request_ident = result.get("diagnostic_id")
            failed = not request_ident
        except Exception:
            request_ident, failed = None, True
        with self.lock:
            job = load_sweep(self.store, session.scope)
            if job.get("ident") != ident:
                return
            target = next(t for t in job["targets"] if t["node"] == destination)
            target["request_ident"] = request_ident
            if failed:
                target.update(state="done", result="unconfirmed")
                if job["state"] == "running":
                    job["state"] = "paused"
                job["phase"] = (
                    "Submission unconfirmed. Target will not be retried; inspect history."
                )
            elif job["state"] == "running":
                job["phase"] = "Awaiting response; no other sweep request will overlap."
            self._save(job)

    def close(self):
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=12)
        with self.lock:
            scope = self.session_provider().scope
            job = load_sweep(self.store, scope)
            if job["state"] == "running":
                job.update(state="paused", phase="Daemon stopped; explicit resume required.")
                self._save(job)
