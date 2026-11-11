"""Install the five bounded telemetry run words without replacing personal scripts."""

from __future__ import annotations

import argparse
import contextlib
import itertools
import json
import os
import secrets

from meshdeck import shell_scripts

# Every installed file is self-contained: only its selected source enters bwrap.
_COMMON = """#!/usr/bin/python3
import json
import math
from pathlib import Path

try:
    with open('/run/host-status.json', encoding='utf-8') as stream:
        raw = stream.read(8192)
    data = json.loads(raw) if len(raw.encode()) < 8192 else {}
    if not isinstance(data, dict):
        data = {}
except (OSError, ValueError):
    data = {}

def section(name):
    value = data.get(name)
    return value if isinstance(value, dict) else {}

def num(value):
    return value if type(value) in (int, float) and math.isfinite(value) else None

def fmt(value, decimals=0):
    value = num(value)
    return '?' if value is None else f'{value:.{decimals}f}'

def age(value):
    value = num(value)
    if value is None or value < 0:
        return '?'
    if value >= 86400:
        return str(int(value // 86400)) + 'd'
    if value >= 3600:
        return str(int(value // 3600)) + 'h'
    if value >= 60:
        return str(int(value // 60)) + 'm'
    return str(int(value)) + 's'

def emit(text):
    # ASCII values, bounded including newline; leaves room for status and RF label.
    print(text.encode('ascii', errors='replace')[:143].decode('ascii'))
"""

_BODIES = {
    "vitals": """v = section('vitals')
try:
    if num(v.get('uptime_seconds')) is None:
        v['uptime_seconds'] = float(Path('/proc/uptime').read_text().split()[0])
    if num(v.get('load_1m')) is None:
        v['load_1m'] = float(Path('/proc/loadavg').read_text().split()[0])
    mem = {}
    for line in Path('/proc/meminfo').read_text().splitlines():
        fields = line.split()
        if len(fields) > 1 and fields[0] in (
            'MemTotal:', 'MemAvailable:', 'SwapTotal:', 'SwapFree:'
        ):
            mem[fields[0][:-1]] = int(fields[1]) * 1024
    for out, key in [('ram_total_bytes', 'MemTotal'), ('ram_available_bytes', 'MemAvailable')]:
        if num(v.get(out)) is None:
            v[out] = mem.get(key)
    if (num(v.get('ram_used_bytes')) is None and v.get('ram_total_bytes') is not None
            and v.get('ram_available_bytes') is not None):
        v['ram_used_bytes'] = max(0, v['ram_total_bytes'] - v['ram_available_bytes'])
    if num(v.get('swap_used_bytes')) is None and 'SwapTotal' in mem and 'SwapFree' in mem:
        v['swap_used_bytes'] = max(0, mem['SwapTotal'] - mem['SwapFree'])
except (OSError, ValueError, IndexError):
    pass

def gib(key):
    value = num(v.get(key))
    return '?' if value is None else fmt(value / 1073741824, 1)

def percent(used, total):
    a, b = num(v.get(used)), num(v.get(total))
    return '?' if a is None or b is None or b <= 0 else fmt(100 * a / b)

emit(f"UP:{age(v.get('uptime_seconds'))} LD:{fmt(v.get('load_1m'),1)} "
     f"CPU:{fmt(v.get('cpu_temp_c'))}C RAM:{gib('ram_used_bytes')}/{gib('ram_total_bytes')}G"
     f"({percent('ram_used_bytes','ram_total_bytes')}%) SWP:{gib('swap_used_bytes')}G "
     f"DISK:{gib('root_used_bytes')}/{gib('root_total_bytes')}G"
     f"({percent('root_used_bytes','root_total_bytes')}%)")
""",
    "pwr": """p = section('power')
state = p.get('status')
state = state if state in ('ONLINE', 'ON_BATTERY') else 'UNKNOWN'
load = (fmt(p.get('load_percent')) + '%' if num(p.get('load_percent')) is not None
        else fmt(p.get('watts'), 1) + 'W')
usb = ' UPS:USB' if p.get('ups_usb_present') is True else ''
emit(f"PWR:{state} BAT:{fmt(p.get('battery_percent'))}% "
     f"EST:{age(p.get('runtime_seconds'))} LOAD:{load}{usb}")
""",
    "net": """n = section('network')
def token(key, limit=18):
    value = n.get(key)
    return str(value)[:limit] if isinstance(value, str) else '?'
wan = n.get('wan') if n.get('wan') in ('UP', 'DOWN') else '?'
mqtt = 'UP' if n.get('mqtt_1883') is True else 'DOWN' if n.get('mqtt_1883') is False else '?'
ts = token('tailscale_state', 11)
if n.get('tailscale_ipv4'):
    ts += '/' + token('tailscale_ipv4', 15)
emit(f"WAN:{wan} GW:{token('gateway_ipv4',15)} TS:{ts} "
     f"MQTT:1883({mqtt}) IF:{token('interface',16)}")
""",
    "mesh": """m = section('mesh')
p = m.get('pinned') if isinstance(m.get('pinned'), dict) else {}
local = m.get('local_id') if isinstance(m.get('local_id'), str) else '?'
distance = fmt(p.get('distance_km'), 1) + 'km' if num(p.get('distance_km')) is not None else '?km'
bearing = p.get('bearing') if p.get('bearing') in ('N','NE','E','SE','S','SW','W','NW') else ''
emit(f"ROOK:{local[:9]} NODES:{fmt(m.get('node_count'))}({fmt(m.get('heard_1h'))}<1h) "
     f"DDM1:{fmt(p.get('rssi'))}dBm/{fmt(p.get('snr'),1)}dB {age(p.get('age_seconds'))} ago "
     f"{distance}{bearing} H:{fmt(p.get('hops'))}")
""",
    "reach": """r = section('reach')
c = r.get('confirmed') if isinstance(r.get('confirmed'), dict) else {}
f = r.get('frontier') if isinstance(r.get('frontier'), list) else []
rl = r.get('relays') if isinstance(r.get('relays'), list) else []
p = r.get('paths') if isinstance(r.get('paths'), dict) else {}
md = c.get('max_distance_km')
far = str(c.get('farthest_name') or c.get('farthest_id') or 'none')
if num(md) is not None:
    far += '@' + fmt(md, 1) + 'km'
emit(f"REACH:{fmt(c.get('count'))} FAR:{far} "
     f"FRONTIER:{len(f)} RELAYS:{len(rl)} PATHS:{len(p)}")
""",
    "frontier": """r = section('reach')
items = r.get('frontier') if isinstance(r.get('frontier'), list) else []
if not items:
    emit("FRONTIER: none")
else:
    parts = []
    for it in items[:4]:
        if not isinstance(it, dict):
            continue
        nm = str(it.get('name') or it.get('id') or '?')[:10]
        dk = it.get('distance_km')
        d = fmt(dk, 1) + 'km' if num(dk) is not None else '?km'
        b = str(it.get('bearing') or '')
        h = 'H' + str(int(it['hops'])) if num(it.get('hops')) is not None else 'H?'
        parts.append(f"{nm}:{d}{b}({h})")
    emit("FRONTIER " + " | ".join(parts))
""",
    "relays": """r = section('reach')
items = r.get('relays') if isinstance(r.get('relays'), list) else []
if not items:
    emit("RELAYS: none")
else:
    parts = []
    for it in items[:4]:
        if not isinstance(it, dict):
            continue
        nm = str(it.get('name') or it.get('id') or '?')[:10]
        dep = fmt(it.get('dependents'))
        bb = fmt(it.get('backbone_links'))
        parts.append(f"{nm}:{dep}dep/{bb}bb")
    emit("RELAYS " + " | ".join(parts))
""",
    "next": """r = section('reach')
items = r.get('next') if isinstance(r.get('next'), list) else []
if not items:
    emit("NEXT: no immediate actions")
else:
    emit("NEXT: " + " ; ".join(str(x) for x in items[:2]))
""",
    "path": """import sys
r = section('reach')
paths = r.get('paths') if isinstance(r.get('paths'), dict) else {}
q = (sys.argv[1].strip().lower() if len(sys.argv) > 1 else '')
if not q:
    emit(f"PATHS:{len(paths)} cached. Usage: !sh .path NODE")
else:
    match = None
    for nid, info in paths.items():
        if not isinstance(info, dict):
            continue
        nm = str(info.get('name') or '').lower()
        if q == nid.lower() or nid.lower().endswith(q.lstrip('!')) or (nm and q in nm):
            match = (nid, info)
            break
    if not match:
        emit(f"PATH {q[:16]}: no backbone path recorded")
    else:
        nid, info = match
        chain = '>'.join(str(x) for x in (info.get('path') or [])[:6]) or nid
        ms = info.get('min_snr_db')
        snr = fmt(ms, 1) + 'dB' if num(ms) is not None else '?dB'
        nm_lbl = info.get('name') or nid
        emit(f"PATH {nm_lbl}: {chain} "
             f"({fmt(info.get('hops'))}h min:{snr} {fmt(info.get('count'))}x)")
""",
    "svcs": """s = section('services')
def state(name):
    value = s.get(name)
    if name == 'meshdeck' and value in (None, 'not-found', 'unknown'):
        value = s.get('meshdeck_user')
    return {'active':'UP','inactive':'DOWN','failed':'FAIL','activating':'START',
            'deactivating':'STOP','not-found':'NA'}.get(value,'?')
emit(f"meshdeck:{state('meshdeck')} mosquitto:{state('mosquitto')} "
     f"tailscaled:{state('tailscaled')} ssh:{state('ssh')} failed:{fmt(s.get('failed_count'))}")
""",
}

