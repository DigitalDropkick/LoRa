"""Side-by-side, read-only private receivers. Never combines the primary relay and slice counts."""

from __future__ import annotations

import datetime as dt
import re
import sqlite3
import time
from collections import defaultdict
from itertools import pairwise
from statistics import median
from zoneinfo import ZoneInfo

from .pocket_evidence import originals, stamp

NAME = re.compile(r"[a-z][a-z0-9_-]{0,31}")
ADDRESS = re.compile(r"(?:[0-9A-F]{2}:){5}[0-9A-F]{2}")
BLE = "Bluetooth LE"
WIFI = "Android Wi-Fi"
FRESH = {BLE: "advertisement", WIFI: "platform_update"}
TZ = ZoneInfo("America/New_York")
SPAN = 60_000
BIN = 10_000
LIMIT = 16000


def catalog(root):
    base = root.folder / "receivers"
    if not base.is_dir() or base.is_symlink():
        return {}
    choices = {}
    for path in sorted(base.iterdir()):
        index = path / "history.sqlite3"
        if (
            NAME.fullmatch(path.name)
            and not path.is_symlink()
            and index.is_file()
            and not index.is_symlink()
        ):
            choices[path.name] = type(root)(path)
    return choices


def select(root, name):
    if not name or name not in (items := catalog(root)):
        raise ValueError("Unknown receiver")
    return items[name]


def summary(reader, now):
    with reader.open() as db:
        db.execute("BEGIN")
        row = db.execute(
            "SELECT started,ended,received,rows,issues,sequence,series FROM collector_slice "
            "ORDER BY ended DESC LIMIT 1"
        ).fetchone()
        if row is None:
            return {"state": "awaiting first receipt"}
        total, rows, latest = db.execute(
            "SELECT count(*),sum(rows),max(received) FROM collector_slice"
        ).fetchone()
        n = db.execute(
            "SELECT count(*) FROM collector_slice WHERE series=? AND sequence>0", (row["series"],)
        ).fetchone()[0]
        fresh = {}
        for src, category in FRESH.items():
            fresh[src] = db.execute(
                "SELECT max(journal) FROM reading WHERE source=? AND category=?", (src, category)
            ).fetchone()[0]
        age = now - row["ended"]
        return {
            "state": "check phone clock"
            if age < -30000
            else "last recording over 20 min old"
            if age > 1200000
            else "recent archive",
            "archives": total,
            "rows": rows,
            "received": latest,
            "fresh": fresh,
            "latest": {
                k: row[k] for k in ("started", "ended", "received", "rows", "issues", "sequence")
            },
            "missing": max(0, row["sequence"] - n),
        }


def inventory(root):
    now = time.time_ns() // 1_000_000
    stations = []
    for name, reader in catalog(root).items():
        try:
            detail = summary(reader, now)
        except (ValueError, OSError, sqlite3.Error):
            detail = {"state": "history unavailable"}
        stations.append({"name": name, **detail})
    return {"stations": stations, "now": now}


def mark(raw):
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}(:[0-9]{2})?", raw):
        raise ValueError("Enter Eastern time")
    value = dt.datetime.fromisoformat(raw).replace(tzinfo=TZ)
    if (
        value.year < 2000
        or value.year > 2100
        or value.utcoffset() != value.replace(fold=1).utcoffset()
    ):
        raise ValueError("Invalid or ambiguous time")
    return int(value.timestamp() * 1000)


