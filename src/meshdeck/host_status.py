"""Bounded operational telemetry: explicit fields only, never config or process secrets.

Collected before entering the worker; the sandbox receives only encoded values.
External probes are capped in time/output and cached for ten seconds. WAN uses a
single TCP connect to 1.1.1.1:443, without application data or DNS.
"""

from __future__ import annotations

import datetime as dt
import fcntl
import ipaddress
import itertools
import json
import math
import os
import re
import selectors
import signal
import socket
import struct
import subprocess
import threading
import time
from pathlib import Path

MAX_BYTES = 8191
PINNED_NODE = ""
UNITS = ("meshdeck", "mosquitto", "tailscaled", "ssh", "openclaw")
UNIT_STATES = {
    "active",
    "inactive",
    "failed",
    "activating",
    "deactivating",
    "reloading",
    "not-found",
    "unknown",
}
POWER_STATES = {"ONLINE", "ON_BATTERY", "UNKNOWN"}
_CACHE = None
_CACHE_TIME = 0.0
_CACHE_LOCK = threading.Lock()


def _number(value, low=0, high=1e18):
    if type(value) not in (int, float) or not math.isfinite(value) or not low <= value <= high:
        return None
    return value


def _dict(value):
    return value if isinstance(value, dict) else {}


def _enum(value, choices, default="UNKNOWN"):
    return value if isinstance(value, str) and value in choices else default


def _node(value):
    return value if isinstance(value, str) and re.fullmatch(r"![0-9a-f]{8}", value) else None


def _resolved_pinned_node() -> str | None:
    if _node(PINNED_NODE):
        return PINNED_NODE
    try:
        if __package__:
            from meshdeck.station_config import pinned_node_id

            return _node(pinned_node_id())
        import tomllib

        from meshdeck.station_config import station_config_path

        st_path = station_config_path()
        if st_path.is_file() and not st_path.is_symlink():
            with st_path.open("rb") as f:
                data = tomllib.load(f)
            st = data.get("station") if isinstance(data.get("station"), dict) else data
            return _node(st.get("pinned_node_id") or st.get("mobile_node_id"))
    except Exception:
        return None
    return None


def _ipv4(value):
    try:
        return str(ipaddress.IPv4Address(value)) if isinstance(value, str) else None
    except ipaddress.AddressValueError:
        return None


def _safe_label(val, limit=24):
    if not isinstance(val, str):
        return None
    cleaned = re.sub(r"[\x00-\x1f\x7f]", "", val).strip()
    return cleaned[:limit] if cleaned else None


def _sanitize_reach(raw):
    raw = _dict(raw)
    conf = _dict(raw.get("confirmed"))
    frontier_in = raw.get("frontier") if isinstance(raw.get("frontier"), list) else []
    relays_in = raw.get("relays") if isinstance(raw.get("relays"), list) else []
    next_in = raw.get("next") if isinstance(raw.get("next"), list) else []
    paths_in = _dict(raw.get("paths"))

    frontier_out = []
    for item in frontier_in[:10]:
        item = _dict(item)
        nid = _node(item.get("id"))
        if not nid:
            continue
        dist = _number(item.get("distance_km"), 0, 21000)
        frontier_out.append(
            {
                "id": nid,
                "name": _safe_label(item.get("name"), 16) or nid[-4:],
                "distance_km": round(float(dist), 1) if dist is not None else None,
                "bearing": _enum(
                    item.get("bearing"), {"N", "NE", "E", "SE", "S", "SW", "W", "NW"}, None
                ),
                "hops": _number(item.get("hops"), 0, 15),
            }
        )

    relays_out = []
    for item in relays_in[:10]:
        item = _dict(item)
        nid = _node(item.get("id") or item.get("node"))
        if not nid:
            continue
        relays_out.append(
            {
                "id": nid,
                "name": _safe_label(item.get("name"), 16) or nid[-4:],
                "dependents": int(_number(item.get("dependents"), 0, 10000) or 0),
                "backbone_links": int(_number(item.get("backbone_links"), 0, 10000) or 0),
            }
        )

    next_out = []
    for line in next_in[:6]:
        s = _safe_label(line, 140)
        if s:
            next_out.append(s)

    paths_out = {}
    for k, v in itertools.islice(paths_in.items(), 40):
        nid = _node(k)
        v = _dict(v)
        if not nid:
            continue
        hops_raw = v.get("path") if isinstance(v.get("path"), list) else []
        clean_hops = [_safe_label(h, 12) for h in hops_raw[:10] if _safe_label(h, 12)]
        snr = _number(v.get("min_snr_db"), -100, 100)
        paths_out[nid] = {
            "name": _safe_label(v.get("name"), 16) or nid[-4:],
            "path": clean_hops,
            "hops": int(_number(v.get("hops"), 0, 15) or max(0, len(clean_hops) - 1)),
            "min_snr_db": round(float(snr), 1) if snr is not None else None,
            "count": int(_number(v.get("count"), 0, 100000) or 0),
        }

    max_d = _number(conf.get("max_distance_km"), 0, 21000)
    return {
        "confirmed": {
            "count": int(_number(conf.get("count"), 0, 100000) or 0),
            "max_distance_km": round(float(max_d), 1) if max_d is not None else None,
            "farthest_name": _safe_label(conf.get("farthest_name"), 16),
            "farthest_id": _node(conf.get("farthest_id")),
        },
        "frontier": frontier_out,
        "relays": relays_out,
        "next": next_out,
        "paths": paths_out,
    }


