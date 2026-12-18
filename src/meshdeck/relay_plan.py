"""Passive route scenarios, survey priorities and terrain-screened candidate sites."""

import math
import sqlite3
import time
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path

from meshdeck import field, terrain
from meshdeck.station_history import NODE, Evidence, packet


def scenario(routes, bases, removed=(), offline=False):
    """Keep complete recorded paths intact. Never splice hops from unrelated traces."""
    removed = set(removed)
    by_node = defaultdict(list)
    critical = Counter()
    for (kind, path), count in routes.items():
        if path[0] in bases:
            continue
        by_node[path[0]].append(
            dict(
                kind=kind,
                path=path,
                count=count,
                survives=not (removed.intersection(path) or (offline and kind == "mqtt")),
            )
        )
    results = []
    for node, paths in sorted(by_node.items()):
        rf = [set(p["path"][1:-1]) for p in paths if p["kind"] != "mqtt"]
        if rf:
            critical.update(set.intersection(*rf))
        live = [p for p in paths if p["survives"]]
        receivers = sorted({p["path"][-1] for p in live if p["kind"] != "mqtt"})
        state = (
            "removed"
            if node in removed
            else "no path"
            if not live
            else "MQTT only"
            if not receivers
            else "alternate"
            if len(live) < len(paths)
            else "retained"
        )
        results.append(dict(node=node, state=state, paths=paths, receivers=receivers))
    return dict(
        nodes=results,
        states=Counter(r["state"] for r in results),
        critical=dict(critical.most_common()),
    )


def priorities(points, now, precise):
    cells = defaultdict(list)
    for p in points:
        key = tuple(round(p[k], 3 if precise else 2) for k in ("lat", "lon"))
        cells[key].append(p)
    tasks = []
    for pos, rows in cells.items():
        counts = Counter(p["type"] for p in rows)
        last = max(p["at"] for p in rows)
        age = max(0, int((now - last) / 86400))
        directions = {p["type"] for p in rows}
        if "roundtrip" in directions:
            if age < 30:
                continue
            reason, score = "Recheck older round trip", 30
        elif counts["timeout"]:
            reason, score = "Repeat timed-out test", 90
        elif ("up" in directions) != ("down" in directions):
            reason, score = "Verify reverse direction", 75
        elif directions == {"sample"}:
            reason, score = "Collect reception evidence", 40
        elif "up" in directions:
            reason, score = "Verify two-way path", 65
        else:
            reason, score = "Check fixed receiver reach", 55
        tasks.append(
            dict(position=pos, reason=reason, score=score + min(age, 14), last=last, counts=counts)
        )
    tasks.sort(key=lambda t: (-t["score"], t["last"], t["position"]))
    return tasks


