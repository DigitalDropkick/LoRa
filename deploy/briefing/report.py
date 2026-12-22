"""Read-only station summary. No names, message bodies or remote commands."""

import json
import sqlite3
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from statistics import median
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
from terrain import Terrain, bearing, distance, sites

DAY = 86400
TZ = ZoneInfo("America/New_York")


def when(ts):
    return datetime.fromtimestamp(ts, TZ).strftime("%b %d %I:%M %p %Z")


def direct(e):
    return bool(e.get("hop_start")) and e.get("hop_start") == e.get("hop_limit")


def summarize(db, ids, now, terrain, home=None):
    start = now - DAY
    radios = list(ids)
    packets = {k: {} for k in radios}
    history = defaultdict(list)
    loc = defaultdict(list)
    direct_solar = defaultdict(list)
    battery = []
    prior = {k: set() for k in radios}
    lines = [
        f"Kestrel • Mesh watch • {when(now)}",
        "Rolling 24 hours • external LoRa, MQTT flags excluded",
    ]
    for k, v in ids.items():
        scope = "radio:" + v
        hours = set()
        head = db.execute(
            "select connected,last_seen from monitor_stations where scope=? "
            "order by last_seen desc limit 1",
            (scope,),
        ).fetchone()
        rows = db.execute(
            """select node,ingested,measurements,evidence from network_observations
            where scope=? and ingested>=? and ingested<? order by ingested""",
            (scope, start - 7 * DAY, now),
        )
        for n, ts, raw, ev in rows:
            hours.add(int((now - ts) // 3600))
            m = json.loads(raw)
            e = json.loads(ev)
            local = n in ids.values()
            if n == v and k == "solar" and ts >= start:
                metrics = m.get("deviceMetrics", {})
                if "voltage" in metrics:
                    battery.append((ts, metrics["voltage"], metrics.get("batteryLevel")))
            if not local and (e.get("transport") != "TRANSPORT_LORA" or e.get("via_mqtt")):
                continue
            p = m.get("position", {})
            if p and p.get("latitude") and p.get("longitude") and (not local or n == v):
                loc[n].append((ts, (p["latitude"], p["longitude"])))
            if local or not n or not e.get("packet_id"):
                continue
            if k == "solar" and direct(e):
                direct_solar[n].append(ts)
            if ts < start:
                history[n].append(ts)
                if ts >= start - DAY:
                    prior[k].add((n, e["packet_id"]))
            else:
                packets[k].setdefault((n, e["packet_id"]), (ts, e))
        state = "active" if head and head[0] and now - head[1] < 120 else "CHECK LINK"
        lines.append(f"{k.title()} {state} • records in {len(hours & set(range(24)))}/24 hours")
    a, b = packets["rook"], packets["solar"]
    both = a.keys() & b.keys()
    union = a.keys() | b.keys()
    nodes = {n for n, i in union}
    lines.append(
        f"{len(union)} distinct packets • {len(nodes)} senders • {len(both)} heard by both"
    )
    relays = Counter()
    if any(prior.values()):
        lines.append(
            f"Previous 24h observed • {len(prior['rook'] | prior['solar'])} packets"
            " (may include partial collection)"
        )
    for k, ps, other in [("rook", a, b), ("solar", b, a)]:
        ds = [n for (n, i), (ts, e) in ps.items() if direct(e)]
        lines.append(
            f"{k.title()} {len(ps)} • {len(ps.keys() - other.keys())} exclusive "
            f"• {len(ds)} direct indications from {len(set(ds))} nodes"
        )
        for _, e in ps.values():
            rr = e.get("relay_resolution") or {}
            if not direct(e) and rr.get("status") == "resolved" and rr.get("node"):
                relays[k, rr["node"]] += 1
    if both:
        lead = [a[i][0] - b[i][0] for i in both]
        lines.append(
            f"Solar logged first on {sum(d > 0 for d in lead)}/{len(lead)} shared "
            f"• median Rook minus Solar {median(lead):+.1f}s"
        )
    lines.append(
        f"Likely last relay • Solar → Rook {relays['rook', ids['solar']]} "
        f"• Rook → Solar {relays['solar', ids['rook']]}"
    )
    prev = {n for n in history if max(history[n]) >= start - DAY}
    new = nodes - history.keys()
    returning = (nodes & history.keys()) - prev
    quiet = {
        n for n, times in history.items() if len({int((start - t) // 3600) for t in times}) >= 3
    } - nodes
    lines.append(
        f"Prior available week • {len(new)} newly seen, {len(returning)} returning after 24h away, "
        f"{len(quiet)} quiet after ≥3 active hours"
    )

    def show(ns):
        return ", ".join(sorted(n[-4:] for n in ns)[:6])

    for label, ns in [("New", new), ("Quiet", quiet), ("Returned", returning)]:
        if ns:
            lines.append(label + " (up to six suffixes) " + show(ns))
    recent = Counter(int((now - max(a.get(i, (0,))[0], b.get(i, (0,))[0])) // 3600) for i in union)
    if recent:
        peak, count = recent.most_common(1)[0]
        normal = median(recent[h] for h in range(24))
        lines.append(
            f"Busiest hour from {when(now - (peak + 1) * 3600)} • {count} vs median {normal:g}/h"
        )
    if battery:
        vv = [v for ts, v, p in battery]
        valid = [p for ts, v, p in battery if p is not None and 0 <= p <= 100]
        lines.append(
            f"DDS1 {vv[-1]:.2f} V • range {min(vv):.2f}–{max(vv):.2f} V"
            + (f" • lowest battery {min(valid)}%" if valid else "")
        )
        night = [v for ts, v, p in battery if datetime.fromtimestamp(ts, TZ).hour < 7]
        if len(night) > 1:
            lines.append(f"Midnight–7 AM samples • {night[0]:.2f} → {night[-1]:.2f} V")
    if not home and not loc[ids["solar"]]:
        return "\n".join(lines + ["No Solar position. Planning withheld."])
    origin = home or loc[ids["solar"]][-1][1]
    lines += [
        "",
        "Relay field tests • "
        + ("house pin" if home else "provisional DDS1 pin, house unverified"),
    ]
    anchors = []
    sector = Counter()
    southern = set()
    for n, fixes in loc.items():
        if n in ids.values():
            continue
        p = fixes[-1][1]
        if len({int(ts // 3600) for ts, pos in fixes}) < 2 or any(
            distance(p, pos) > 1 for ts, pos in fixes
        ):
            continue
        if not 0.75 < distance(origin, p) < 40:
            continue
        anchors.append(p)
        key = "NESW"[int((bearing(origin, p) + 45) % 360 // 90)]
        sector[key] += 1
        if key == "S":
            southern.add(n)
        if len({int(t // 3600) for t in direct_solar[n]}) >= 2:
            sector[key + "d"] += 1
    lines.append(
        "Up to 8 days • repeated stable pins / senders also heard directly by Solar in ≥2 hours"
    )
    lines.append(" • ".join(f"{k} {sector[k]}/{sector[k + 'd']}" for k in "SNEW"))
    paths = Counter()
    for (n, _), (_, e) in b.items():
        rr = e.get("relay_resolution") or {}
        if n in southern and not direct(e) and rr.get("status") == "resolved" and rr.get("node"):
            paths[rr["node"]] += 1
    if paths:
        lines.append(
            "South → Solar likely last relays (24h) "
            + ", ".join(f"{n[-4:]} ×{count}" for n, count in paths.most_common(3))
        )
    for label, best, edge in sites(terrain, origin, anchors):
        if not best:
            lines.append(label + " • no clear sampled path")
            continue
        _, km, p, onward, margin, mast = best
        lines.append(
            f"{label} {p[0]:.5f}, {p[1]:.5f} • {km:.2f} km • {mast} m mast • {onward} onward areas"
        )
        lines.append(f"Terrain margin {margin:.1f} m" + (" • marginal" if margin < 2 else ""))
        if label == "South":
            if edge and edge != best:
                _, d, xy, count, clearance, height = edge
                lines.append(
                    f"Marginal alternative {xy[0]:.5f}, {xy[1]:.5f} • {d:g} km"
                    f" • {height} m mast • {clearance:.2f} m margin • {count} onward"
                )
            if onward:
                lines.append("Test south first. Verify both DDS1 and the onward hop separately.")
            else:
                lines.append("Preferred south pin needs an intermediate hop or field confirmation.")
    lines.append(
        "Lat, lon • south aimed at Lexington. Terrain only, 915 MHz, 8 m origin, "
        "4 m onward, 60% Fresnel. "
        "Approximate pins. Verify access and two-way delivery before siting."
    )
    return "\n".join(lines)


if __name__ == "__main__":
    from meshdeck.live_ui import station_ids

    root = Path.home() / ".local/share/meshdeck"
    pin = root / "brief-origin.txt"
    coords = tuple(map(float, pin.read_text().replace(",", " ").split())) if pin.exists() else None
    if coords is not None and not (
        len(coords) == 2 and 38 < coords[0] < 38.4 and -84.8 < coords[1] < -84.3
    ):
        raise ValueError("Check the Georgetown origin file")
    db = sqlite3.connect((root / "history.sqlite3").as_uri() + "?mode=ro", uri=True)
    with db:
        db.execute("BEGIN")
        print(
            summarize(
                db,
                station_ids(),
                time.time(),
                Terrain(root / "terrain"),
                coords,
            )
        )