def sanitize(value):
    """Rebuild the complete whitelist, rejecting arbitrary extra keys and text."""
    value = _dict(value)
    stamp = _dict(value.get("timestamp"))
    epoch = _number(stamp.get("epoch"), 0, 253402300799)
    result = {
        "timestamp": {
            "epoch": epoch,
            "utc": None,
            "local": None,
            "probe_age_seconds": _number(stamp.get("probe_age_seconds"), 0, 86400),
        }
    }
    for key in ("utc", "local"):
        text = stamp.get(key)
        try:
            if isinstance(text, str) and len(text) <= 40:
                parsed = dt.datetime.fromisoformat(text)
                if parsed.tzinfo is not None:
                    result["timestamp"][key] = parsed.isoformat()
        except ValueError:
            pass
    vitals = _dict(value.get("vitals"))
    result["vitals"] = {
        key: _number(vitals.get(key))
        for key in (
            "uptime_seconds",
            "load_1m",
            "load_5m",
            "load_15m",
            "ram_total_bytes",
            "ram_available_bytes",
            "ram_used_bytes",
            "swap_total_bytes",
            "swap_used_bytes",
            "root_total_bytes",
            "root_used_bytes",
            "root_free_bytes",
        )
    }
    result["vitals"]["cpu_temp_c"] = _number(vitals.get("cpu_temp_c"), -50, 180)
    power = _dict(value.get("power"))
    result["power"] = {
        "status": _enum(power.get("status"), POWER_STATES),
        "battery_percent": _number(power.get("battery_percent"), 0, 100),
        "load_percent": _number(power.get("load_percent"), 0, 100),
        "watts": _number(power.get("watts"), 0, 100000),
        "runtime_seconds": _number(power.get("runtime_seconds"), 0, 31536000),
        "ups_usb_present": power.get("ups_usb_present")
        if type(power.get("ups_usb_present")) is bool
        else None,
    }
    network = _dict(value.get("network"))
    interface = network.get("interface")
    result["network"] = {
        "interface": interface
        if isinstance(interface, str) and re.fullmatch(r"[A-Za-z0-9_.:-]{1,32}", interface)
        else None,
        "gateway_ipv4": _ipv4(network.get("gateway_ipv4")),
        "tailscale_ipv4": _ipv4(network.get("tailscale_ipv4")),
        "tailscale_state": _enum(
            network.get("tailscale_state"), {"UP", "DOWN", "UNAVAILABLE", "UNKNOWN"}
        ),
        "mqtt_1883": network.get("mqtt_1883") if type(network.get("mqtt_1883")) is bool else None,
        "wan": _enum(network.get("wan"), {"UP", "DOWN", "UNKNOWN"}),
    }
    services = _dict(value.get("services"))
    result["services"] = {
        name: _enum(services.get(name), UNIT_STATES, "unknown")
        for name in (*UNITS, "meshdeck_user")
    }
    result["services"]["failed_count"] = _number(services.get("failed_count"), 0, 100000)
    mesh = _dict(value.get("mesh"))
    pinned = _dict(mesh.get("pinned"))
    result["mesh"] = {
        "local_id": _node(mesh.get("local_id")),
        "connected": mesh.get("connected") is True,
        "mqtt_proxy": _enum(
            mesh.get("mqtt_proxy"), {"connected", "disconnected", "disabled", "unknown"}, "unknown"
        ),
        **{
            key: _number(mesh.get(key), 0, 100000)
            for key in ("node_count", "heard_15m", "heard_1h")
        },
        "pinned": {
            "node_id": _resolved_pinned_node() or _node(pinned.get("node_id")),
            "age_seconds": _number(pinned.get("age_seconds"), 0, 1e12),
            "snr": _number(pinned.get("snr"), -100, 100),
            "rssi": _number(pinned.get("rssi"), -200, 100),
            "hops": _number(pinned.get("hops"), 0, 15),
            "distance_km": _number(pinned.get("distance_km"), 0, 21000),
            "bearing": _enum(
                pinned.get("bearing"), {"N", "NE", "E", "SE", "S", "SW", "W", "NW"}, None
            ),
        },
    }
    result["reach"] = _sanitize_reach(value.get("reach"))
    return result


