"""Read-only correlation of station receptions with the co-located Pocket receiver."""

import bisect
import sqlite3
import time
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path

from meshdeck.diagnostics import finite
from meshdeck.station_history import NODE, Evidence, packet, unpack

POCKET = "station:dd-pocket"
LIMIT = 100000


def groups(events):
    """Packet ID reuse, generic mobile packet records and absent channels are expected."""
    buckets = defaultdict(list)
    for e in events:
        if e["rf"] and e.get("packet_id"):
            buckets[e["node"], e["packet_id"]].append(e)
    for (sender, num), rows in buckets.items():
        cluster = []
        for row in sorted(rows, key=lambda r: r["at"]):
            if cluster and row["at"] - cluster[0]["at"] > 60:
                yield from candidate(sender, num, cluster)
                cluster = []
            cluster.append(row)
        yield from candidate(sender, num, cluster)


def candidate(sender, num, rows):
    channels = {e["channel"] for e in rows if "channel" in e}
    kinds = {e["kind"] for e in rows if e["kind"] != "packet"}
    rx = {e["receiver"] for e in rows}
    if len(rx) < 2 or len(channels) > 1 or len(kinds) > 1:
        return
    readings = []
    for row in rows:
        readings.append(
            {
                k: row.get(k)
                for k in (
                    "receiver",
                    "at",
                    "snr",
                    "rssi",
                    "hops",
                    "path",
                    "channel",
                    "kind",
                    "relay_node",
                )
            }
        )
    yield dict(
        node=sender,
        packet=num,
        at=rows[0]["at"],
        span=round(rows[-1]["at"] - rows[0]["at"], 3),
        receivers=sorted(rx),
        readings=readings,
        partial=any("channel" not in e or e["kind"] == "packet" for e in rows),
    )


def fixes(folder, start, end):
    surveys = {}
    tracks = defaultdict(list)
    path = folder / "history.sqlite3"
    if not path.is_file():
        return surveys, tracks, False
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        for sid, mobile in db.execute(
            "SELECT session,receiver FROM survey WHERE kind='receiver_run'"
        ):
            if NODE.fullmatch(mobile or ""):
                surveys[sid] = mobile
        rows = db.execute(
            """SELECT session,recorded,latitude,longitude,accuracy FROM reading
        WHERE source='Handset location provider' AND latitude IS NOT NULL
        AND recorded BETWEEN ? AND ? ORDER BY recorded DESC LIMIT ?""",
            ((start - 15) * 1000, (end + 15) * 1000, LIMIT + 1),
        )
        capped = False
        for i, (sid, t, lat, lon, acc) in enumerate(rows):
            if i == LIMIT:
                capped = True
                break
            if sid in surveys and finite(acc) and 0 <= acc <= 100:
                tracks[surveys[sid]].append((t / 1000, lat, lon, acc, sid))
    for items in tracks.values():
        items.reverse()
    return surveys, tracks, capped


def nearest(tracks, node, t):
    items = tracks.get(node, [])
    i = bisect.bisect_left(items, (t,))
    near = min(items[max(0, i - 1) : i + 1], key=lambda p: abs(p[0] - t), default=None)
    if near and abs(near[0] - t) <= 15:
        return near


