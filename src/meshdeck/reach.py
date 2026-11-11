"""Step 5: Frontier list, confirmed round-trip reach by sector/hops, and lopsided paths."""

from __future__ import annotations

import math
import time
from statistics import median

from meshdeck.diagnostics import SUCCESS, classify_rf_evidence, finite
from meshdeck.presentation import _coordinates

# Application policy constant: minimum median weakest-hop SNR difference (dB) to flag a path as lopsided.
LOPSIDED_THRESHOLD_DB = 6.0
SECTORS = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")


def _dist_and_bearing_km(base_coords: tuple[float, float], node_coords: tuple[float, float]) -> tuple[float, float, str]:
    lat1, lon1 = map(math.radians, base_coords)
    lat2, lon2 = map(math.radians, node_coords)
    dlat, dlon = lat2 - lat1, lon2 - lon1
    a = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    dist_km = 6371.0 * 2 * math.asin(math.sqrt(min(1.0, max(0.0, a))))
    y = math.sin(dlon) * math.cos(lat2)
    x = math.cos(lat1) * math.sin(lat2) - math.sin(lat1) * math.cos(lat2) * math.cos(dlon)
    brng = (math.degrees(math.atan2(y, x)) + 360.0) % 360.0
    sector = SECTORS[int(((brng + 22.5) % 360.0) // 45.0)]
    return round(dist_km, 2), round(brng, 1), sector


def _resolve_base_coords(nodes: list[dict], fallback: tuple[float, float] | None = (38.2133028, -84.549913)) -> tuple[float, float] | None:
    local = next((n for n in (nodes or []) if n.get("local")), None)
    if local:
        c = _coordinates(local.get("position"))
        if c:
            return c
    return fallback


def is_responded_non_mqtt(test_row: dict) -> bool:
    if test_row.get("state") not in SUCCESS:
        return False
    if test_row.get("transport") == "MQTT-assisted":
        return False
    rf_ev = test_row.get("rf_evidence") or {}
    if rf_ev.get("mqtt_assisted"):
        return False
    return True


def frontier_list(
    nodes: list[dict],
    history: list[dict],
    observations: list[dict] | None = None,
    diag_observations: dict | None = None,
    *,
    now: float | None = None,
    window_days: float = 30.0,
    base_coords: tuple[float, float] | None = None,
) -> list[dict]:
    """Nodes with LoRa reception evidence in the last 30 days, known position, and no responded non-MQTT test."""
    now = time.time() if now is None else now
    cutoff = now - window_days * 86400.0
    base = base_coords or _resolve_base_coords(nodes)

    responded_nodes = {
        r.get("destination")
        for r in (history or [])
        if is_responded_non_mqtt(r) and r.get("destination")
    }
    attempts_by_dest = {}
    last_tested_by_dest = {}
    for r in history or []:
        dest = r.get("destination")
        if dest:
            attempts_by_dest[dest] = attempts_by_dest.get(dest, 0) + 1
            req_t = r.get("requested") or 0.0
            if finite(req_t):
                last_tested_by_dest[dest] = max(last_tested_by_dest.get(dest, 0.0), float(req_t))

    # Gather latest LoRa reception evidence per node within 30d
    lora_evidence = {}
    for row in observations or []:
        obs_t = row.get("observed")
        if not finite(obs_t) or obs_t < cutoff:
            continue
        ev = row.get("evidence") or {}
        rf = classify_rf_evidence(ev)
        if not rf["rf_reception"] or rf["mqtt_assisted"]:
            continue
        nid = row.get("node") or ev.get("sender")
        if not nid:
            continue
        prev = lora_evidence.get(nid)
        if not prev or obs_t >= prev["observed"]:
            res = ev.get("relay_resolution") or {}
            lora_evidence[nid] = {
                "observed": obs_t,
                "hops": rf["hops_traversed"],
                "inbound_relay": res.get("node") if res.get("status") == "resolved" else None,
            }

    for nid, ev in (diag_observations or {}).items():
        obs_t = ev.get("observed_at") or ev.get("time")
        if not finite(obs_t) or obs_t < cutoff:
            continue
        rf = classify_rf_evidence(ev)
        if not rf["rf_reception"] or rf["mqtt_assisted"]:
            continue
        prev = lora_evidence.get(nid)
        if not prev or obs_t >= prev["observed"]:
            res = ev.get("relay_resolution") or {}
            lora_evidence[nid] = {
                "observed": obs_t,
                "hops": rf["hops_traversed"],
                "inbound_relay": res.get("node") if res.get("status") == "resolved" else None,
            }

    out = []
    for n in nodes or []:
        if n.get("local"):
            continue
        nid = n.get("id")
        if not nid or nid in responded_nodes or nid not in lora_evidence:
            continue
        coords = _coordinates(n.get("position"))
        if not coords or not base:
            continue
        dist_km, brng, sector = _dist_and_bearing_km(base, coords)
        ev_info = lora_evidence[nid]
        out.append(
            {
                "node": nid,
                "name": n.get("name", nid),
                "distance_km": dist_km,
                "bearing_deg": brng,
                "sector": sector,
                "last_heard": ev_info["observed"],
                "hops_when_heard": ev_info["hops"],
                "resolved_inbound_relay": ev_info["inbound_relay"],
                "tests_attempted": attempts_by_dest.get(nid, 0),
                "last_tested": last_tested_by_dest.get(nid),
            }
        )

    out.sort(key=lambda x: (-x["distance_km"], x["node"]))
    return out


def confirmed_reach(
    nodes: list[dict],
    history: list[dict],
    *,
    now: float | None = None,
    window_days: float = 7.0,
    base_coords: tuple[float, float] | None = None,
) -> dict:
    """Farthest responded non-MQTT round trip per compass sector, overall, and per hop count."""
    now = time.time() if now is None else now
    cutoff_7d = now - window_days * 86400.0
    base = base_coords or _resolve_base_coords(nodes)
    node_map = {n["id"]: n for n in (nodes or []) if isinstance(n, dict) and n.get("id")}

    # Group non-MQTT responded tests by destination
    by_dest = {}
    for r in history or []:
        if not is_responded_non_mqtt(r):
            continue
        dest = r.get("destination")
        if dest and dest != r.get("source"):
            by_dest.setdefault(dest, []).append(r)

    sector_best = {s: None for s in SECTORS}
    overall_best = None
    by_hops = {}

    for dest, rows in by_dest.items():
        n = node_map.get(dest, {})
        coords = _coordinates(n.get("position"))
        if not coords or not base:
            continue
        dist_km, brng, sector = _dist_and_bearing_km(base, coords)
        latest = max(rows, key=lambda r: r.get("response_time") or r.get("requested") or 0.0)
        count_7d = sum(1 for r in rows if (r.get("response_time") or r.get("requested") or 0.0) >= cutoff_7d)
        fwd_hops = (latest.get("forward") or {}).get("hops")
        bck_hops = (latest.get("back") or {}).get("hops")
        record = {
            "node": dest,
            "name": n.get("name", dest),
            "distance_km": dist_km,
            "bearing_deg": brng,
            "sector": sector,
            "forward_hops": fwd_hops,
            "return_hops": bck_hops,
            "last_response": latest.get("response_time") or latest.get("requested"),
            "total_responses": len(rows),
            "responses_in_window": count_7d,
            "repeatability": "repeatable" if count_7d >= 3 else "once",
        }
        cur_sec = sector_best[sector]
        if cur_sec is None or dist_km > cur_sec["distance_km"]:
            sector_best[sector] = record
        if overall_best is None or dist_km > overall_best["distance_km"]:
            overall_best = record
        if type(fwd_hops) is int and fwd_hops >= 1:
            cur_h = by_hops.get(fwd_hops)
            if cur_h is None or dist_km > cur_h["distance_km"]:
                by_hops[fwd_hops] = record

    return {
        "sectors": [
            {"sector": s, "farthest": sector_best[s]}
            for s in SECTORS
        ],
        "overall_farthest": overall_best,
        "farthest_by_hops": {str(k): by_hops[k] for k in sorted(by_hops)},
    }


def lopsided_paths(
    history: list[dict],
    *,
    min_tests: int = 3,
    threshold_db: float = LOPSIDED_THRESHOLD_DB,
) -> list[dict]:
    """Destinations with >=min_tests responded tests where median weakest forward vs return SNR differs by >=threshold_db."""
    by_dest = {}
    for r in history or []:
        if not is_responded_non_mqtt(r):
            continue
        dest = r.get("destination")
        if dest:
            by_dest.setdefault(dest, []).append(r)

    out = []
    for dest, rows in sorted(by_dest.items()):
        if len(rows) < min_tests:
            continue
        fwd_weakest = []
        bck_weakest = []
        weak_hop_counts = {}
        for r in rows:
            fwd = r.get("forward") or {}
            bck = r.get("back") or {}
            f_snrs = [v for v in (fwd.get("snr_db") or []) if finite(v)]
            b_snrs = [v for v in (bck.get("snr_db") or []) if finite(v)]
            if not f_snrs or not b_snrs:
                continue
            f_min = min(f_snrs)
            b_min = min(b_snrs)
            fwd_weakest.append(f_min)
            bck_weakest.append(b_min)
            # Identify the weakest hop link segment
            if f_min <= b_min and fwd.get("nodes") and len(fwd["nodes"]) - 1 == len(fwd.get("snr_db") or []):
                idx = fwd["snr_db"].index(f_min)
                hop_pair = f"{fwd['nodes'][idx]}->{fwd['nodes'][idx + 1]}"
                weak_hop_counts[hop_pair] = weak_hop_counts.get(hop_pair, 0) + 1
            elif bck.get("nodes") and len(bck["nodes"]) - 1 == len(bck.get("snr_db") or []):
                idx = bck["snr_db"].index(b_min)
                hop_pair = f"{bck['nodes'][idx]}->{bck['nodes'][idx + 1]}"
                weak_hop_counts[hop_pair] = weak_hop_counts.get(hop_pair, 0) + 1

        if len(fwd_weakest) < min_tests or len(bck_weakest) < min_tests:
            continue
        med_fwd = median(fwd_weakest)
        med_bck = median(bck_weakest)
        diff = abs(med_fwd - med_bck)
        if diff >= threshold_db:
            weak_dir = "forward" if med_fwd < med_bck else "return"
            weak_hop = max(weak_hop_counts, key=weak_hop_counts.get) if weak_hop_counts else None
            out.append(
                {
                    "destination": dest,
                    "responded_tests": len(fwd_weakest),
                    "median_weakest_forward_snr_db": round(med_fwd, 2),
                    "median_weakest_return_snr_db": round(med_bck, 2),
                    "difference_db": round(diff, 2),
                    "weak_direction": weak_dir,
                    "weak_hop": weak_hop,
                    "policy_threshold_db": threshold_db,
                    "policy_note": f"Application policy threshold ({threshold_db:g} dB); not a protocol limit.",
                }
            )
    out.sort(key=lambda x: (-x["difference_db"], x["destination"]))
    return out


def reach_report(
    nodes: list[dict],
    history: list[dict],
    observations: list[dict] | None = None,
    diag_observations: dict | None = None,
    *,
    now: float | None = None,
) -> dict:
    now = time.time() if now is None else now
    return {
        "generated_at": now,
        "policy_lopsided_threshold_db": LOPSIDED_THRESHOLD_DB,
        "frontier": frontier_list(nodes, history, observations, diag_observations, now=now),
        "confirmed_reach": confirmed_reach(nodes, history, now=now),
        "lopsided_paths": lopsided_paths(history),
    }
