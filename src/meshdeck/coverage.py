"""Step 4 & Step 9: Honest geographic evidence map and link_summary edges. No built-in station coordinates."""  # noqa: E501

from __future__ import annotations

import math

from meshdeck.diagnostics import SUCCESS, classify_rf_evidence, finite
from meshdeck.links import critical_nodes, inbound_relays, link_summary
from meshdeck.station_config import base_coordinates, hub_node_id, local_station_id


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


def _resolve_base(nodes, explicit=None):
    if explicit is not None:
        return explicit
    for n in nodes or []:
        if n.get("local"):
            pos = n.get("position") or {}
            if finite(pos.get("latitude")) and finite(pos.get("longitude")):
                return float(pos["latitude"]), float(pos["longitude"])
    return base_coordinates()


def reach_by_distance(nodes, history, diag_observations, base_coords=None):
    """Measured node counts by distance band and compass sector (no unmodeled expectation strings)."""  # noqa: E501
    resolved_base = _resolve_base(nodes, base_coords)
    rings = [
        {"band": "0-2 km", "min_km": 0.0, "max_km": 2.0},
        {"band": "2-5 km", "min_km": 2.0, "max_km": 5.0},
        {"band": "5-15 km", "min_km": 5.0, "max_km": 15.0},
        {"band": "15-30 km", "min_km": 15.0, "max_km": 30.0},
        {"band": "30-60 km", "min_km": 30.0, "max_km": 60.0},
        {"band": "60+ km", "min_km": 60.0, "max_km": 9999.0},
    ]
    for r in rings:
        r.update(
            direct_rf=0,
            relayed_rf=0,
            lora_unknown_hops=0,
            tested_unconfirmed=0,
            mqtt_only=0,
            total_nodes=0,
        )

    sectors = {
        d: {
            "sector": d,
            "direct_rf": 0,
            "relayed_rf": 0,
            "tested_unconfirmed": 0,
            "mqtt_only": 0,
            "max_rf_km": 0.0,
        }
        for d in ("N", "NE", "E", "SE", "S", "SW", "W", "NW")
    }
    if resolved_base is None:
        return {
            "status": "base position not configured",
            "distance_rings": rings,
            "compass_sectors": list(sectors.values()),
        }

    dirs = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")
    lat1, lon1 = map(math.radians, resolved_base)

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
        sec = sectors[dirs[int(((brng + 22.5) % 360.0) // 45.0)]]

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
        "status": "ok",
        "distance_rings": rings,
        "compass_sectors": list(sectors.values()),
    }


actual_vs_predicted_coverage = reach_by_distance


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
                return (
                    dict(
                        row["measurements"]["position"], observed=row["observed"], source_time=stamp
                    ),
                    False,
                )
        if positions.get(node):
            row = max(positions[node], key=lambda r: r["observed"])
            return (
                dict(
                    row["measurements"]["position"],
                    observed=row["observed"],
                    source_time=row["observed"],
                ),
                True,
            )
        if node in snap_positions:
            return dict(snap_positions[node]), True
        return None, False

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
                a, a_nc = position_at(source, trace["requested"])
                b, b_nc = position_at(destination, trace["requested"])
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
                        position_not_contemporaneous=bool(a_nc or b_nc),
                        label=trace["label"],
                        evidence="reported traceroute segment",
                    )
                )

    raw_links = (
        store.link_rows(scope, since=now - 7 * 86400)
        if (scope and hasattr(store, "link_rows"))
        else []
    )
    summarized_links = link_summary(raw_links, now=now, window_days=7)
    local_id = (
        snapshot.get("local_id")
        or (scope.split(":", 1)[1] if isinstance(scope, str) and ":" in scope else None)
        or local_station_id()
    )
    crit_list = critical_nodes(raw_links, local_id, now=now, window_days=7) if local_id else []
    in_relays = inbound_relays(observations, now=now, window_days=7)

    link_edges = []
    linked_node_ids = set()
    for edge in summarized_links:
        na, nb = edge["node_a"], edge["node_b"]
        pa, pa_nc = position_at(na, edge["last_seen"])
        pb, pb_nc = position_at(nb, edge["last_seen"])
        if not pa or not pb:
            continue
        linked_node_ids.add(na)
        linked_node_ids.add(nb)
        link_edges.append(
            dict(
                node_a=na,
                node_b=nb,
                start=pa,
                end=pb,
                directionality=edge["directionality"],
                occasion_count=edge["occasion_count"],
                is_backbone=edge["occasion_count"] >= 3,
                median_snr_db=edge["median_snr_db"],
                last_seen=edge["last_seen"],
                age_seconds=max(0.0, now - edge["last_seen"]),
                sources=edge["sources"],
                position_not_contemporaneous=bool(pa_nc or pb_nc),
            )
        )

    rf_hull_points = []
    for nid, pos in snap_positions.items():
        if nid == local_id:
            rf_hull_points.append((pos["latitude"], pos["longitude"]))
            continue
        ob = diag_obs.get(nid) or {}
        rf = classify_rf_evidence(ob)
        if rf["rf_reception"] and not rf["mqtt_assisted"]:
            rf_hull_points.append((pos["latitude"], pos["longitude"]))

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
    rbd = reach_by_distance(snapshot.get("nodes", []), history, diag_obs)
    return dict(
        hub_id=hub_node_id() or local_id,
        links=links,
        link_edges=link_edges,
        linked_nodes=sorted(linked_node_ids),
        critical_nodes=crit_list,
        inbound_relays=in_relays,
        rf_hull=_convex_hull(rf_hull_points),
        rf_hull_label="outline of nodes heard over radio",
        reach_by_distance=rbd,
        actual_vs_predicted=rbd,
        field_tests=fields,
        measurement_gaps=gaps,
        omitted_segments=omitted,
        position_max_age_seconds=3600,
        limits=dict(tests=5000, observations=10000, fields=5000),
        explanation="Solid lines: two-way observed radio links; dashed lines: one-way observed radio links; "  # noqa: E501
        "thinner lines indicate fallback non-contemporaneous positions. Nodes heard without link evidence show a marker only.",  # noqa: E501
    )
