"""Owner-enabled, stale-only device telemetry collection through the existing daemon.

One request per invocation, durable reservations, no serial/Bluetooth ownership,
no admin/configuration writes and no traceroutes. Default is disabled.
"""

from __future__ import annotations

import sqlite3
import time
import uuid
from contextlib import closing
from pathlib import Path

from meshdeck.diagnostics import finite
from meshdeck.model import MeshError, node_id
from meshdeck.power import device_samples
from meshdeck.sweeps import CHANNEL_HOLD, TX_HOLD

MIN_INTERVAL = 1800
SEND_GAP = 120
RESPONSE_WAIT = 30
MAX_BACKOFF = 6 * 3600
SCHEMA = """
CREATE TABLE IF NOT EXISTS telemetry_collection (
 scope TEXT NOT NULL, node TEXT NOT NULL, enabled INTEGER NOT NULL,
 interval_seconds INTEGER NOT NULL, configured REAL NOT NULL, initial_due REAL NOT NULL,
 PRIMARY KEY(scope,node));
CREATE TABLE IF NOT EXISTS telemetry_collection_requests (
 ident TEXT PRIMARY KEY, scope TEXT NOT NULL, node TEXT NOT NULL, source TEXT NOT NULL,
 requested REAL NOT NULL, deadline REAL NOT NULL, packet_id INTEGER,
 state TEXT NOT NULL, response_ident TEXT, response_time REAL, error TEXT);
CREATE INDEX IF NOT EXISTS telemetry_collection_time
 ON telemetry_collection_requests(scope,requested);
CREATE TABLE IF NOT EXISTS telemetry_collection_status (
 scope TEXT PRIMARY KEY, checked REAL NOT NULL, state TEXT NOT NULL, detail TEXT NOT NULL);
"""
SUCCESS = {"responded", "late-response"}


def usable_power(sample):
    metrics = sample["metrics"]
    return (finite(metrics.get("voltage")) and 0 < metrics["voltage"] < 100) or (
        finite(metrics.get("batteryLevel")) and 0 <= metrics["batteryLevel"] <= 101
    )


def latest_power(store, scope, node, now):
    samples = device_samples(store.telemetry_history(scope, node=node, limit=1000))
    return next(
        (
            s
            for s in reversed(samples)
            if not s["clock_uncertain"] and s["observed"] <= now and usable_power(s)
        ),
        None,
    )


