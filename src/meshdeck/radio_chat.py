"""Opt-in authenticated chat. Only the radio daemon may use the serial session."""

from __future__ import annotations

import hmac
import logging
import os
import queue
import re
import secrets
import socket
import sqlite3
import threading
import time
from contextlib import closing

from meshdeck.diagnostics import finite
from meshdeck.model import MeshError
from meshdeck.radio_agent import LIMIT, address, check_peer, read_frame, write_frame
from meshdeck.radio_contact import OPS, ContactError, ContactState
from meshdeck.shell_transport import reserved
from meshdeck.station_config import load_station_config
from meshdeck.sweeps import CHANNEL_HOLD, TX_HOLD
from meshdeck.telemetry_collection import latest_power

log = logging.getLogger(__name__)


def config():
    settings = load_station_config()
    cfg = settings.get("radio_chat", {})
    if not isinstance(cfg, dict) or cfg.get("enabled") is not True:
        return None
    ids = (settings.get("station", {}).get("local_node_id"), cfg.get("peer"), cfg.get("solar"))
    if (
        any(
            not isinstance(i, str)
            or not re.fullmatch("![0-9a-f]{8}", i)
            or int(i[1:], 16) in (0, 0xFFFFFFFF)
            for i in ids
        )
        or len(set(ids)) != 3
        or type(cfg.get("agent_uid")) is not int
        or cfg["agent_uid"] <= 0
        or cfg["agent_uid"] == os.getuid()
        or not isinstance(cfg.get("sha256"), str)
        or not re.fullmatch("[0-9a-f]{64}", cfg["sha256"])
    ):
        raise ValueError("Invalid chat policy")
    return {**cfg, "local": ids[0]}


def start_chat(daemon):
    try:
        cfg = config()
        if cfg:
            chat = RadioChat(daemon, cfg)
            chat.start()
            return chat
    except (OSError, ValueError, MeshError, AttributeError, RuntimeError) as exc:
        log.warning("Chat startup refused (%s)", type(exc).__name__)
    return None


