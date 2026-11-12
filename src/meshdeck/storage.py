"""Local-only profiles and per-radio conversation history."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from pathlib import Path

from platformdirs import user_data_path

from meshdeck.delivery import SCHEMA as DELIVERY_SCHEMA
from meshdeck.delivery import DeliveryStore
from meshdeck.diagnostics import SCHEMA, DiagnosticsStore
from meshdeck.digest import SCHEMA as DIGEST_SCHEMA
from meshdeck.digest import DigestStore
from meshdeck.links import SCHEMA as LINKS_SCHEMA
from meshdeck.links import LinkStore
from meshdeck.model import BROADCAST, ConnectionSpec, MeshError
from meshdeck.monitoring_storage import SCHEMA as MONITOR_SCHEMA
from meshdeck.monitoring_storage import MonitoringStore
from meshdeck.observations import SCHEMA as OBSERVATION_SCHEMA
from meshdeck.observations import ObservationStore
from meshdeck.planning import SCHEMA as PLANNING_SCHEMA
from meshdeck.planning import PlanningStore
from meshdeck.survey import SCHEMA as SURVEY_SCHEMA
from meshdeck.survey import SurveyStore
from meshdeck.telemetry_collection import SCHEMA as COLLECTION_SCHEMA
from meshdeck.telemetry_collection import CollectionStore


def data_dir(path: Path | None = None) -> Path:
    path = path or user_data_path("meshdeck", appauthor=False)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.is_symlink():
        raise MeshError("The MeshDeck data directory must not be a symlink.")
    return path


def private_create(path: Path, content: str) -> None:
    """Never overwrite an existing export, or follow a symlink."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        stream.write(content)


