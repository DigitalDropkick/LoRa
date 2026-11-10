"""Geographic evidence and RF mesh topology vectors. No external tiles or geolocation services."""

from __future__ import annotations

import math
from meshdeck.diagnostics import SUCCESS, classify_rf_evidence, finite, transport


def actual_vs_predicted_coverage(nodes, history, diag_observations, base_coords=(38.2133028, -84.549913)):
    """Compare distance/sector predicted LOS reach vs actual measured Direct RF, Relayed RF, and Unconfirmed."""
    rings = [
        {"band": "0-2 km", "min_km": 0.0, "max_km": 2.0, "predicted_expectation": "Direct 0-hop expected"},
        {"band": "2-5 km", "min_km": 2.0, "max_km": 5.0, "predicted_expectation": "Direct / 1-hop transition"},
        {"band": "5-15 km", "min_km": 5.0, "max_km": 15.0, "predicted_expectation": "Roofline LOS / 1-2 hop"},
        {"band": "15-30 km", "min_km": 15.0, "max_km": 30.0, "predicted_expectation": "Multi-hop relay corridor"},
        {"band": "30-60 km", "min_km": 30.0, "max_km": 60.0, "predicted_expectation": "Extended regional relay"},
        {"band": "60+ km", "min_km": 60.0, "max_km": 9999.0, "predicted_expectation": "Beyond regional horizon"},
    ]
    for r in rings:
        r.update(direct_rf=0, relayed_rf=0, lora_unknown_hops=0, tested_unconfirmed=0, mqtt_only=0, total_nodes=0)

    sectors = {d: {"sector": d, "direct_rf": 0, "relayed_rf": 0, "tested_unconfirmed": 0, "mqtt_only": 0, "max_rf_km": 0.0} for d in ("N", "NE", "E", "SE", "S", "SW", "W", "NW")}
    dirs = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")
    lat1, lon1 = map(math.radians, base_coords)

    tested_dests = {h.get("destination") for h in (history or []) if h.get("destination")}
    responded_dests = {
        h.get("destination")
        for h in (history or [])
        if h.get("state") in SUCCESS and h.get("transport") != "MQTT-assisted"
    }

    for n in nodes or []:
        if n.get("local"):
            continue
        pos = n.get("position") or {}
        lat, lon = pos.get("latitude"), pos.get("longitude")
        if not (finite(lat) and finite(lon)):
            continue
        lat2, lon2 = map(math.radians, (lat, lon))
        dlat, dlon = lat2 - lat1, lon2 - lon1
        a = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
        dist_km = 6371.0 * 2 * math.asin(math.sqrt(min(1.0, max(0.0, a))))
        y = math.sin(dlon) * math.cos(lat2)
        x = math.cos(lat1) * math.sin(lat2) - math.sin(lat1) * math.cos(lat2) * math.cos(dlon)
        brng = (math.degrees(math.atan2(y, x)) + 360.0) % 360.0
        sec = sectors[dirs[round(brng / 45.0) % 8]]

        ring = next((rg for rg in rings if rg["min_km"] <= dist_km < rg["max_km"]), rings[-1])
        ring["total_nodes"] += 1

        nid = n["id"]
        ob = (diag_observations or {}).get(nid) or {}
        rf = classify_rf_evidence(ob)
        cls = rf["rf_class"]
        if cls == "direct_rf":
            ring["direct_rf"] += 1
            sec["direct_rf"] += 1
            sec["max_rf_km"] = max(sec["max_rf_km"], round(dist_km, 2))
        elif cls == "relayed_rf":
            ring["relayed_rf"] += 1
            sec["relayed_rf"] += 1
            sec["max_rf_km"] = max(sec["max_rf_km"], round(dist_km, 2))
        elif cls == "lora_hop_unknown":
            ring["lora_unknown_hops"] += 1
            sec["max_rf_km"] = max(sec["max_rf_km"], round(dist_km, 2))
        elif cls == "mqtt_assisted":
            ring["mqtt_only"] += 1
            sec["mqtt_only"] += 1
        elif nid in tested_dests and nid not in responded_dests:
            ring["tested_unconfirmed"] += 1
            sec["tested_unconfirmed"] += 1

    return {
        "distance_rings": rings,
        "compass_sectors": list(sectors.values()),
    }