class CollectionStore:
    def configure_collection(self, scope, node, interval_minutes=60, enabled=True, now=None):
        node = node_id(node, broadcast=False)
        if not finite(interval_minutes) or not MIN_INTERVAL / 60 <= interval_minutes <= 1440:
            raise MeshError("Collection interval must be 30–1440 minutes.")
        if type(enabled) is not bool:
            raise MeshError("Collection enabled must be true or false.")
        now = time.time() if now is None else now
        interval = int(interval_minutes * 60)
        # Changing policy cannot reset a previous attempt's cooldown or cause an immediate send.
        with self.lock, self.db:
            self.db.execute(
                "INSERT INTO telemetry_collection VALUES (?,?,?,?,?,?) "
                "ON CONFLICT(scope,node) DO UPDATE SET enabled=excluded.enabled,"
                "interval_seconds=excluded.interval_seconds,configured=excluded.configured,"
                "initial_due=max(telemetry_collection.initial_due,excluded.initial_due)",
                (scope, node, int(enabled), interval, now, now + interval),
            )
        return dict(
            node=node,
            enabled=enabled,
            interval_minutes=interval_minutes,
            first_eligible=now + interval,
        )

    def collection_requests(self, scope, limit=100):
        with self.lock:
            return [
                dict(r)
                for r in self.db.execute(
                    "SELECT * FROM telemetry_collection_requests WHERE scope=? "
                    "ORDER BY requested DESC LIMIT ?",
                    (scope, max(1, min(limit, 5000))),
                )
            ]

    def collection_status(self, scope, now=None):
        now = time.time() if now is None else now
        with self.lock:
            # The read-only web view can inspect a pre-collection database without migrating it.
            if not self.db.execute(
                "SELECT 1 FROM sqlite_master WHERE name='telemetry_collection'"
            ).fetchone():
                return dict(targets=[], requests=[], collector=None)
            targets = [
                dict(r)
                for r in self.db.execute(
                    "SELECT * FROM telemetry_collection WHERE scope=? ORDER BY node", (scope,)
                )
            ]
            status = self.db.execute(
                "SELECT * FROM telemetry_collection_status WHERE scope=?", (scope,)
            ).fetchone()
        requests = self.collection_requests(scope, 5000)
        for target in targets:
            latest = latest_power(self, scope, target["node"], now)
            stamp = latest["effective_time"] if latest else None
            history = [r for r in requests if r["node"] == target["node"]]
            failures = 0
            for row in history:
                if row["state"] in SUCCESS or (stamp is not None and row["requested"] < stamp):
                    break
                failures += 1
            base = target["interval_seconds"]
            interval = max(base, min(MAX_BACKOFF, base * 2 ** min(failures, 4)))
            due = max(
                target["initial_due"],
                (stamp + target["interval_seconds"]) if stamp is not None else 0,
                (history[0]["requested"] + interval) if history else 0,
            )
            target.update(
                last_power=stamp,
                next_eligible=due,
                failures=failures,
                backoff_seconds=interval,
                last_request=history[0] if history else None,
                due=now >= due,
            )
        return dict(
            targets=targets,
            requests=requests[:100],
            collector=dict(status) if status else None,
            radio_requests_per_run=1,
            minimum_spacing_seconds=SEND_GAP,
        )

    def collection_note(self, scope, state, detail, now):
        with self.lock, self.db:
            self.db.execute(
                "INSERT INTO telemetry_collection_status VALUES (?,?,?,?) "
                "ON CONFLICT(scope) DO UPDATE SET checked=excluded.checked,"
                "state=excluded.state,detail=excluded.detail",
                (scope, now, state, detail),
            )

    def reconcile_collection(self, scope, now=None):
        now = time.time() if now is None else now
        requests = self.collection_requests(scope, 1000)
        for request in requests:
            if request["state"] in SUCCESS:
                continue
            candidates = []
            if request["packet_id"] is not None and now - request["requested"] <= 86400:
                rows = self.telemetry_history(
                    scope, since=request["requested"], node=request["node"], limit=1000
                )
                for row in rows:
                    evidence = row["evidence"]
                    if (
                        evidence.get("request_id") != request["packet_id"]
                        or evidence.get("sender") != request["node"]
                        or evidence.get("target") != request["source"]
                        or not row["measurements"].get("deviceMetrics")
                        or row["observed"] > now
                    ):
                        continue
                    # Packet-ID reuse may be ambiguous; never assign one reply to two requests.
                    matching = [
                        r
                        for r in requests
                        if r["packet_id"] == request["packet_id"]
                        and r["node"] == request["node"]
                        and r["source"] == request["source"]
                        and r["requested"] <= row["observed"] <= r["requested"] + 86400
                    ]
                    if len(matching) == 1:
                        candidates.append(row)
            with self.lock, self.db:
                if candidates:
                    response = min(candidates, key=lambda r: r["observed"])
                    state = (
                        "late-response"
                        if response["observed"] > request["deadline"]
                        else "responded"
                    )
                    self.db.execute(
                        "UPDATE telemetry_collection_requests SET state=?,response_ident=?,"
                        "response_time=? WHERE ident=?",
                        (state, response["ident"], response["observed"], request["ident"]),
                    )
                elif now >= request["deadline"]:
                    self.db.execute(
                        "UPDATE telemetry_collection_requests SET state='unconfirmed' "
                        "WHERE ident=? AND state IN ('reserved','submitted')",
                        (request["ident"],),
                    )


