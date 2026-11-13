"""Step 6: Measured DM round-trip delivery probes to enrolled nodes."""

from __future__ import annotations

import datetime
import json
import sqlite3
import time
import uuid
from statistics import median

from meshdeck.diagnostics import DEFAULT_TIMEOUT, finite
from meshdeck.links import direct_neighbors_7d, resolve_relay
from meshdeck.model import MeshError, node_id

SCHEMA = """
CREATE TABLE IF NOT EXISTS probe_targets (
    scope TEXT NOT NULL,
    node TEXT NOT NULL,
    enrolled_at REAL NOT NULL,
    label TEXT NOT NULL,
    PRIMARY KEY(scope, node)
);

CREATE TABLE IF NOT EXISTS delivery_tests (
    ident TEXT NOT NULL,
    scope TEXT NOT NULL,
    target TEXT NOT NULL,
    label TEXT NOT NULL,
    requested REAL NOT NULL,
    deadline REAL NOT NULL,
    packet_id INTEGER,
    hop_limit INTEGER NOT NULL,
    state TEXT NOT NULL,
    ack_time REAL,
    rtt_seconds REAL,
    ack_sender TEXT,
    ack_hop_start INTEGER,
    ack_hop_limit INTEGER,
    ack_snr REAL,
    ack_rssi REAL,
    relay_evidence TEXT NOT NULL,
    error TEXT,
    PRIMARY KEY(scope, ident)
);
CREATE INDEX IF NOT EXISTS delivery_tests_time ON delivery_tests(scope, requested);
CREATE INDEX IF NOT EXISTS delivery_tests_packet ON delivery_tests(scope, packet_id);

CREATE TABLE IF NOT EXISTS outbound_queue (
    ident TEXT NOT NULL,
    scope TEXT NOT NULL,
    target TEXT NOT NULL,
    text TEXT NOT NULL,
    channel INTEGER NOT NULL,
    rf_only INTEGER NOT NULL,
    created REAL NOT NULL,
    expires REAL NOT NULL,
    state TEXT NOT NULL,
    attempts INTEGER NOT NULL,
    last_attempt REAL,
    last_packet_id INTEGER,
    last_probe_ident TEXT,
    delivered_at REAL,
    error TEXT,
    wait_reason TEXT DEFAULT 'waiting: not heard yet',
    PRIMARY KEY(scope, ident)
);
CREATE INDEX IF NOT EXISTS outbound_queue_state ON outbound_queue(scope, state, target);

CREATE TABLE IF NOT EXISTS local_utilization_samples (
    scope TEXT NOT NULL,
    observed REAL NOT NULL,
    channel_utilization REAL,
    air_util_tx REAL,
    PRIMARY KEY(scope, observed)
);
CREATE INDEX IF NOT EXISTS local_util_time ON local_utilization_samples(scope, observed);

CREATE TABLE IF NOT EXISTS auto_transmitter_log (
    scope TEXT NOT NULL,
    kind TEXT NOT NULL,
    target TEXT NOT NULL,
    sent_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS auto_tx_log_time ON auto_transmitter_log(scope, kind, sent_at);
"""

MAX_QUEUE_TOTAL = 20
MAX_QUEUE_PER_TARGET = 3
MAX_QUEUE_ATTEMPTS = 3
MIN_ATTEMPT_INTERVAL = 600.0
DEFAULT_EXPIRES_HOURS = 24.0
MAX_EXPIRES_HOURS = 72.0


def classify_probe_ack(target: str, ack_event: dict) -> tuple[str, str | None]:
    """Classify a routing ACK by who sent it.
    Only an ACK with error=='NONE' whose sender == target counts as 'delivered'.
    An ACK from any other node (or local station / None) is 'relay-ack'.
    """
    err = ack_event.get("error", "NONE")
    if err and err != "NONE":
        return "failed", str(err)
    sender = ack_event.get("sender")
    if sender == target:
        return "delivered", None
    return "relay-ack", None