class RadioChat:
    def __init__(self, daemon, cfg):
        self.daemon = daemon
        self.cfg = cfg
        self.contact = ContactState(daemon.store.root, cfg)
        self.inbox = queue.Queue(maxsize=4)
        self.stop = threading.Event()
        self.worker = threading.Thread(target=self.serve, name="radio-chat", daemon=True)
        self.last_poll = None
        self.pending = None
        self.outcome = "waiting"
        self.accepted = self.submitted = self.rejected = 0

    def start(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            self.sock.bind(address(os.getuid()))
            self.sock.listen(4)
            self.sock.settimeout(1)
            self.worker.start()
        except (OSError, RuntimeError):
            self.sock.close()
            raise

    def close(self):
        self.stop.set()
        self.sock.close()
        self.worker.join(timeout=3)

    def health(self):
        age = round(time.monotonic() - self.last_poll) if self.last_poll is not None else None
        return {
            "enabled": True,
            "listening": self.worker.is_alive(),
            "contact_admin": self.contact.enabled,
            "paused": self.contact.paused,
            "poll_age_seconds": age,
            "busy": bool(self.pending),
            "queued": self.inbox.qsize(),
            "accepted": self.accepted,
            "submitted": self.submitted,
            "held": self.rejected,
            "last": self.outcome,
        }

    def offer(self, event, local):
        epoch = self.contact.epoch
        if self.contact.paused:
            return
        if event.get("sender") != self.cfg["peer"] or event.get("target") != self.cfg["local"]:
            return
        proof = event.get("chat_proof")
        stamp = event.get("time")
        text = event.get("text")
        pid = event.get("packet_id")
        if (
            local != self.cfg["local"]
            or not isinstance(proof, str)
            or not proof.isascii()
            or not hmac.compare_digest(proof, self.contact.pin)
            or type(stamp) is not int
            or not -5 <= time.time() - stamp <= 120
            or type(pid) is not int
            or not 0 < pid <= 0xFFFFFFFF
            or not isinstance(text, str)
            or not text.strip()
            or len(text.encode()) > 233
            or reserved(event)
            or any(ord(c) < 32 and c not in "\t\r\n" for c in text)
        ):
            self.rejected += 1
            self.outcome = "unverified or stale"
            return
        try:
            self.inbox.put_nowait((pid, stamp, text.strip(), epoch))
        except queue.Full:
            self.rejected += 1
            self.outcome = "busy"

    def discard_waiting(self):
        while True:
            try:
                self.inbox.get_nowait()
            except queue.Empty:
                return
            self.inbox.task_done()

    def serve(self):
        while not self.stop.is_set():
            try:
                conn, _ = self.sock.accept()
            except TimeoutError:
                continue
            except OSError:
                if not self.stop.is_set():
                    log.warning("Chat listener closed")
                return
            with conn:
                try:
                    conn.settimeout(2)
                    check_peer(conn, self.cfg["agent_uid"])
                    req = read_frame(conn)
                    if req.get("op") in {"pause", "resume", "add-contact"}:
                        from meshdeck.operator_radio import check_operator

                        check_operator(conn, self.cfg["agent_uid"])
                    try:
                        result = self.dispatch(req)
                    except ContactError as exc:
                        result = {"error": str(exc)}
                    except (
                        MeshError,
                        OSError,
                        sqlite3.Error,
                        ValueError,
                        TypeError,
                        KeyError,
                        RuntimeError,
                        AttributeError,
                    ) as exc:
                        self.outcome = "held"
                        self.rejected += 1
                        log.warning("Chat operation held (%s)", type(exc).__name__)
                        result = {"error": "held"}
                    write_frame(conn, result)
                except (OSError, ValueError, RecursionError) as exc:
                    log.warning("Chat peer rejected (%s)", type(exc).__name__)

    def check_policy(self):
        if self.stop.is_set() or config() != self.cfg:
            raise ValueError("Station policy changed")

    def station(self, tx=False):
        self.check_policy()
        s = self.daemon.session
        snap = s.snapshot or {}
        if (
            not s.connected
            or snap.get("local_id") != self.cfg["local"]
            or time.time() - snap.get("snapshot_at", 0) > 90
        ):
            raise ValueError("Station unavailable or policy changed")
        if tx:
            metrics = next(
                (n.get("metrics") or {} for n in snap.get("nodes", []) if n.get("local")), {}
            )
            if any(
                finite(metrics.get(k)) and metrics[k] >= limit
                for k, limit in (("channelUtilization", CHANNEL_HOLD), ("airUtilTx", TX_HOLD))
            ):
                raise ValueError("Airtime hold")
            if self.daemon.sweeps.command("status")["state"] == "running":
                raise ValueError("Sweep active")
        return s

    def context(self):
        s = self.station()
        store = self.daemon.store
        now = time.time()
        solar = self.cfg["solar"]
        health = self.daemon._health()
        result = {
            k: health[k]
            for k in (
                "connected",
                "observations",
                "last_observation_seconds_ago",
                "responder_enabled",
                "responder_worker",
                "last_test_outcome",
                "last_test_seconds_ago",
            )
        }
        samples = store.observation_history(s.scope, solar, limit=100)
        if samples:
            result["solar_last_observation_seconds_ago"] = round(now - samples[0]["observed"])
        power = latest_power(store, s.scope, solar, now)
        if power:
            result["solar_cached_power"] = {
                "age_seconds": round(now - power["effective_time"]),
                **{
                    k: power["metrics"][k]
                    for k in ("batteryLevel", "voltage")
                    if finite(power["metrics"].get(k))
                },
            }
        for row in store.diagnostic_history(s.scope, limit=100):
            if row["destination"] == solar:
                result["solar_last_trace"] = {
                    "age_seconds": round(now - row["requested"]),
                    "state": row["state"],
                    "rf_verified": row["rf_verified"],
                    "seconds": round(row["elapsed"], 2) if finite(row["elapsed"]) else None,
                    **{
                        side: {k: row[side][k] for k in ("intermediates", "snr_db")}
                        for side in ("forward", "back")
                        if row.get(side)
                    },
                }
                break
        return result

    def reserve(self, item, interval):
        # One durable claim before each model turn or RF attempt. No messages in this file.
        path = self.daemon.store.root / "radio-chat.sqlite3"
        if path.is_symlink():
            raise ValueError("Invalid ledger")
        now = time.time()
        with closing(sqlite3.connect(path, timeout=2)) as db, db:
            path.chmod(0o600)
            db.execute("CREATE TABLE IF NOT EXISTS claims (item TEXT PRIMARY KEY, stamp REAL)")
            db.execute("BEGIN IMMEDIATE")
            if item.startswith("rx:"):
                db.execute("INSERT INTO claims VALUES(?,?)", (item, now))
            elif not db.execute(
                "INSERT INTO claims VALUES (?,?) ON CONFLICT(item) DO UPDATE "
                "SET stamp=excluded.stamp WHERE stamp<=?",
                (item, now, now - interval),
            ).rowcount:
                raise ValueError("Cooldown")

    def send(self, text, reply_id):
        if (
            not isinstance(text, str)
            or not text.strip()
            or len(text.encode()) > LIMIT
            or not text.isprintable()
            or reserved({"text": text})
        ):
            raise ValueError("Invalid text")
        s = self.station(tx=True)
        identity = s.call("shell_identity", node=self.cfg["peer"])
        if (
            identity.get("node") != self.cfg["peer"]
            or identity.get("reply_policy_safe") is not True
            or not hmac.compare_digest(identity["sha256"], self.contact.pin)
        ):
            raise ValueError("Peer pin unavailable")
        self.reserve("dm", 5)
        if s is not self.station(tx=True):
            raise ValueError("Station changed")
        result = s.call(
            "shell_send",
            text=text,
            to=self.cfg["peer"],
            key=identity["candidate_key"],
            reply_id=reply_id,
        )
        if not result.get("packet_id"):
            raise ValueError("Unconfirmed submission")
        self.submitted += 1
        self.outcome = "submitted"
        return result

    def trace(self):
        s = self.station(tx=True)
        self.reserve("trace", 60)
        result = s.call(
            "traceroute",
            to=self.cfg["solar"],
            channel=0,
            hops=3,
            trace_timeout=45,
            label="Operator Solar check",
        )
        return {"packet_id": result["packet_id"], "status": "submitted, check status for result"}

    def dispatch(self, req):
        op = req.get("op")
        now = time.time()
        if self.pending and now > self.pending[2]:
            self.pending = None
            self.outcome = "expired"
        if op in OPS:
            return self.contact.command(self, req)
        if op == "status":
            return {**self.context(), "chat_paused": self.contact.paused}
        if self.contact.paused:
            if op == "pull":
                self.last_poll = time.monotonic()
                return {}
            raise ContactError("Radio chat is paused.")
        if op == "send":
            return self.send(req["text"], 0)
        if op == "trace":
            return self.trace()
        if op == "reply":
            job = self.pending
            if not job or job[0] != req.get("ticket"):
                raise ValueError("Unknown job")
            self.pending = None
            return self.send(req["text"], job[1])
        if op != "pull":
            raise ValueError("Unknown operation")
        self.last_poll = time.monotonic()
        if self.pending or self.inbox.empty():
            return {}
        pid, stamp, text, epoch = self.inbox.get_nowait()
        self.inbox.task_done()
        if now - stamp > 120 or self.contact.epoch != epoch:
            raise ValueError("Expired message")
        self.station()
        self.reserve(f"rx:{self.contact.pin}:{pid}", 0)
        self.accepted += 1
        if text.lower() == "!solar scan":
            self.trace()
            self.send("Solar trace submitted. Ask me for the result in 45 seconds.", pid)
            return {}
        station = self.context()
        ticket = secrets.token_hex(16)
        self.pending = (ticket, pid, now + 195)
        self.outcome = "processing"
        return {"ticket": ticket, "message": text, "station": station, "epoch": epoch}