def collection_hold(store, scope, snapshot, now):
    if snapshot.get("scope") != scope or not snapshot.get("connected"):
        return "Radio disconnected or observer scope differs; no request sent."
    local = snapshot.get("local_id")
    if not local:
        return "Local radio identity is unavailable."
    sample = latest_power(store, scope, local, now)
    if not sample or not 0 <= now - sample["effective_time"] <= 300:
        return "Fresh local telemetry is unavailable; airtime cannot be checked."
    metrics = sample["metrics"]
    for key, limit in (("channelUtilization", CHANNEL_HOLD), ("airUtilTx", TX_HOLD)):
        if not finite(metrics.get(key)) or metrics[key] < 0 or metrics[key] >= limit:
            return "Airtime unavailable or busy (channel ≥25% / TX ≥5%); deferred."
    with store.lock:
        if store.db.execute(
            "SELECT 1 FROM diagnostic_sweeps WHERE scope=? "
            "AND state IN ('running','paused') LIMIT 1",
            (scope,),
        ).fetchone():
            return "Owner sweep is active or paused; collection deferred."
        if store.db.execute(
            "SELECT 1 FROM diagnostic_requests WHERE scope=? AND deadline>? LIMIT 1", (scope, now)
        ).fetchone():
            return "A traceroute deadline is pending; collection deferred."
        recent = store.db.execute(
            "SELECT sent FROM diagnostic_cooldowns WHERE scope=?", (scope,)
        ).fetchone()
        if recent and now - recent[0] < SEND_GAP:
            return "Recent radio diagnostic activity; collection deferred."
        if store.db.execute(
            "SELECT 1 FROM messages WHERE scope=? AND direction='out' AND time>? LIMIT 1",
            (scope, now - SEND_GAP),
        ).fetchone():
            return "Recent outgoing message; collection deferred."
        recent = store.db.execute(
            "SELECT max(requested) FROM telemetry_collection_requests WHERE scope=?", (scope,)
        ).fetchone()[0]
        if recent is not None and now - recent < SEND_GAP:
            return "Collection spacing guard; no overlapping request."
    return None


def shell_busy(socket_path):
    """Inspect only execution state, never shell arguments, output or credentials."""
    ledger = Path(socket_path).parent / "shell-bridge" / "requests.sqlite3"
    if not ledger.exists():
        return False
    try:
        with closing(
            sqlite3.connect(ledger.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.2)
        ) as db:
            return bool(
                db.execute(
                    "SELECT 1 FROM requests WHERE state IN ('accepted','running') LIMIT 1"
                ).fetchone()
            )
    except sqlite3.Error:
        return True  # Unknown execution state defers background collection.