def read(path, ids, hours=168, removed=(), offline=False, precise=False, folder=None):
    now = time.time()
    start = now - hours * 3600
    bases = {k: ids[k] for k in ("rook", "solar") if k in ids}
    routes = Counter()
    positions = {}
    seen = {}
    limited = False
    unknown = 0
    trips = []
    with closing(sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        reader = Evidence(db, ids)
        for name, base in bases.items():
            scope = "radio:" + base
            rows = db.execute(
                "SELECT * FROM network_observations WHERE scope=? AND "
                "observed BETWEEN ? AND ? ORDER BY observed DESC LIMIT 25001",
                (scope, start, now),
            )
            for index, row in enumerate(rows):
                if index >= 25000:
                    limited = True
                    break
                e = packet(row, name, precise)
                n = e["node"]
                if not NODE.fullmatch(n):
                    continue
                if e["position"] and e["at"] > seen.get(n, 0):
                    positions[n] = e["position"]
                    seen[n] = e["at"]
                if n == base:
                    continue
                if e["direct"]:
                    routes["direct", (n, base)] += 1
                elif e["path"] == "mqtt_assisted":
                    routes["mqtt", (n, base)] += 1
                elif e["rf"]:
                    unknown += 1
            if "diagnostic_requests" in reader.tables:
                traces = reader.diagnostic_history(scope, now=now, limit=500)
                limited |= len(traces) >= 500
                for t in traces:
                    if t["rf_verified"] and start <= t["requested"] <= now:
                        back = tuple(t["back"]["nodes"])
                        if back[-1] == base and all(NODE.fullmatch(n) for n in back):
                            routes["trace return", back] += 1
                            forward = t["forward"]["nodes"]
                            trips.append(
                                dict(
                                    at=t["requested"],
                                    outbound=forward,
                                    back=back,
                                    broken=bool(set(removed).intersection([*forward, *back])),
                                )
                            )
    data = scenario(routes, set(bases.values()), removed, offline)
    report = field.read(path, ids, folder=folder, hours=hours, precise=precise, now=now)
    tasks = priorities(report["points"], now, precise)
    data.update(
        trips=trips,
        bases=bases,
        positions=positions,
        observed=seen,
        unknown=unknown,
        limited=limited or report["limited"],
        tasks=tasks[:60],
        total=len(tasks),
        at=now,
    )
    return data


def evaluate(site, target, tdir, height, peer_height, freq, power, gain, loss, sensitivity):
    result = terrain.line_of_sight(
        site,
        target,
        terrain_dir=tdir,
        height_a_m=height,
        height_b_m=peer_height,
        freq_mhz=freq,
        samples=120,
    )
    distance = result["distance_m"]
    if distance < 30 or result["verdict"] == "unknown":
        return None
    margin = (
        power
        + gain
        - loss
        - sensitivity
        - 20 * math.log10(4 * math.pi * distance * freq * 1e6 / terrain.SPEED_OF_LIGHT)
    )
    required = 0
    profile = terrain.profile(site, target, terrain_dir=tdir, samples=120)
    d = profile[-1]["distance_m"]
    for p in profile[1:-1]:
        x = p["distance_m"]
        fraction = x / d
        h = p["elevation_m"] + x * (d - x) / (2 * terrain.EFFECTIVE_EARTH_RADIUS_M)
        h += 0.6 * math.sqrt(terrain.SPEED_OF_LIGHT / (freq * 1e6) * x * (d - x) / d)
        required = max(
            required,
            (h - fraction * (profile[-1]["elevation_m"] + peer_height)) / (1 - fraction)
            - profile[0]["elevation_m"],
        )
    return dict(
        required=math.ceil(required * 10) / 10,
        clear=result["verdict"] == "clear" and margin >= 10,
        verdict=result["verdict"],
        km=result["distance_km"],
        margin=round(margin, 1),
        fresnel=result["worst_fresnel_point"]["fresnel_60_margin_m"],
    )


def rank(data, bounds, tdir, height, peer_height, freq, power, gain, loss, sensitivity):
    south, west, north, east = bounds
    if not (0 <= north - south <= 1 and 0 <= east - west <= 1):
        raise ValueError
    bases = set(data["bases"].values())
    fragile = {r["node"] for r in data["nodes"] if len(r["receivers"]) < 2}
    center = ((south + north) / 2, (west + east) / 2)

    def distance(pos):
        return terrain._great_circle_distance_m(center, pos)

    peers = sorted(
        data["positions"].items(),
        key=lambda p: (p[0] not in bases, p[0] not in fragile, distance(p[1])),
    )[:24]
    targets = [
        (n, p, "base" if n in bases else "single" if n in fragile else "peer") for n, p in peers
    ]
    targets.extend((str(i + 1), t["position"], "survey") for i, t in enumerate(data["tasks"][:12]))
    sites = []
    grid = sorted(
        {
            (south + (north - south) * i / 4, west + (east - west) * j / 4)
            for i in range(5)
            for j in range(5)
        }
    )
    for site in grid:
        ground = terrain.elevation(*site, terrain_dir=tdir)
        if ground is None:
            continue
        links = []
        for name, pos, kind in targets:
            result = evaluate(
                site, pos, tdir, height, peer_height, freq, power, gain, loss, sensitivity
            )
            if result is not None:
                links.append(dict(target=name, kind=kind, **result))
        if not links:
            continue
        counts = Counter(r["kind"] for r in links if r["clear"])
        score = counts["base"] * 10 + counts["single"] * 4 + counts["survey"] * 3 + counts["peer"]
        sites.append(
            dict(
                position=site,
                ground=round(ground, 1),
                score=score,
                counts=counts,
                links=links,
                unknown=len(targets) - len(links),
            )
        )
    sites.sort(key=lambda s: (-bool(s["counts"]["base"]), -s["score"], s["unknown"], -s["ground"]))
    return dict(tested=len(grid), usable=len(sites), targets=len(targets), sites=sites[:5])