def delivery_summary(rows: list[dict], *, now: float | None = None) -> dict:
    """Summarize delivered fraction (with settled denominator), median RTT, by hop count and hour of day."""  # noqa: E501
    now = time.time() if now is None else now
    settled = [
        r
        for r in (rows or [])
        if r.get("state") in {"delivered", "relay-ack", "failed", "timed-out"}
    ]
    pending = [r for r in (rows or []) if r.get("state") in {"submitted", "reserved"}]
    delivered = [r for r in settled if r.get("state") == "delivered"]
    relay_acks = [r for r in settled if r.get("state") == "relay-ack"]
    failed = [r for r in settled if r.get("state") == "failed"]
    timed_out = [r for r in settled if r.get("state") == "timed-out"]
    rtts = [r["rtt_seconds"] for r in delivered if finite(r.get("rtt_seconds"))]

    by_hops = {}
    by_hour = {}
    for r in settled:
        h = r.get("hop_limit")
        if type(h) is int:
            hb = by_hops.setdefault(
                str(h), {"settled": 0, "delivered": 0, "relay_ack": 0, "rtts": []}
            )
            hb["settled"] += 1
            if r["state"] == "delivered":
                hb["delivered"] += 1
                if finite(r.get("rtt_seconds")):
                    hb["rtts"].append(r["rtt_seconds"])
            elif r["state"] == "relay-ack":
                hb["relay_ack"] += 1
        req_t = r.get("requested")
        if finite(req_t):
            hr = datetime.datetime.fromtimestamp(req_t, datetime.UTC).hour
            hr_b = by_hour.setdefault(f"{hr:02d}:00", {"settled": 0, "delivered": 0})
            hr_b["settled"] += 1
            if r["state"] == "delivered":
                hr_b["delivered"] += 1

    for _k, hb in by_hops.items():
        rs = hb.pop("rtts")
        hb["delivered_fraction"] = (
            round(hb["delivered"] / hb["settled"], 4) if hb["settled"] else None
        )
        hb["median_ack_seconds"] = round(median(rs), 2) if rs else None

    for _k, hrb in by_hour.items():
        hrb["delivered_fraction"] = (
            round(hrb["delivered"] / hrb["settled"], 4) if hrb["settled"] else None
        )

    return {
        "total_tests": len(rows or []),
        "settled": len(settled),
        "pending": len(pending),
        "delivered": len(delivered),
        "relay_ack": len(relay_acks),
        "failed": len(failed),
        "timed_out": len(timed_out),
        "delivered_fraction": round(len(delivered) / len(settled), 4) if settled else None,
        "denominator_note": f"{len(delivered)} delivered / {len(settled)} settled tests (relay-ack and timed-out are not delivered)",  # noqa: E501
        "median_ack_seconds": round(median(rtts), 2) if rtts else None,
        "by_hop_limit": dict(sorted(by_hops.items())),
        "by_hour_utc": dict(sorted(by_hour.items())),
    }


