"""Measurement-clock trend for one exact saved interface. No model of movement."""

import statistics
import time
from collections import Counter, deque
from itertools import pairwise

from .pocket_environment import available, checked
from .pocket_evidence import originals, stamp

WINDOWS = (10, 30, 60, 120, 180)
SPAN = 360000
CAP = 4096
TYPES = {
    "Bluetooth LE": ("advertisement", 30000),
    "Bluetooth Classic": ("classic_response", 45000),
    "Native Wi-Fi": ("beacon", 20000),
    "Android Wi-Fi": ("platform_update", 90000),
}


def scope(src, raw):
    mode = {
        "Android Wi-Fi": "managed",
        "Native Wi-Fi": "native",
        "Bluetooth Classic": "inquiry",
    }.get(src)
    if not mode:
        mode = raw.get("ble_request")
        if mode not in ("balanced", "low_power"):
            mode = "unreported"
    mhz = raw.get("mhz")
    band = "unreported"
    if src.startswith("Bluetooth"):
        band = "2.4 GHz"
    elif type(mhz) is int:
        for lo, hi, label in (
            (2400, 2500, "2.4 GHz"),
            (4900, 5924, "5 GHz"),
            (5925, 7125, "6 GHz"),
        ):
            if lo <= mhz <= hi:
                band = label
    return (mode, band, raw.get("receiver_id") or "Pocket handset")


