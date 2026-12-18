"""Step 8 & Part A (A2/A3): Offline 1-arc-second (.hgt) terrain line-of-sight and site scoring.

Terrain only: knows nothing about trees, buildings, antenna gain, or RF noise.
"""

from __future__ import annotations

import hashlib
import json
import math
import struct
from collections import OrderedDict
from functools import lru_cache
from pathlib import Path
from threading import RLock

from platformdirs import user_data_path

from meshdeck.diagnostics import finite
from meshdeck.model import MeshError
from meshdeck.presentation import _coordinates

HGT_SAMPLES = 3601
HGT_BYTES = HGT_SAMPLES * HGT_SAMPLES * 2  # 25,934,402 bytes
VOID_SAMPLE = -32768
EARTH_RADIUS_M = 6371008.8
EFFECTIVE_EARTH_RADIUS_M = (4.0 / 3.0) * EARTH_RADIUS_M
SPEED_OF_LIGHT = 299792458.0
DEFAULT_HEIGHT_M = 2.0
DEFAULT_FREQ_MHZ = 915.0
MIN_SAMPLES = 50
MAX_SAMPLES = 4000
SAMPLE_STEP_M = 30.0
TERRAIN_NOTE = "terrain only — trees, buildings, antenna gain and noise are not modeled"


def default_terrain_dir(data_root: Path | None = None) -> Path:
    root = Path(data_root) if data_root else user_data_path("meshdeck", appauthor=False)
    return root / "terrain"


def tile_name_for(lat: float, lon: float) -> str:
    lat_floor = math.floor(float(lat))
    lon_floor = math.floor(float(lon))
    ns = "N" if lat_floor >= 0 else "S"
    ew = "E" if lon_floor >= 0 else "W"
    return f"{ns}{abs(lat_floor):02d}{ew}{abs(lon_floor):03d}.hgt"


def load_terrain_manifest(terrain_dir: Path | None = None) -> dict:
    tdir = Path(terrain_dir) if terrain_dir else default_terrain_dir()
    mpath = tdir / "manifest.json"
    if not mpath.exists() or mpath.is_symlink():
        return {}
    try:
        data = json.loads(mpath.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


# A single SRTM tile is nearly 25 MiB. Keep one verified tile and at most
# eight paths (each capped at 4,001 samples) within the Observatory's memory budget.
_PROFILE_LOCK = RLock()
_PROFILE_CACHE: OrderedDict[tuple, list[dict]] = OrderedDict()


def _read_verified_tile(tdir: Path, name: str) -> bytes | None:
    path = tdir / name
    if not path.exists() or path.is_symlink() or not path.is_file():
        return None
    st = path.stat()
    if st.st_size != HGT_BYTES:
        raise MeshError(
            f"Terrain tile {name} has invalid size ({st.st_size} bytes; expected {HGT_BYTES})."
        )
    manifest = load_terrain_manifest(tdir)
    tiles_meta = manifest.get("tiles") if isinstance(manifest.get("tiles"), dict) else {}
    entry = tiles_meta.get(name)
    if not isinstance(entry, dict) or not entry.get("sha256"):
        raise MeshError(f"Terrain tile {name} is missing from manifest.json.")
    return _load_tile(path.resolve(), st.st_mtime_ns, st.st_ino, str(entry["sha256"]).lower())


# A search spanning tile boundaries otherwise rereads and hashes every crossing.
@lru_cache(maxsize=4)
def _load_tile(path: Path, mtime_ns: int, inode: int, expected_hash: str) -> bytes:
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected_hash:
        raise MeshError(f"Terrain tile {path.name} SHA-256 mismatch against manifest.json.")
    return raw


def elevation(lat: float, lon: float, terrain_dir: Path | None = None) -> float | None:
    """Bilinear interpolation on 1-arc-second .hgt tile. Returns None for void or missing tiles."""
    if not (finite(lat) and finite(lon)) or not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return None
    tdir = Path(terrain_dir) if terrain_dir else default_terrain_dir()
    name = tile_name_for(lat, lon)
    raw = _read_verified_tile(tdir, name)
    if raw is None:
        return None
    return _tile_sample(raw, lat, lon)


def _tile_sample(raw: bytes, lat: float, lon: float) -> float | None:
    lat_floor = math.floor(float(lat))
    lon_floor = math.floor(float(lon))
    u = (float(lon) - lon_floor) * (HGT_SAMPLES - 1)
    v = ((lat_floor + 1.0) - float(lat)) * (HGT_SAMPLES - 1)
    col0 = max(0, min(HGT_SAMPLES - 2, int(math.floor(u))))
    row0 = max(0, min(HGT_SAMPLES - 2, int(math.floor(v))))
    du = max(0.0, min(1.0, u - col0))
    dv = max(0.0, min(1.0, v - row0))

    def sample(r: int, c: int) -> int:
        offset = (r * HGT_SAMPLES + c) * 2
        return struct.unpack(">h", raw[offset : offset + 2])[0]

    s00 = sample(row0, col0)
    s10 = sample(row0, col0 + 1)
    s01 = sample(row0 + 1, col0)
    s11 = sample(row0 + 1, col0 + 1)
    if VOID_SAMPLE in (s00, s10, s01, s11):
        return None
    top = s00 * (1.0 - du) + s10 * du
    bot = s01 * (1.0 - du) + s11 * du
    return round(top * (1.0 - dv) + bot * dv, 2)


def _great_circle_distance_m(a: tuple[float, float], b: tuple[float, float]) -> float:
    lat1, lon1 = map(math.radians, a)
    lat2, lon2 = map(math.radians, b)
    dlat, dlon = lat2 - lat1, lon2 - lon1
    h = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return EARTH_RADIUS_M * 2.0 * math.asin(math.sqrt(min(1.0, max(0.0, h))))


def _interpolate_point(
    a: tuple[float, float], b: tuple[float, float], t: float
) -> tuple[float, float]:
    return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)