def collect_once(
    store,
    scope,
    socket_path,
    *,
    allow_transmit=False,
    client_factory=None,
    clock=time.time,
    wait=time.sleep,
):
    """Local timer entry: reserve before send, never retry an ambiguous invocation."""
    now = clock()
    store.reconcile_collection(scope, now)
    status = store.collection_status(scope, now)
    policies = store.monitoring_policies(scope)
    due = [
        t
        for t in status["targets"]
        if t["enabled"]
        and t["due"]
        and policies.get(t["node"], {}).get("enabled")
        and policies[t["node"]].get("maintenance_until", 0) <= now
    ]
    if not due:
        store.collection_note(
            scope, "waiting", "Fresh data, cooldown, maintenance or no enabled target.", now
        )
        return dict(state="waiting", transmissions=0)
    if not allow_transmit:
        return dict(state="preview", due=[t["node"] for t in due], transmissions=0)
    if client_factory is None:
        from meshdeck.connection import SocketClient
        from meshdeck.model import ConnectionSpec

        def client_factory():
            return SocketClient(
                ConnectionSpec("socket", str(socket_path), timeout=10), on_event=lambda event: None
            )

    client = None
    ident = None
    try:
        client = client_factory()
        # Initial snapshot has shell queue metadata but is not persisted or printed.
        initial = client.ready()
        snapshot = client.call("observatory_snapshot")
        now = clock()
        if (initial.get("shell_status") or {}).get("queue_size", 0) or shell_busy(socket_path):
            store.collection_note(scope, "held", "Shell queue active; collection deferred.", now)
            return dict(state="held", transmissions=0)
        with store.lock:
            store.db.execute("BEGIN IMMEDIATE")
            try:
                reason = collection_hold(store, scope, snapshot, now)
                fresh_status = store.collection_status(scope, now)
                policies = store.monitoring_policies(scope)
                # Recheck durable state under the SQLite write lock across processes.
                candidates = [
                    t
                    for t in fresh_status["targets"]
                    if t["enabled"]
                    and t["due"]
                    and policies.get(t["node"], {}).get("enabled")
                    and policies[t["node"]].get("maintenance_until", 0) <= now
                    and t["node"] != snapshot.get("local_id")
                ]
                if reason or not candidates:
                    store.db.rollback()
                    store.collection_note(scope, "held", reason or "No due remote target.", now)
                    return dict(state="held", transmissions=0)
                target = min(candidates, key=lambda t: (t["next_eligible"], t["node"]))
                ident = uuid.uuid4().hex
                store.db.execute(
                    "INSERT INTO telemetry_collection_requests "
                    "VALUES (?,?,?,?,?,?,NULL,?,NULL,NULL,NULL)",
                    (
                        ident,
                        scope,
                        target["node"],
                        snapshot["local_id"],
                        now,
                        now + RESPONSE_WAIT,
                        "reserved",
                    ),
                )
                # Share spacing with manual traceroutes and owner sweeps.
                store.db.execute(
                    "INSERT INTO diagnostic_cooldowns VALUES (?,?) ON CONFLICT(scope) "
                    "DO UPDATE SET sent=excluded.sent",
                    (scope, now),
                )
                store.db.commit()
            except Exception:
                store.db.rollback()
                raise
        store.collection_note(
            scope, "requesting", "Requesting device telemetry from one enrolled node.", now
        )
        try:
            result = client.call(
                "telemetry", to=target["node"], metric="device_metrics", channel=0, hops=3
            )
            packet_id = result.get("packet_id")
            if type(packet_id) is not int or not 0 < packet_id < 2**32:
                raise MeshError("Submission identity unavailable.")
            with store.lock, store.db:
                store.db.execute(
                    "UPDATE telemetry_collection_requests SET packet_id=?,state='submitted' "
                    "WHERE ident=?",
                    (packet_id, ident),
                )
        except Exception:
            with store.lock, store.db:
                store.db.execute(
                    "UPDATE telemetry_collection_requests SET state='unconfirmed',error=? "
                    "WHERE ident=?",
                    ("Submission outcome unknown; no immediate retry.", ident),
                )
            store.collection_note(
                scope, "unconfirmed", "Submission outcome unknown; backoff applies.", clock()
            )
            return dict(state="unconfirmed", request=ident, transmissions="unknown")
        # Reconcile from daemon-owned persistence, not ACKs or cached node metrics.
        deadline = now + RESPONSE_WAIT
        while clock() < deadline:
            store.reconcile_collection(scope, clock())
            row = next(r for r in store.collection_requests(scope) if r["ident"] == ident)
            if row["state"] in SUCCESS:
                break
            wait(min(1, max(0, deadline - clock())))
        store.reconcile_collection(scope, clock())
        row = next(r for r in store.collection_requests(scope) if r["ident"] == ident)
        store.collection_note(
            scope,
            row["state"],
            "One device telemetry request; next collection remains rate-limited.",
            clock(),
        )
        return dict(state=row["state"], request=ident, node=target["node"], transmissions=1)
    except (OSError, MeshError):
        if ident:
            store.collection_note(
                scope,
                "unconfirmed",
                "Collection interrupted; reservation and backoff retained.",
                clock(),
            )
            return dict(state="unconfirmed", request=ident, transmissions="unknown")
        store.collection_note(
            scope, "held", "Daemon unavailable; no collection attempt reserved.", clock()
        )
        return dict(state="held", transmissions=0)
    finally:
        if client:
            client.close()
