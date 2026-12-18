"""Two time slices from one read-only snapshot. No current archive backfill."""

import math
import sqlite3
import time
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path
from statistics import median

from meshdeck.field import POCKET, fixes, groups
from meshdeck.station_history import NODE, finite, packet, unpack

BASES = ("rook", "solar")
LIMIT = 25000


def mid(values):
    vals = [v for v in values if finite(v)]
    return round(median(vals), 2) if vals else None


def sector(a, b):
    x, y = map(math.radians, a)
    u, v = map(math.radians, b)
    d = v - y
    az = math.degrees(
        math.atan2(
            math.sin(d) * math.cos(u),
            math.cos(x) * math.sin(u) - math.sin(x) * math.cos(u) * math.cos(d),
        )
    )
    km = 12742 * math.asin(
        min(
            1,
            math.sqrt(
                math.sin((x - u) / 2) ** 2 + math.cos(x) * math.cos(u) * math.sin(d / 2) ** 2
            ),
        )
    )
    return (
        "near" if km < 0.1 else ("N", "NE", "E", "SE", "S", "SW", "W", "NW")[round(az / 45) % 8],
        "<2 km" if km < 2 else "2–10 km" if km < 10 else "10+ km",
    )


def pairs(events):
    rows = []
    for g in groups(e for e in events if e["receiver"] in BASES):
        a, b = [next(r for r in g["readings"] if r["receiver"] == name) for name in BASES]
        item = dict(
            node=g["node"], direct=a["path"] == b["path"] == "direct_rf", partial=g["partial"]
        )
        for key in ("snr", "rssi"):
            if key in a and key in b:
                item[key] = b[key] - a[key]
        rows.append(item)
    return rows


def summary(rows):
    return dict(
        n=len(rows),
        snr=mid(r.get("snr") for r in rows),
        rssi=mid(r.get("rssi") for r in rows),
        snr_n=sum("snr" in r for r in rows),
        rssi_n=sum("rssi" in r for r in rows),
    )


