"""Part F (F1, F2, F3): Candidate site log & what-if, coverage gap finder, mesh census, and local node notes."""  # noqa: E501

from __future__ import annotations

import math
import re
import time
from collections import Counter
from pathlib import Path

from meshdeck.diagnostics import classify_rf_evidence, finite
from meshdeck.links import (
    GATEWAY_EVIDENCE_LABEL,
    GATEWAY_SOURCE_KINDS,
    backbone,
    critical_nodes,
    link_summary,
)
from meshdeck.model import MeshError, node_id
from meshdeck.presentation import _coordinates
from meshdeck.reach import frontier_list
from meshdeck.station_config import (
    antenna_heights,
    base_coordinates,
    local_station_id,
    own_fleet_ids,
)
from meshdeck.terrain import (
    DEFAULT_HEIGHT_M,
    _great_circle_distance_m,
    default_terrain_dir,
    evaluate_site,
    height_values_map,
    line_of_sight,
    resolve_antenna_heights,
)

SITE_STATUSES = (
    "idea",
    "to visit",
    "tested",
    "permission asked",
    "installed",
    "rejected",
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS sites (
    scope TEXT NOT NULL,
    name TEXT NOT NULL,
    latitude REAL NOT NULL,
    longitude REAL NOT NULL,
    height_m REAL NOT NULL DEFAULT 10.0,
    status TEXT NOT NULL DEFAULT 'idea',
    notes TEXT NOT NULL DEFAULT '',
    created REAL NOT NULL,
    updated REAL NOT NULL,
    PRIMARY KEY(scope, name)
);
CREATE INDEX IF NOT EXISTS sites_status ON sites(scope, status);

CREATE TABLE IF NOT EXISTS node_notes (
    scope TEXT NOT NULL,
    node_id TEXT NOT NULL,
    note TEXT NOT NULL,
    updated REAL NOT NULL,
    PRIMARY KEY(scope, node_id)
);
"""

ROLE_NAMES = {
    0: "CLIENT",
    1: "CLIENT_MUTE",
    2: "ROUTER",
    3: "ROUTER_CLIENT",
    4: "REPEATER",
    5: "TRACKER",
    6: "SENSOR",
    7: "TAK",
    8: "CLIENT_HIDDEN",
    9: "LOST_AND_FOUND",
    10: "TAK_TRACKER",
    11: "ROUTER_LATE",
}


def _clean_site_name(name: str) -> str:
    s = re.sub(r"[^A-Za-z0-9_. -]", "", (name or "").strip())[:64].strip()
    if not s:
        raise MeshError("Provide a valid site name (1..64 characters).")
    return s


def _validate_status(status: str) -> str:
    st = (status or "idea").strip().lower()
    if st not in SITE_STATUSES:
        raise MeshError(f"Invalid site status {status!r}; choose from: {', '.join(SITE_STATUSES)}.")
    return st


def _round_coord(val: float, privacy: str) -> float:
    return round(float(val), 6 if privacy == "precise" else 3)


def coverage_gaps(
    survey_rep: dict,
    *,
    cluster_radius_m: float = 400.0,
    nodes: list[dict] | None = None,
    links: list[dict] | None = None,
    backbone_links: list[dict] | None = None,
    critical: list[dict] | None = None,
    frontier: list[dict] | None = None,
    terrain_dir: Path | None = None,
    suggest: bool = False,
    height_m: float = 10.0,
    step_m: float = 500.0,
    heights: dict[str, float] | None = None,
    privacy: str = "generalized",
) -> dict:
    """F2: Cluster no_reception stretches and MQTT-only breadcrumbs across surveys; optionally suggest gap-filler sites."""  # noqa: E501
    windows = survey_rep.get("windows") or []
    surveys = survey_rep.get("surveys") or []
    raw_points = []
    for s_idx, s in enumerate(surveys):
        s_node = s.get("node") or f"survey-{s_idx}"
        for nr_idx, nr in enumerate(s.get("no_reception") or []):
            sp = nr.get("start_position") or {}
            ep = nr.get("end_position") or {}
            lat1, lon1 = sp.get("latitude"), sp.get("longitude")
            lat2, lon2 = ep.get("latitude"), ep.get("longitude")
            if finite(lat1) and finite(lon1) and finite(lat2) and finite(lon2):
                clat = (float(lat1) + float(lat2)) / 2.0
                clon = (float(lon1) + float(lon2)) / 2.0
                t_mid = (
                    (float(nr.get("started") or 0) + float(nr.get("finished") or 0)) / 2.0
                ) or 0.0
                win_ids = [
                    w["ident"]
                    for w in windows
                    if finite(w.get("started"))
                    and float(w["started"]) <= float(nr.get("finished") or t_mid or 0)
                    and (
                        w.get("finished") is None
                        or float(w["finished"]) >= float(nr.get("started") or t_mid or 0)
                    )
                ]
                raw_points.append(
                    {
                        "kind": "no_reception",
                        "node": s_node,
                        "latitude": clat,
                        "longitude": clon,
                        "time": t_mid,
                        "duration_s": float(nr.get("duration_s") or 0.0),
                        "distance_m": float(nr.get("distance_m") or 0.0),
                        "windows": set(win_ids) if win_ids else {f"stretch:{s_node}:{nr_idx}"},
                        "is_stretch": True,
                    }
                )
        for _b_idx, b in enumerate(s.get("breadcrumbs") or []):  # noqa: E501
            if b.get("best_arrival_class") == "MQTT only":
                pos = b.get("position") or {}
                lat, lon = pos.get("latitude"), pos.get("longitude")
                if finite(lat) and finite(lon):
                    bt = float(b.get("time") or 0.0)
                    win_ids = [
                        w["ident"]
                        for w in windows
                        if finite(w.get("started"))
                        and float(w["started"]) <= bt
                        and (w.get("finished") is None or float(w["finished"]) >= bt)
                    ]
                    raw_points.append(
                        {
                            "kind": "mqtt_only_breadcrumb",
                            "node": s_node,
                            "latitude": float(lat),
                            "longitude": float(lon),
                            "time": bt,
                            "duration_s": 0.0,
                            "distance_m": 0.0,
                            "windows": set(win_ids)
                            if win_ids
                            else {f"mqtt:{s_node}:{int(bt // 300)}"},
                            "is_stretch": False,
                        }
                    )

    clusters: list[dict] = []
    for pt in raw_points:
        placed = False
        for cl in clusters:
            d_m = _great_circle_distance_m(
                (pt["latitude"], pt["longitude"]), (cl["lat"], cl["lon"])
            )
            if d_m <= float(cluster_radius_m):
                cl["points"].append(pt)
                n_pts = len(cl["points"])
                cl["lat"] = sum(p["latitude"] for p in cl["points"]) / n_pts
                cl["lon"] = sum(p["longitude"] for p in cl["points"]) / n_pts
                cl["windows"].update(pt["windows"])
                placed = True
                break
        if not placed:
            clusters.append(
                {
                    "lat": pt["latitude"],
                    "lon": pt["longitude"],
                    "points": [pt],
                    "windows": set(pt["windows"]),
                }
            )

    gaps = []
    for idx, cl in enumerate(clusters, start=1):
        pts = sorted(cl["points"], key=lambda x: x["time"])
        crossings = 0
        last_t = None
        for p in pts:
            if p["is_stretch"]:
                crossings += 1
                last_t = p["time"]
            elif last_t is None or abs(p["time"] - last_t) >= 120.0:
                crossings += 1
                last_t = p["time"]
        win_count = len(cl["windows"])
        confirmed = win_count >= 2 or crossings >= 2
        gaps.append(
            {
                "gap_id": f"gap-{idx}",
                "status": "confirmed_gap" if confirmed else "unconfirmed",
                "confirmed": confirmed,
                "evidence_label": "confirmed across >=2 surveys/crossings"
                if confirmed
                else "seen once, unconfirmed",
                "centroid": {
                    "latitude": _round_coord(cl["lat"], privacy),
                    "longitude": _round_coord(cl["lon"], privacy),
                },
                "_raw_centroid": (cl["lat"], cl["lon"]),
                "crossing_count": max(1, crossings),
                "survey_window_count": win_count,
                "stretch_count": sum(1 for p in pts if p["is_stretch"]),
                "mqtt_only_count": sum(1 for p in pts if not p["is_stretch"]),
                "total_duration_s": round(sum(p["duration_s"] for p in pts), 1),
                "max_distance_m": round(max((p["distance_m"] for p in pts), default=0.0), 1),
            }
        )
    gaps.sort(key=lambda g: (not g["confirmed"], -g["crossing_count"], -g["total_duration_s"]))

    suggestions = []
    if suggest and gaps:
        heights = heights or {}
        bb_nodes = {lk["node_a"] for lk in (backbone_links or [])} | {
            lk["node_b"] for lk in (backbone_links or [])
        }
        local_ids = {
            n["id"] for n in (nodes or []) if isinstance(n, dict) and n.get("local") and n.get("id")
        }
        anchor_ids = bb_nodes | local_ids
        anchor_coords = {}
        for n in nodes or []:
            if isinstance(n, dict) and n.get("id") in anchor_ids:
                c = _coordinates(n.get("position"))
                if c:
                    anchor_coords[n["id"]] = c
        if not anchor_coords:
            bc = base_coordinates()
            if bc:
                anchor_coords[local_station_id() or "!base"] = bc

        lats = [g["_raw_centroid"][0] for g in gaps] + [c[0] for c in anchor_coords.values()]
        lons = [g["_raw_centroid"][1] for g in gaps] + [c[1] for c in anchor_coords.values()]
        south, north = min(lats) - 0.01, max(lats) + 0.01
        west, east = min(lons) - 0.01, max(lons) + 0.01
        mid_lat = (south + north) / 2.0
        lat_step = max(float(step_m), 100.0) / 111320.0
        lon_step = max(float(step_m), 100.0) / max(
            10000.0, 111320.0 * math.cos(math.radians(mid_lat))
        )
        n_lat = min(15, max(1, int(math.ceil((north - south) / lat_step))))
        n_lon = min(15, max(1, int(math.ceil((east - west) / lon_step))))
        candidates = []
        for i in range(n_lat + 1):
            clat = south + i * ((north - south) / max(1, n_lat))
            for j in range(n_lon + 1):
                clon = west + j * ((east - west) / max(1, n_lon))
                # Check LOS to anchor/backbone nodes
                clear_anchors = []
                for aid, acoord in anchor_coords.items():
                    los_a = line_of_sight(
                        (clat, clon),
                        acoord,
                        terrain_dir=terrain_dir,
                        height_a_m=float(height_m),
                        height_b_m=heights.get(aid, DEFAULT_HEIGHT_M),
                    )
                    if los_a["verdict"] in {"clear", "marginal"}:
                        clear_anchors.append(aid)
                if not clear_anchors:
                    continue
                covered_gaps = []
                for g in gaps:
                    los_g = line_of_sight(
                        (clat, clon),
                        g["_raw_centroid"],
                        terrain_dir=terrain_dir,
                        height_a_m=float(height_m),
                        height_b_m=DEFAULT_HEIGHT_M,
                    )
                    if los_g["verdict"] in {"clear", "marginal"}:
                        covered_gaps.append(g["gap_id"])
                if covered_gaps:
                    candidates.append(
                        {
                            "latitude": _round_coord(clat, privacy),
                            "longitude": _round_coord(clon, privacy),
                            "_raw_lat": round(clat, 6),
                            "_raw_lon": round(clon, 6),
                            "height_m": float(height_m),
                            "covered_gaps": covered_gaps,
                            "covered_gap_count": len(covered_gaps),
                            "backbone_anchors": sorted(clear_anchors),
                            "score": len(covered_gaps) * 10 + len(clear_anchors),
                        }
                    )
        candidates.sort(key=lambda c: (-c["score"], c["_raw_lat"], c["_raw_lon"]))
        suggestions = candidates[:5]

    for g in gaps:
        g.pop("_raw_centroid", None)
    return {
        "privacy": privacy,
        "cluster_radius_m": float(cluster_radius_m),
        "gap_count": len(gaps),
        "confirmed_gap_count": sum(1 for g in gaps if g["confirmed"]),
        "unconfirmed_gap_count": sum(1 for g in gaps if not g["confirmed"]),
        "gaps": gaps,
        "suggestions": [{k: v for k, v in s.items() if not k.startswith("_")} for s in suggestions],
        "_raw_suggestions": suggestions,
    }


def _parse_fw_tuple(ver: str) -> tuple[int, ...]:
    nums = [int(x) for x in re.findall(r"\d+", str(ver or ""))[:4]]
    return tuple(nums) if nums else (0,)


def census(
    nodes: list[dict],
    observations: list[dict],
    link_rows: list[dict],
    *,
    gw_report: dict | None = None,
    notes_map: dict[str, dict] | None = None,
    fleet_ids: set[str] | None = None,
    now: float | None = None,
    window_days: float = 30.0,
) -> dict:
    """F3: 30-day mesh census by role, firmware, hardware, and evidence source, plus well-placed clients and fleet firmware audit."""  # noqa: E501
    now = time.time() if now is None else float(now)
    cutoff = now - float(window_days) * 86400.0
    notes_map = notes_map or {}
    fleet_ids = set(fleet_ids) if fleet_ids is not None else own_fleet_ids()

    node_map: dict[str, dict] = {}
    for n in nodes or []:
        if isinstance(n, dict) and isinstance(n.get("id"), str) and n["id"].startswith("!"):
            node_map[n["id"]] = dict(n)

    active_ids: set[str] = set()
    ev_sources_by_node: dict[str, set[str]] = {}
    fw_by_node: dict[str, str] = {}
    hw_by_node: dict[str, str] = {}
    role_by_node: dict[str, str] = {}

    for nid, n in node_map.items():
        lh = n.get("last_heard")
        if finite(lh) and float(lh) >= cutoff:
            active_ids.add(nid)
        meta = n.get("metadata") if isinstance(n.get("metadata"), dict) else {}
        user = n.get("user") if isinstance(n.get("user"), dict) else {}
        role = n.get("role") or user.get("role") or meta.get("role")
        if isinstance(role, int):
            role = ROLE_NAMES.get(role, f"ROLE_{role}")
        if role:
            role_by_node[nid] = str(role)
        fw = (
            n.get("firmware_version") or meta.get("firmware_version") or meta.get("firmwareVersion")
        )
        if fw:
            fw_by_node[nid] = str(fw)
        hw = (
            n.get("hw_model") or user.get("hwModel") or user.get("hw_model") or meta.get("hw_model")
        )
        if hw:
            hw_by_node[nid] = str(hw)

    for r in observations or []:
        obs_t = r.get("observed")
        nid = r.get("node")
        if not (
            isinstance(nid, str)
            and nid.startswith("!")
            and finite(obs_t)
            and float(obs_t) >= cutoff
        ):
            continue
        active_ids.add(nid)
        ev = r.get("evidence") if isinstance(r.get("evidence"), dict) else {}
        meas = r.get("measurements") if isinstance(r.get("measurements"), dict) else {}
        rf = classify_rf_evidence(ev)
        if str(r.get("scope") or "").startswith("station:"):
            ev_sources_by_node.setdefault(nid, set()).add("second_station")
        elif rf["mqtt_assisted"]:
            ev_sources_by_node.setdefault(nid, set()).add("mqtt_only")
        elif rf["rf_class"] == "direct_rf":
            ev_sources_by_node.setdefault(nid, set()).add("direct_rf")
        elif rf["rf_reception"]:
            ev_sources_by_node.setdefault(nid, set()).add("relayed_rf")
        if r.get("kind") == "user":
            if meas.get("role") and nid not in role_by_node:
                role_by_node[nid] = str(meas["role"])
            if meas.get("hw_model") and nid not in hw_by_node:
                hw_by_node[nid] = str(meas["hw_model"])
            if meas.get("firmware_version") and nid not in fw_by_node:
                fw_by_node[nid] = str(meas["firmware_version"])

    measured_links_by_node: dict[str, set[str]] = {}
    measured_snrs_by_node: dict[str, list[float]] = {}
    for lk in link_rows or []:
        obs_t = lk.get("observed")
        if not finite(obs_t) or float(obs_t) < cutoff:
            continue
        u, v = lk.get("from_node"), lk.get("to_node")
        sk = str(lk.get("source_kind") or "")
        if not (
            isinstance(u, str) and u.startswith("!") and isinstance(v, str) and v.startswith("!")
        ):
            continue
        active_ids.update((u, v))
        if sk in GATEWAY_SOURCE_KINDS:
            ev_sources_by_node.setdefault(u, set()).add("gateway_reported_unverified")
            ev_sources_by_node.setdefault(v, set()).add("gateway_reported_unverified")
        else:
            if str(lk.get("scope") or "").startswith("station:"):
                ev_sources_by_node.setdefault(u, set()).add("second_station")
                ev_sources_by_node.setdefault(v, set()).add("second_station")
            if sk in {"traceroute", "neighborinfo", "direct", "relay"}:
                ev_sources_by_node.setdefault(u, set()).add(
                    "direct_rf" if sk == "direct" else ("relayed_rf" if sk == "relay" else sk)
                )
                ev_sources_by_node.setdefault(v, set()).add(
                    "direct_rf" if sk == "direct" else ("relayed_rf" if sk == "relay" else sk)
                )
            measured_links_by_node.setdefault(u, set()).add(v)
            measured_links_by_node.setdefault(v, set()).add(u)
            if finite(lk.get("snr")):
                measured_snrs_by_node.setdefault(u, []).append(float(lk["snr"]))
                measured_snrs_by_node.setdefault(v, []).append(float(lk["snr"]))

    for gw in (gw_report or {}).get("gateways") or []:
        gid = gw.get("gateway_id")
        if (
            isinstance(gid, str)
            and gid.startswith("!")
            and finite(gw.get("last_seen"))
            and float(gw["last_seen"]) >= cutoff
        ):
            active_ids.add(gid)
            ev_sources_by_node.setdefault(gid, set()).add("gateway_reported_unverified")
            mr = gw.get("map_report") if isinstance(gw.get("map_report"), dict) else {}
            if mr.get("firmware_version") and gid not in fw_by_node:
                fw_by_node[gid] = f"{mr['firmware_version']} (self-reported via MQTT)"
            if mr.get("role") is not None and gid not in role_by_node:
                r_val = mr["role"]
                role_by_node[gid] = (
                    ROLE_NAMES.get(r_val, str(r_val)) if isinstance(r_val, int) else str(r_val)
                )
            if mr.get("hw_model") is not None and gid not in hw_by_node:
                hw_by_node[gid] = str(mr["hw_model"])

    by_role: Counter = Counter()
    by_firmware: Counter = Counter()
    by_hardware: Counter = Counter()
    by_source: Counter = Counter()

    for nid in sorted(active_ids):
        by_role[role_by_node.get(nid, "UNKNOWN")] += 1
        by_firmware[fw_by_node.get(nid, "unknown")] += 1
        by_hardware[hw_by_node.get(nid, "unknown")] += 1
        srcs = ev_sources_by_node.get(nid) or {"unknown"}
        for s in srcs:
            by_source[s] += 1

    well_placed_clients = []
    for nid in sorted(active_ids):
        if nid in fleet_ids:
            continue
        role_str = role_by_node.get(nid, "CLIENT").upper()
        if "ROUTER" in role_str or "REPEATER" in role_str:
            continue
        peers = measured_links_by_node.get(nid, set())
        if not peers:
            continue
        snrs = measured_snrs_by_node.get(nid, [])
        nrec = node_map.get(nid) or {}
        note_rec = notes_map.get(nid)
        well_placed_clients.append(
            {
                "node": nid,
                "name": nrec.get("name", nid),
                "role": role_str,
                "measured_link_count": len(peers),
                "measured_peers": sorted(peers),
                "median_snr_db": round(sorted(snrs)[len(snrs) // 2], 2) if snrs else None,
                "note": note_rec["note"]
                if isinstance(note_rec, dict)
                else (str(note_rec) if note_rec else None),
            }
        )
    well_placed_clients.sort(
        key=lambda x: (-x["measured_link_count"], -(x["median_snr_db"] or -999.0), x["node"])
    )

    known_fws = [fw.split()[0] for fw in fw_by_node.values() if fw and fw != "unknown"]
    highest_fw = max(known_fws, key=_parse_fw_tuple) if known_fws else None
    highest_tuple = _parse_fw_tuple(highest_fw) if highest_fw else (0,)
    fleet_audit = []
    for fid in sorted(fleet_ids):
        f_parts = (fw_by_node.get(fid) or "").split()
        f_fw = f_parts[0] if f_parts else None
        outdated = bool(f_fw and highest_fw and _parse_fw_tuple(f_fw) < highest_tuple)
        nrec = node_map.get(fid) or {}
        fleet_audit.append(
            {
                "node": fid,
                "name": nrec.get("name", fid),
                "firmware_version": f_fw,
                "latest_observed_firmware": highest_fw,
                "outdated": outdated,
            }
        )

    return {
        "generated_at": now,
        "window_days": float(window_days),
        "active_node_count": len(active_ids),
        "by_role": dict(by_role.most_common()),
        "by_firmware": dict(by_firmware.most_common()),
        "by_hardware": dict(by_hardware.most_common()),
        "by_evidence_source": dict(by_source.most_common()),
        "well_placed_clients": well_placed_clients[:20],
        "fleet_firmware_audit": fleet_audit,
        "outdated_fleet_nodes": [f for f in fleet_audit if f["outdated"]],
    }


class PlanningStore:
    """Mixin for Store providing F1 (sites & what-if), F2 (gaps), and F3 (census & private node notes)."""  # noqa: E501

    def save_site(
        self,
        scope: str,
        name: str,
        latitude: float,
        longitude: float,
        *,
        height_m: float = 10.0,
        status: str = "idea",
        notes: str = "",
        now: float | None = None,
    ) -> dict:
        clean_name = _clean_site_name(name)
        st = _validate_status(status)
        if not (
            finite(latitude)
            and -90.0 <= float(latitude) <= 90.0
            and finite(longitude)
            and -180.0 <= float(longitude) <= 180.0
        ):
            raise MeshError("Site latitude must be in [-90, 90] and longitude in [-180, 180].")
        if not (finite(height_m) and 0.0 <= float(height_m) <= 500.0):
            raise MeshError("Site height_m must be between 0 and 500 metres.")
        now = time.time() if now is None else float(now)
        clean_notes = str(notes or "").strip()[:500]
        with self.lock, self.db:
            existing = self.db.execute(
                "SELECT created FROM sites WHERE scope=? AND name=?", (scope, clean_name)
            ).fetchone()
            created = float(existing["created"]) if existing else now
            self.db.execute(
                "INSERT OR REPLACE INTO sites VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    scope,
                    clean_name,
                    round(float(latitude), 6),
                    round(float(longitude), 6),
                    float(height_m),
                    st,
                    clean_notes,
                    created,
                    now,
                ),
            )
        return {
            "scope": scope,
            "name": clean_name,
            "latitude": round(float(latitude), 6),
            "longitude": round(float(longitude), 6),
            "height_m": float(height_m),
            "status": st,
            "notes": clean_notes,
            "created": created,
            "updated": now,
        }

    def list_sites(self, scope: str, *, status: str | None = None) -> list[dict]:
        with self.lock:
            if status:
                st = _validate_status(status)
                rows = self.db.execute(
                    "SELECT * FROM sites WHERE scope=? AND status=? ORDER BY updated DESC, name ASC",  # noqa: E501
                    (scope, st),
                ).fetchall()
            else:
                rows = self.db.execute(
                    "SELECT * FROM sites WHERE scope=? ORDER BY updated DESC, name ASC",
                    (scope,),
                ).fetchall()
        return [dict(r) for r in rows]

    def update_site_status(
        self, scope: str, name: str, status: str, *, now: float | None = None
    ) -> dict:
        clean_name = _clean_site_name(name)
        st = _validate_status(status)
        now = time.time() if now is None else float(now)
        with self.lock, self.db:
            row = self.db.execute(
                "SELECT * FROM sites WHERE scope=? AND name=?", (scope, clean_name)
            ).fetchone()
            if not row:
                raise MeshError(f"Unknown site {clean_name!r}.")
            self.db.execute(
                "UPDATE sites SET status=?, updated=? WHERE scope=? AND name=?",
                (st, now, scope, clean_name),
            )
            updated = dict(row, status=st, updated=now)
        return updated

    def update_site_note(
        self,
        scope: str,
        name: str,
        notes: str,
        *,
        replace: bool = False,
        now: float | None = None,
    ) -> dict:
        clean_name = _clean_site_name(name)
        now = time.time() if now is None else float(now)
        addition = str(notes or "").strip()[:500]
        with self.lock, self.db:
            row = self.db.execute(
                "SELECT * FROM sites WHERE scope=? AND name=?", (scope, clean_name)
            ).fetchone()
            if not row:
                raise MeshError(f"Unknown site {clean_name!r}.")
            prev = str(row["notes"] or "").strip()
            merged_notes = addition if (replace or not prev) else f"{prev}; {addition}"[:500]
            self.db.execute(
                "UPDATE sites SET notes=?, updated=? WHERE scope=? AND name=?",
                (merged_notes, now, scope, clean_name),
            )
            updated = dict(row, notes=merged_notes, updated=now)
        return updated

    def remove_site(self, scope: str, name: str) -> dict:
        clean_name = _clean_site_name(name)
        with self.lock, self.db:
            cur = self.db.execute("DELETE FROM sites WHERE scope=? AND name=?", (scope, clean_name))
            if cur.rowcount == 0:
                raise MeshError(f"Unknown site {clean_name!r}.")
        return {"scope": scope, "name": clean_name, "removed": True}

    def save_search_candidates(
        self, scope: str, search_result: dict, count: int, *, now: float | None = None
    ) -> list[dict]:
        top = (search_result.get("candidates") or [])[: max(1, min(int(count), 10))]
        height_m = float((search_result.get("search") or {}).get("height_m") or 10.0)
        saved = []
        for idx, c in enumerate(top, start=1):
            lat, lon = c.get("latitude"), c.get("longitude")
            if not (finite(lat) and finite(lon)):
                continue
            nm = f"candidate-{idx}-{abs(float(lat)):.3f}-{abs(float(lon)):.3f}"
            saved.append(
                self.save_site(
                    scope,
                    nm,
                    float(lat),
                    float(lon),
                    height_m=height_m,
                    status="idea",
                    notes=f"site-search rank {idx} (score {c.get('score')})",
                    now=now,
                )
            )
        return saved

    def what_if_sites(
        self, scope: str, site_names: list[str], *, terrain_dir: Path | None = None
    ) -> dict:
        """F1: Simulate one or more saved candidate repeater sites against measured and gateway-reported nodes."""  # noqa: E501
        if not site_names:
            raise MeshError("Provide at least one saved site name for what-if evaluation.")
        all_sites = {s["name"]: s for s in self.list_sites(scope)}
        selected = []
        for nm in site_names:
            clean = _clean_site_name(nm)
            if clean not in all_sites:
                raise MeshError(f"Unknown saved site {clean!r}.")
            selected.append(all_sites[clean])

        st_rows = (
            [s for s in self.stations() if s["scope"] == scope] if hasattr(self, "stations") else []
        )
        snap_nodes = st_rows[0]["snapshot"].get("nodes", []) if st_rows else []
        merged = self.sync_node_archive({"scope": scope, "nodes": snap_nodes})
        nodes = list(merged.get("nodes", []))
        node_map = {n["id"]: n for n in nodes if isinstance(n, dict) and n.get("id")}

        # Add gateway-reported positioned nodes (from MAP_REPORT_APP) if not already positioned
        gw_rep = self.gateways_report(scope) if hasattr(self, "gateways_report") else {}
        gw_node_ids = set()
        for gw in gw_rep.get("gateways") or []:
            gid = gw.get("gateway_id")
            if isinstance(gid, str) and gid.startswith("!"):
                gw_node_ids.add(gid)
                mr = gw.get("map_report") if isinstance(gw.get("map_report"), dict) else {}
                pos = mr.get("position") if isinstance(mr.get("position"), dict) else None
                if pos and (gid not in node_map or not _coordinates(node_map[gid].get("position"))):
                    rec = dict(node_map.get(gid) or {"id": gid, "name": gid})
                    rec["position"] = pos
                    rec["evidence_label"] = GATEWAY_EVIDENCE_LABEL
                    node_map[gid] = rec
        for lk in gw_rep.get("gateway_links") or []:
            gw_node_ids.update((lk["node_a"], lk["node_b"]))
        nodes = list(node_map.values())

        raw_links = self.link_rows(scope)
        measured_rows = [r for r in raw_links if r.get("source_kind") not in GATEWAY_SOURCE_KINDS]
        measured_node_ids = {
            r["from_node"] for r in measured_rows if isinstance(r.get("from_node"), str)
        } | {r["to_node"] for r in measured_rows if isinstance(r.get("to_node"), str)}
        obs = self.observation_history(scope, limit=5000)
        for r in obs:
            ev = r.get("evidence") if isinstance(r.get("evidence"), dict) else {}
            rf = classify_rf_evidence(ev)
            if rf["rf_reception"] and not rf["mqtt_assisted"] and isinstance(r.get("node"), str):
                measured_node_ids.add(r["node"])

        sum_links = link_summary(measured_rows, include_gateway_reports=False)
        bb_links = backbone(measured_rows, include_gateway_reports=False)
        local_id = scope.split(":", 1)[1] if ":" in scope else scope
        crit = critical_nodes(measured_rows, local_id, include_gateway_reports=False)
        hist = self.diagnostic_history(scope, limit=5000)
        diag_obs = self.diagnostic_observations(scope)
        front = frontier_list(nodes, hist, obs, diag_obs)
        tdir = Path(terrain_dir) if terrain_dir else default_terrain_dir(self.root)
        heights = {
            **height_values_map(
                resolve_antenna_heights(
                    nodes, [r for r in obs if r.get("kind") == "position"], terrain_dir=tdir
                )
            ),
            **antenna_heights(),
        }

        per_site = []
        measured_unlocked = {}
        gw_unlocked = {}
        reached_frontier = set()
        bypassed_crit = set()
        backbone_reached_sites = set()

        for s in selected:
            ev = evaluate_site(
                s["latitude"],
                s["longitude"],
                s["height_m"],
                nodes,
                sum_links,
                bb_links,
                crit,
                front,
                terrain_dir=tdir,
                heights=heights,
            )
            per_site.append({"site": s, "evaluation": ev})
            if ev["clear_backbone_count"] > 0 or local_id in [
                x["node"] for x in ev["nodes_by_verdict"].get("clear", [])
            ]:
                backbone_reached_sites.add(s["name"])
            reached_frontier.update(ev.get("clear_frontier_nodes") or [])
            bypassed_crit.update(ev.get("critical_bypass_nodes") or [])
            for v_key in ("clear", "marginal"):
                for item in ev["nodes_by_verdict"].get(v_key, []):
                    nid = item["node"]
                    if nid == local_id:
                        continue
                    if nid in gw_node_ids and nid not in measured_node_ids:
                        gw_unlocked[nid] = {
                            "node": nid,
                            "name": item.get("name", nid),
                            "via_site": s["name"],
                            "verdict": v_key,
                            "distance_km": item["distance_km"],
                            "evidence_label": GATEWAY_EVIDENCE_LABEL,
                            "verified": False,
                        }
                    else:
                        measured_unlocked[nid] = {
                            "node": nid,
                            "name": item.get("name", nid),
                            "via_site": s["name"],
                            "verdict": v_key,
                            "distance_km": item["distance_km"],
                            "evidence_label": "measured",
                            "verified": True,
                        }

        site_links = []
        for i, sa in enumerate(selected):
            for sb in selected[i + 1 :]:
                los = line_of_sight(
                    (sa["latitude"], sa["longitude"]),
                    (sb["latitude"], sb["longitude"]),
                    terrain_dir=tdir,
                    height_a_m=sa["height_m"],
                    height_b_m=sb["height_m"],
                )
                site_links.append(
                    {
                        "site_a": sa["name"],
                        "site_b": sb["name"],
                        "verdict": los["verdict"],
                        "distance_km": los["distance_km"],
                        "worst_point": los["worst_point"],
                    }
                )

        return {
            "scope": scope,
            "sites": selected,
            "site_to_site_links": site_links,
            "measured_unlocked_count": len(measured_unlocked),
            "measured_unlocked_nodes": sorted(
                measured_unlocked.values(), key=lambda x: x["distance_km"]
            ),
            "gateway_reported_unlocked_count": len(gw_unlocked),
            "gateway_reported_unlocked_nodes": sorted(
                gw_unlocked.values(), key=lambda x: x["distance_km"]
            ),
            "gateway_evidence_label": GATEWAY_EVIDENCE_LABEL,
            "clear_frontier_nodes": sorted(reached_frontier),
            "critical_bypass_nodes": sorted(bypassed_crit),
            "per_site": per_site,
        }

    def gaps_report(
        self,
        scope: str,
        *,
        suggest: bool = False,
        save_suggestions: bool = False,
        height_m: float = 10.0,
        step_m: float = 500.0,
        privacy: str = "generalized",
        terrain_dir: Path | None = None,
    ) -> dict:
        srep = self.survey_report(scope, privacy="precise")
        st_rows = (
            [s for s in self.stations() if s["scope"] == scope] if hasattr(self, "stations") else []
        )
        snap_nodes = st_rows[0]["snapshot"].get("nodes", []) if st_rows else []
        merged = self.sync_node_archive({"scope": scope, "nodes": snap_nodes})
        nodes = merged.get("nodes", [])
        lrep = self.links_report(scope)
        tdir = Path(terrain_dir) if terrain_dir else default_terrain_dir(self.root)
        res = coverage_gaps(
            srep,
            nodes=nodes,
            links=lrep.get("links", []),
            backbone_links=lrep.get("backbone", []),
            critical=lrep.get("critical_nodes", []),
            terrain_dir=tdir,
            suggest=bool(suggest or save_suggestions),
            height_m=height_m,
            step_m=step_m,
            privacy=privacy,
        )
        raw_suggs = res.pop("_raw_suggestions", [])
        saved = []
        if save_suggestions and raw_suggs:
            for idx, s in enumerate(raw_suggs[:5], start=1):
                nm = f"gap-filler-{idx}-{abs(float(s['_raw_lat'])):.3f}-{abs(float(s['_raw_lon'])):.3f}"  # noqa: E501
                saved.append(
                    self.save_site(
                        scope,
                        nm,
                        float(s["_raw_lat"]),
                        float(s["_raw_lon"]),
                        height_m=float(height_m),
                        status="idea",
                        notes=f"Gap filler covering {', '.join(s['covered_gaps'])}",
                    )
                )
        res["saved_sites"] = saved
        return res

    def set_node_note(self, scope: str, node: str, note: str, *, now: float | None = None) -> dict:
        target = node_id(node, broadcast=False)
        now = time.time() if now is None else float(now)
        clean_note = str(note or "").strip()[:500]
        with self.lock, self.db:
            if not clean_note:
                self.db.execute(
                    "DELETE FROM node_notes WHERE scope=? AND node_id=?", (scope, target)
                )
            else:
                self.db.execute(
                    "INSERT OR REPLACE INTO node_notes VALUES (?,?,?,?)",
                    (scope, target, clean_note, now),
                )
        return {"scope": scope, "node": target, "note": clean_note, "updated": now}

    def node_notes(self, scope: str) -> dict[str, dict]:
        with self.lock:
            rows = self.db.execute(
                "SELECT * FROM node_notes WHERE scope=? ORDER BY node_id ASC", (scope,)
            ).fetchall()
        return {r["node_id"]: dict(r) for r in rows}

    def census_report(
        self, scope: str, *, window_days: float = 30.0, now: float | None = None
    ) -> dict:
        now = time.time() if now is None else float(now)
        since = now - float(window_days) * 86400.0
        st_rows = (
            [s for s in self.stations() if s["scope"] == scope] if hasattr(self, "stations") else []
        )
        snap_nodes = st_rows[0]["snapshot"].get("nodes", []) if st_rows else []
        merged = self.sync_node_archive({"scope": scope, "nodes": snap_nodes})
        obs = self.observation_history(scope, limit=20000)
        lks = self.link_rows(scope, since=since)
        gw_rep = self.gateways_report(scope, now=now, window_days=window_days)
        notes = self.node_notes(scope)
        rep = census(
            merged.get("nodes", []),
            obs,
            lks,
            gw_report=gw_rep,
            notes_map=notes,
            now=now,
            window_days=window_days,
        )
        rep["scope"] = scope
        return rep