def resolve_antenna_heights(
    nodes: list[dict] | None = None,
    position_observations: list[dict] | None = None,
    *,
    terrain_dir: Path | None = None,
    configured_heights: dict[str, float] | None = None,
) -> dict[str, dict]:
    """C3: Resolve per-node antenna height above ground.
    Precedence: station.toml -> derived ("from reported altitude", 1..150 m, >=3 reports within 10 m) -> 2.0 m default.
    """  # noqa: E501
    from statistics import median

    from meshdeck.station_config import antenna_heights

    tdir = Path(terrain_dir) if terrain_dir else default_terrain_dir()
    cfg = dict(configured_heights) if isinstance(configured_heights, dict) else antenna_heights()

    samples_by_node: dict[str, list[tuple[float, float, float]]] = {}
    for row in position_observations or []:
        if not isinstance(row, dict):
            continue
        nid = row.get("node") or (row.get("evidence") or {}).get("sender")
        if not isinstance(nid, str) or not nid.startswith("!"):
            continue
        meas = row.get("measurements") if isinstance(row.get("measurements"), dict) else row
        pos = meas.get("position") if isinstance(meas.get("position"), dict) else meas
        coords = _coordinates(pos)
        alt = pos.get("altitude")
        if coords and finite(alt):
            samples_by_node.setdefault(nid, []).append((coords[0], coords[1], float(alt)))

    all_ids = set(cfg) | set(samples_by_node)
    for n in nodes or []:
        if isinstance(n, dict) and isinstance(n.get("id"), str):
            nid = n["id"]
            all_ids.add(nid)
            pos = n.get("position") if isinstance(n.get("position"), dict) else {}
            coords = _coordinates(pos)
            alt = pos.get("altitude")
            if coords and finite(alt) and nid not in samples_by_node:
                samples_by_node.setdefault(nid, []).append((coords[0], coords[1], float(alt)))

    resolved: dict[str, dict] = {}
    for nid in sorted(all_ids):
        if nid in cfg and finite(cfg[nid]) and float(cfg[nid]) > 0:
            resolved[nid] = {
                "height_m": round(float(cfg[nid]), 2),
                "source": "station.toml",
            }
            continue

        agls: list[float] = []
        for lat, lon, alt in samples_by_node.get(nid, []):
            try:
                ground = elevation(lat, lon, terrain_dir=tdir)
            except MeshError:
                ground = None
            if ground is None:
                continue
            agl = float(alt) - float(ground)
            if 1.0 <= agl <= 150.0:
                agls.append(agl)

        derived_val = None
        if len(agls) >= 3:
            s_agls = sorted(agls)
            best_cluster: list[float] = []
            for i in range(len(s_agls)):
                cluster = [x for x in s_agls[i:] if x - s_agls[i] <= 10.0]
                if len(cluster) >= 3 and len(cluster) >= len(best_cluster):
                    best_cluster = cluster
            if len(best_cluster) >= 3:
                derived_val = round(float(median(best_cluster)), 2)

        if derived_val is not None:
            resolved[nid] = {
                "height_m": derived_val,
                "source": "from reported altitude",
            }
        else:
            resolved[nid] = {
                "height_m": DEFAULT_HEIGHT_M,
                "source": "default 2.0 m",
            }
    return resolved