def encode(snapshot):
    data = json.dumps(sanitize(snapshot), separators=(",", ":"), allow_nan=False).encode("utf-8")
    if len(data) > MAX_BYTES:
        raise ValueError("host status exceeds bounded snapshot size")
    return data


def _read(path, limit=16384):
    try:
        with Path(path).open("rb") as stream:
            return stream.read(limit).decode("utf-8", errors="replace")
    except OSError:
        return ""


def _float(text):
    try:
        value = float(text.strip())
        return value if math.isfinite(value) else None
    except (ValueError, AttributeError):
        return None


def _paths(pattern, count=64):
    return itertools.islice(Path("/").glob(pattern.lstrip("/")), count)


def _vitals():
    result = {"uptime_seconds": _float(_read("/proc/uptime").split(" ")[0])}
    try:
        result.update(zip(("load_1m", "load_5m", "load_15m"), os.getloadavg(), strict=True))
    except OSError:
        pass
    mem = {}
    for line in _read("/proc/meminfo").splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0] in {
            "MemTotal:",
            "MemAvailable:",
            "SwapTotal:",
            "SwapFree:",
        }:
            with_value = _float(parts[1])
            if with_value is not None:
                mem[parts[0][:-1]] = int(with_value * 1024)
    for output, key in (
        ("ram_total_bytes", "MemTotal"),
        ("ram_available_bytes", "MemAvailable"),
        ("swap_total_bytes", "SwapTotal"),
    ):
        result[output] = mem.get(key)
    if "MemTotal" in mem and "MemAvailable" in mem:
        result["ram_used_bytes"] = max(0, mem["MemTotal"] - mem["MemAvailable"])
    if "SwapTotal" in mem and "SwapFree" in mem:
        result["swap_used_bytes"] = max(0, mem["SwapTotal"] - mem["SwapFree"])
    try:
        disk = os.statvfs("/")
        result.update(
            root_total_bytes=disk.f_blocks * disk.f_frsize,
            root_used_bytes=(disk.f_blocks - disk.f_bfree) * disk.f_frsize,
            root_free_bytes=disk.f_bavail * disk.f_frsize,
        )
    except OSError:
        pass
    temps = []
    for path in itertools.chain(
        _paths("sys/class/thermal/thermal_zone*/temp", 32),
        _paths("sys/class/hwmon/hwmon*/temp*_input", 32),
    ):
        device = _read(path.parent / ("type" if path.name == "temp" else "name"), 64).lower()
        label = (
            _read(path.with_name(path.name.replace("_input", "_label")), 64).lower()
            if path.name != "temp"
            else ""
        )
        if not any(
            word in device + label
            for word in (
                "cpu",
                "x86_pkg",
                "coretemp",
                "k10temp",
                "zenpower",
                "package",
                "tctl",
                "tdie",
            )
        ):
            continue
        value = _float(_read(path, 64))
        if value is not None and -50000 <= value <= 180000:
            temps.append(value / 1000)
    result["cpu_temp_c"] = round(max(temps), 1) if temps else None
    return result