class Store(
    DiagnosticsStore,
    ObservationStore,
    MonitoringStore,
    CollectionStore,
    LinkStore,
    DeliveryStore,
    SurveyStore,
    DigestStore,
    PlanningStore,
):
    def __init__(self, root: Path | None = None):
        self.root = data_dir(root)
        path = self.root / "history.sqlite3"
        if path.is_symlink():
            raise MeshError("The history database must not be a symlink.")
        fd = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
        os.close(fd)
        path.chmod(0o600)
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS messages (
                scope TEXT NOT NULL, packet_id INTEGER NOT NULL, sender TEXT NOT NULL,
                target TEXT NOT NULL, channel INTEGER NOT NULL, text TEXT NOT NULL,
                direction TEXT NOT NULL, status TEXT NOT NULL, time REAL NOT NULL,
                reply_id INTEGER,
                PRIMARY KEY(scope, packet_id, sender)
            );
            CREATE INDEX IF NOT EXISTS messages_time ON messages(scope, time);
            CREATE TABLE IF NOT EXISTS receipts (
                scope TEXT NOT NULL, packet_id INTEGER NOT NULL, status TEXT NOT NULL,
                PRIMARY KEY(scope, packet_id)
            );
            CREATE TABLE IF NOT EXISTS profiles (name TEXT PRIMARY KEY, spec TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS message_metadata (
                scope TEXT NOT NULL, packet_id INTEGER NOT NULL, sender TEXT NOT NULL,
                pki_encrypted INTEGER, snr REAL, rssi REAL,
                PRIMARY KEY(scope, packet_id, sender)
            );
        """)

        self.db.executescript(SCHEMA)
        self.db.executescript(OBSERVATION_SCHEMA)
        from meshdeck.sweeps import SCHEMA as SWEEP_SCHEMA

        self.db.executescript(SWEEP_SCHEMA)
        self.db.executescript(MONITOR_SCHEMA)
        self.db.executescript(COLLECTION_SCHEMA)
        self.db.executescript(LINKS_SCHEMA)
        self.db.executescript(DELIVERY_SCHEMA)
        self.db.executescript(SURVEY_SCHEMA)
        self.db.executescript(DIGEST_SCHEMA)
        self.db.executescript(PLANNING_SCHEMA)
        cols = {r[1] for r in self.db.execute("PRAGMA table_info(tester_reports)").fetchall()}
        if "roundtrip_outcome" not in cols:
            self.db.execute("ALTER TABLE tester_reports ADD COLUMN roundtrip_outcome TEXT")
        oq_cols = {r[1] for r in self.db.execute("PRAGMA table_info(outbound_queue)").fetchall()}
        if "wait_reason" not in oq_cols:
            self.db.execute(
                "ALTER TABLE outbound_queue ADD COLUMN wait_reason TEXT DEFAULT 'waiting: not heard yet'"  # noqa: E501
            )
        self.db.execute(
            "INSERT OR IGNORE INTO station_receipts "
            "SELECT scope,ident,scope,NULL,observed FROM network_observations"
        )
        self.db.commit()

    def record(self, scope: str, event: dict) -> None:
        with self.lock, self.db:
            if event.get("kind") == "mqtt_envelope":
                self.record_mqtt_envelope(scope, event)
                return
            self.record_diagnostic(scope, event)
            self.record_observation(scope, event)
            self.station_receipt(scope, event)
            if event.get("kind") == "ack":
                self.record_delivery_ack(scope, event)
            if event["kind"] == "ack":
                status = (
                    "acknowledged"
                    if event.get("error", "NONE") == "NONE"
                    else f"failed: {event['error']}"
                )
                self.db.execute(
                    "INSERT OR REPLACE INTO receipts VALUES (?, ?, ?)",
                    (scope, event["request_id"], status),
                )
                self.db.execute(
                    "UPDATE messages SET status=? WHERE scope=? AND packet_id=? "
                    "AND direction='out'",
                    (status, scope, event["request_id"]),
                )
            elif event["kind"] == "message":
                status = event["status"]
                if event["direction"] == "out":
                    ack = self.db.execute(
                        "SELECT status FROM receipts WHERE scope=? AND packet_id=?",
                        (scope, event["packet_id"]),
                    ).fetchone()
                    if ack:
                        status = ack["status"]
                self.db.execute(
                    "INSERT OR IGNORE INTO messages "
                    "(scope,packet_id,sender,target,channel,text,direction,status,time,reply_id) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        scope,
                        event["packet_id"],
                        event["sender"],
                        event["target"],
                        event["channel"],
                        event["text"],
                        event["direction"],
                        status,
                        event["time"],
                        event.get("reply_id"),
                    ),
                )
                self.db.execute(
                    "INSERT OR IGNORE INTO message_metadata VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        scope,
                        event["packet_id"],
                        event["sender"],
                        event.get("pki_encrypted"),
                        event.get("snr"),
                        event.get("rssi"),
                    ),
                )

    def history(
        self, scope: str, *, channel: int | None = None, peer: str | None = None, limit: int = 200
    ) -> list[dict]:
        sql = (
            "SELECT m.*, meta.pki_encrypted, meta.snr, meta.rssi FROM messages m "
            "LEFT JOIN message_metadata meta ON m.scope=meta.scope "
            "AND m.packet_id=meta.packet_id AND m.sender=meta.sender WHERE m.scope=?"
        )
        args: list = [scope]
        if peer:
            sql += " AND m.target != ? AND (m.sender=? OR m.target=?)"
            args.extend([BROADCAST, peer, peer])
        elif channel is not None:
            sql += " AND m.channel=? AND m.target=?"
            args.extend([channel, BROADCAST])
        sql += " ORDER BY m.time DESC, m.rowid DESC LIMIT ?"
        args.append(max(1, min(limit, 10000)))
        with self.lock:
            self.expire_unconfirmed(scope)
            return [dict(r) for r in reversed(self.db.execute(sql, args).fetchall())]

    def expire_unconfirmed(self, scope: str):
        with self.lock, self.db:
            self.db.execute(
                "UPDATE messages SET status='unconfirmed' WHERE scope=? "
                "AND direction='out' AND status='queued' AND time<?",
                (scope, time.time() - 60),
            )

    def message_status(self, scope: str, packet_id: int) -> str | None:
        with self.lock:
            row = self.db.execute(
                "SELECT status FROM messages WHERE scope=? AND packet_id=? AND direction='out'",
                (scope, packet_id),
            ).fetchone()
            return row[0] if row else None

    def unconfirmed(self, scope: str, packet_id: int) -> None:
        with self.lock, self.db:
            self.db.execute(
                "UPDATE messages SET status='unconfirmed' WHERE scope=? "
                "AND packet_id=? AND status='queued'",
                (scope, packet_id),
            )

    def profiles(self) -> dict[str, dict]:
        with self.lock:
            return {
                r["name"]: json.loads(r["spec"])
                for r in self.db.execute("SELECT * FROM profiles ORDER BY name")
            }

    def save_profile(self, name: str, spec: ConnectionSpec) -> None:
        if not name.strip() or len(name) > 64:
            raise MeshError("Profile names must contain 1 to 64 characters.")
        with self.lock, self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO profiles VALUES (?, ?)", (name, json.dumps(spec.as_dict()))
            )

    def close(self):
        with self.lock:
            self.db.close()