def height_values_map(resolved: dict[str, dict] | dict[str, float] | None) -> dict[str, float]:
    out: dict[str, float] = {}
    for k, v in (resolved or {}).items():
        if isinstance(v, dict) and finite(v.get("height_m")):
            out[k] = float(v["height_m"])
        elif finite(v):
            out[k] = float(v)
    return out


def sample_count_for_distance(distance_m: float) -> int:
    """A2 rule: one sample per 30 m, minimum 50, maximum 4000."""
    if not finite(distance_m) or distance_m <= 0:
        return MIN_SAMPLES
    return max(MIN_SAMPLES, min(MAX_SAMPLES, math.ceil(float(distance_m) / SAMPLE_STEP_M)))


def profile(
    a: tuple[float, float],
    b: tuple[float, float],
    terrain_dir: Path | None = None,
    *,
    samples: int | None = None,
) -> list[dict]:
    """Ground elevation profile along the path between a and b (1 sample per 30 m, 50..4000)."""
    tdir = Path(terrain_dir) if terrain_dir else default_terrain_dir()
    total_m = _great_circle_distance_m(a, b)
    count = (
        sample_count_for_distance(total_m)
        if samples is None
        else max(MIN_SAMPLES, min(int(samples), MAX_SAMPLES))
    )
    mpath = tdir / "manifest.json"
    mtime = mpath.stat().st_mtime if mpath.exists() else 0.0
    cache_key = (
        round(float(a[0]), 6),
        round(float(a[1]), 6),
        round(float(b[0]), 6),
        round(float(b[1]), 6),
        count,
        str(tdir),
        mtime,
    )
    with _PROFILE_LOCK:
        if cache_key in _PROFILE_CACHE:
            _PROFILE_CACHE.move_to_end(cache_key)
            return _PROFILE_CACHE[cache_key]

    out = []
    last_name, last_tile = None, None
    for i in range(count + 1):
        t = i / count
        pt = _interpolate_point(a, b, t)
        name = tile_name_for(*pt)
        if name != last_name:
            last_name, last_tile = name, _read_verified_tile(tdir, name)
        elev = _tile_sample(last_tile, *pt) if last_tile is not None else None
        out.append(
            {
                "index": i,
                "fraction": round(t, 6),
                "distance_m": round(total_m * t, 2),
                "latitude": round(pt[0], 6),
                "longitude": round(pt[1], 6),
                "elevation_m": elev,
            }
        )
    with _PROFILE_LOCK:
        _PROFILE_CACHE[cache_key] = out
        _PROFILE_CACHE.move_to_end(cache_key)
        if len(_PROFILE_CACHE) > 8:
            _PROFILE_CACHE.popitem(last=False)
    return out


def display_profile(points, height_a_m, height_b_m):
    """Retain the tightest clearance in each of 32 buckets and both endpoints for the plot."""
    if len(points) < 2 or any(p["elevation_m"] is None for p in points):
        return []
    length = points[-1]["distance_m"]
    if length <= 0:
        return []
    start_height = points[0]["elevation_m"] + height_a_m
    end_height = points[-1]["elevation_m"] + height_b_m

    def values(p):
        distance = p["distance_m"]
        ground = p["elevation_m"] + distance * (length - distance) / (2 * EFFECTIVE_EARTH_RADIUS_M)
        sight = start_height + distance / length * (end_height - start_height)
        return distance, ground, sight

    step = max(1, math.ceil((len(points) - 2) / 32))
    sampled = [values(points[0])]
    for start in range(1, len(points) - 1, step):
        group = (values(p) for p in points[start : min(start + step, len(points) - 1)])
        sampled.append(min(group, key=lambda v: v[2] - v[1]))
    sampled.append(values(points[-1]))
    return [
        [round(distance / 1000, 5), round(ground, 2), round(sight, 2)]
        for distance, ground, sight in sampled
    ]