def stats(points):
    n = len(points)
    values = sorted(p[1] for p in points)
    result = {"n": n, "occupied": len({p[0] // 1000 for p in points})}
    if n:
        result.update(
            low=values[0],
            high=values[-1],
            median=statistics.median(values),
            iqr=values[3 * n // 4] - values[(n - 1) // 4],
        )
    return result


def summary(label, stats):
    text = f"{label} · {stats['n']} samples · {stats['occupied']} occupied seconds"
    if stats["n"]:
        text += f" · median {stats['median']:g} dBm · IQR {stats['iqr']:g} dB"
        text += f" · {stats['low']} to {stats['high']} dBm"
    return text


def marker(src, raw):
    detail = str(raw.get("detail", "")).lower()
    state = raw.get("state")
    if state in ("coverage", "scan_failure"):
        if src == "Bluetooth LE" and "classic" in detail:
            return "Classic inquiry boundary", True
        if src == "Android Wi-Fi" and "native" in detail:
            return "Native Wi-Fi reservation boundary", True
        if state == "scan_failure" or any(k in detail for k in ("suspend", "error", "paused")):
            return "Receiver interruption", True
    motion = raw.get("receiver_context")
    if isinstance(motion, dict) and (
        motion.get("motion") == "variation"
        or motion.get("tilt") == "changed"
        or motion.get("clock_change")
    ):
        return "Receiver motion, tilt or clock change", True
    if raw.get("native_reserved"):
        return "Native Wi-Fi reserved", src == "Android Wi-Fi"
    return None


def events(db, row, original, end):
    inst, sid, src = row["installation"], row["session"], row["source"]
    sessions = [sid]
    if src != "Bluetooth LE" and available(db, "context"):
        keys = db.execute(
            "SELECT ident FROM context WHERE installation=? AND kind='receipt' "
            "AND ident GLOB 'coverage-owner/*' AND substr(ident,-length(?))=? LIMIT 2",
            (inst, "/" + sid, "/" + sid),
        ).fetchall()
        if len(keys) == 1:
            prefix = keys[0][0][: -len(sid)]
            sessions.extend(
                v[0][len(prefix) :]
                for v in db.execute(
                    "SELECT ident FROM context WHERE installation=? AND kind='receipt' "
                    "AND ident GLOB 'coverage-owner/*' AND substr(ident,1,length(?))=? "
                    "AND ident<>? LIMIT 64",
                    (inst, prefix, prefix, keys[0][0]),
                )
            )
        elif len(keys) > 1:
            yield end, "Conflicting receiver ownership", True
    marks = db.execute(
        "SELECT id,session,journal FROM reading WHERE installation=? "
        "AND session IN (" + ",".join("?" for _ in sessions) + ") AND category='receipt' "
        "AND journal>? AND journal<=? ORDER BY journal DESC LIMIT 513",
        (inst, *sessions, end - SPAN, end),
    )
    for i, (ident, owner, at) in enumerate(marks):
        if i == 512:
            yield end, "Limited receiver history", True
            break
        raw = original(ident, inst) or {}
        if owner != sid and raw.get("state") != "sweep_health":
            continue
        value = marker(src, raw)
        if value:
            yield at, *value
    for (at,) in db.execute(
        "SELECT ended FROM survey WHERE installation=? AND session=? AND ended>? AND ended<=?",
        (inst, sid, end - SPAN, end),
    ):
        yield at, "Receiver stopped", True


def compute(src, measurements, marks, end, seconds):
    width = seconds * 1000
    tolerance = min(width, TYPES[src][1])
    points = sorted(measurements.items())
    gaps = sorted(t for t, label, stop in marks if stop)

    def blocked(a, b):
        return any(a < t <= b for t in gaps)

    last = None
    breaks = largest = 0
    rolling = deque()
    occupied = Counter()
    since = end - SPAN
    trace = []
    for t, dbm in points:
        gap = last is not None and (t - last > tolerance or blocked(last, t))
        if last is not None:
            largest = max(largest, t - last)
        if gap:
            breaks += 1
            since = t - 1
            rolling.clear()
            occupied.clear()
        while rolling and rolling[0][0] <= t - width:
            old = rolling.popleft()[0] // 1000
            occupied[old] -= 1
            if not occupied[old]:
                del occupied[old]
        rolling.append((t, dbm))
        occupied[t // 1000] += 1
        median = statistics.median(v for _, v in rolling) if len(occupied) >= 3 else None
        trace.append([t, dbm, median, gap])
        last = t
    current = stats([x for x in points if x[0] > max(since, end - width)])
    previous = strongest = None
    for hi in range(end, end - SPAN + width - 1, -width):
        block = [x for x in points if hi - width < x[0] <= hi]
        times = [hi - width, *(x[0] for x in block), hi]
        values = stats(block)
        if (
            values["occupied"] < 3
            or blocked(hi - width, hi)
            or max(b - a for a, b in pairwise(times)) > tolerance
        ):
            previous = None
            continue
        if previous and previous[0] - block[-1][0] <= tolerance:
            delta = previous[1] - values["median"]
            if strongest is None or abs(delta) > abs(strongest):
                strongest = delta
        previous = (block[0][0], values["median"])
    return {
        "points": trace,
        "total": stats(points),
        "recent": current,
        "change": strongest,
        "breaks": breaks,
        "largest_gap_ms": largest if len(points) > 1 else None,
        "interrupted": last is None or end - last > tolerance or blocked(last, end),
    }


def collect(db, row, seconds, join, site):
    src = row["source"]
    if src not in TYPES or row["category"] not in (TYPES[src][0], "platform_cache"):
        return None
    if seconds not in WINDOWS:
        raise ValueError("Invalid signal window")
    end, inst = row["journal"], row["installation"]
    if not row["address"] or not row["session"] or type(end) is not int or end <= 0:
        return None
    raw = row["original"].get("measurement", {}).get("retained_original")
    if not isinstance(raw, dict) or raw.get("at") != end:
        return {"lines": ["Original measurement time unavailable · range unavailable."]}
    key = scope(src, raw)
    sample = originals(db, private=True)
    marks = list(events(db, row, sample, end))
    rows = db.execute(
        "SELECT r.id,r.journal,r.category"
        + join
        + "WHERE r.installation=? AND r.session=? AND r.source=? AND r.address=? AND r.receiver=? "
        "AND r.journal>? AND r.journal<=? AND " + site + " IS ? "
        "ORDER BY r.journal DESC,r.cursor DESC LIMIT ?",
        (
            inst,
            row["session"],
            src,
            row["address"],
            row["receiver"],
            end - SPAN,
            end,
            row["site"],
            CAP + 1,
        ),
    )
    points = {}
    conflict = set()
    excluded = 0
    limited = False
    screens = {}
    reports = {}
    for i, (ident, at, kind) in enumerate(rows):
        if i == CAP:
            limited = True
            break
        r = sample(ident, inst)
        if (
            not r
            or r.get("at") != at
            or r.get("session") != row["session"]
            or r.get("src") != src
            or str(r.get("addr", "")).upper() != row["address"]
            or scope(src, r) != key
        ):
            continue
        if kind == "platform_cache":
            marks.append((at, "Stale framework result", False))
        if "wall_change_ms" in r:
            marks.append((at, "Clock change", True))
            continue
        level = r.get("rssi")
        wifi = src.endswith("Wi-Fi")
        if (
            kind != TYPES[src][0]
            or r.get("class") != kind
            or type(level) is not int
            or (
                wifi
                and (
                    not -127 < level < 0
                    or r.get("role") not in (None, "", "advertising_wifi")
                    or r.get("address_role") not in (None, "", "access point BSSID")
                )
            )
            or (not wifi and not -127 <= level <= 126)
        ):
            excluded += 1
            continue
        if at in points and points[at] != level:
            conflict.add(at)
        points[at] = level
        if (
            r.get("screen_state_basis") == "callback"
            and type(r.get("callback_ms")) is int
            and r["callback_ms"] > 0
            and type(r.get("screen_off")) is bool
        ):
            screens[at] = "off" if r["screen_off"] else "on"
        if wifi:
            ad = r.get("advertisement") or r
            value = checked(ad.get("bss_load"))
            if (
                value["state"] == "reported"
                and ad.get("information_elements_complete") is not False
            ):
                reports[at] = (value["stations"], value["utilization_255"])
    for t in conflict:
        del points[t]
        reports.pop(t, None)
        marks.append((t, "Conflicting samples", True))
    result = compute(src, points, marks, end, seconds)
    change = result["change"]
    word = (
        "insufficient coverage"
        if change is None
        else "unchanged"
        if change == 0
        else f"{abs(change):g} dB " + ("stronger" if change > 0 else "weaker")
    )
    lines = [
        f"Same saved session · {key[2]} · {key[1]} · mode {key[0]}",
        summary("Six minutes", result["total"]),
        summary(f"{seconds} s", result["recent"]),
    ]
    if points:
        t = max(points)
        age = time.time_ns() // 1000000 - t
        detail = f"Last raw {points[t]} dBm · {stamp(t)} · " + (
            f"{age // 1000} s ago" if age >= 0 else "check clock"
        )
        if src == "Bluetooth LE":
            detail += " · screen at callback " + screens.get(t, "unavailable")
        lines.insert(1, detail)
    if result["interrupted"]:
        lines.append("Coverage gap · current signal unavailable")
    elif result["recent"]["occupied"] < 3:
        lines.append("Rolling trend pending · need 3 occupied seconds")
    lines.append(f"Strongest adjacent {seconds} s change · {word}")
    lines.append(
        f"{result['breaks']} breaks · {excluded} excluded · {len(conflict)} conflicts"
        + (" · limited history" if limited else "")
    )
    if marks:
        lines.append(" · ".join(sorted({label for t, label, gap in marks})))
    if reports:
        count, busy = zip(*reports.values(), strict=True)
        lines.append(
            f"BSSID · {len(count)} dated reports · {min(count)}–{max(count)} associated "
            f"stations · {100 * min(busy) / 255:.1f}–{100 * max(busy) / 255:.1f}% channel busy. "
            "Repeated reports can share a measurement window."
        )
    lines.append(
        "Range unavailable · historical placement unconfirmed. "
        "Signal variation alone does not establish movement."
    )
    return dict(
        result, lines=lines, marks=marks, window=seconds, end=end, span=SPAN, limited=limited
    )
