#!/usr/bin/python3 -I
"""Scoped local station operator. No raw USB, command execution or radio-chat commands."""

import collections
import contextlib
import hashlib
import json
import os
import re
import socket
import sqlite3
import struct
import sys
import tempfile
import time
import tomllib
from pathlib import Path

BASE = Path.home()
PRIVATE = BASE / ".config/meshdeck"
STATE = BASE / ".local/state/meshdeck"
OPS = BASE / ".local/share/meshdeck-operator"
DB = BASE / ".local/share/meshdeck/history.sqlite3"
ENDPOINT = "/run/mesh-ops.sock"
RESTART = Path("/run/mesh-ops/restart")
LIMIT = 3_000_000
RULES = {
    "lora.hop_limit": (1, 7),
    "lora.ignore_mqtt": bool,
    "lora.sx126x_rx_boosted_gain": bool,
    "device.node_info_broadcast_secs": (3600, 86400),
    "device.led_heartbeat_disabled": bool,
    "display.screen_on_secs": (1, 3600),
    "display.auto_screen_carousel_secs": (0, 3600),
    "display.flip_screen": bool,
    "display.use_12h_clock": bool,
    "display.use_long_node_name": bool,
    "display.wake_on_tap_or_motion": bool,
    "telemetry.device_update_interval": (900, 86400),
    "telemetry.environment_update_interval": (900, 86400),
    "telemetry.environment_screen_enabled": bool,
    "telemetry.environment_display_fahrenheit": bool,
    "telemetry.power_update_interval": (900, 86400),
    "position.gps_update_interval": (30, 86400),
    "position.position_broadcast_secs": (900, 86400),
}
HELP = """mesh-ops status | settings | metrics [1..50] | audit | releases
mesh-ops scan rook|solar|both status|preview|start|pause|resume|cancel [1..7] [--apply]
mesh-ops history rook|solar|both coverage|observations|traces|jobs [hours [!NODE|all [page [end]]]]
mesh-ops set FIELD VALUE [--apply]          preview by default
mesh-ops favorite|ignore !NODE true|false --apply
mesh-ops solar-hops [1..7 --apply]         sends a pinned admin request
mesh-ops restart --apply | recover --apply
mesh-ops submit CHECKOUT                   snapshot src/meshdeck/*.py for owner review
mesh-ops approve SHA256                    only station owner after source review
mesh-ops activate SHA256 --apply | rollback --apply"""


class Hold(Exception):
    pass


def check(ok, msg="Bad request. See mesh-ops help."):
    if not ok:
        raise Hold(msg)


def field_value(path, s):
    rule = RULES.get(path)
    check(rule is not None, "Setting is outside delegated scope.")
    if rule is bool:
        check(s in ("true", "false"), "Expected true or false.")
        return s == "true"
    check(re.fullmatch("[0-9]{1,6}", s) and rule[0] <= int(s) <= rule[1], "Out of range.")
    return int(s)