def line_of_sight(
    a: tuple[float, float],
    b: tuple[float, float],
    terrain_dir: Path | None = None,
    *,
    height_a_m: float = DEFAULT_HEIGHT_M,
    height_b_m: float = DEFAULT_HEIGHT_M,
    height_a_source: str = "default 2.0 m",
    height_b_source: str = "default 2.0 m",
    freq_mhz: float | None = None,
    freq_source: str | None = None,
    samples: int | None = None,
) -> dict:
    """Evaluate terrain LOS with 4/3 earth curvature, 60% F1, and separate clearance/Fresnel tracking."""  # noqa: E501
    used_freq = float(freq_mhz) if (finite(freq_mhz) and float(freq_mhz) > 0) else DEFAULT_FREQ_MHZ
    used_source = freq_source or (
        "radio config" if (finite(freq_mhz) and float(freq_mhz) > 0) else "fallback 915.0 MHz"
    )
    wavelength_m = SPEED_OF_LIGHT / (used_freq * 1e6)
    pts = profile(a, b, terrain_dir=terrain_dir, samples=samples)
    total_m = pts[-1]["distance_m"] if pts else 0.0
    sample_count = len(pts) - 1 if pts else 0

    if not pts or any(p["elevation_m"] is None for p in pts):
        return {
            "verdict": "unknown",
            "samples": sample_count,
            "distance_m": round(total_m, 2),
            "distance_km": round(total_m / 1000.0, 2),
            "height_a_m": float(height_a_m),
            "height_b_m": float(height_b_m),
            "height_a_source": height_a_source,
            "height_b_source": height_b_source,
            "freq_mhz": used_freq,
            "freq_source": used_source,
            "worst_clearance_point": None,
            "worst_fresnel_point": None,
            "worst_point": None,
            "note": TERRAIN_NOTE,
        }

    start_abs = pts[0]["elevation_m"] + float(height_a_m)
    end_abs = pts[-1]["elevation_m"] + float(height_b_m)

    if total_m < 1.0:
        pt0 = {
            "distance_from_a_m": 0.0,
            "clearance_m": round(min(float(height_a_m), float(height_b_m)), 2),
            "fresnel_60_margin_m": round(min(float(height_a_m), float(height_b_m)), 2),
            "latitude": pts[0]["latitude"],
            "longitude": pts[0]["longitude"],
        }
        return {
            "verdict": "clear",
            "samples": sample_count,
            "distance_m": round(total_m, 2),
            "distance_km": round(total_m / 1000.0, 2),
            "height_a_m": float(height_a_m),
            "height_b_m": float(height_b_m),
            "height_a_source": height_a_source,
            "height_b_source": height_b_source,
            "freq_mhz": used_freq,
            "freq_source": used_source,
            "worst_clearance_point": pt0,
            "worst_fresnel_point": pt0,
            "worst_point": pt0,
            "note": TERRAIN_NOTE,
        }

    min_los_clearance = float("inf")
    min_fresnel_margin = float("inf")
    worst_clearance_pt = None
    worst_fresnel_pt = None

    for p in pts[1:-1]:
        d1 = p["distance_m"]
        d2 = max(0.0, total_m - d1)
        t = d1 / total_m
        sight_h = start_abs + (end_abs - start_abs) * t
        bulge_m = (d1 * d2) / (2.0 * EFFECTIVE_EARTH_RADIUS_M)
        eff_terrain_h = p["elevation_m"] + bulge_m
        f1_r = math.sqrt((wavelength_m * d1 * d2) / total_m)
        f60_r = 0.6 * f1_r
        los_clearance = sight_h - eff_terrain_h
        fresnel_margin = los_clearance - f60_r
        sample_info = {
            "distance_from_a_m": round(d1, 2),
            "clearance_m": round(los_clearance, 2),
            "fresnel_60_margin_m": round(fresnel_margin, 2),
            "terrain_elevation_m": p["elevation_m"],
            "earth_bulge_m": round(bulge_m, 2),
            "fresnel_60_radius_m": round(f60_r, 2),
            "latitude": p["latitude"],
            "longitude": p["longitude"],
        }
        if los_clearance < min_los_clearance:
            min_los_clearance = los_clearance
            worst_clearance_pt = sample_info
        if fresnel_margin < min_fresnel_margin:
            min_fresnel_margin = fresnel_margin
            worst_fresnel_pt = sample_info

    if min_los_clearance <= 0.0:
        verdict = "obstructed"
    elif min_fresnel_margin < 0.0:
        verdict = "marginal"
    else:
        verdict = "clear"

    primary_worst = worst_clearance_pt if verdict == "obstructed" else worst_fresnel_pt
    return {
        "verdict": verdict,
        "samples": sample_count,
        "distance_m": round(total_m, 2),
        "distance_km": round(total_m / 1000.0, 2),
        "height_a_m": float(height_a_m),
        "height_b_m": float(height_b_m),
        "height_a_source": height_a_source,
        "height_b_source": height_b_source,
        "freq_mhz": used_freq,
        "freq_source": used_source,
        "worst_clearance_point": worst_clearance_pt,
        "worst_fresnel_point": worst_fresnel_pt,
        "worst_point": primary_worst,
        "note": TERRAIN_NOTE,
    }


