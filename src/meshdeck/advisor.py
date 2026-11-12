"""Part B (B3): Actionable Do-Next card built from existing read models (at most 6 lines)."""

from __future__ import annotations

import time

from meshdeck.delivery import delivery_summary
from meshdeck.diagnostics import finite
from meshdeck.links import backbone, critical_nodes
from meshdeck.reach import frontier_list, lopsided_paths
from meshdeck.station_config import local_station_id, own_fleet_ids

MAX_ACTIONS = 6
EMPTY_MESSAGE = (
    "No immediate actions recommended; all monitored links and probes are within normal bounds."
)


def _node_label(node_id: str, node_map: dict[str, dict]) -> str:
    rec = node_map.get(node_id) or {}
    name = rec.get("name")
    if name and name != node_id:
        return f"{name} ({node_id})"
    return str(node_id)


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
    """Build at most 6 prioritized action lines, each carrying the exact CLI command to act on it."""  # noqa: E501
    now = time.time() if now is None else float(now)
    node_map = {n["id"]: n for n in (nodes or []) if isinstance(n, dict) and n.get("id")}
    local_id = (
        next((n["id"] for n in (nodes or []) if isinstance(n, dict) and n.get("local")), None)
        or (scope.split(":", 1)[1] if isinstance(scope, str) and ":" in scope else None)
        or local_station_id()
    )
    eff_scope = scope or (f"radio:{local_id}" if local_id else "radio:local")
    actions = []

    # 1. Up to 3 frontier nodes most worth testing: farthest first, not tested in 24 hours
    front = frontier_list(nodes, history, observations, diag_observations, now=now)
    eligible_front = [
        f
        for f in front
        if f.get("last_tested") is None or (now - float(f["last_tested"])) >= 86400.0
    ][:3]
    for f in eligible_front:
        nid = f["node"]
        cmd = f'mesh traceroute {nid} --hops 3 --label "Frontier test"'
        summary = (
            f"Test frontier node {_node_label(nid, node_map)} at {f['distance_km']} km "
            f"({f['sector']}, {f.get('hops_when_heard') or '?'} hops when heard)"
        )
        actions.append(
            {
                "category": "frontier",
                "target": nid,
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
        cmd = f"mesh path {far_end} --scope {eff_scope}"
        summary = (
            f"Weakest backbone link: {_node_label(na, node_map)} ↔ {_node_label(nb, node_map)} "
            f"(median SNR {weakest['median_snr_db']:+.2f} dB over {weakest['occasion_count']} occasions)"  # noqa: E501
        )
        actions.append(
            {
                "category": "weak_backbone",
                "target": far_end,
                "summary": summary,
                "command": cmd,
                "line": f"{summary} — run: {cmd}",
            }
        )

    # 3. The critical node with the most dependents, and whether mesh site has a bypass candidate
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
                else "evaluate bypass with mesh site"
            )
            if finite(lat) and finite(lon):
                cmd = f"mesh site {float(lat):.4f} {float(lon):.4f} --height 4 --scope {eff_scope}"
            else:
                cmd = f"mesh links --scope {eff_scope}"
            summary = (
                f"Critical bridge {_node_label(cid, node_map)} has {top_c['dependent_count']} "
                f"dependent node(s) ({bypass_str})"
            )
            actions.append(
                {
                    "category": "critical_node",
                    "target": cid,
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
            cmd = f'mesh traceroute {dest} --hops 3 --label "Lopsided recheck"'
            summary = (
                f"Lopsided path to {_node_label(dest, node_map)}: Δ {top_l['difference_db']} dB "
                f"(weak {top_l['weak_direction']} hop {top_l.get('weak_hop') or 'unknown'})"
            )
            actions.append(
                {
                    "category": "lopsided_path",
                    "target": dest,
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
                cmd = f'mesh probe {target_id} --label "Delivery recheck"'
                summary = (
                    f"Low delivery rate to {_node_label(target_id, node_map)}: "
                    f"{d_sum['delivered']}/{d_sum['settled']} ({pct}% < 50%)"
                )
                actions.append(
                    {
                        "category": "low_delivery",
                        "target": target_id,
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
                lbl = _node_label(fid, node_map)
                cmd = f"mesh links --scope {eff_scope}"
                summary = f"Neighbor Info appears off on {lbl} (no neighbor report in 24h; see docs/neighbor-info.md)"  # noqa: E501
                actions.append(
                    {
                        "category": "neighbor_info",
                        "target": fid,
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
        "lines": lines,
    }