def peer(conn):
    pid, uid, _ = struct.unpack("3i", conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
    if uid == os.getuid():
        return "owner"
    policy = json.loads((PRIVATE / "operator.json").read_bytes())
    check(uid == policy["uid"], "Wrong operator account.")
    scope = Path(f"/proc/{pid}/cgroup").read_text().strip()
    check(
        scope == policy["gateway"] or scope.startswith(policy["gateway"] + "/"),
        "Use the authenticated gateway session.",
    )
    return "gateway"


def audit(who, action, status, **fields):
    event = {"time": int(time.time()), "caller": who, "action": action, "status": status, **fields}
    line = json.dumps(event, allow_nan=False)
    print(line, file=sys.stderr, flush=True)
    with (OPS / "audit.jsonl").open("a") as f:
        f.write(line + "\n")
        f.flush()
        os.fsync(f.fileno())


def rpc(op, **args):
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(24)
        s.connect(str(STATE / "meshdeck.sock"))
        s.sendall(json.dumps({"operation": op, "id": 91, "args": args}).encode() + b"\n")
        with s.makefile("rb") as stream:
            for _ in range(256):
                line = stream.readline(8_000_000)
                check(line.endswith(b"\n"), "No daemon response. Verify before retrying.")
                r = json.loads(line)
                if r.get("id") == 91:
                    check(
                        "result" in r, "Radio operation unconfirmed. Check state before retrying."
                    )
                    return r["result"]
    raise Hold("No matching reply.")


def local():
    return tomllib.loads((PRIVATE / "station.toml").read_text())["station"]["local_node_id"]


def snapshot():
    snap = rpc("snapshot")
    check(snap["local_id"] == local() and not snap.get("demo"), "Wrong radio.")
    return snap


def status():
    h = rpc("health")
    snap = snapshot()
    c = h["radio_chat"]
    h["firmware"] = snap.get("metadata", {}).get("firmware_version")
    h["known_nodes"] = len(snap.get("nodes", []))
    h["hop_limit"] = snap["config"]["radio"]["lora"]["hop_limit"]
    h["ready"] = bool(
        h["connected"]
        and h["responder_worker"]
        and c.get("listening")
        and c.get("poll_age_seconds") is not None
        and c["poll_age_seconds"] < 30
        and (h["snapshot_age_seconds"] or 0) <= 90
    )
    return h


def settings():
    snap = snapshot()
    safe = {}
    for section in ("radio", "modules"):
        for name, values in snap["config"][section].items():
            if name not in {
                "lora",
                "device",
                "display",
                "position",
                "telemetry",
                "power",
                "neighbor_info",
                "bluetooth",
            } or not isinstance(values, dict):
                continue
            for field, value in values.items():
                if type(value) in (bool, int, float) or (
                    field
                    in {
                        "role",
                        "region",
                        "modem_preset",
                        "rebroadcast_mode",
                        "gps_mode",
                        "units",
                        "mode",
                    }
                    and isinstance(value, str)
                ):
                    if not re.search("key|pass|pin|token|secret|address", field):
                        safe[name + "." + field] = value
    return {
        "settings": safe,
        "writable": {k: ("true/false" if v is bool else v) for k, v in RULES.items()},
    }


def metrics(count):
    with contextlib.closing(sqlite3.connect(DB.as_uri() + "?mode=ro", uri=True)) as con:
        query = (
            "SELECT observed,kind,evidence FROM network_observations "
            "WHERE scope=? ORDER BY observed DESC LIMIT ?"
        )
        rows = []
        for observed, kind, j in con.execute(query, ("radio:" + local(), count)):
            packet = json.loads(j)
            row = {"observed": observed, "kind": kind}
            for k in (
                "transport",
                "via_mqtt",
                "hop_start",
                "hop_limit",
                "snr",
                "rssi",
                "channel",
                "relay_node",
            ):
                value = packet.get(k)
                if (
                    type(value) in (int, float, bool)
                    or k == "transport"
                    and isinstance(value, str)
                    and re.fullmatch("TRANSPORT_[A-Z_]+", value)
                ):
                    row[k] = value
            rows.append(row)
        return {
            "recent": rows,
            "note": "Signal describes the receiving link. Packet hop_limit is remaining budget.",
        }


def preflight(recovery=False, backup_needed=True):
    try:
        h = rpc("health")
    except (OSError, Hold):
        check(recovery, "Daemon unavailable. Use recover.")
    else:
        c = h["radio_chat"]
        check(
            not (c.get("busy") or c.get("queued") or h["responder_queue"]),
            "Chat or responder busy.",
        )
    with contextlib.closing(sqlite3.connect(DB.as_uri() + "?mode=ro", uri=True)) as con:
        for query in (
            "SELECT 1 FROM diagnostic_sweeps WHERE state='running'",
            "SELECT 1 FROM outbound_queue WHERE state='queued'",
            "SELECT 1 FROM diagnostic_requests WHERE deadline>strftime('%s','now')",
        ):
            check(not con.execute(query).fetchone(), "Active sweep, pending send or diagnostic.")
        if not backup_needed:
            return
        dst = OPS / "backups" / f"{time.time_ns()}.sqlite3"
        dst.touch(mode=0o600, exist_ok=False)
        with contextlib.closing(sqlite3.connect(dst)) as backup:
            con.backup(backup)
            check(backup.execute("PRAGMA quick_check").fetchone() == ("ok",), "Backup failed.")


def pid():
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(1)
        try:
            s.connect(str(STATE / "meshdeck.sock"))
        except OSError:
            return None
        return struct.unpack("3i", s.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[0]


def restart():
    old = pid()
    RESTART.touch(exist_ok=False)
    for _ in range(48):
        time.sleep(1)
        new = pid()
        if new and new != old and not RESTART.exists():
            try:
                h = status()
                if h["ready"]:
                    return h
            except (Hold, OSError, KeyError, json.JSONDecodeError):
                continue
    raise Hold("Restart health check failed.")


def package():
    paths = list((BASE / ".local/opt/meshdeck/lib").glob("python3.*/site-packages/meshdeck"))
    check(len(paths) == 1, "Check runtime layout.")
    return paths[0]


def sources(folder):
    files = {}
    for p in sorted(folder.glob("*.py")):
        check(not p.is_symlink() and p.is_file() and p.stat().st_size < 400000)
        files[p.name] = p.read_text()
    return files


def digest(files):
    check(
        isinstance(files, dict)
        and 1 <= len(files) <= 120
        and {"__main__.py", "__init__.py", "radio.py", "daemon.py"} <= files.keys()
    )
    for name, body in files.items():
        check(
            re.fullmatch("[A-Za-z_][A-Za-z0-9_]*[.]py", name)
            and isinstance(body, str)
            and len(body.encode()) < 400000
        )
    return hashlib.sha256(
        json.dumps(files, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def store(files, approved=False):
    key = digest(files)
    root = OPS / ("approved" if approved else "inbox")
    target = root / key
    if target.exists():
        check(digest(sources(target)) == key, "Review store changed.")
        return key
    check(len(list(root.iterdir())) < 40, "Review store full.")
    tmp = Path(tempfile.mkdtemp(dir=root))
    for name, body in files.items():
        p = tmp / name
        p.write_text(body)
        p.chmod(0o400)
    tmp.chmod(0o500)
    tmp.rename(target)
    return key


def pointer(name, key):
    tmp = OPS / (name + ".new")
    tmp.write_text(key)
    tmp.replace(OPS / name)


def reviewed(key):
    check(re.fullmatch("[a-f0-9]{64}", key))
    folder = OPS / "approved" / key
    check(
        folder.is_dir() and not folder.is_symlink() and digest(sources(folder)) == key,
        "No matching reviewed release.",
    )
    return folder


def link(key):
    target = reviewed(key)
    active = package()
    tmp = active.with_name(".meshdeck-switch")
    tmp.symlink_to(target, target_is_directory=True)
    tmp.replace(active)


def activate(key):
    reviewed(key)
    prior = digest(sources(package()))
    check(package().is_symlink() and package().resolve() == reviewed(prior))
    check(key != prior, "Already active.")
    preflight(recovery=True)
    pointer("previous", prior)
    link(key)
    try:
        h = restart()
    except (OSError, Hold, ValueError, KeyError, TypeError, AttributeError) as exc:
        preflight(recovery=True)
        link(prior)
        try:
            restart()
        except (OSError, Hold, ValueError, KeyError) as rollback:
            raise Hold("Previous code selected. Recovery health check required.") from rollback
        raise Hold("Activation failed. Previous release restored and healthy.") from exc
    return {"active": key, "previous": prior, "health": h}


def survey(argv):
    check(3 <= len(argv) <= 7)
    cmd, radio, action, *rest = argv
    check(radio in ("rook", "solar", "both"))
    options = dict(action=action, radio=radio)
    if cmd == "scan":
        check(action in ("status", "preview", "start", "pause", "resume", "cancel"))
        if action not in ("preview", "status"):
            check(rest and rest.pop() == "--apply", "Explicit --apply required.")
        if rest:
            check(
                action in ("preview", "start") and len(rest) == 1 and re.fullmatch("[1-7]", rest[0])
            )
            options["hops"] = int(rest[0])
    else:
        check(action in ("coverage", "observations", "traces", "jobs"))
        for field, value in zip(("hours", "node", "page", "end"), rest, strict=False):
            if field == "node":
                if value != "all":
                    check(action != "jobs" and re.fullmatch("![a-fA-F0-9]{8}", value))
                    options[field] = value
            else:
                check(re.fullmatch("[0-9]{1,10}", value))
                options[field] = int(value)
        check(1 <= options.get("hours", 24) <= 8760 and options.get("page", 0) <= 100000)
    return rpc("fleet", **options)


def execute(who, argv, files=None):
    check(
        isinstance(argv, list)
        and 1 <= len(argv) <= 7
        and all(isinstance(a, str) and 0 < len(a) <= 80 for a in argv)
    )
    cmd = argv[0]
    if cmd in ("scan", "history"):
        return survey(argv)
    check(len(argv) <= 4)
    if argv == ["status"]:
        return status()
    if argv == ["settings"]:
        return settings()
    if cmd == "metrics" and len(argv) <= 2:
        count = int(argv[1]) if len(argv) == 2 else 10
        check(1 <= count <= 50)
        return metrics(count)
    if argv == ["audit"]:
        with (OPS / "audit.jsonl").open() as f:
            return [json.loads(line) for line in collections.deque(f, 25)]
    if argv == ["releases"]:
        return {
            "active": digest(sources(package())),
            "previous": (OPS / "previous").read_text(),
            "approved": sorted(f.name for f in (OPS / "approved").iterdir()),
            "pending": sorted(f.name for f in (OPS / "inbox").iterdir()),
        }
    if argv == ["submit"]:
        return {"pending": store(files)}
    if cmd == "approve" and len(argv) == 2:
        check(
            who == "owner" and re.fullmatch("[0-9a-f]{64}", argv[1]),
            "Requires separate owner review.",
        )
        candidate = sources(OPS / "inbox" / argv[1])
        check(digest(candidate) == argv[1])
        return {"approved": store(candidate, True)}
    if cmd == "activate" and len(argv) == 3 and argv[2] == "--apply":
        return activate(argv[1])
    if argv == ["rollback", "--apply"]:
        return activate((OPS / "previous").read_text())
    if argv in (["restart", "--apply"], ["recover", "--apply"]):
        preflight(recovery=cmd == "recover")
        return restart()
    if cmd in ("favorite", "ignore") and len(argv) == 4 and argv[3] == "--apply":
        node, flag = argv[1:3]
        check(re.fullmatch("![a-f0-9]{8}", node) and flag in ("true", "false"))
        chat = tomllib.loads((PRIVATE / "station.toml").read_text())["radio_chat"]
        check(node not in (local(), chat["solar"], chat["peer"]), "Protected station.")
        check(status()["ready"], "Station not ready.")
        prop = "favorite" if cmd == "favorite" else "ignored"

        def current():
            rows = [r for r in snapshot()["nodes"] if r["id"] == node]
            check(len(rows) == 1, "Node missing.")
            return rows[0][prop]

        enabled = flag == "true"
        if current() == enabled:
            return {"changed": False}
        preflight()
        audit(who, cmd, "submitting", target=node, enabled=enabled)
        rpc(cmd, to=node, enabled=enabled)
        time.sleep(3)
        preflight(recovery=True)
        h = restart()
        check(current() == enabled, "Flag not verified. Check radio before retrying.")
        return {"verified": True, "health": h}
    if cmd == "set" and len(argv) in (3, 4):
        path, s = argv[1:3]
        value = field_value(path, s)
        check(len(argv) == 3 or argv[3] == "--apply")
        check(status()["ready"], "Station not ready.")
        preview = rpc("config_preview", path=path, value=s)
        check(preview["after"] == value)
        if len(argv) == 3 or preview["before"] == value:
            return {"preview": preview, "changed": False}
        preflight()
        audit(who, "set", "submitting", field=path, before=preview["before"], after=value)
        rpc("config_set", path=path, value=s)
        time.sleep(5)
        preflight(recovery=True)
        h = restart()
        check(
            settings()["settings"].get(path) == value,
            "Readback mismatch. Do not repeat automatically.",
        )
        return {"verified": preview, "health": h}
    if cmd == "solar-hops" and (len(argv) == 1 or len(argv) == 3 and argv[2] == "--apply"):
        value = field_value("lora.hop_limit", argv[1]) if len(argv) == 3 else None
        check(status()["ready"], "Station not ready.")
        preflight(backup_needed=value is not None)
        audit(who, cmd, "request", value=value)
        data = rpc("solar_hops", value=value)
        if "submitted" in data:
            time.sleep(10)
            data = rpc("solar_hops")
            check(data["hop_limit"] == value, "Solar readback mismatch.")
        return {"solar": data, "health": status()}
    raise Hold("Unknown command or missing --apply. Use mesh-ops help.")


def handle(conn):
    who = "unknown"
    action = "refused"
    try:
        who = peer(conn)
        conn.settimeout(5)
        line = conn.makefile("rb").readline(LIMIT + 1)
        check(line.endswith(b"\n") and len(line) <= LIMIT)
        obj = json.loads(line)
        args = obj["args"]
        if args[0] in (
            "status",
            "settings",
            "favorite",
            "ignore",
            "metrics",
            "scan",
            "history",
            "audit",
            "releases",
            "set",
            "restart",
            "recover",
            "solar-hops",
            "approve",
            "activate",
            "rollback",
            "submit",
        ):
            action = args[0]
        details = {}
        if (
            action in ("scan", "history")
            and len(args) >= 3
            and args[1] in ("rook", "solar", "both")
            and args[2]
            in (
                "status",
                "preview",
                "start",
                "pause",
                "resume",
                "cancel",
                "coverage",
                "observations",
                "traces",
                "jobs",
            )
        ):
            details.update(radio=args[1], operation=args[2])
        if (
            action in ("activate", "approve")
            and len(args) > 1
            and re.fullmatch("[a-f0-9]{64}", args[1])
        ):
            details["release"] = args[1]
        audit(who, action, "start", **details)
        result = execute(who, args, obj.get("files"))
        audit(
            who,
            action,
            "verified",
            **{
                k: result[k]
                for k in ("active", "approved", "pending")
                if isinstance(result, dict) and k in result
            },
        )
        return {"result": result}
    except Exception as exc:
        audit(who, action, "held", reason=type(exc).__name__)
        return {
            "error": str(exc)
            if isinstance(exc, Hold)
            else "Operation unavailable. Check health and audit before retrying."
        }


def main(args):
    if (
        args == ["--serve"]
        and os.environ.get("LISTEN_PID") == str(os.getpid())
        and os.environ.get("LISTEN_FDS") == "1"
    ):
        os.umask(0o077)
        with socket.socket(fileno=3) as server:
            while True:
                client, _ = server.accept()
                with client:
                    response = handle(client)
                    try:
                        client.sendall(json.dumps(response).encode() + b"\n")
                    except OSError as exc:
                        print(type(exc).__name__, file=sys.stderr)
    if not args or args == ["help"]:
        print(HELP)
        return
    obj = {"args": args}
    if args[0] == "submit":
        check(len(args) == 2)
        obj = {"args": ["submit"], "files": sources(Path(args[1]) / "src/meshdeck")}
        print("Submitted source digest", digest(obj["files"]), file=sys.stderr)
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(125)
        s.connect(ENDPOINT)
        s.sendall(json.dumps(obj).encode() + b"\n")
        result = json.loads(s.makefile("rb").readline(LIMIT))
        if "error" in result:
            raise SystemExit(result["error"])
        print(json.dumps(result["result"], indent=2))


if __name__ == "__main__":
    main(sys.argv[1:])