def calibrate_terrain(
    nodes: list[dict],
    summarized_links: list[dict],
    terrain_dir: Path | None = None,
    *,
    heights: dict[str, float] | None = None,
    freq_mhz: float | None = None,
    freq_source: str | None = None,
) -> dict:
    """Compare terrain line_of_sight verdicts against measured mesh_links and <15 km unobserved pairs."""  # noqa: E501
    heights = heights or {}
    pos_by_id = {}
    for n in nodes or []:
        nid = n.get("id")
        c = _coordinates(n.get("position"))
        if nid and c:
            pos_by_id[nid] = c

    observed_pairs = set()
    two_way_counts = {"clear": 0, "marginal": 0, "obstructed": 0, "unknown": 0}
    one_way_counts = {"clear": 0, "marginal": 0, "obstructed": 0, "unknown": 0}
    link_verdicts = {}

    for lk in summarized_links or []:
        na, nb = lk["node_a"], lk["node_b"]
        observed_pairs.add(tuple(sorted((na, nb))))
        if na not in pos_by_id or nb not in pos_by_id:
            continue
        res = line_of_sight(
            pos_by_id[na],
            pos_by_id[nb],
            terrain_dir=terrain_dir,
            height_a_m=heights.get(na, DEFAULT_HEIGHT_M),
            height_b_m=heights.get(nb, DEFAULT_HEIGHT_M),
            freq_mhz=freq_mhz,
            freq_source=freq_source,
        )
        v = res["verdict"]
        link_verdicts[f"{na}<->{nb}"] = {
            "directionality": lk.get("directionality"),
            "verdict": v,
            "samples": res["samples"],
            "distance_km": res["distance_km"],
        }
        if lk.get("directionality") == "two-way":
            two_way_counts[v] = two_way_counts.get(v, 0) + 1
        else:
            one_way_counts[v] = one_way_counts.get(v, 0) + 1

    unobserved_clear_15km = 0
    ids = sorted(pos_by_id)
    for i, na in enumerate(ids):
        for nb in ids[i + 1 :]:
            if (na, nb) in observed_pairs:
                continue
            dist_m = _great_circle_distance_m(pos_by_id[na], pos_by_id[nb])
            if dist_m > 15000.0:
                continue
            res = line_of_sight(
                pos_by_id[na],
                pos_by_id[nb],
                terrain_dir=terrain_dir,
                height_a_m=heights.get(na, DEFAULT_HEIGHT_M),
                height_b_m=heights.get(nb, DEFAULT_HEIGHT_M),
                freq_mhz=freq_mhz,
                freq_source=freq_source,
            )
            if res["verdict"] == "clear":
                unobserved_clear_15km += 1

    return {
        "two_way_links": two_way_counts,
        "one_way_links": one_way_counts,
        "unobserved_clear_pairs_within_15km": unobserved_clear_15km,
        "link_verdicts": link_verdicts,
        "note": TERRAIN_NOTE,
    }


