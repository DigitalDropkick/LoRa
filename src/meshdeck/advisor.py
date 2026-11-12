"""Part B (B3) & Web Release 1: Actionable Do-Next card with realistic frontier selection and structured fields."""  # noqa: E501

from __future__ import annotations

import time

from meshdeck.delivery import delivery_summary
from meshdeck.diagnostics import finite
from meshdeck.links import backbone, critical_nodes
from meshdeck.reach import confirmed_reach, frontier_list, lopsided_paths
from meshdeck.station_config import local_station_id, own_fleet_ids
from meshdeck.ui_format import fmt_distance, fmt_snr

MAX_ACTIONS = 5
MIN_FRONTIER_CAP_KM = 30.0 * 1.609344  # 30 miles floor in km
EMPTY_MESSAGE = "Nothing needs you right now."


def _node_label(node_id: str, node_map: dict[str, dict]) -> str:
    rec = node_map.get(node_id) or {}
    name = rec.get("name")
    if name and name != node_id:
        return str(name)
    return str(node_id)


def _node_label_with_id(node_id: str, node_map: dict[str, dict]) -> str:
    rec = node_map.get(node_id) or {}
    name = rec.get("name")
    if name and name != node_id:
        return f"{name} ({node_id})"
    return str(node_id)


def eligible_do_next_frontier(
    nodes: list[dict],
    history: list[dict],
    observations: list[dict] | None = None,
    diag_observations: dict | None = None,
    *,
    now: float | None = None,
) -> tuple[list[dict], set[str]]:
    """Select realistic Do-Next frontier candidates:
    - Radio reception evidence in the last 7 days
    - Heard at 3 hops or fewer
    - Position does not come only from an internet self-report
    - Distance <= max(30 miles, 3x farthest confirmed round trip)
    - Not tested in the last 24 hours
    - Ranked by hops_when_heard (fewest first), then distance (nearest first).
    """
    now = time.time() if now is None else float(now)
    node_map = {n["id"]: n for n in (nodes or []) if isinstance(n, dict) and n.get("id")}
    cr = confirmed_reach(nodes, history, now=now)
    far_rt = (cr.get("overall_farthest") or {}).get("distance_km")
    max_dist_km = (
        max(MIN_FRONTIER_CAP_KM, 3.0 * float(far_rt)) if finite(far_rt) else MIN_FRONTIER_CAP_KM
    )

    front = frontier_list(nodes, history, observations, diag_observations, now=now)
    cutoff_7d = now - 7.0 * 86400.0
    candidates = []
    for f in front:
        nid = f.get("node")
        nrec = node_map.get(nid) or {}
        pos = nrec.get("position") if isinstance(nrec.get("position"), dict) else {}
        if (
            pos.get("source") == "self-reported via MQTT"
            or nrec.get("evidence_label") == "gateway-reported, unverified"
        ):
            continue
        lh = f.get("last_heard")
        if not finite(lh) or float(lh) < cutoff_7d:
            continue
        hops = f.get("hops_when_heard")
        if hops is not None and (not isinstance(hops, int) or hops < 0 or hops > 3):
            continue
        if hops is None:
            continue
        dist_km = f.get("distance_km")
        if not finite(dist_km) or float(dist_km) > max_dist_km:
            continue
        last_t = f.get("last_tested")
        if last_t is not None and (now - float(last_t)) < 86400.0:
            continue
        rec_hops = min(4, max(3, int(hops) + 1))
        item = dict(f, worth_testing=True, recommended_hops=rec_hops)
        candidates.append(item)

    candidates.sort(
        key=lambda x: (
            int(x.get("hops_when_heard") or 0),
            float(x.get("distance_km") or 0.0),
            x.get("node") or "",
        )
    )
    worth_ids = {c["node"] for c in candidates}
    return candidates, worth_ids