def samples(db, src, start, offset):
    # Only compressed originals in the selected minute. Bound CPU even on a crowded receiver.
    read = originals(db, private=True)
    grouped = defaultdict(lambda: defaultdict(list))
    excluded = 0
    count = 0
    last = None
    installed = None
    lo = start + offset
    rows = db.execute(
        "SELECT r.id,r.installation,r.address,r.journal,r.rssi,r.session,s.started,s.ended "
        "FROM reading r JOIN survey s USING(installation,session) "
        "WHERE r.source=? AND r.category=? AND r.journal>=? AND r.journal<? "
        "AND s.kind='field_run' ORDER BY r.block,r.offset LIMIT ?",
        (src, FRESH[src], lo, lo + SPAN, LIMIT + 1),
    )
    for index, r in enumerate(rows):
        if index == LIMIT:
            raise ValueError("Too many records in one minute")
        if installed and installed != r["installation"]:
            raise ValueError("Mixed receivers")
        installed = r["installation"]
        v = read(r["id"], installed)
        t = r["journal"]
        mhz = v.get("mhz") if isinstance(v, dict) and src == WIFI else 0
        if (
            not isinstance(v, dict)
            or v.get("at") != t
            or v.get("session") != r["session"]
            or r["ended"] is None
            or not r["started"] <= t < r["ended"]
            or v.get("src") != src
            or v.get("class") != FRESH[src]
            or not ADDRESS.fullmatch(r["address"])
            or str(v.get("addr", "")).upper() != r["address"]
            or type(v.get("rssi")) is not int
            or v["rssi"] != r["rssi"]
            or not -127 <= v["rssi"] < 0
            or src == WIFI
            and (type(mhz) is not int or mhz <= 0)
            or type(v.get("wall_change_ms")) is int
            and abs(v["wall_change_ms"]) >= 2000
        ):
            excluded += 1
            continue
        grouped[r["address"], mhz][(t - lo) // BIN].append(v["rssi"])
        count += 1
        last = max(last or 0, t - offset)
    return grouped, {"count": count, "excluded": excluded, "last": last}, installed


def phase(a, b):
    def describe(data):
        levels = [v for vs in data.values() for v in vs]
        center = median(levels) if levels else None
        return {
            "samples": len(levels),
            "median": center,
            "mad": median(abs(x - center) for x in levels) if levels else None,
        }

    common = sorted(a.keys() & b.keys())
    delta = [median(a[k]) - median(b[k]) for k in common]
    return {
        "a": describe(a),
        "b": describe(b),
        "paired": len(common),
        "contrast": median(delta) if delta else None,
    }


def compare(root, params):
    """Three stationary one-minute stops. Never match names, enroll devices or estimate range."""
    left, right = params.get("a"), params.get("b")
    src = params.get("source", BLE)
    marks = [mark(params.get(k, "")) for k in ("first", "away", "back")]
    offset = int(params.get("b_minus_a_ms", 0))
    if (
        abs(offset) > 30000
        or left == right
        or src not in FRESH
        or any(y - x < SPAN for x, y in pairwise(marks))
        or marks[-1] - marks[0] > 86400000
    ):
        raise ValueError("Invalid walk")
    windows = []
    receivers = []
    for name, shift in ((left, 0), (right, offset)):
        with select(root, name).open() as db:
            db.execute("BEGIN")
            bins = [samples(db, src, t, shift) for t in marks]
            windows.append(bins)
            receivers.append({ident for _, _, ident in bins if ident})
    if receivers[0] & receivers[1] or any(len(group) > 1 for group in receivers):
        raise ValueError("Receiver identities overlap")
    labels = set().union(*(x[0] for series in windows for x in series))
    candidates = []
    for key in sorted(labels):
        phases = [
            phase(a[0].get(key, {}), b[0].get(key, {})) for a, b in zip(*windows, strict=True)
        ]
        shifts = None
        if min(p["paired"] for p in phases) >= 2:
            start, away, back = (p["contrast"] for p in phases)
            shifts = [start - away, back - away]
        candidates.append({"address": key[0], "mhz": key[1], "phases": phases, "changes": shifts})
    candidates.sort(
        key=lambda r: (
            r["changes"] is not None,
            min(r["changes"] or [0]),
            sum(p["paired"] for p in r["phases"]),
        ),
        reverse=True,
    )
    return {
        "a": left,
        "b": right,
        "source": src,
        "times": marks,
        "b_minus_a_ms": offset,
        "coverage": [[entry[1] for entry in series] for series in windows],
        "rows": candidates[:250],
        "omitted": max(0, len(candidates) - 250),
    }


def report(root, params):
    if params is None:
        entries = inventory(root)["stations"]
        if not entries:
            print("No separate station archives received.")
        for row in entries:
            print(row["name"], "·", row["state"])
            if "latest" in row:
                last = row["latest"]
                print(
                    "  Last recording",
                    stamp(last["ended"]),
                    "· receipt",
                    stamp(last["received"]),
                    "· rows",
                    last["rows"],
                    "· limitations",
                    last["issues"],
                    "· missing earlier slices",
                    row["missing"],
                )
                print(
                    "  Last fresh", " · ".join(f"{s} {stamp(t)}" for s, t in row["fresh"].items())
                )
        return
    result = compare(root, params)
    print("One-minute stops ·", result["a"], "minus", result["b"], "·", result["source"])
    print("Two changes in dB relative to the middle stop. Shared ten-second bins only.")
    print("Separate exact interfaces. No identity, distance or direction is established.")
    for row in result["rows"]:
        print(row["address"], row["mhz"] or "", row["changes"] or "insufficient pairs")
        for p in row["phases"]:
            print(
                "  A/B counts",
                p["a"]["samples"],
                p["b"]["samples"],
                "medians dBm",
                p["a"]["median"],
                p["b"]["median"],
                "paired bins",
                p["paired"],
                "dB",
                p["contrast"],
            )
    if result["omitted"]:
        print("Additional interfaces omitted", result["omitted"])