def evaluate_site(
    lat: float,
    lon: float,
    height_m: float,
    nodes: list[dict],
    summarized_links: list[dict],
    backbone_links: list[dict],
    critical_list: list[dict],
    frontier_rows: list[dict],
    terrain_dir: Path | None = None,
    *,
    heights: dict[str, float] | None = None,
    freq_mhz: float | None = None,
    freq_source: str | None = None,
) -> dict:
    """Score a candidate repeater site (lat, lon, height_m) against known nodes, frontier, and backbone."""  # noqa: E501
    heights = heights or {}
    cand = (float(lat), float(lon))
    cand_elev = elevation(cand[0], cand[1], terrain_dir=terrain_dir)
    frontier_ids = {f["node"] for f in (frontier_rows or [])}
    backbone_nodes = {lk["node_a"] for lk in (backbone_links or [])} | {
        lk["node_b"] for lk in (backbone_links or [])
    }
    critical_dependents = {
        dep for c in (critical_list or []) for dep in c.get("dependent_nodes", [])
    }

    snr_models = fit_snr_models(
        nodes,
        summarized_links,
        terrain_dir=terrain_dir,
        heights=heights,
        freq_mhz=freq_mhz,
        freq_source=freq_source,
    )
    by_verdict = {"clear": [], "marginal": [], "obstructed": [], "unknown": []}
    clear_frontier = []
    clear_backbone = []
    clear_critical_bypass = []

    for n in nodes or []:
        nid = n.get("id")
        coords = _coordinates(n.get("position"))
        if not nid or not coords:
            continue
        nh = heights.get(nid, DEFAULT_HEIGHT_M)
        res = line_of_sight(
            cand,
            coords,
            terrain_dir=terrain_dir,
            height_a_m=float(height_m),
            height_b_m=nh,
            freq_mhz=freq_mhz,
            freq_source=freq_source,
        )
        entry = {
            "node": nid,
            "name": n.get("name", nid),
            "distance_km": res["distance_km"],
            "samples": res["samples"],
            "verdict": res["verdict"],
            "node_height_m": nh,
            "worst_point": res["worst_point"],
            "worst_clearance_point": res["worst_clearance_point"],
            "worst_fresnel_point": res["worst_fresnel_point"],
            "is_frontier": nid in frontier_ids,
            "is_backbone": nid in backbone_nodes,
            "predicted_snr": predict_snr_margin(res["verdict"], res["distance_km"], snr_models),
        }
        by_verdict.setdefault(res["verdict"], []).append(entry)
        if res["verdict"] == "clear":
            if nid in frontier_ids:
                clear_frontier.append(nid)
            if nid in backbone_nodes:
                clear_backbone.append(nid)
            if nid in critical_dependents:
                clear_critical_bypass.append(nid)

    for k in by_verdict:
        by_verdict[k].sort(key=lambda x: x["distance_km"])

    manifest = load_terrain_manifest(terrain_dir)
    return {
        "candidate": {
            "latitude": cand[0],
            "longitude": cand[1],
            "ground_elevation_m": cand_elev,
            "antenna_height_m": float(height_m),
        },
        "freq_mhz": float(freq_mhz)
        if (finite(freq_mhz) and float(freq_mhz) > 0)
        else DEFAULT_FREQ_MHZ,
        "freq_source": freq_source or "fallback 915.0 MHz",
        "counts": {k: len(v) for k, v in by_verdict.items()},
        "clear_frontier_count": len(clear_frontier),
        "clear_frontier_nodes": clear_frontier,
        "clear_backbone_count": len(clear_backbone),
        "clear_backbone_nodes": clear_backbone,
        "critical_bypass_count": len(clear_critical_bypass),
        "critical_bypass_nodes": clear_critical_bypass,
        "nodes_by_verdict": by_verdict,
        "snr_models": snr_models,
        "calibration": calibrate_terrain(
            nodes,
            summarized_links,
            terrain_dir=terrain_dir,
            heights=heights,
            freq_mhz=freq_mhz,
            freq_source=freq_source,
        ),
        "dataset": {
            "name": manifest.get("dataset", "USGS SRTM 1 Arc-Second Global"),
            "version": manifest.get("version", "v1"),
            "license": manifest.get("license", "Public Domain (USGS / NASA SRTM)"),
        },
        "note": TERRAIN_NOTE,
    }


MAX_SITE_SEARCH_POINTS = 2500
INSUFFICIENT_SNR_MSG = "not enough measured links to estimate"