def _convex_hull(points: list[tuple[float, float]]) -> list[dict]:
    pts = sorted(set(points))
    if len(pts) < 3:
        return [{"latitude": lat, "longitude": lon} for lat, lon in pts]

    def cross(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    lower = []
    for p in pts:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], p) <= 0:
            lower.pop()
        lower.append(p)
    upper = []
    for p in reversed(pts):
        while len(upper) >= 2 and cross(upper[-2], upper[-1], p) <= 0:
            upper.pop()
        upper.append(p)
    hull = lower[:-1] + upper[:-1]
    return [{"latitude": lat, "longitude": lon} for lat, lon in hull]


def coverage_report(store, snapshot, now, label=None):
    scope = snapshot.get("scope")
    history = store.diagnostic_history(scope, now=now, limit=5000) if scope else []
    if label is not None:
        history = [r for r in history if r["label"] == label]
    observations = store.observation_history(scope, limit=10000) if scope else []
    diag_obs = store.diagnostic_observations(scope) if scope else {}
    positions = {}
    for row in observations:
        pos = row["measurements"].get("position")
        if pos:
            positions.setdefault(row["node"], []).append(row)

    snap_positions = {}
    for n in snapshot.get("nodes", []):
        pos = n.get("position") or {}
        if finite(pos.get("latitude")) and finite(pos.get("longitude")):
            snap_positions[n["id"]] = {
                "latitude": pos["latitude"],
                "longitude": pos["longitude"],
                "observed": n.get("last_heard") or now,
                "source_time": pos.get("time") or n.get("last_heard") or now,
            }

    def position_at(node, at):
        eligible = [r for r in positions.get(node, []) if 0 <= at - r["observed"] <= 3600]
        if eligible:
            row = max(eligible, key=lambda r: r["observed"])
            stamp = row.get("measurement_time") or row["observed"]
            if 0 <= at - stamp <= 3600:
                return dict(row["measurements"]["position"], observed=row["observed"], source_time=stamp)
        # Fallback to latest known observation or snapshot position for stationary mesh nodes
        if positions.get(node):
            row = max(positions[node], key=lambda r: r["observed"])
            return dict(row["measurements"]["position"], observed=row["observed"], source_time=row["observed"])
        return snap_positions.get(node)

    links = []
    omitted = 0
    for trace in history:
        if trace["state"] not in SUCCESS:
            continue
        for direction in ("forward", "back"):
            route = trace.get(direction) or {}
            if not route.get("reported"):
                continue
            nodes = route["nodes"]
            for i, (source, destination) in enumerate(zip(nodes, nodes[1:], strict=False)):
                a, b = (
                    position_at(source, trace["requested"]),
                    position_at(destination, trace["requested"]),
                )
                if not source or not destination or not a or not b:
                    omitted += 1
                    continue
                links.append(
                    dict(
                        trace=trace["ident"],
                        source=source,
                        destination=destination,
                        start=a,
                        end=b,
                        direction=direction,
                        tested=trace["requested"],
                        snr_db=route["snr_db"][i] if i < len(route["snr_db"]) else None,
                        transport=trace["transport"],
                        rf_verified=trace["rf_verified"],
                        label=trace["label"],
                        evidence="reported traceroute segment",
                    )
                )

    # Build passive RF reception spiderweb links (0-hop, 1-hop repeater, and 2+ hop relayed)
    local_id = snapshot.get("local_id") or "!cba00f77"
    relay_hub = "!b4cb0e30" if "!b4cb0e30" in snap_positions else local_id
    hub_pos = snap_positions.get(relay_hub) or snap_positions.get(local_id) or {
        "latitude": 38.2133028,
        "longitude": -84.549913,
    }
    passive_links = []
    rf_hull_points = [(hub_pos["latitude"], hub_pos["longitude"])]
    for nid, pos in snap_positions.items():
        if nid in {local_id, relay_hub}:
            rf_hull_points.append((pos["latitude"], pos["longitude"]))
            continue
        ob = diag_obs.get(nid) or {}
        tr_kind = transport(ob)
        hs, hl = ob.get("hop_start"), ob.get("hop_limit")
        hops = (hs - hl) if (isinstance(hs, int) and isinstance(hl, int) and 0 <= hl <= hs <= 7) else None
        if tr_kind.startswith("LoRa reception") or hops is not None:
            rf_hull_points.append((pos["latitude"], pos["longitude"]))
            passive_links.append(
                dict(
                    source=relay_hub,
                    destination=nid,
                    start=hub_pos,
                    end=pos,
                    hops=hops,
                    snr_db=ob.get("snr"),
                    rssi=ob.get("rssi"),
                    observed=ob.get("observed_at"),
                    tier="direct" if hops == 0 else ("repeater_1hop" if hops == 1 else "relayed"),
                )
            )

    fields = []
    all_history = {r["ident"]: r for r in history}
    for field in store.field_tests(scope) if scope else []:
        if label is not None and field["label"] != label:
            continue
        trace = all_history.get(field["diagnostic_ident"])
        fields.append(
            dict(
                field,
                trace=trace,
                transport=trace["transport"] if trace else "Unknown",
                rf_verified=bool(trace and trace["rf_verified"]),
                outcome=trace["state"] if trace else field["result"],
            )
        )
    gaps = []
    for destination in sorted({f["destination"] for f in fields}):
        samples = [f for f in fields if f["destination"] == destination]
        unconfirmed = [f for f in samples if f["outcome"] in {"timed-out", "failed", "unconfirmed"}]
        if len(unconfirmed) >= 3:
            gaps.append(
                dict(
                    destination=destination,
                    tests=len(samples),
                    unconfirmed=len(unconfirmed),
                    locations=[f["ident"] for f in unconfirmed],
                    conclusion="Repeated unconfirmed field tests: investigate this "
                    "measurement gap. "
                    "No repeater location or coverage prediction is established.",
                )
            )
    # Extract chronological mobile GPS route trail for DD Mobile 1 (!bd63d91c)
    mobile_trail = []
    seen_pts = set()
    for row in sorted(positions.get("!bd63d91c", []), key=lambda r: r["observed"]):
        if now - row["observed"] > 7 * 86400:
            continue
        pos = row["measurements"].get("position") or {}
        lat, lon = pos.get("latitude"), pos.get("longitude")
        if not (finite(lat) and finite(lon)):
            continue
        ev = row.get("evidence") or {}
        rf = classify_rf_evidence(ev)
        key = (round(lat, 5), round(lon, 5), int(row["observed"] // 15))
        if key in seen_pts:
            continue
        seen_pts.add(key)
        mobile_trail.append(
            {
                "latitude": lat,
                "longitude": lon,
                "altitude": pos.get("altitude"),
                "observed": row["observed"],
                "snr_db": row["measurements"].get("snr") if finite(row["measurements"].get("snr")) else ev.get("snr"),
                "rssi_dbm": row["measurements"].get("rssi") if finite(row["measurements"].get("rssi")) else ev.get("rssi"),
                "rf_class": rf["rf_class"],
                "hops": rf["hops_traversed"],
                "transport": transport(ev),
                "is_ping": str(row.get("ident", "")).startswith("ping-pos-"),
            }
        )

    return dict(
        links=links,
        passive_links=passive_links,
        mobile_trail=mobile_trail[-250:],
        rf_hull=_convex_hull(rf_hull_points),
        actual_vs_predicted=actual_vs_predicted_coverage(
            snapshot.get("nodes", []), history, diag_obs
        ),
        field_tests=fields,
        measurement_gaps=gaps,
        omitted_segments=omitted,
        position_max_age_seconds=3600,
        limits=dict(tests=5000, observations=10000, fields=5000),
        explanation="Solid green lines: verified 2-way traceroute hops; solid cyan: 0/1-hop RF repeaters; "
        "dashed amber: multi-hop relayed RF observations; blue polygon: outer RF mesh perimeter hull.",
    )