def window(db, ids, end, hours, precise):
    start = end - hours * 3600
    sources = {"radio:" + ids[k]: k for k in BASES if k in ids}
    sources[POCKET] = "pocket"
    positions = {}
    events = []
    track = []
    fixes_by_id = {}
    links = []
    solar = {}
    limited = False
    total = mqtt = 0
    for scope, name in sources.items():
        rows = db.execute(
            "SELECT * FROM network_observations WHERE scope=? AND observed>=? AND observed<? "
            "ORDER BY observed DESC,rowid DESC LIMIT ?",
            (scope, start, end, LIMIT + 1),
        )
        for i, r in enumerate(rows):
            if i == LIMIT:
                limited = True
                break
            e = packet(r, name, True)
            node = e["node"]
            if not NODE.fullmatch(node):
                continue
            if name == "pocket" and e["kind"] == "position":
                if e["position"]:
                    track.append([e["at"], *e["position"]])
                    fixes_by_id[r["ident"]] = (
                        e["at"],
                        e["position"],
                        unpack(r["measurements"]).get("survey_id"),
                    )
                continue
            if e["position"] and (node not in positions or e["at"] > positions[node][0]):
                alt = unpack(r["measurements"]).get("position", {}).get("altitude")
                positions[node] = (e["at"], e["position"], alt if finite(alt) else None)
            if node == ids.get("solar") and e.get("deviceMetrics") and e["at"] > solar.get("at", 0):
                solar = {
                    "at": e["at"],
                    **{
                        k: e["deviceMetrics"][k]
                        for k in ("batteryLevel", "voltage", "channelUtilization")
                        if k in e["deviceMetrics"]
                    },
                }
            if node == ids.get(name):
                continue
            total += 1
            mqtt += e["path"] == "mqtt_assisted"
            if e["rf"]:
                events.append(e)
                if name == "pocket":
                    raw = unpack(r["measurements"])
                    links.append((e, raw.get("receiver_position_id"), raw.get("survey_id")))

    def rounded(p):
        return p if precise else [round(x, 2) for x in p]

    events.sort(key=lambda e: e["at"], reverse=True)
    nodes = defaultdict(list)
    bins = defaultdict(list)
    receivers = {}
    exclusive = {}
    for e in events:
        n, k = e["node"], e["receiver"]
        nodes[n].append(e)
        if k not in BASES or not e["direct"]:
            continue
        bins[k, "UTC hour", time.strftime("%H", time.gmtime(e["at"]))].append(e)
        if n in positions and ids[k] in positions:
            _, p, alt = positions[n]
            compass, distance = sector(positions[ids[k]][1], p)
            bins[k, "Bearing", compass].append(e)
            bins[k, "Range", distance].append(e)
            if alt is not None:
                bins[k, "Sender altitude", f"{math.floor(alt / 100) * 100} m band"].append(e)
    for k in (*BASES, "pocket"):
        subset = [e for e in events if e["receiver"] == k]
        peers = {e["node"] for e in subset}
        receivers[k] = dict(
            rf=len(subset),
            nodes=len(peers),
            direct=sum(e["direct"] for e in subset),
            active_hours=len({int(e["at"] // 3600) for e in subset}),
        )
        if k in BASES:
            exclusive[k] = sorted(
                peers - {e["node"] for e in events if e["receiver"] in BASES and e["receiver"] != k}
            )
            receivers[k]["exclusive"] = len(exclusive[k])
    paired = pairs(events)
    direct = [r for r in paired if r["direct"]]
    stats = dict(
        start=start,
        end=end,
        limited=limited,
        observations=total,
        mqtt=mqtt,
        rf=len(events),
        nodes=len(nodes),
        receivers=receivers,
        solar=solar,
        paired=summary(paired),
        direct=summary(direct),
        partial=sum(r["partial"] for r in paired),
    )
    points = {}
    for n, rows in nodes.items():
        points[n] = dict(
            last=rows[0]["at"],
            rf=len(rows),
            snr=mid(r.get("snr") for r in rows),
            paths=dict(Counter(r["path"] for r in rows)),
            sources=sorted({r["receiver"] for r in rows}),
            position=rounded(positions[n][1]) if n in positions else None,
        )
    cuts = [
        dict(receiver=k, group=g, band=b, **summary(rows))
        for (k, g, b), rows in sorted(bins.items())
    ]
    coverage = []
    for e, key, sid in links:
        fix = fixes_by_id.get(key)
        t = e["measured"] if finite(e["measured"]) else e["at"]
        if fix and sid and fix[2] == sid and abs(fix[0] - t) <= 15 and start <= t < end:
            base = next((k for k in BASES if ids.get(k) == e["node"]), "other")
            coverage.append([t, *rounded(fix[1]), base, e["path"]])
    stats["pocket_links"] = dict(Counter(f"{v[3]} {v[4]}" for v in coverage))
    track.sort()
    return dict(
        stats=stats,
        exclusive=exclusive,
        nodes=points,
        bands=cuts,
        coverage=coverage[:1500],
        track=[[t, *rounded(p)] for t, *p in track[:: max(1, math.ceil(len(track) / 1500))]],
    ), direct


def compare(path, ids, a, b, hours, precise=False):
    if not all(type(x) is int for x in (a, b, hours)) or not (
        0 < a < b <= time.time() + 1 and 1 <= hours <= 720
    ):
        raise ValueError("Invalid windows")
    with closing(
        sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=2)
    ) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        left, x = window(db, ids, a, hours, precise)
        right, y = window(db, ids, b, hours, precise)

    _, tracks, capped = fixes(Path(path).parent / "pocket-history", left["stats"]["start"], b)
    for part in (left, right):
        stats = part["stats"]
        points = sorted(
            [t, lat if precise else round(lat, 2), lon if precise else round(lon, 2)]
            for track in tracks.values()
            for t, lat, lon, _, _ in track
            if stats["start"] <= t < stats["end"]
            and finite(lat)
            and finite(lon)
            and abs(lat) <= 90
            and abs(lon) <= 180
        )
        if points:
            part["track"] = points[:: max(1, math.ceil(len(points) / 1500))]
        stats["gps_sampled"] = capped or len(points) > 1500 or len(part["coverage"]) >= 1500

    def by_sender(rows):
        out = defaultdict(list)
        for r in rows:
            out[r["node"]].append(r)
        return {n: summary(v) for n, v in out.items()}

    old, new = by_sender(x), by_sender(y)
    changes = []
    for n in sorted(left["nodes"].keys() | right["nodes"].keys()):
        p = left["nodes"].get(n)
        q = right["nodes"].get(n)
        entry = dict(node=n, state="both" if p and q else "A only" if p else "B only")
        if p and q:
            entry["path_change"] = p["paths"].keys() != q["paths"].keys()
            if p["snr"] is not None and q["snr"] is not None:
                entry["snr_change"] = round(q["snr"] - p["snr"], 2)
        if n in old and n in new:
            for k in ("snr", "rssi"):
                if old[n][k] is not None and new[n][k] is not None:
                    entry[k] = round(new[n][k] - old[n][k], 2)
        changes.append(entry)
    changes.sort(key=lambda e: e.get("snr_change", -10000), reverse=True)
    metrics = summary(changes)
    metrics["n"] = len(old.keys() & new.keys())
    evidence = dict(
        before=left["stats"],
        after=right["stats"],
        overlap=b - a < hours * 3600,
        senders=dict(Counter(c["state"] for c in changes)),
        path_changes=sum(c.get("path_change", False) for c in changes),
        solar_minus_rook_direct_change=metrics,
        top_snr_changes=[c["snr_change"] for c in changes if "snr_change" in c][:10],
        direct_bands=right["bands"][:150],
    )
    return dict(left=left, right=right, changes=changes, analytics=evidence)