def fit_snr_models(
    nodes: list[dict],
    summarized_links: list[dict],
    terrain_dir: Path | None = None,
    *,
    heights: dict[str, float] | None = None,
    freq_mhz: float | None = None,
    freq_source: str | None = None,
) -> dict[str, dict]:
    """C4: Standard-library least-squares fit of median link SNR vs log(distance_km) per terrain verdict.
    Uses two-way links with >= 3 observations. Requires >= 8 links in a verdict class to estimate.
    """  # noqa: E501
    heights = heights or {}
    pos_by_id = {}
    for n in nodes or []:
        if isinstance(n, dict) and n.get("id"):
            c = _coordinates(n.get("position"))
            if c:
                pos_by_id[n["id"]] = c

    by_class: dict[str, list[tuple[float, float]]] = {
        "clear": [],
        "marginal": [],
        "obstructed": [],
    }
    for lk in summarized_links or []:
        if lk.get("directionality") != "two-way":
            continue
        obs_cnt = lk.get("total_observations") or lk.get("occasion_count") or 0
        med_snr = lk.get("median_snr_db")
        if obs_cnt < 3 or not finite(med_snr):
            continue
        na, nb = lk.get("node_a"), lk.get("node_b")
        if na not in pos_by_id or nb not in pos_by_id:
            continue
        los = line_of_sight(
            pos_by_id[na],
            pos_by_id[nb],
            terrain_dir=terrain_dir,
            height_a_m=heights.get(na, DEFAULT_HEIGHT_M),
            height_b_m=heights.get(nb, DEFAULT_HEIGHT_M),
            freq_mhz=freq_mhz,
            freq_source=freq_source,
        )
        v = los["verdict"]
        d_km = los["distance_km"]
        if v in by_class and finite(d_km) and float(d_km) > 0.05:
            by_class[v].append((float(d_km), float(med_snr)))

    models: dict[str, dict] = {}
    for v_class, pairs in by_class.items():
        n_links = len(pairs)
        if n_links < 8:
            models[v_class] = {
                "verdict": v_class,
                "status": "insufficient",
                "link_count": n_links,
                "max_distance_km": round(max(p[0] for p in pairs), 2) if pairs else None,
                "intercept": None,
                "slope": None,
                "sd_db": None,
                "message": INSUFFICIENT_SNR_MSG,
            }
            continue
        xs = [math.log(p[0]) for p in pairs]
        ys = [p[1] for p in pairs]
        mean_x = sum(xs) / n_links
        mean_y = sum(ys) / n_links
        s_xx = sum((x - mean_x) ** 2 for x in xs)
        if s_xx <= 1e-12:
            slope = 0.0
            intercept = mean_y
        else:
            s_xy = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys, strict=True))
            slope = s_xy / s_xx
            intercept = mean_y - slope * mean_x
        residuals = [y - (intercept + slope * x) for x, y in zip(xs, ys, strict=True)]
        variance = sum(r**2 for r in residuals) / n_links
        sd = math.sqrt(max(0.0, variance))
        models[v_class] = {
            "verdict": v_class,
            "status": "fitted",
            "link_count": n_links,
            "max_distance_km": round(max(p[0] for p in pairs), 2),
            "intercept": round(intercept, 4),
            "slope": round(slope, 4),
            "sd_db": round(sd, 2),
            "message": "fitted +/- 1 SD",
        }
    return models


def predict_snr_margin(
    verdict: str, distance_km: float | None, models: dict[str, dict] | None
) -> dict:
    """C4: Predict expected SNR range (fitted +/- 1 SD) when class has >= 8 links and distance <= max_distance."""  # noqa: E501
    if not models or verdict not in models or not finite(distance_km) or float(distance_km) <= 0.0:
        return {
            "status": "insufficient",
            "expected_snr_db": None,
            "sd_db": None,
            "range_db": None,
            "estimate": INSUFFICIENT_SNR_MSG,
        }
    m = models[verdict]
    if (
        m.get("status") != "fitted"
        or m.get("link_count", 0) < 8
        or not finite(m.get("max_distance_km"))
        or float(distance_km) > float(m["max_distance_km"])
    ):
        return {
            "status": "insufficient",
            "expected_snr_db": None,
            "sd_db": None,
            "range_db": None,
            "estimate": INSUFFICIENT_SNR_MSG,
        }
    fitted = float(m["intercept"]) + float(m["slope"]) * math.log(max(0.05, float(distance_km)))
    sd = float(m["sd_db"])
    low = round(fitted - sd, 2)
    high = round(fitted + sd, 2)
    return {
        "status": "estimated",
        "expected_snr_db": round(fitted, 2),
        "sd_db": round(sd, 2),
        "range_db": [low, high],
        "estimate": f"{low:+.1f} to {high:+.1f} dB (fitted {fitted:+.1f} +/- {sd:.1f} dB)",
    }


_SITE_SEARCH_CACHE: OrderedDict[tuple, dict] = OrderedDict()


def build_site_grid(
    bbox: tuple[float, float, float, float], step_m: float = 250.0
) -> list[tuple[float, float]]:
    """Build grid points (lat, lon) inside (south, west, north, east) capped at 2,500 points."""
    south, west, north, east = map(float, bbox)
    if not (-90.0 <= south < north <= 90.0 and -180.0 <= west < east <= 180.0):
        raise MeshError(
            "Invalid --bbox: require south < north and west < east within valid lat/lon."
        )
    if not finite(step_m) or float(step_m) < 30.0:
        raise MeshError("--step must be at least 30 meters.")
    mid_lat = 0.5 * (south + north)
    dlat = float(step_m) / 111320.0
    dlon = float(step_m) / max(1.0, 111320.0 * math.cos(math.radians(mid_lat)))
    n_rows = int(math.floor((north - south) / dlat)) + 1
    n_cols = int(math.floor((east - west) / dlon)) + 1
    total = n_rows * n_cols
    if total > MAX_SITE_SEARCH_POINTS:
        raise MeshError(
            f"Site search grid has {total} points, exceeding the {MAX_SITE_SEARCH_POINTS}-point cap. Increase --step or shrink --bbox."  # noqa: E501
        )
    pts: list[tuple[float, float]] = []
    for r in range(n_rows):
        lat = round(south + r * dlat, 6)
        for c in range(n_cols):
            lon = round(west + c * dlon, 6)
            pts.append((lat, lon))
    return pts