def _probe(args, deadline, *, timeout=0.6, limit=8192, user=False):
    remaining = min(timeout, deadline - time.monotonic())
    if remaining <= 0 or not Path(args[0]).is_file():
        return ""
    env = {"PATH": "/usr/bin:/bin", "LANG": "C", "HOME": "/nonexistent"}
    if user:
        env.update(
            XDG_RUNTIME_DIR=f"/run/user/{os.getuid()}",
            DBUS_SESSION_BUS_ADDRESS=f"unix:path=/run/user/{os.getuid()}/bus",
        )
    try:
        child = subprocess.Popen(
            args,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=env,
            close_fds=True,
            start_new_session=True,
        )
    except OSError:
        return ""
    output = bytearray()
    end = time.monotonic() + remaining
    try:
        with selectors.DefaultSelector() as selector:
            selector.register(child.stdout, selectors.EVENT_READ)
            while time.monotonic() < end:
                ready = selector.select(max(0, end - time.monotonic()))
                if not ready:
                    break
                data = os.read(child.stdout.fileno(), min(4096, limit + 1 - len(output)))
                if not data:
                    return (
                        output.decode("utf-8", errors="replace")
                        if child.wait(timeout=0.1) == 0
                        else ""
                    )
                output.extend(data)
                if len(output) > limit:
                    return ""
        return ""
    except (OSError, subprocess.TimeoutExpired):
        return ""
    finally:
        if child.poll() is None:
            try:
                os.killpg(child.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        try:
            child.wait(timeout=0.2)
        except subprocess.TimeoutExpired:
            pass
        child.stdout.close()


def _power(deadline):
    result = {"status": "UNKNOWN", "ups_usb_present": False}
    online = []
    for path in _paths("sys/class/power_supply/*", 16):
        kind = _read(path / "type", 64).strip().lower()
        if kind in {"mains", "usb", "usb_c"}:
            value = _read(path / "online", 8).strip()
            if value in {"0", "1"}:
                online.append(value == "1")
        if kind in {"battery", "ups"}:
            if kind == "ups":
                result["ups_usb_present"] = True
            state = _read(path / "status", 32).strip().lower()
            if state == "discharging":
                result["status"] = "ON_BATTERY"
            elif state in {"charging", "full", "not charging"}:
                result["status"] = "ONLINE"
            result["battery_percent"] = _float(_read(path / "capacity", 64))
            rate = _float(_read(path / "power_now", 64))
            if rate is not None:
                result["watts"] = rate / 1e6
            runtime = _float(_read(path / "time_to_empty_now", 64))
            if runtime is not None:
                result["runtime_seconds"] = runtime
    if any(online):
        result["status"] = "ONLINE"
    elif online and result["status"] == "UNKNOWN":
        result["status"] = "ON_BATTERY"
    # Read only classification fields, never USB serial numbers or full descriptors.
    for path in _paths("sys/bus/usb/devices/*", 64):
        vendor = _read(path / "idVendor", 8).strip().lower()
        product = _read(path / "product", 128).lower()
        if vendor in {"051d", "0764", "0665"} or "ups" in product or "uninterruptible" in product:
            result["ups_usb_present"] = True
    if result.get("battery_percent") is None:
        text = _probe(["/usr/bin/upower", "-d"], deadline, timeout=0.5, limit=12288)
        # Parse only one UPS/battery block, never copy user strings or device IDs.
        for block in text.split("Device:")[1:17]:
            if not re.search(r"^\s*(ups|battery)\s*$", block, re.MULTILINE):
                continue

            def field(name, block=block):
                found = re.search(r"^\s*" + re.escape(name) + r":\s*([^\n]+)", block, re.MULTILINE)
                return found.group(1).strip() if found else ""

            state = field("state")
            if state == "discharging":
                result["status"] = "ON_BATTERY"
            elif state in {"charging", "fully-charged", "pending-charge"}:
                result["status"] = "ONLINE"
            result["battery_percent"] = _float(field("percentage").removesuffix("%"))
            result["watts"] = _float(field("energy-rate").split(" ")[0])
            runtime = field("time to empty").split()
            if len(runtime) == 2 and _float(runtime[0]) is not None:
                scale = {"seconds": 1, "minutes": 60, "hours": 3600}.get(runtime[1])
                if scale:
                    result["runtime_seconds"] = _float(runtime[0]) * scale
            break
    if result.get("battery_percent") is None:
        names = _probe(
            ["/usr/bin/upsc", "-l", "localhost"], deadline, timeout=0.3, limit=512
        ).splitlines()
        name = next(
            (name for name in names[:8] if re.fullmatch(r"[A-Za-z0-9_.-]{1,48}", name)), None
        )
        if name:
            text = _probe(["/usr/bin/upsc", name + "@localhost"], deadline, timeout=0.5, limit=8192)
            fields = dict(line.split(": ", 1) for line in text.splitlines() if ": " in line)
            status = fields.get("ups.status", "").split()
            if "OB" in status:
                result["status"] = "ON_BATTERY"
            elif "OL" in status:
                result["status"] = "ONLINE"
            for key, field in (
                ("battery_percent", "battery.charge"),
                ("load_percent", "ups.load"),
                ("watts", "ups.realpower"),
                ("runtime_seconds", "battery.runtime"),
            ):
                result[key] = _float(fields.get(field, ""))
    return result


def _network(deadline):
    result = {"tailscale_state": "UNAVAILABLE", "wan": "UNKNOWN", "mqtt_1883": None}
    for line in _read("/proc/net/route").splitlines()[1:65]:
        fields = line.split()
        if len(fields) >= 4 and fields[1] == "00000000":
            try:
                if int(fields[3], 16) & 2:
                    result.update(
                        interface=fields[0],
                        gateway_ipv4=socket.inet_ntoa(struct.pack("<I", int(fields[2], 16))),
                    )
                    break
            except (ValueError, OSError, struct.error):
                continue
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            info = fcntl.ioctl(sock.fileno(), 0x8915, struct.pack("256s", b"tailscale0"))
            result["tailscale_ipv4"] = socket.inet_ntoa(info[20:24])
            result["tailscale_state"] = "UP"
    except OSError:
        if Path("/usr/bin/tailscale").exists():
            text = _probe(["/usr/bin/tailscale", "ip", "-4"], deadline, timeout=0.35, limit=64)
            result["tailscale_ipv4"] = _ipv4(text.strip())
            result["tailscale_state"] = "UP" if result["tailscale_ipv4"] else "DOWN"
    tcp = _read("/proc/net/tcp", 65536) + _read("/proc/net/tcp6", 65536)
    if tcp:
        result["mqtt_1883"] = any(
            len(parts := line.split()) >= 4 and parts[1].endswith(":075B") and parts[3] == "0A"
            for line in tcp.splitlines()
        )
    remaining = min(0.6, deadline - time.monotonic())
    if remaining > 0:
        try:
            with socket.create_connection(("1.1.1.1", 443), timeout=remaining):
                result["wan"] = "UP"
        except OSError:
            result["wan"] = "DOWN"
    return result


def _services(deadline):
    result = {}
    text = _probe(
        [
            "/usr/bin/systemctl",
            "show",
            "--no-pager",
            "--property=Id,LoadState,ActiveState",
            *(name + ".service" for name in UNITS),
        ],
        deadline,
        timeout=0.5,
        limit=4096,
    )
    for block in text.split("\n\n"):
        data = dict(line.split("=", 1) for line in block.splitlines() if "=" in line)
        name = data.get("Id", "").removesuffix(".service")
        if name in UNITS:
            result[name] = (
                "not-found"
                if data.get("LoadState") == "not-found"
                else data.get("ActiveState", "unknown")
            )
    text = _probe(
        [
            "/usr/bin/systemctl",
            "--user",
            "show",
            "meshdeck.service",
            "--property=LoadState,ActiveState",
            "--no-pager",
        ],
        deadline,
        timeout=0.4,
        limit=512,
        user=True,
    )
    data = dict(line.split("=", 1) for line in text.splitlines() if "=" in line)
    if data:
        result["meshdeck_user"] = (
            "not-found"
            if data.get("LoadState") == "not-found"
            else data.get("ActiveState", "unknown")
        )
    text = _probe(
        ["/usr/bin/systemctl", "show", "--property=NFailedUnits", "--no-pager"],
        deadline,
        timeout=0.4,
        limit=64,
    )
    if text.startswith("NFailedUnits="):
        result["failed_count"] = _float(text.partition("=")[2])
    return result


def _coords(node):
    pos = _dict(node.get("position"))
    try:
        lat = float(pos["latitude"]) if "latitude" in pos else float(pos["latitudeI"]) / 1e7
        lon = float(pos["longitude"]) if "longitude" in pos else float(pos["longitudeI"]) / 1e7
        if math.isfinite(lat) and math.isfinite(lon) and -90 <= lat <= 90 and -180 <= lon <= 180:
            return lat, lon
    except (KeyError, TypeError, ValueError):
        pass
    return None


def distance_bearing(base, target):
    first, second = _coords(base), _coords(target)
    if not first or not second:
        return None, None
    lat1, lon1, lat2, lon2 = map(math.radians, (*first, *second))
    delta = lon2 - lon1
    a = (
        math.sin((lat2 - lat1) / 2) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin(delta / 2) ** 2
    )
    distance = 6371 * 2 * math.atan2(math.sqrt(max(0, a)), math.sqrt(max(0, 1 - a)))
    angle = (
        math.degrees(
            math.atan2(
                math.sin(delta) * math.cos(lat2),
                math.cos(lat1) * math.sin(lat2) - math.sin(lat1) * math.cos(lat2) * math.cos(delta),
            )
        )
        + 360
    ) % 360
    return round(distance, 3), ("N", "NE", "E", "SE", "S", "SW", "W", "NW")[
        int((angle + 22.5) // 45) % 8
    ]


def mesh_summary(snapshot=None):
    snapshot = _dict(snapshot)
    nodes = snapshot.get("nodes")
    nodes = nodes[:10000] if isinstance(nodes, list) else []
    nodes = [node for node in nodes if isinstance(node, dict)]
    now = time.time()

    def age(node):
        stamp = _number(node.get("last_heard"), 0, now + 300)
        return max(0, now - stamp) if stamp is not None else None

    ages = [value for node in nodes if (value := age(node)) is not None]
    pin_id = _resolved_pinned_node()
    base = next((node for node in nodes if node.get("id") == snapshot.get("local_id")), {})
    target = next((node for node in nodes if pin_id and node.get("id") == pin_id), {})
    distance, direction = distance_bearing(base, target)
    return {
        "local_id": snapshot.get("local_id"),
        "connected": snapshot.get("connected") is True,
        "mqtt_proxy": snapshot.get("mqtt_proxy", "unknown"),
        "node_count": len(nodes),
        "heard_15m": sum(value <= 900 for value in ages),
        "heard_1h": sum(value <= 3600 for value in ages),
        "pinned": {
            "node_id": pin_id,
            "age_seconds": age(target),
            "snr": target.get("snr"),
            "rssi": target.get("rssi"),
            "hops": target.get("hops"),
            "distance_km": distance,
            "bearing": direction,
        },
    }


def collect(mesh_snapshot=None):
    """Collect a safe snapshot; missing probes are represented honestly as unknown."""
    global _CACHE, _CACHE_TIME
    now = time.monotonic()
    # One collector refreshes at a time; other callers use the last bounded values.
    if (_CACHE is None or now - _CACHE_TIME >= 10) and _CACHE_LOCK.acquire(blocking=False):
        try:
            deadline = time.monotonic() + 2.5
            data = {
                "power": _power(deadline),
                "services": _services(deadline),
                "network": _network(deadline),
            }
            _CACHE, _CACHE_TIME = data, time.monotonic()
        finally:
            _CACHE_LOCK.release()
    current = dt.datetime.now(dt.UTC)
    result = {
        **(_CACHE or {}),
        "timestamp": {
            "utc": current.isoformat(),
            "local": current.astimezone().isoformat(),
            "epoch": current.timestamp(),
            "probe_age_seconds": max(0, time.monotonic() - _CACHE_TIME)
            if _CACHE is not None
            else None,
        },
        "vitals": _vitals(),
        "mesh": mesh_summary(mesh_snapshot),
        "reach": _dict(mesh_snapshot).get("reach") or {},
    }
    return sanitize(result)