def read(path, ids, folder=None, hours=0, precise=False, now=None):
    now = now or time.time()
    start = now - hours * 3600 if hours else 0
    folder = Path(folder or Path(path).parent / "pocket-history")
    surveys, tracks, limited = fixes(folder, start, now)
    status = folder / "status.json"
    sync = unpack(status.read_text()) if status.is_file() else {}
    names = {"radio:" + v: k for k, v in ids.items() if k in ("rook", "solar")}
    names[POCKET] = "pocket"
    points = []
    digits = 5 if precise else 2

    def mark(fix, at, kind, peer, base=None, ev=None):
        _, lat, lon, acc, sid = fix
        p = dict(
            at=at,
            lat=round(lat, digits),
            lon=round(lon, digits),
            accuracy=round(acc) if finite(acc) else None,
            type=kind,
            peer=peer,
            base=base,
            mobile=surveys.get(sid),
            survey=sid,
        )
        if ev:
            p.update({k: ev.get(k) for k in ("path", "snr", "rssi", "packet_id", "hops")})
        points.append(p)

    with closing(sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        reader = Evidence(db, ids)
        events = []
        positions = {}
        for scope, name in names.items():
            rows = db.execute(
                """SELECT * FROM network_observations WHERE scope=? AND observed>=? AND observed<=?
                    ORDER BY observed DESC LIMIT ?""",
                (scope, start, now, LIMIT + 1),
            )
            for i, row in enumerate(rows):
                if i == LIMIT:
                    limited = True
                    break
                e = packet(row, name, True)
                if name == "pocket":
                    m = unpack(row["measurements"])
                    if row["kind"] == "position" and e["position"]:
                        positions[row["ident"]] = (
                            row["observed"],
                            *e["position"],
                            m.get("accuracy_m"),
                            m.get("survey_id"),
                        )
                        continue
                    e["position_id"] = m.get("receiver_position_id")
                    e["survey"] = m.get("survey_id")
                    if finite(e["measured"]):
                        e["at"] = e["measured"]
                if e["rf"] and e["node"] != ids.get(name):
                    events.append(e)
        for ev in events:
            node = ev["node"]
            if ev["receiver"] == "pocket":
                fix = positions.get(ev["position_id"])
                if fix and fix[-1] == ev["survey"] and abs(fix[0] - ev["at"]) <= 15:
                    base = next((k for k, v in ids.items() if v == node), None)
                    mark(fix, ev["at"], "down" if base else "heard", node, base, ev)
            elif fix := nearest(tracks, node, ev["at"]):
                mark(fix, ev["at"], "up", node, ev["receiver"], ev)
        if "diagnostic_requests" in reader.tables:
            for scope, name in names.items():
                if name == "pocket":
                    continue
                for t in reader.diagnostic_history(scope, now=now, limit=500):
                    at = t["requested"]
                    if not start <= at <= now:
                        continue
                    fix = nearest(tracks, t["destination"], at)
                    if not fix:
                        continue
                    if t["rf_verified"]:
                        mark(fix, at, "roundtrip", t["destination"], name, t["rf_evidence"])
                    elif (
                        t["state"] == "timed-out"
                        and t["packet_id"]
                        and not t.get("identity_reused")
                    ):
                        mark(fix, at, "timeout", t["destination"], name)
    matches = sorted(groups(events), key=lambda r: r["at"], reverse=True)
    # One fix per survey cell. Silence does not imply a failed transmission.
    seen = set()
    for mobile, items in tracks.items():
        for fix in reversed(items):
            key = (round(fix[1], min(3, digits)), round(fix[2], min(3, digits)), fix[4])
            if key not in seen and start <= fix[0] <= now:
                seen.add(key)
                mark(fix, fix[0], "sample", mobile)
    points.sort(key=lambda p: p["at"], reverse=True)
    points.sort(key=lambda p: p["type"] == "sample")
    pocket = [g for g in matches if "pocket" in g["receivers"]]
    return dict(
        sync={
            k: sync.get(k)
            for k in (
                "cursor",
                "phone_cursor",
                "outcome",
                "last_success_ms",
                "last_attempt_ms",
                "last_import_ms",
                "verified_native_files",
            )
        },
        at=now,
        start=start,
        precise=precise,
        limited=limited or len(points) > 25000,
        points=points[:25000],
        counts=Counter(p["type"] for p in points),
        matched=len(matches),
        three=sum(len(m["receivers"]) == 3 for m in matches),
        mobile=len(pocket),
        matches=sorted(
            matches, key=lambda m: ("pocket" not in m["receivers"], -len(m["receivers"]))
        )[:500],
        receivers=Counter(e["receiver"] for e in events),
    )
