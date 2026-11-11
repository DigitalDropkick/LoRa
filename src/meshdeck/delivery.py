"""Step 6: Measured DM round-trip delivery probes to enrolled nodes."""

from __future__ import annotations

import datetime
import json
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
"""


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