SOURCES = {name: _COMMON + body for name, body in _BODIES.items()}


def install(directory=None):
    """Atomically publish missing starter scripts only; preserve hello and operator edits."""
    installed, kept = [], []
    with shell_scripts._directory(directory, create=True) as (fd, path):
        entries = shell_scripts._entries(fd)
        with os.scandir(fd) as scan:
            count = sum(1 for _ in itertools.islice(scan, shell_scripts.MAX_ENTRIES + 1))
        required = sum(name not in entries for name in SOURCES)
        if count + required > shell_scripts.MAX_ENTRIES:
            raise shell_scripts.ScriptError("Starter pack exceeds the library entry limit")
        for name, source in SOURCES.items():
            if name in entries:
                kept.append(name)
                continue
            temporary = ".starter-" + secrets.token_hex(8)
            output = os.open(
                temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd
            )
            try:
                with os.fdopen(output, "w", encoding="utf-8") as stream:
                    stream.write(source)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.link(
                    temporary, name + ".py", src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False
                )
                os.fsync(fd)
                installed.append(name)
            finally:
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(temporary, dir_fd=fd)
    return {"installed": installed, "kept": kept, "directory": str(path)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--install", action="store_true", required=True)
    parser.add_argument("--directory")
    args = parser.parse_args(argv)
    try:
        print(json.dumps(install(args.directory), indent=2))
    except (OSError, shell_scripts.ScriptError) as exc:
        parser.exit(2, f"Starter installation refused: {exc}\n")


if __name__ == "__main__":
    main()
