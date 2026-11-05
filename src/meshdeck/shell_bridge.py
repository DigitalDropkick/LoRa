"""Fail-closed, firmware-authenticated command routing; no radio handles or AI calls.

Packet IDs suppress repeated delivery, not cryptographic replay of unseen ciphertext.
The ledger intentionally never evicts identities: exhaustion disables new requests.
"""

from __future__ import annotations

import argparse
import base64
import fcntl
import hashlib
import hmac
import json
import math
import os
import queue
import re
import secrets
import shlex
import sqlite3
import threading
import time
from collections import OrderedDict
from pathlib import Path

DEFAULTS = {
    "enabled": False,
    "node_id": "!bd63d91c",
    "local_id": "!cba00f77",
    "public_key": "",
    "timeout": 15,
    "capture_limit": 1024,
    "queue_limit": 4,
    "rate_seconds": 5,
    "packet_interval": 8,
    "cache_seconds": 300,
    "cache_bytes": 16384,
    "max_requests": 8192,
    "max_age_seconds": 120,
}
NODE = re.compile(r"![0-9a-f]{8}\Z")
REQUEST = re.compile(r"[0-9a-f]{8}\Z")


def config_path(config_dir=None):
    return Path(config_dir or Path.home() / ".config/meshdeck") / "shell-bridge.json"


def key_bytes(value):
    if not isinstance(value, str):
        raise ValueError("Public key must be base64 text")
    try:
        raw = base64.b64decode(value, validate=True)
    except (ValueError, TypeError) as exc:
        raise ValueError("Invalid base64 public key") from exc
    if len(raw) != 32 or not any(raw):
        raise ValueError("Public key must contain 32 nonzero-key bytes")
    return raw


def fingerprint(value):
    return hashlib.sha256(key_bytes(value)).hexdigest()


def load_config(path):
    cfg = dict(DEFAULTS)
    if path.exists():
        if path.is_symlink() or path.stat().st_mode & 0o022:
            raise ValueError("Configuration must not be symlinked or group/world writable")
        data = json.loads(path.read_text())
        if not isinstance(data, dict):
            raise ValueError("Configuration must be an object")
        cfg.update(data)
    for name in ("node_id", "local_id"):
        if not isinstance(cfg[name], str) or not NODE.fullmatch(cfg[name]):
            raise ValueError(f"Invalid {name}")
    if cfg["node_id"] == cfg["local_id"]:
        raise ValueError("Sender and local node must differ")
    if type(cfg["enabled"]) is not bool:
        raise ValueError("enabled must be boolean")
    limits = {
        "timeout": (1, 30),
        "capture_limit": (1, 1024),
        "queue_limit": (1, 8),
        "rate_seconds": (1, 60),
        "packet_interval": (8, 60),
        "cache_seconds": (10, 600),
        "cache_bytes": (1024, 65536),
        "max_requests": (1, 65536),
        "max_age_seconds": (10, 300),
    }
    for name, (low, high) in limits.items():
        if type(cfg[name]) is not int or not low <= cfg[name] <= high:
            raise ValueError(f"{name} must be an integer in {low}..{high}")
    if cfg["public_key"]:
        key_bytes(cfg["public_key"])
    return cfg


def save_config(path, cfg):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = path.with_name(path.name + "." + secrets.token_hex(4))
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as stream:
        json.dump(cfg, stream, indent=2)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def chunks(text, request_id, limit=180):
    """Fit UTF-8, labels and request ID in the conservative PKI text budget."""
    # Reserve worst-case two-digit chunk labels. Output is capped at 1 KiB upstream.
    budget = limit - len(f"[{request_id} 99/99] ".encode())
    pieces, part = [], ""
    for char in text:
        if len((part + char).encode("utf-8")) > budget:
            pieces.append(part)
            part = ""
        part += char
    if part or not pieces:
        pieces.append(part)
    return [f"[{request_id} {i}/{len(pieces)}] {p}" for i, p in enumerate(pieces, 1)]


