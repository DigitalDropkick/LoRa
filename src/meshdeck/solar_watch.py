"""One timer tick for the paired Solar observer. No radio commands or pairing."""

import fcntl
import json
import os
import re
import sqlite3
import subprocess
import time
from contextlib import closing
from pathlib import Path

from meshdeck.station_config import load_station_config, local_station_id

ROOT = Path.home() / ".local/share/meshdeck"
STATE = Path.home() / ".local/state/meshdeck-solar-watch/status.json"
OPS = "/usr/local/bin/mesh-ops"
STALE = 300
GRACE = 240
RESTART_LIMIT = 6 * 3600


class Hold(Exception):
    """A specific, non-sensitive reason to defer recovery."""


def endpoint(config):
    link = config.get("solar_collector", {})
    node = config.get("radio_chat", {}).get("solar", "")
    address = link.get("target", "")
    if not (
        link.get("enabled") is True
        and link.get("kind") == "ble"
        and re.fullmatch(r"![0-9a-f]{8}", node)
        and local_station_id(config)
        and node != local_station_id(config)
        and re.fullmatch(r"(?:[0-9A-F]{2}:){5}[0-9A-F]{2}", address.upper())
        and address.replace(":", "").lower().endswith(node[1:])
    ):
        raise Hold("disabled or unexpected Solar configuration")
    return node, "/org/bluez/hci0/dev_" + address.upper().replace(":", "_")


def sample(db, node):
    # A connected heartbeat can be emitted forever from a frozen SDK snapshot.
    # Require a device sample from the receiver itself, not a packet about it.
    row = db.execute(
        """SELECT ingested FROM network_observations
        WHERE scope=? AND node=? AND kind='telemetry'
        AND json_type(measurements,'$.deviceMetrics.uptimeSeconds') IN ('integer','real')
        ORDER BY ingested DESC LIMIT 1""",
        ("radio:" + node, node),
    ).fetchone()
    return row[0] if row else None


def decide(state, now, last, connected):
    """Persist each attempt before I/O. Only new telemetry ends an incident."""
    if last is None or not 0 < last <= now:
        raise Hold("missing history or clock mismatch")
    if connected and now - last < STALE:
        if state.get("attempts") and last <= state["attempts"][-1]:
            return "settling"
        state.pop("since", None)
        state.pop("attempts", None)
        return "healthy"
    since = state.setdefault("since", now)
    attempts = state.get("attempts", [])
    if now - since < 50:
        return "confirming"
    if attempts and now - attempts[-1] < GRACE:
        return "settling"
    if not attempts:
        return "release" if connected else "awaiting collector"
    if len(attempts) == 1:
        if now - state.get("restart", -RESTART_LIMIT) < RESTART_LIMIT:
            return "restart limited"
        return "restart"
    if len(attempts) == 2 and connected:
        return "release"
    return "manual check required"


def run(*args, timeout=8):
    return subprocess.run(
        args, check=True, timeout=timeout, capture_output=True, stdin=subprocess.DEVNULL, text=True
    ).stdout.strip()


def connected(path):
    def flag(name):
        value = run(
            "busctl", "--system", "get-property", "org.bluez", path, "org.bluez.Device1", name
        )
        if value not in ("b true", "b false"):
            raise Hold("unknown Bluetooth status")
        return value == "b true"

    if not flag("Paired"):
        raise Hold("Solar is not paired")
    return flag("Connected")


def service():
    props = dict(
        line.split("=", 1)
        for line in run(
            "systemctl",
            "show",
            "meshdeck.service",
            "-p",
            "ActiveState",
            "-p",
            "ActiveEnterTimestampMonotonic",
            "-p",
            "MainPID",
        ).splitlines()
    )
    if props["ActiveState"] != "active" or int(props["MainPID"]) <= 0:
        raise Hold("collector not active")
    if time.monotonic() - int(props["ActiveEnterTimestampMonotonic"]) / 1e6 < GRACE:
        raise Hold("collector starting")
    return props["MainPID"]


def guard(db):
    status = json.loads(run(OPS, "status"))
    chat = status["radio_chat"]
    if chat["busy"] or chat["queued"] or status["responder_queue"]:
        raise Hold("operator busy")
    for query in (
        "SELECT 1 FROM diagnostic_sweeps WHERE state='running'",
        "SELECT 1 FROM outbound_queue WHERE state='queued'",
        "SELECT 1 FROM diagnostic_requests WHERE deadline>unixepoch()",
    ):
        if db.execute(query).fetchone():
            raise Hold("pending radio work")
    # The Desktop broker passes the accepted socket to the exclusive radio worker.
    for line in Path("/proc/net/unix").read_text().splitlines():
        fields = line.split()
        if len(fields) >= 8 and fields[7] == "/run/meshdeck-native/broker" and fields[5] != "01":
            raise Hold("Desktop lease")


def save(state, result):
    state.update(checked=int(time.time()), result=result)
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state) + "\n")
    tmp.replace(STATE)
    print("Solar watch:", result, "| sample age (s):", state.get("age", "unknown"), flush=True)


def tick(db, state):
    node, path = endpoint(load_station_config())
    pid = service()
    last = sample(db, node)
    link = connected(path)
    now = time.time()
    state.update(age=int(now - last) if last else None, connected=link)
    result = decide(state, now, last, link)
    if result not in ("release", "restart", "awaiting collector"):
        save(state, result)
        return
    guard(db)
    if (
        service() != pid
        or endpoint(load_station_config()) != (node, path)
        or connected(path) != link
        or sample(db, node) != last
    ):
        raise Hold("state changed")
    state.setdefault("attempts", []).append(now)
    if result == "restart":
        state["restart"] = now
    save(state, result)
    if result == "release":
        # Never force a new bond. The existing Fleet retry loop reopens and verifies Solar.
        run(
            "busctl",
            "--system",
            "call",
            "org.bluez",
            path,
            "org.bluez.Device1",
            "Disconnect",
            timeout=20,
        )
    elif result == "restart":
        # Station gateway rechecks queues/sweeps and takes a verified SQLite backup.
        run(OPS, "restart", "--apply", timeout=80)


def main():
    os.umask(0o077)
    STATE.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (ROOT / "solar-maintenance.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("Solar watch: maintenance active")
            return
        state = json.loads(STATE.read_text()) if STATE.exists() else {}
        try:
            uri = (ROOT / "history.sqlite3").as_uri() + "?mode=ro"
            with closing(sqlite3.connect(uri, uri=True, timeout=2)) as db:
                tick(db, state)
        except Hold as exc:
            save(state, str(exc))


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        # Never forward SDK, subprocess, database or configuration details.
        print("Solar watch: check failed", type(exc).__name__)
        raise SystemExit(1) from None