def next_actions(
    nodes: list[dict],
    history: list[dict],
    observations: list[dict] | None = None,
    diag_observations: dict | None = None,
    link_rows: list[dict] | None = None,
    delivery_rows: list[dict] | None = None,
    *,
    scope: str | None = None,
    now: float | None = None,
    bypass_candidates: int | None = None,
) -> dict:
    """Build at most 5 prioritized action cards with structured fields and CLI commands."""
    now = time.time() if now is None else float(now)
    node_map = {n["id"]: n for n in (nodes or []) if isinstance(n, dict) and n.get("id")}
    local_id = (
        next((n["id"] for n in (nodes or []) if isinstance(n, dict) and n.get("local")), None)
        or (scope.split(":", 1)[1] if isinstance(scope, str) and ":" in scope else None)
        or local_station_id()
    )
    eff_scope = scope or (f"radio:{local_id}" if local_id else "radio:local")
    actions = []

    # 1. Up to 3 realistic frontier nodes (7d RF, <=3 hops, <=max(30mi, 3x max RT), fewest hops then nearest)  # noqa: E501
    eligible_front, worth_ids = eligible_do_next_frontier(
        nodes, history, observations, diag_observations, now=now
    )
    for f in eligible_front[:3]:
        nid = f["node"]
        rec_hops = f["recommended_hops"]
        cmd = f'meshdeck traceroute {nid} --hops {rec_hops} --label "Frontier test"'
        name_clean = _node_label(nid, node_map)
        name_full = _node_label_with_id(nid, node_map)
        dist_disp = fmt_distance(f.get("distance_km"))
        hops_w = f.get("hops_when_heard")
        hops_str = "direct (0 hops)" if hops_w == 0 else f"{hops_w} hop{'' if hops_w == 1 else 's'}"
        title = f"Nearby node heard but never answered a test: {name_clean}"
        reason = f"{dist_disp} {f.get('sector', '')} · heard at {hops_str} in the last 7 days."
        summary = f"Test frontier node {name_full} at {f['distance_km']} km ({f['sector']}, {hops_w} hops when heard)"  # noqa: E501
        actions.append(
            {
                "category": "frontier",
                "severity": "info",
                "symbol": "?",
                "tone": "dim",
                "target": nid,
                "target_view": "#/network/reach",
                "target_id": nid,
                "action_label": "See them",
                "title": title,
                "reason": reason,
                "hops": rec_hops,
                "summary": summary,
                "command": cmd,
                "line": f"{summary} — run: {cmd}",
            }
        )

    # 2. The weakest backbone link by median SNR, with both ends named
    bb = backbone(link_rows or [], now=now)
    with_snr = [lk for lk in bb if finite(lk.get("median_snr_db"))]
    if with_snr and len(actions) < MAX_ACTIONS:
        weakest = min(with_snr, key=lambda lk: float(lk["median_snr_db"]))
        na, nb = weakest["node_a"], weakest["node_b"]
        far_end = nb if na == local_id else na
        cmd = f"meshdeck path {far_end} --scope {eff_scope}"
        title = f"Weakest backbone link: {_node_label(na, node_map)} ↔ {_node_label(nb, node_map)}"
        reason = f"Median {fmt_snr(weakest['median_snr_db'])} over {weakest['occasion_count']} sightings."  # noqa: E501
        summary = (
            f"Weakest backbone link: {_node_label_with_id(na, node_map)} ↔ {_node_label_with_id(nb, node_map)} "  # noqa: E501
            f"(median SNR {weakest['median_snr_db']:+.2f} dB over {weakest['occasion_count']} occasions)"  # noqa: E501
        )
        actions.append(
            {
                "category": "weak_backbone",
                "severity": "warn",
                "symbol": "▲",
                "tone": "warn",
                "target": far_end,
                "target_view": "#/network/links",
                "target_id": f"{na}<->{nb}",
                "action_label": "Open link",
                "title": title,
                "reason": reason,
                "summary": summary,
                "command": cmd,
                "line": f"{summary} — run: {cmd}",
            }
        )

    # 3. The critical node with the most dependents
    if local_id and len(actions) < MAX_ACTIONS:
        crit = critical_nodes(link_rows or [], local_id, now=now)
        if crit:
            top_c = crit[0]
            cid = top_c["node"]
            c_rec = node_map.get(cid) or {}
            pos = c_rec.get("position") or {}
            lat, lon = pos.get("latitude"), pos.get("longitude")
            bypass_str = (
                f"{bypass_candidates} bypass candidate(s) found"
                if isinstance(bypass_candidates, int)
                else "evaluate bypass with meshdeck site"
            )
            if finite(lat) and finite(lon):
                cmd = f"meshdeck site {float(lat):.4f} {float(lon):.4f} --height 4 --scope {eff_scope}"  # noqa: E501
            else:
                cmd = f"meshdeck links --scope {eff_scope}"
            cnt = top_c["dependent_count"]
            title = f"Critical bridge {_node_label(cid, node_map)} carries {cnt} dependent node{'' if cnt == 1 else 's'}"  # noqa: E501
            reason = f"Single point of relay ({bypass_str})."
            summary = (
                f"Critical bridge {_node_label_with_id(cid, node_map)} has {cnt} "
                f"dependent node(s) ({bypass_str})"
            )
            actions.append(
                {
                    "category": "critical_node",
                    "severity": "warn",
                    "symbol": "▲",
                    "tone": "warn",
                    "target": cid,
                    "target_view": "#/network/links",
                    "target_id": cid,
                    "action_label": "Open link",
                    "title": title,
                    "reason": reason,
                    "summary": summary,
                    "command": cmd,
                    "line": f"{summary} — run: {cmd}",
                }
            )

    # 4. Any lopsided path, naming the weak hop
    if len(actions) < MAX_ACTIONS:
        lop = lopsided_paths(history)
        if lop:
            top_l = lop[0]
            dest = top_l["destination"]
            cmd = f'meshdeck traceroute {dest} --hops 3 --label "Lopsided recheck"'
            title = f"Lopsided path to {_node_label(dest, node_map)}"
            reason = (
                f"Difference of {top_l['difference_db']} dB (weak {top_l['weak_direction']} hop)."
            )
            summary = (
                f"Lopsided path to {_node_label_with_id(dest, node_map)}: Δ {top_l['difference_db']} dB "  # noqa: E501
                f"(weak {top_l['weak_direction']} hop {top_l.get('weak_hop') or 'unknown'})"
            )
            actions.append(
                {
                    "category": "lopsided_path",
                    "severity": "warn",
                    "symbol": "▲",
                    "tone": "warn",
                    "target": dest,
                    "target_view": "#/network/reach",
                    "target_id": dest,
                    "action_label": "Open path",
                    "title": title,
                    "reason": reason,
                    "summary": summary,
                    "command": cmd,
                    "line": f"{summary} — run: {cmd}",
                }
            )

    # 5. Any enrolled probe target with a delivered fraction under 50% over at least 5 settled tests
    if len(actions) < MAX_ACTIONS and delivery_rows:
        by_target: dict[str, list[dict]] = {}
        for r in delivery_rows:
            if r.get("target"):
                by_target.setdefault(r["target"], []).append(r)
        for target_id, t_rows in sorted(by_target.items()):
            if len(actions) >= MAX_ACTIONS:
                break
            d_sum = delivery_summary(t_rows, now=now)
            if (
                d_sum["settled"] >= 5
                and d_sum["delivered_fraction"] is not None
                and d_sum["delivered_fraction"] < 0.5
            ):
                pct = round(d_sum["delivered_fraction"] * 100, 1)
                cmd = f'meshdeck probe {target_id} --label "Delivery recheck"'
                title = f"Low delivery rate to {_node_label(target_id, node_map)}"
                reason = f"{d_sum['delivered']} of {d_sum['settled']} delivered ({pct}%)."
                summary = (
                    f"Low delivery rate to {_node_label_with_id(target_id, node_map)}: "
                    f"{d_sum['delivered']}/{d_sum['settled']} ({pct}% < 50%)"
                )
                actions.append(
                    {
                        "category": "low_delivery",
                        "severity": "bad",
                        "symbol": "✕",
                        "tone": "bad",
                        "target": target_id,
                        "target_view": f"#/nodes/{target_id}",
                        "target_id": target_id,
                        "action_label": "Open node",
                        "title": title,
                        "reason": reason,
                        "summary": summary,
                        "command": cmd,
                        "line": f"{summary} — run: {cmd}",
                    }
                )

    # 6. E3: Any fleet node from station.toml that has sent no neighbor report in 24 hours
    if len(actions) < MAX_ACTIONS and (observations or link_rows):
        fleet_ids = sorted(own_fleet_ids())
        nb_recent = set()
        cutoff_24h = now - 86400.0
        for r in observations or []:
            if (
                r.get("kind") == "neighborinfo"
                and finite(r.get("observed"))
                and float(r["observed"]) >= cutoff_24h
                and r.get("node")
            ):
                nb_recent.add(r["node"])
        for lk in link_rows or []:
            if (
                lk.get("source_kind") == "neighborinfo"
                and finite(lk.get("observed"))
                and float(lk["observed"]) >= cutoff_24h
                and lk.get("to_node")
            ):
                nb_recent.add(lk["to_node"])
        for fid in fleet_ids:
            if len(actions) >= MAX_ACTIONS:
                break
            if fid in node_map and fid not in nb_recent:
                clean_nm = _node_label(fid, node_map)
                lbl = _node_label_with_id(fid, node_map)
                cmd = f"meshdeck links --scope {eff_scope}"
                title = f"Neighbor Info looks off on {clean_nm}"
                reason = "No neighbor report in 24 hours."
                summary = f"Neighbor Info appears off on {lbl} (no neighbor report in 24h; see docs/neighbor-info.md)"  # noqa: E501
                actions.append(
                    {
                        "category": "neighbor_info",
                        "severity": "warn",
                        "symbol": "▲",
                        "tone": "warn",
                        "target": fid,
                        "target_view": "#/help/neighbor-info",
                        "target_id": fid,
                        "action_label": "How to turn it on",
                        "title": title,
                        "reason": reason,
                        "summary": summary,
                        "command": cmd,
                        "line": f"{summary} — run: {cmd}",
                    }
                )

    actions = actions[:MAX_ACTIONS]
    lines = [a["line"] for a in actions] if actions else [EMPTY_MESSAGE]
    return {
        "generated_at": now,
        "scope": eff_scope,
        "action_count": len(actions),
        "actions": actions,
        "worth_testing_nodes": sorted(worth_ids),
        "lines": lines,
    }