class ShellBridge:
    def __init__(self, send, config_dir=None, runner=None, state_dir=None):
        if runner is None:
            from meshdeck import shell_runner

            runner = shell_runner
        self.send = send
        self.runner = runner
        self.path = config_path(config_dir)
        self.state_dir = Path(state_dir or Path.home() / ".local/state/meshdeck/shell-bridge")
        if self.state_dir.is_symlink():
            raise ValueError("State directory cannot be a symlink")
        self.state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.state_dir.chmod(0o700)
        self.db_path = self.state_dir / "requests.sqlite3"
        cfg = load_config(self.path)
        self.queue = queue.Queue(maxsize=cfg["queue_limit"])
        self.ledger_lock = None
        self.stop_event = threading.Event()
        self.thread = None
        self.cache = OrderedDict()
        self.last_send = 0.0
        self.error = ""
        self.audit = {"rejected": 0, "queue_full": 0, "send_failed": 0}
        self.db = None
        self.start()

    def start(self):
        if self.thread is None:
            self.thread = threading.Thread(target=self._loop, daemon=True, name="shell-bridge")
            self.thread.start()

    def close(self):
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=2)

    @staticmethod
    def is_command(event):
        text = event.get("text")
        return isinstance(text, str) and text.lstrip().lower().startswith("!sh")

    def consume(self, event, local_id):
        if not self.is_command(event):
            return False
        # Never copy arbitrary huge input or block the radio callback.
        if len(event["text"].encode("utf-8", errors="replace")) > 233:
            self.audit["rejected"] += 1
            return True
        item = dict(event)
        item["_local_id"] = local_id
        item["_arrived"] = time.time()
        try:
            self.queue.put_nowait(item)
        except queue.Full:
            self.audit["queue_full"] += 1
        return True

    def _open(self):
        lock_path = self.state_dir / "worker.lock"
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        self.ledger_lock = os.fdopen(fd, "w")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if self.db_path.is_symlink():
            raise ValueError("Ledger cannot be a symlink")
        self.db = sqlite3.connect(self.db_path, timeout=2)
        self.db_path.chmod(0o600)
        self.db.execute("PRAGMA journal_mode=DELETE")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute("""CREATE TABLE IF NOT EXISTS requests (
            identity TEXT NOT NULL, packet INTEGER NOT NULL, request TEXT NOT NULL,
            created REAL NOT NULL, state TEXT NOT NULL, PRIMARY KEY(identity,packet))""")
        self.db.execute(
            "UPDATE requests SET state='uncertain' WHERE state IN ('accepted','running')"
        )
        self.db.commit()

    def _loop(self):
        try:
            self._open()
        except Exception:
            self.error = "persistent request ledger unavailable; execution disabled"
            return
        while not self.stop_event.is_set():
            try:
                event = self.queue.get(timeout=0.2)
            except queue.Empty:
                continue
            try:
                self._process(event)
            except Exception:
                # Do not log exceptions carrying command text or output.
                self.error = "request failed; any accepted execution outcome may be uncertain"
            finally:
                self.queue.task_done()
        self.db.close()
        self.ledger_lock.close()

    def status(self):
        return {"error": self.error, "queue_size": self.queue.qsize(), **self.audit}

    def _authenticate(self, event, cfg):
        if not cfg["public_key"] or event.get("pki_encrypted") is not True:
            return False
        if (
            event.get("via_mqtt") is not False
            or type(event.get("transport_mechanism")) is not int
            or event.get("transport_mechanism") != 1
            or event.get("firmware_verified") is not True
            or event.get("reply_policy_safe") is not True
        ):
            return False
        if (
            event.get("sender") != cfg["node_id"]
            or event.get("target") != cfg["local_id"]
            or event.get("_local_id") != cfg["local_id"]
        ):
            return False
        if event.get("port") not in (1, "TEXT_MESSAGE_APP"):
            return False
        if type(event.get("packet_id")) is not int or not 0 < event["packet_id"] <= 0xFFFFFFFF:
            return False
        stamp = event.get("rx_time")
        if (
            type(stamp) not in (int, float)
            or not math.isfinite(stamp)
            or not -5 <= event["_arrived"] - stamp <= cfg["max_age_seconds"]
        ):
            return False
        try:
            return hmac.compare_digest(
                key_bytes(event.get("public_key")), key_bytes(cfg["public_key"])
            )
        except ValueError:
            return False

    def _state(self, identity, packet, state):
        self.db.execute(
            "UPDATE requests SET state=? WHERE identity=? AND packet=?", (state, identity, packet)
        )
        self.db.commit()

    def _expire(self, cfg):
        now = time.time()
        for key, entry in list(self.cache.items()):
            if entry["expires"] <= now:
                del self.cache[key]
        while self.cache and sum(e["bytes"] for e in self.cache.values()) > cfg["cache_bytes"]:
            self.cache.popitem(last=False)

    def _reply(self, text, event, cfg):
        delay = cfg["packet_interval"] - (time.monotonic() - self.last_send)
        if delay > 0 and self.stop_event.wait(delay):
            return
        if self.stop_event.is_set():
            return
        self.last_send = time.monotonic()
        try:
            self.send(text, event["sender"], cfg["public_key"], event["packet_id"])
        except Exception:
            self.audit["send_failed"] += 1
            # No retry: API failure can mean transmission outcome is ambiguous.

    def _process(self, event):
        cfg = load_config(self.path)
        if not self._authenticate(event, cfg):
            self.audit["rejected"] += 1
            return
        identity = fingerprint(cfg["public_key"])
        packet = event["packet_id"]
        previous = self.db.execute(
            "SELECT request,state FROM requests WHERE identity=? AND packet=?", (identity, packet)
        ).fetchone()
        if previous:
            if previous[1] == "uncertain":
                self._state(identity, packet, "uncertain_reported")
                self._reply(
                    f"[{previous[0]}] outcome uncertain after restart; not rerun", event, cfg
                )
            return
        count = self.db.execute("SELECT COUNT(*) FROM requests").fetchone()[0]
        if count >= cfg["max_requests"]:
            self.error = "dedup ledger full; new requests disabled (no automatic eviction)"
            return
        last = self.db.execute(
            "SELECT MAX(created) FROM requests WHERE identity=?", (identity,)
        ).fetchone()[0]
        request_id = secrets.token_hex(4)
        while self.db.execute(
            "SELECT 1 FROM requests WHERE identity=? AND request=?", (identity, request_id)
        ).fetchone():
            request_id = secrets.token_hex(4)
        self.db.execute(
            "INSERT INTO requests VALUES (?,?,?,?,?)",
            (identity, packet, request_id, event["_arrived"], "accepted"),
        )
        self.db.commit()
        if last is not None and event["_arrived"] - last < cfg["rate_seconds"]:
            self._state(identity, packet, "rate_limited")
            return
        self._expire(cfg)
        text = event["text"].lstrip()
        if not text.startswith("!sh") or (len(text) > 3 and not text[3].isspace()):
            self._state(identity, packet, "malformed")
            return
        command = text[3:].strip()
        if not command or "\x00" in command:
            self._state(identity, packet, "malformed")
            return
        if command == "help":
            response = (
                "!sh COMMAND; !sh scripts; !sh run NAME [args]; !sh status; !sh more [ID]. "
                "Fresh /work each time. No prompts/editors/host control sockets."
            )
        elif command == "scripts":
            from meshdeck import shell_scripts

            try:
                available = shell_scripts.discover()
                response = "Scripts (!sh run NAME [args]):\n" + (
                    "\n".join(f"{item['name']} ({item['language']})" for item in available)
                    or "None installed. Add locally with meshdeck scripts new NAME."
                )
                if len(response.encode()) > 1024:
                    response = response.encode()[:950].decode("utf-8", errors="ignore")
                    response += "\nTRUNCATED; full list: meshdeck scripts list locally"
            except shell_scripts.ScriptError as exc:
                response = f"Script library unavailable: {exc}"
        elif command == "status":
            ok, reason = self.runner.probe()
            uncertain = self.db.execute(
                "SELECT COUNT(*) FROM requests WHERE state LIKE 'uncertain%'"
            ).fetchone()[0]
            response = (
                f"execution={'enabled' if cfg['enabled'] and ok else 'disabled'}; "
                f"uncertain={uncertain}; {reason}"
            )
        elif command == "more" or command.startswith("more "):
            parts = command.split()
            response = "No eligible cached output (expired, completed, or restarted)."
            if len(parts) <= 2 and (len(parts) == 1 or REQUEST.fullmatch(parts[1])):
                eligible = [
                    (key, value)
                    for key, value in self.cache.items()
                    if key[0] == identity
                    and value["cursor"] < len(value["chunks"])
                    and (len(parts) == 1 or key[1] == parts[1])
                ]
                if eligible:
                    _, result = eligible[-1]
                    response = result["chunks"][result["cursor"]]
                    # Durable acceptance precedes cursor advancement; duplicates never advance.
                    result["cursor"] += 1
            self._state(identity, packet, "done")
            self._reply(response[:180], event, cfg)
            return
        elif not cfg["enabled"]:
            response = "Execution disabled. Local verified enrollment and sandbox enable required."
        else:
            from meshdeck import shell_scripts

            operation, payload = self.runner.run, command
            if command.split(maxsplit=1)[0] == "run":
                try:
                    words = shlex.split(command)
                    if len(words) < 2:
                        raise shell_scripts.ScriptError("Use !sh run NAME [arguments]")
                    payload = shell_scripts.load(words[1], words[2:])
                    operation = self.runner.run_script
                except (shell_scripts.ScriptError, ValueError) as exc:
                    self._state(identity, packet, "done")
                    pages = chunks(f"Script refused: {exc}", request_id)
                    self._reply(pages[0], event, cfg)
                    return
            ok, reason = self.runner.probe()
            if not ok:
                response = "Execution disabled: " + reason
            else:
                self._state(identity, packet, "running")
                try:
                    result = operation(
                        payload, timeout=cfg["timeout"], capture_limit=cfg["capture_limit"]
                    )
                except Exception:
                    self._state(identity, packet, "uncertain")
                    self._reply(
                        f"[{request_id}] execution outcome uncertain; not rerun", event, cfg
                    )
                    return
                output = str(result.get("output", ""))
                # Defense in depth: runner itself must bound capture while the child runs.
                raw = output.encode("utf-8")
                clipped = len(raw) > cfg["capture_limit"]
                output = raw[: cfg["capture_limit"]].decode("utf-8", errors="ignore")
                response = (
                    f"{result.get('status', 'uncertain')}; exit={result.get('exit_code')}"
                    + ("; TRUNCATED" if clipped or result.get("truncated") else "")
                    + "\n"
                    + (output or "(no output)")
                )
        pages = chunks(response, request_id)
        self.cache[(identity, request_id)] = {
            "chunks": pages,
            "cursor": 1,
            "expires": time.time() + cfg["cache_seconds"],
            "bytes": sum(len(page.encode()) for page in pages),
        }
        self._expire(cfg)
        self._state(identity, packet, "done")
        self._reply(pages[0], event, cfg)