def search_sites(
    bbox: tuple[float, float, float, float],
    height_m: float,
    nodes: list[dict],
    summarized_links: list[dict],
    backbone_links: list[dict],
    critical_list: list[dict],
    frontier_rows: list[dict],
    terrain_dir: Path | None = None,
    *,
    step_m: float = 250.0,
    heights: dict[str, float] | None = None,
    link_version: str = "",
    cancel_event=None,
    progress_cb=None,
) -> dict:
    """C5: Evaluate grid of candidate sites (<=2500 pts), cached by (bbox, height, step, link_version), returning top 10."""  # noqa: E501
    pts = build_site_grid(bbox, step_m=step_m)
    tdir = Path(terrain_dir) if terrain_dir else default_terrain_dir()
    mpath = tdir / "manifest.json"
    mtime = mpath.stat().st_mtime if mpath.exists() else 0.0
    cache_key = (
        tuple(round(float(x), 5) for x in bbox),
        round(float(height_m), 2),
        round(float(step_m), 1),
        str(link_version),
        str(tdir),
        mtime,
    )
    if cache_key in _SITE_SEARCH_CACHE:
        _SITE_SEARCH_CACHE.move_to_end(cache_key)
        cached = dict(_SITE_SEARCH_CACHE[cache_key], cached=True)
        if progress_cb:
            progress_cb(len(pts), len(pts))
        return cached

    heights = heights or {}
    frontier_ids = {f.get("node") or f.get("id") for f in (frontier_rows or [])}
    backbone_nodes = {lk["node_a"] for lk in (backbone_links or [])} | {
        lk["node_b"] for lk in (backbone_links or [])
    }
    critical_dependents = {
        dep for c in (critical_list or []) for dep in c.get("dependent_nodes", [])
    }

    positioned_nodes = []
    for n in nodes or []:
        nid = n.get("id")
        coords = _coordinates(n.get("position"))
        if nid and coords:
            positioned_nodes.append((nid, coords, heights.get(nid, DEFAULT_HEIGHT_M)))

    candidates = []
    total = len(pts)
    for idx, (lat, lon) in enumerate(pts, 1):
        if cancel_event is not None and cancel_event.is_set():
            return {
                "state": "cancelled",
                "evaluated_points": idx - 1,
                "total_points": total,
                "top_sites": [],
                "note": TERRAIN_NOTE,
            }
        ground = elevation(lat, lon, terrain_dir=tdir)
        if ground is None:
            if progress_cb:
                progress_cb(idx, total)
            continue
        c_bb = 0
        c_fr = 0
        c_cb = 0
        c_all = 0
        for nid, coords, nh in positioned_nodes:
            res = line_of_sight(
                (lat, lon),
                coords,
                terrain_dir=tdir,
                height_a_m=float(height_m),
                height_b_m=nh,
            )
            if res["verdict"] == "clear":
                c_all += 1
                if nid in backbone_nodes:
                    c_bb += 1
                if nid in frontier_ids:
                    c_fr += 1
                if nid in critical_dependents:
                    c_cb += 1
        score = c_bb * 10 + c_fr * 5 + c_cb * 8 + c_all
        candidates.append(
            {
                "latitude": lat,
                "longitude": lon,
                "ground_elevation_m": ground,
                "antenna_height_m": float(height_m),
                "score": score,
                "clear_backbone_count": c_bb,
                "clear_frontier_count": c_fr,
                "critical_bypass_count": c_cb,
                "clear_total_count": c_all,
            }
        )
        if progress_cb:
            progress_cb(idx, total)

    candidates.sort(
        key=lambda x: (
            -x["score"],
            -x["clear_backbone_count"],
            -x["clear_frontier_count"],
            -x["critical_bypass_count"],
            -(x["ground_elevation_m"] or 0.0),
        )
    )
    top_10 = [dict(c, rank=i + 1) for i, c in enumerate(candidates[:10])]
    result = {
        "state": "completed",
        "cached": False,
        "bbox": list(map(float, bbox)),
        "height_m": float(height_m),
        "step_m": float(step_m),
        "evaluated_points": total,
        "total_points": total,
        "top_sites": top_10,
        "note": TERRAIN_NOTE,
    }
    if len(_SITE_SEARCH_CACHE) >= 32:
        _SITE_SEARCH_CACHE.popitem(last=False)
    _SITE_SEARCH_CACHE[cache_key] = result
    return result