class DeliveryStore:
    """Mixin for Store managing probe_targets and delivery_tests."""

    def enroll_probe_target(
        self, scope: str, node: str, label: str = "", now: float | None = None
    ) -> dict:
        target = node_id(node, broadcast=False)
        now = time.time() if now is None else float(now)
        with self.lock, self.db:
            self.db.execute(
                "INSERT INTO probe_targets VALUES (?,?,?,?) ON CONFLICT(scope,node) "
                "DO UPDATE SET label=excluded.label",
                (scope, target, now, label.strip()[:80]),
            )
        return {"scope": scope, "node": target, "enrolled_at": now, "label": label.strip()[:80]}

    def probe_targets(self, scope: str) -> list[dict]:
        with self.lock:
            if not self.db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='probe_targets'"
            ).fetchone():
                return []
            return [
                dict(r)
                for r in self.db.execute(
                    "SELECT * FROM probe_targets WHERE scope=? ORDER BY node", (scope,)
                ).fetchall()
            ]

    def is_probe_enrolled(self, scope: str, node: str) -> bool:
        target = node_id(node, broadcast=False)
        with self.lock:
            return bool(
                self.db.execute(
                    "SELECT 1 FROM probe_targets WHERE scope=? AND node=?", (scope, target)
                ).fetchone()
            )

    def create_delivery_probe(
        self,
        scope: str,
        target: str,
        *,
        label: str = "",
        hop_limit: int = 3,
        packet_id: int | None = None,
        now: float | None = None,
        timeout: float = DEFAULT_TIMEOUT,
        reserve_cooldown: bool = True,
    ) -> dict:
        target = node_id(target, broadcast=False)
        if not self.is_probe_enrolled(scope, target):
            raise MeshError(
                f"Target {target} is not enrolled in probe_targets. Enroll with --enroll first."
            )
        now = time.time() if now is None else float(now)
        if reserve_cooldown and hasattr(self, "reserve_trace"):
            self.reserve_trace(scope, now=now)
        ident = uuid.uuid4().hex
        deadline = now + float(timeout)
        with self.lock, self.db:
            self.db.execute(
                "INSERT INTO delivery_tests VALUES (?,?,?,?,?,?,?,?,?,NULL,NULL,NULL,NULL,NULL,NULL,NULL,?,NULL)",  # noqa: E501
                (
                    ident,
                    scope,
                    target,
                    label.strip()[:80],
                    now,
                    deadline,
                    packet_id,
                    int(hop_limit),
                    "submitted" if packet_id is not None else "reserved",
                    json.dumps({}),
                ),
            )
        if packet_id is not None:
            self.reconcile_delivery_probes(scope, now=now)
        return self.delivery_tests(scope, ident=ident)[0]

    def bind_delivery_probe_packet(
        self, scope: str, ident: str, packet_id: int, now: float | None = None
    ) -> dict:
        now = time.time() if now is None else float(now)
        with self.lock, self.db:
            self.db.execute(
                "UPDATE delivery_tests SET packet_id=?, state=CASE WHEN state='reserved' THEN 'submitted' ELSE state END "  # noqa: E501
                "WHERE scope=? AND ident=?",
                (int(packet_id), scope, ident),
            )
        # Reconcile immediately in case the ACK event arrived before send() returned!
        self.reconcile_delivery_probes(scope, now=now)
        return self.delivery_tests(scope, ident=ident)[0]

    def record_delivery_ack(self, scope: str, event: dict) -> None:
        if event.get("kind") != "ack" or not event.get("request_id"):
            return
        self.reconcile_delivery_probes(
            scope, now=event.get("observed_at") or time.time(), incoming_ack=event
        )

    def reconcile_delivery_probes(
        self, scope: str, *, now: float | None = None, incoming_ack: dict | None = None
    ) -> None:
        now = time.time() if now is None else float(now)
        with self.lock:
            if not self.db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='delivery_tests'"
            ).fetchone():
                return
            open_rows = [
                dict(r)
                for r in self.db.execute(
                    "SELECT * FROM delivery_tests WHERE scope=? AND state IN ('reserved','submitted','relay-ack')",  # noqa: E501
                    (scope,),
                ).fetchall()
            ]
        if not open_rows:
            return

        recent_obs = (
            self.observation_history(scope, limit=1000)
            if hasattr(self, "observation_history")
            else []
        )
        direct_set = direct_neighbors_7d(recent_obs, now=now)

        for probe in open_rows:
            pid = probe.get("packet_id")
            candidate_acks = []
            if pid is not None:
                with self.lock:
                    ev_rows = self.db.execute(
                        "SELECT event FROM diagnostic_events WHERE scope=? AND request_id=? ORDER BY observed ASC",  # noqa: E501
                        (scope, pid),
                    ).fetchall()
                candidate_acks.extend(json.loads(r[0]) for r in ev_rows)
            if incoming_ack and incoming_ack.get("request_id") == pid and pid is not None:
                candidate_acks.append(incoming_ack)

            best_state = probe["state"]
            best_ack = None
            best_err = probe.get("error")
            for ack_ev in candidate_acks:
                if ack_ev.get("kind") != "ack":
                    continue
                st, err = classify_probe_ack(probe["target"], ack_ev)
                if st == "delivered":
                    best_state, best_ack, best_err = "delivered", ack_ev, None
                    break
                if st == "failed" and best_state != "delivered":
                    best_state, best_ack, best_err = "failed", ack_ev, err
                elif st == "relay-ack" and best_state in {"reserved", "submitted"}:
                    best_state, best_ack, best_err = "relay-ack", ack_ev, None

            with self.lock, self.db:
                if best_ack is not None:
                    ack_t = float(best_ack.get("observed_at") or best_ack.get("time") or now)
                    rtt = max(0.0, ack_t - float(probe["requested"]))
                    relay_res = resolve_relay(best_ack.get("relay_node"), direct_set, direct_set)
                    self.db.execute(
                        "UPDATE delivery_tests SET state=?, ack_time=?, rtt_seconds=?, ack_sender=?, "  # noqa: E501
                        "ack_hop_start=?, ack_hop_limit=?, ack_snr=?, ack_rssi=?, relay_evidence=?, error=? "  # noqa: E501
                        "WHERE scope=? AND ident=?",
                        (
                            best_state,
                            ack_t,
                            round(rtt, 3),
                            best_ack.get("sender"),
                            best_ack.get("hop_start"),
                            best_ack.get("hop_limit"),
                            best_ack.get("snr"),
                            best_ack.get("rssi"),
                            json.dumps(relay_res),
                            best_err,
                            scope,
                            probe["ident"],
                        ),
                    )
                elif now >= float(probe["deadline"]) and probe["state"] in {
                    "reserved",
                    "submitted",
                }:
                    self.db.execute(
                        "UPDATE delivery_tests SET state='timed-out' WHERE scope=? AND ident=?",
                        (scope, probe["ident"]),
                    )
                    best_state = "timed-out"
                if probe.get("label") == "send-when-heard":
                    if best_state == "delivered":
                        ack_ts = (
                            float(best_ack.get("observed_at") or best_ack.get("time") or now)
                            if best_ack
                            else now
                        )  # noqa: E501
                        self.db.execute(
                            "UPDATE outbound_queue SET state='delivered', delivered_at=?, wait_reason='delivered' WHERE scope=? AND last_probe_ident=?",  # noqa: E501
                            (ack_ts, scope, probe["ident"]),
                        )
                        self._refresh_queued_targets(scope)
                    elif best_state in {"relay-ack", "failed", "timed-out"} and (
                        best_state != "relay-ack" or now >= float(probe["deadline"])
                    ):
                        self.db.execute(
                            "UPDATE outbound_queue SET state='expired', error=? WHERE scope=? AND last_probe_ident=? AND state='queued' AND attempts>=?",  # noqa: E501
                            (best_err or best_state, scope, probe["ident"], MAX_QUEUE_ATTEMPTS),
                        )
                        self._refresh_queued_targets(scope)

    def record_local_utilization(
        self,
        scope: str,
        channel_utilization: float | None,
        air_util_tx: float | None,
        *,
        observed: float | None = None,
    ) -> None:
        if not (finite(channel_utilization) or finite(air_util_tx)):
            return
        ts = time.time() if not finite(observed) else float(observed)
        with self.lock, self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO local_utilization_samples VALUES (?,?,?,?)",
                (
                    scope,
                    ts,
                    float(channel_utilization) if finite(channel_utilization) else None,
                    float(air_util_tx) if finite(air_util_tx) else None,
                ),
            )

    def local_utilization_history(
        self, scope: str, *, since: float = 0.0, limit: int = 20000
    ) -> list[dict]:
        with self.lock:
            rows = [
                dict(r)
                for r in self.db.execute(
                    "SELECT * FROM local_utilization_samples WHERE scope=? AND observed>=? ORDER BY observed DESC LIMIT ?",  # noqa: E501
                    (scope, float(since), max(1, min(int(limit), 50000))),
                ).fetchall()
            ]
            local_id = scope.split(":", 1)[1] if isinstance(scope, str) and ":" in scope else None
            if local_id:
                obs_rows = self.db.execute(
                    "SELECT observed, measurements FROM network_observations WHERE scope=? AND node=? AND kind='telemetry' AND observed>=? ORDER BY observed DESC LIMIT ?",  # noqa: E501
                    (scope, local_id, float(since), max(1, min(int(limit), 20000))),
                ).fetchall()
                seen_ts = {r["observed"] for r in rows}
                for orow in obs_rows:
                    if orow["observed"] in seen_ts:
                        continue
                    meas = json.loads(orow["measurements"] or "{}")
                    dm = (
                        meas.get("deviceMetrics")
                        if isinstance(meas.get("deviceMetrics"), dict)
                        else {}
                    )
                    cu = dm.get("channelUtilization")
                    au = dm.get("airUtilTx")
                    if finite(cu) or finite(au):
                        rows.append(
                            {
                                "scope": scope,
                                "observed": orow["observed"],
                                "channel_utilization": float(cu) if finite(cu) else None,
                                "air_util_tx": float(au) if finite(au) else None,
                            }
                        )
        return rows

    def hours_report(
        self,
        scope: str,
        *,
        days: float = 7.0,
        now: float | None = None,
        tz: datetime.tzinfo | None = None,
    ) -> dict:
        now = time.time() if now is None else float(now)
        since = now - float(days) * 86400.0
        dels = self.delivery_tests(scope, limit=5000)
        utils = self.local_utilization_history(scope, since=since)
        rep = hourly_history(dels, utils, now=now, days=days, tz=tz)
        rep["scope"] = scope
        return rep

    def record_auto_transmitter_send(
        self, scope: str, kind: str, target: str, *, now: float | None = None
    ) -> None:
        ts = time.time() if now is None else float(now)
        with self.lock, self.db:
            self.db.execute(
                "INSERT INTO auto_transmitter_log VALUES (?,?,?,?)",
                (scope, str(kind), str(target), ts),
            )

    def auto_transmitter_count_24h(self, scope: str, kind: str, *, now: float | None = None) -> int:
        ts = time.time() if now is None else float(now)
        with self.lock:
            return int(
                self.db.execute(
                    "SELECT count(*) FROM auto_transmitter_log WHERE scope=? AND kind=? AND sent_at>=?",  # noqa: E501
                    (scope, str(kind), ts - 86400.0),
                ).fetchone()[0]
            )

    def _refresh_queued_targets(self, scope: str) -> set[str]:
        cache = getattr(self, "_queued_targets_by_scope", None)
        if cache is None:
            cache = {}
            self._queued_targets_by_scope = cache
        with self.lock:
            rows = self.db.execute(
                "SELECT DISTINCT target FROM outbound_queue WHERE scope=? AND state='queued'",
                (scope,),
            ).fetchall()
        targets = {r[0] for r in rows if isinstance(r[0], str)}
        cache[scope] = targets
        return targets

    def has_queued_target(self, scope: str, sender: str) -> bool:
        """D2: Fast in-memory check so packets from nodes with nothing queued cost no thread and no DB query."""  # noqa: E501
        if not isinstance(sender, str) or not sender.startswith("!"):
            return False
        cache = getattr(self, "_queued_targets_by_scope", None)
        if cache is None or scope not in cache:
            targets = self._refresh_queued_targets(scope)
        else:
            targets = cache[scope]
        return sender in targets

    def expire_outbound_queue(self, scope: str, *, now: float | None = None) -> int:
        if now is None:
            now = time.time()
        else:
            now = float(now)
        try:
            with self.lock, self.db:
                cur = self.db.execute(
                    "UPDATE outbound_queue SET state='expired' WHERE scope=? AND state='queued' AND expires<=?",  # noqa: E501
                    (scope, now),
                )
                changed = cur.rowcount
        except sqlite3.OperationalError:
            return 0
        if changed:
            self._refresh_queued_targets(scope)
        return changed

    def enqueue_when_heard(
        self,
        scope: str,
        target: str,
        text: str,
        *,
        channel: int = 0,
        expires_hours: float = DEFAULT_EXPIRES_HOURS,
        rf_only: bool = True,
        now: float | None = None,
    ) -> dict:
        target = node_id(target, broadcast=False)
        if not isinstance(text, str) or not text.strip():
            raise MeshError("Message text must not be empty.")
        enc = text.encode("utf-8")
        if len(enc) > 200:
            raise MeshError("Queued message must be 200 UTF-8 bytes or fewer.")
        if not finite(expires_hours) or not (0.0 < float(expires_hours) <= MAX_EXPIRES_HOURS):
            raise MeshError(f"--expires must be between 0 and {int(MAX_EXPIRES_HOURS)} hours.")
        now = time.time() if now is None else float(now)
        self.expire_outbound_queue(scope, now=now)
        with self.lock, self.db:
            total_q = self.db.execute(
                "SELECT count(*) FROM outbound_queue WHERE scope=? AND state='queued'",
                (scope,),
            ).fetchone()[0]
            if total_q >= MAX_QUEUE_TOTAL:
                raise MeshError(f"Outbound queue is full (max {MAX_QUEUE_TOTAL} queued messages).")
            target_q = self.db.execute(
                "SELECT count(*) FROM outbound_queue WHERE scope=? AND target=? AND state='queued'",
                (scope, target),
            ).fetchone()[0]
            if target_q >= MAX_QUEUE_PER_TARGET:
                raise MeshError(
                    f"Target {target} already has {MAX_QUEUE_PER_TARGET} queued messages."
                )
            ident = uuid.uuid4().hex[:12]
            expires = now + float(expires_hours) * 3600.0
            self.db.execute(
                "INSERT INTO outbound_queue "
                "(ident,scope,target,text,channel,rf_only,created,expires,state,attempts,"
                "last_attempt,last_packet_id,last_probe_ident,delivered_at,error,wait_reason) "
                "VALUES (?,?,?,?,?,?,?,?,?,0,NULL,NULL,NULL,NULL,NULL,'waiting: not heard yet')",
                (
                    ident,
                    scope,
                    target,
                    text,
                    int(channel),
                    1 if rf_only else 0,
                    now,
                    expires,
                    "queued",
                ),
            )
        self._refresh_queued_targets(scope)
        return self.queue_items(scope, ident=ident, now=now)[0]

    def cancel_queue_item(self, scope: str, ident: str, *, now: float | None = None) -> dict:
        with self.lock, self.db:
            row = self.db.execute(
                "SELECT * FROM outbound_queue WHERE scope=? AND ident=?", (scope, ident)
            ).fetchone()
            if not row:
                raise MeshError(f"No queued item with ID {ident}.")
            if row["state"] == "queued":
                self.db.execute(
                    "UPDATE outbound_queue SET state='cancelled' WHERE scope=? AND ident=?",
                    (scope, ident),
                )
        self._refresh_queued_targets(scope)
        return self.queue_items(scope, ident=ident, now=now)[0]

    def queue_items(
        self,
        scope: str,
        *,
        ident: str | None = None,
        state: str | None = None,
        include_text: bool = False,
        now: float | None = None,
    ) -> list[dict]:
        if now is not None:
            self.expire_outbound_queue(scope, now=now)
        with self.lock:
            rows = self.db.execute(
                "SELECT * FROM outbound_queue WHERE scope=? AND (? IS NULL OR ident=?) "
                "AND (? IS NULL OR state=?) ORDER BY created ASC",
                (scope, ident, ident, state, state),
            ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            raw_txt = d.pop("text", "")
            d["rf_only"] = bool(d.get("rf_only"))
            d["byte_length"] = len(raw_txt.encode("utf-8"))
            if d.get("state") == "queued" and not d.get("wait_reason"):
                d["wait_reason"] = "waiting: not heard yet"
            if include_text:
                d["text"] = raw_txt
            out.append(d)
        return out

    def queue_summary(self, scope: str, *, now: float | None = None) -> dict:
        self.expire_outbound_queue(scope, now=now)
        items = self.queue_items(scope, include_text=False, now=now)
        counts = {"queued": 0, "delivered": 0, "expired": 0, "cancelled": 0}
        by_target: dict[str, int] = {}
        waiting_reasons: dict[str, int] = {
            "waiting: not heard yet": 0,
            "waiting: sweep running": 0,
            "waiting: channel busy": 0,
        }
        for it in items:
            st = it["state"]
            counts[st] = counts.get(st, 0) + 1
            if st == "queued":
                by_target[it["target"]] = by_target.get(it["target"], 0) + 1
                wr = it.get("wait_reason") or "waiting: not heard yet"
                waiting_reasons[wr] = waiting_reasons.get(wr, 0) + 1
        return {
            "scope": scope,
            "queued": counts.get("queued", 0),
            "delivered": counts.get("delivered", 0),
            "expired": counts.get("expired", 0),
            "cancelled": counts.get("cancelled", 0),
            "by_target": by_target,
            "waiting_reasons": waiting_reasons,
            "items": items[:50],
        }

    def record_queue_hold_reason(self, scope: str, sender: str, reason: str) -> None:
        """D3: Record explicit hold reason on queued items for sender."""
        with self.lock, self.db:
            self.db.execute(
                "UPDATE outbound_queue SET wait_reason=? WHERE scope=? AND target=? AND state='queued'",  # noqa: E501
                (str(reason), scope, sender),
            )

    def claim_due_queue_item(
        self,
        scope: str,
        sender: str,
        *,
        is_lora_rf: bool,
        now: float | None = None,
        hop_limit: int = 3,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> dict | None:
        """D2: Atomically claim one due queued item before sending so concurrent packets never double-send."""  # noqa: E501
        now = time.time() if now is None else float(now)
        with self.lock, self.db:
            row = self.db.execute(
                "SELECT * FROM outbound_queue WHERE scope=? AND target=? AND state='queued' "
                "AND expires>? AND attempts<? AND (rf_only=0 OR ?=1) "
                "AND (last_attempt IS NULL OR (?-last_attempt)>=?) "
                "ORDER BY created ASC LIMIT 1",
                (
                    scope,
                    sender,
                    now,
                    MAX_QUEUE_ATTEMPTS,
                    1 if is_lora_rf else 0,
                    now,
                    MIN_ATTEMPT_INTERVAL,
                ),
            ).fetchone()
            if not row:
                return None
            ident = row["ident"]
            prev_attempts = int(row["attempts"])
            new_attempts = prev_attempts + 1
            probe_ident = f"swh-{ident}-{new_attempts}"
            cur = self.db.execute(
                "UPDATE outbound_queue SET attempts=?, last_attempt=?, last_probe_ident=?, "
                "wait_reason='sending' WHERE scope=? AND ident=? AND state='queued' AND attempts=?",
                (new_attempts, now, probe_ident, scope, ident, prev_attempts),
            )
            if cur.rowcount != 1:
                return None
            deadline = now + float(timeout)
            self.db.execute(
                "INSERT OR REPLACE INTO delivery_tests VALUES (?,?,?,?,?,?,?,?,?,NULL,NULL,NULL,NULL,NULL,NULL,NULL,?,NULL)",  # noqa: E501
                (
                    probe_ident,
                    scope,
                    sender,
                    "send-when-heard",
                    now,
                    deadline,
                    None,
                    int(hop_limit),
                    "reserved",
                    json.dumps({}),
                ),
            )
            claimed = dict(row)
            claimed["attempts"] = new_attempts
            claimed["last_attempt"] = now
            claimed["last_probe_ident"] = probe_ident
            claimed["wait_reason"] = "sending"
            return claimed

    def bind_claimed_queue_packet(
        self,
        scope: str,
        ident: str,
        probe_ident: str,
        packet_id: int | None,
        *,
        now: float | None = None,
    ) -> None:
        now = time.time() if now is None else float(now)
        with self.lock, self.db:
            self.db.execute(
                "UPDATE outbound_queue SET last_packet_id=? WHERE scope=? AND ident=?",
                (int(packet_id) if isinstance(packet_id, int) else None, scope, ident),
            )
            if isinstance(packet_id, int):
                self.db.execute(
                    "UPDATE delivery_tests SET packet_id=?, state='submitted' WHERE scope=? AND ident=?",  # noqa: E501
                    (int(packet_id), scope, probe_ident),
                )
        if isinstance(packet_id, int):
            self.reconcile_delivery_probes(scope, now=now)

    def record_claimed_queue_failure(
        self,
        scope: str,
        ident: str,
        probe_ident: str,
        error: str,
        *,
        now: float | None = None,
    ) -> None:
        """D2: Record send failure against the claimed attempt without un-claiming."""
        now = time.time() if now is None else float(now)
        with self.lock, self.db:
            self.db.execute(
                "UPDATE delivery_tests SET state='failed', error=? WHERE scope=? AND ident=?",
                (str(error)[:120], scope, probe_ident),
            )
            self.db.execute(
                "UPDATE outbound_queue SET error=?, "
                "state=CASE WHEN attempts>=? THEN 'expired' ELSE state END, "
                "wait_reason=CASE WHEN attempts>=? THEN 'failed' ELSE 'waiting: not heard yet' END "
                "WHERE scope=? AND ident=?",
                (str(error)[:120], MAX_QUEUE_ATTEMPTS, MAX_QUEUE_ATTEMPTS, scope, ident),
            )
        self._refresh_queued_targets(scope)

    def due_queue_items_for_sender(
        self,
        scope: str,
        sender: str,
        *,
        is_lora_rf: bool,
        now: float | None = None,
    ) -> list[dict]:
        now = time.time() if now is None else float(now)
        items = self.queue_items(scope, state="queued", include_text=True)
        due = []
        for it in items:
            if it["target"] != sender:
                continue
            if it["rf_only"] and not is_lora_rf:
                continue
            if it["attempts"] >= MAX_QUEUE_ATTEMPTS:
                continue
            last_att = it.get("last_attempt")
            if finite(last_att) and (now - float(last_att)) < MIN_ATTEMPT_INTERVAL:
                continue
            due.append(it)
        return due

    def record_queue_attempt(
        self,
        scope: str,
        ident: str,
        packet_id: int | None,
        *,
        hop_limit: int = 3,
        now: float | None = None,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> dict:
        now = time.time() if now is None else float(now)
        with self.lock, self.db:
            row = self.db.execute(
                "SELECT * FROM outbound_queue WHERE scope=? AND ident=?", (scope, ident)
            ).fetchone()
            if not row:
                raise MeshError(f"Queue item {ident} not found.")
            target = row["target"]
            probe_ident = f"swh-{ident}-{int(row['attempts']) + 1}"
            deadline = now + float(timeout)
            self.db.execute(
                "INSERT OR REPLACE INTO delivery_tests VALUES (?,?,?,?,?,?,?,?,?,NULL,NULL,NULL,NULL,NULL,NULL,NULL,?,NULL)",  # noqa: E501
                (
                    probe_ident,
                    scope,
                    target,
                    "send-when-heard",
                    now,
                    deadline,
                    int(packet_id) if isinstance(packet_id, int) else None,
                    int(hop_limit),
                    "submitted" if isinstance(packet_id, int) else "reserved",
                    json.dumps({}),
                ),
            )
            new_attempts = int(row["attempts"]) + 1
            self.db.execute(
                "UPDATE outbound_queue SET attempts=?, last_attempt=?, last_packet_id=?, last_probe_ident=? WHERE scope=? AND ident=?",  # noqa: E501
                (
                    new_attempts,
                    now,
                    int(packet_id) if isinstance(packet_id, int) else None,
                    probe_ident,
                    scope,
                    ident,
                ),
            )
        if isinstance(packet_id, int):
            self.reconcile_delivery_probes(scope, now=now)
        return self.queue_items(scope, ident=ident, now=now)[0]

    def delivery_tests(
        self, scope: str, *, ident: str | None = None, limit: int = 500
    ) -> list[dict]:
        with self.lock:
            if not self.db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='delivery_tests'"
            ).fetchone():
                return []
            rows = self.db.execute(
                "SELECT * FROM delivery_tests WHERE scope=? AND (? IS NULL OR ident=?) ORDER BY requested DESC LIMIT ?",  # noqa: E501
                (scope, ident, ident, max(1, min(int(limit), 5000))),
            ).fetchall()
        return [dict(r, relay_evidence=json.loads(r["relay_evidence"] or "{}")) for r in rows]


def hourly_history(
    delivery_rows: list[dict],
    util_rows: list[dict],
    *,
    now: float | None = None,
    days: float = 7.0,
    tz: datetime.tzinfo | None = None,
) -> dict:
    """C2: Build 24-hour local-time strip of channelUtilization, airUtilTx, and delivery probes (<5 settled = insufficient)."""  # noqa: E501
    now = time.time() if now is None else float(now)
    cutoff = now - float(days) * 86400.0
    local_tz = tz or datetime.datetime.now().astimezone().tzinfo or datetime.UTC

    ch_by_hr: dict[int, list[float]] = {h: [] for h in range(24)}
    tx_by_hr: dict[int, list[float]] = {h: [] for h in range(24)}
    settled_by_hr: dict[int, int] = {h: 0 for h in range(24)}
    deliv_by_hr: dict[int, int] = {h: 0 for h in range(24)}

    for u in util_rows or []:
        obs = u.get("observed")
        if not finite(obs) or float(obs) < cutoff:
            continue
        hr = datetime.datetime.fromtimestamp(float(obs), tz=local_tz).hour
        cu = u.get("channel_utilization")
        au = u.get("air_util_tx")
        if finite(cu):
            ch_by_hr[hr].append(float(cu))
        if finite(au):
            tx_by_hr[hr].append(float(au))

    for r in delivery_rows or []:
        req_t = r.get("requested")
        st = r.get("state")
        if not finite(req_t) or float(req_t) < cutoff:
            continue
        if st not in {"delivered", "relay-ack", "failed", "timed-out"}:
            continue
        hr = datetime.datetime.fromtimestamp(float(req_t), tz=local_tz).hour
        settled_by_hr[hr] += 1
        if st == "delivered":
            deliv_by_hr[hr] += 1

    def _stats(vals: list[float]) -> dict:
        if not vals:
            return {"min": None, "median": None, "max": None, "samples": 0}
        return {
            "min": round(min(vals), 2),
            "median": round(median(vals), 2),
            "max": round(max(vals), 2),
            "samples": len(vals),
        }

    hours = []
    for h in range(24):
        s_cnt = settled_by_hr[h]
        d_cnt = deliv_by_hr[h]
        sufficient = s_cnt >= 5
        hours.append(
            {
                "hour": h,
                "label": f"{h:02d}:00",
                "channel_utilization": _stats(ch_by_hr[h]),
                "air_util_tx": _stats(tx_by_hr[h]),
                "settled_tests": s_cnt,
                "delivered_tests": d_cnt,
                "status": "measured" if sufficient else "insufficient",
                "delivered_fraction": round(d_cnt / s_cnt, 4) if sufficient else None,
            }
        )

    return {
        "days": days,
        "generated_at": now,
        "timezone": str(local_tz),
        "min_settled_for_rate": 5,
        "hours": hours,
    }