class DisabledBridge:
    """Preserve exclusive prefix routing even if local setup cannot be read."""

    def consume(self, event, local_id):
        return ShellBridge.is_command(event)

    def close(self):
        pass

    def status(self):
        return {"error": "bridge configuration/state unavailable; execution disabled"}


def create_bridge(send):
    try:
        return ShellBridge(send)
    except Exception:
        # Invalid config must neither stop mesh reception nor expose commands to AI.
        return DisabledBridge()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config-dir", type=Path)
    sub = parser.add_subparsers(dest="action", required=True)
    enroll = sub.add_parser(
        "enroll", help="Pin a key verified over direct portable-radio connection"
    )
    enroll.add_argument("--node", default=DEFAULTS["node_id"])
    enroll.add_argument("--local-node", default=DEFAULTS["local_id"])
    expected = enroll.add_mutually_exclusive_group(required=True)
    expected.add_argument("--expected-key", help="Base64 public key read directly from portable")
    expected.add_argument(
        "--expected-fingerprint", help="SHA256 hex read/derived directly from portable"
    )
    enroll.add_argument(
        "--candidate-key", help="Required with fingerprint; candidate base64 from NodeDB"
    )
    sub.add_parser("status")
    sub.add_parser("enable")
    sub.add_parser("disable")
    args = parser.parse_args(argv)
    path = config_path(args.config_dir)
    try:
        cfg = load_config(path)
        if args.action == "enroll":
            value = args.expected_key or args.candidate_key
            if not value:
                raise ValueError("--candidate-key is required with --expected-fingerprint")
            actual = fingerprint(value)
            if args.expected_fingerprint and not hmac.compare_digest(
                actual, args.expected_fingerprint.lower().removeprefix("sha256:")
            ):
                raise ValueError("Candidate key fingerprint does not match expected portable key")
            if (
                args.candidate_key
                and args.expected_key
                and not hmac.compare_digest(
                    key_bytes(args.expected_key), key_bytes(args.candidate_key)
                )
            ):
                raise ValueError("Candidate and expected public keys do not match")
            if not NODE.fullmatch(args.node) or not NODE.fullmatch(args.local_node):
                raise ValueError("Invalid node identity")
            if args.node == args.local_node:
                raise ValueError("Sender and local node must differ")
            cfg.update(public_key=value, node_id=args.node, local_id=args.local_node, enabled=False)
            save_config(path, cfg)
            print(f"Enrolled {args.node}; SHA256 {actual}; execution remains disabled")
        elif args.action == "disable":
            cfg["enabled"] = False
            save_config(path, cfg)
            print("Remote execution disabled; authenticated help/status remain available")
        else:
            from meshdeck import shell_runner

            ok, reason = shell_runner.probe()
            if args.action == "enable":
                if not cfg["public_key"] or not ok:
                    raise ValueError(
                        "Enable refused: enrollment and working sandbox required; " + reason
                    )
                cfg["enabled"] = True
                save_config(path, cfg)
            print(
                json.dumps(
                    {
                        "configured_enabled": cfg["enabled"],
                        "execution_enabled": cfg["enabled"] and ok and bool(cfg["public_key"]),
                        "node": cfg["node_id"],
                        "local_node": cfg["local_id"],
                        "fingerprint": fingerprint(cfg["public_key"])
                        if cfg["public_key"]
                        else None,
                        "sandbox_ok": ok,
                        "sandbox": reason,
                        "config": str(path),
                    },
                    indent=2,
                )
            )
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        parser.exit(2, f"Refused: {exc}\n")


if __name__ == "__main__":
    main()
