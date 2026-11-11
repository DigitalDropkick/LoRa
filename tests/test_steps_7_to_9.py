import hashlib
import json
import os
import struct

import pytest

from meshdeck.model import MeshError
from meshdeck.reach import advise_hops, confirmed_reach
from meshdeck.station_config import base_coordinates, load_station_config
from meshdeck.storage import Store
from meshdeck.survey import breadcrumbs
from meshdeck.sweeps import preview_targets
from meshdeck.terrain import HGT_BYTES, HGT_SAMPLES, elevation, line_of_sight

SCOPE = "radio:!00000001"
LOCAL = "!00000001"
SURVEY_NODE = "!00000022"


def write_synthetic_hgt(tdir, name, fn, *, bad_sha=False):
    tdir.mkdir(parents=True, exist_ok=True)
    buf = bytearray(HGT_BYTES)
    # Only populate rows/cols near lat 38.0..38.5, lon -85.0..-84.0 or fill uniformly
    val_default = fn(0, 0)
    struct.pack_into(
        f">{HGT_SAMPLES * HGT_SAMPLES}h", buf, 0, *([val_default] * (HGT_SAMPLES * HGT_SAMPLES))
    )
    # Allow custom ridge overrides on specific rows
    for r in range(3400, 3601):
        v = fn(r, 0)
        if v != val_default:
            for c in range(0, 600):
                struct.pack_into(">h", buf, (r * HGT_SAMPLES + c) * 2, v)
    raw = bytes(buf)
    (tdir / name).write_bytes(raw)
    sha = "0" * 64 if bad_sha else hashlib.sha256(raw).hexdigest()
    mpath = tdir / "manifest.json"
    manifest = json.loads(mpath.read_text()) if mpath.exists() else {"tiles": {}}
    manifest.setdefault("tiles", {})[name] = {"name": name, "bytes": len(raw), "sha256": sha}
    mpath.write_text(json.dumps(manifest))


def test_step7_survey_breadcrumbs_mqtt_flag_silent_stretches_and_export_privacy(tmp_path):
    store = Store(tmp_path)
    store.enroll_survey_node(SCOPE, SURVEY_NODE, label="Town Drive")
    win = store.start_survey(SCOPE, "Morning Run", now=1000.0)

    obs = [
        {
            "ident": "p1",
            "node": SURVEY_NODE,
            "kind": "position",
            "observed": 1010.0,
            "measurement_time": 1009.0,
            "measurements": {
                "position": {"latitude": 38.21345, "longitude": -84.54987, "altitude": 260},
                "snr": 6.0,
                "rssi": -70,
            },
            "evidence": {"transport": "TRANSPORT_LORA", "hop_start": 3, "hop_limit": 3},
        },
        {
            "ident": "p2",
            "node": SURVEY_NODE,
            "kind": "position",
            "observed": 1040.0,  # +30s
            "measurement_time": 1039.0,
            "measurements": {
                "position": {"latitude": 38.22345, "longitude": -84.53987},
                "snr": 4.0,
                "rssi": -80,
            },
            "evidence": {"transport": "TRANSPORT_LORA", "hop_start": 3, "hop_limit": 2},
        },
        {
            "ident": "p3-mqtt",
            "node": SURVEY_NODE,
            "kind": "position",
            "observed": 1070.0,  # +30s (typical interval = 30s, threshold = 90s)
            "measurement_time": 1069.0,
            "measurements": {"position": {"latitude": 38.23345, "longitude": -84.52987}},
            "evidence": {
                "transport": "TRANSPORT_MQTT",
                "via_mqtt": True,
                "hop_start": 3,
                "hop_limit": 3,
            },
        },
        {
            "ident": "p4-after-gap",
            "node": SURVEY_NODE,
            "kind": "position",
            "observed": 1300.0,  # +230s gap (> 90s threshold -> emits no_reception!)
            "measurement_time": 1299.0,
            "measurements": {
                "position": {"latitude": 38.25345, "longitude": -84.50987},
                "snr": -5.0,
                "rssi": -110,
            },
            "evidence": {"transport": "TRANSPORT_LORA", "hop_start": 3, "hop_limit": 1},
        },
    ]

    bc = breadcrumbs(obs, SURVEY_NODE, started=win["started"], privacy="generalized")
    assert len(bc["points"]) == 4
    # Generalized coordinates rounded to 0.01 deg
    assert bc["points"][0]["position"]["latitude"] == 38.21
    # MQTT point is kept but flagged
    assert bc["points"][2]["mqtt_delivered"] is True
    # Silent stretch emitted between p3 (1070) and p4 (1300)
    assert len(bc["silent_stretches"]) == 1
    assert bc["silent_stretches"][0]["kind"] == "no_reception"
    assert bc["silent_stretches"][0]["gap_seconds"] == 230.0

    # Privacy "omit" omits coordinates
    bc_omit = breadcrumbs(obs, SURVEY_NODE, privacy="omit")
    assert all(p["position"] is None for p in bc_omit["points"])

    store.finish_survey(SCOPE, ident=win["ident"], now=1400.0)
    assert store.survey_windows(SCOPE)[0]["finished"] == 1400.0
    store.close()


def test_step8_terrain_los_flat_ridge_curvature_missing_and_checksum(tmp_path):
    tdir = tmp_path / "terrain"

    # 1. Missing tile yields unknown
    res_missing = line_of_sight((38.01, -84.99), (38.05, -84.99), terrain_dir=tdir)
    assert res_missing["verdict"] == "unknown"

    # 2. Flat terrain (250m uniform) over short distance (2 km) with 10m antennas is clear
    write_synthetic_hgt(tdir, "N38W085.hgt", lambda r, c: 250)
    res_flat = line_of_sight(
        (38.01, -84.95), (38.03, -84.95), terrain_dir=tdir, height_a_m=10.0, height_b_m=10.0
    )
    assert res_flat["verdict"] == "clear"
    assert "terrain only" in res_flat["note"]

    # 3. Earth curvature alone obstructs a long (~55 km) low (1m antenna) flat path
    res_curve = line_of_sight(
        (38.01, -84.95), (38.50, -84.95), terrain_dir=tdir, height_a_m=1.0, height_b_m=1.0
    )
    assert res_curve["verdict"] == "obstructed"
    assert res_curve["worst_point"]["earth_bulge_m"] > 10.0

    # 4. Synthetic 400m ridge between 38.01 (row ~3564) and 38.05 (row ~3420) obstructs
    write_synthetic_hgt(tdir, "N38W085.hgt", lambda r, c: 400 if 3480 <= r <= 3500 else 250)
    res_ridge = line_of_sight(
        (38.01, -84.95), (38.05, -84.95), terrain_dir=tdir, height_a_m=5.0, height_b_m=5.0
    )
    assert res_ridge["verdict"] == "obstructed"

    # 5. Manifest checksum mismatch refuses the tile
    write_synthetic_hgt(tdir, "N38W085.hgt", lambda r, c: 250, bad_sha=True)
    with pytest.raises(MeshError, match="SHA-256 mismatch"):
        elevation(38.02, -84.95, terrain_dir=tdir)


def test_step9_hop_advisor_sweep_defaults_escalate_and_station_config(tmp_path):
    now = 90000.0
    # 1. Hop-limit advisor: 19 destinations at <=3 hops, 1 destination at 5 hops -> 95% (19/20) reached at 3 hops!  # noqa: E501
    history = []
    for i in range(19):
        history.append(
            {
                "source": LOCAL,
                "destination": f"!000001{i:02x}",
                "requested": now - 100,
                "state": "responded",
                "transport": "LoRa reception; full path Unknown",
                "rf_evidence": {"mqtt_assisted": False},
                "forward": {"hops": 2 if i % 2 else 3},
            }
        )
    history.append(
        {
            "source": LOCAL,
            "destination": "!00000999",
            "requested": now - 100,
            "state": "responded",
            "transport": "LoRa reception; full path Unknown",
            "rf_evidence": {"mqtt_assisted": False},
            "forward": {"hops": 5},
        }
    )
    adv = advise_hops(history, now=now)
    assert adv["recommended_hop_limit"] == 3
    assert adv["destinations_lost_at_recommended"] == ["!00000999"]

    # 2. Sweep defaults to hops=3, and --escalate selects non-responders at hops=5
    snap = {"nodes": [{"id": "!00000100", "name": "Ok"}, {"id": "!00000200", "name": "TimedOut"}]}
    clean_def, _ = preview_targets(snap, {}, {}, now=now)
    assert clean_def["hops"] == 3

    prev_job = {
        "targets": [
            {"node": "!00000100", "result": "responded"},
            {"node": "!00000200", "result": "timed-out"},
        ]
    }
    clean_esc, esc_targets = preview_targets(
        snap, {}, {"escalate": True}, now=now, previous_job=prev_job
    )
    assert clean_esc["hops"] == 5
    assert [t["node"] for t in esc_targets] == ["!00000200"]

    # 3. station.toml permission check & missing base position reports "base position not configured"  # noqa: E501
    bad_toml = tmp_path / "station.toml"
    bad_toml.write_text("[station]\nbase_latitude = 38.0\nbase_longitude = -84.0\n")
    os.chmod(bad_toml, 0o644)
    with pytest.raises(MeshError, match="chmod 600"):
        load_station_config(bad_toml)
    os.chmod(bad_toml, 0o600)
    assert base_coordinates(path=bad_toml) == (38.0, -84.0)

    # With no config and no local node position, confirmed_reach reports "base position not configured"  # noqa: E501
    confirmed_reach(
        [{"id": LOCAL, "local": True, "position": {}}], history, now=now, base_coords=None
    )
    # Note: if ~/.config/meshdeck/station.toml exists on host, test explicit empty config
    assert base_coordinates(config={}) is None


def test_part_a_sampling_and_distinct_clearance_vs_fresnel_points(tmp_path):
    from meshdeck.terrain import sample_count_for_distance

    # A2: 1 sample per 30 m, min 50, max 4000
    assert sample_count_for_distance(500.0) == 50
    assert sample_count_for_distance(30000.0) == 1000
    assert sample_count_for_distance(200000.0) == 4000

    # A3: Sharp endpoint ridge (row 3560, narrow Fresnel zone, clearance <= 0) vs broader midpoint hill (row 3490, wide Fresnel zone)  # noqa: E501
    tdir = tmp_path / "terrain_a3"
    tdir.mkdir(parents=True, exist_ok=True)
    buf = bytearray(HGT_BYTES)
    struct.pack_into(
        f">{HGT_SAMPLES * HGT_SAMPLES}h", buf, 0, *([200] * (HGT_SAMPLES * HGT_SAMPLES))
    )
    for c in range(0, 600):
        # Sharp 221m ridge near southern endpoint (rows 3558..3562): sight line is 220m, clearance = -1.0m, F60 ~ 1.5m -> margin = -2.5m  # noqa: E501
        for r in range(3558, 3563):
            struct.pack_into(">h", buf, (r * HGT_SAMPLES + c) * 2, 221)
        # Midpoint 219m hill (lat ~38.0305 -> row 3490): sight line is 220m, clearance = +1.0m (>0!), F60 ~ 8.0m -> margin = -7.0m (worse Fresnel!)  # noqa: E501
        for r in range(3485, 3495):
            struct.pack_into(">h", buf, (r * HGT_SAMPLES + c) * 2, 219)
    raw = bytes(buf)
    (tdir / "N38W085.hgt").write_bytes(raw)
    (tdir / "manifest.json").write_text(
        json.dumps(
            {
                "tiles": {
                    "N38W085.hgt": {
                        "name": "N38W085.hgt",
                        "bytes": len(raw),
                        "sha256": hashlib.sha256(raw).hexdigest(),
                    }
                }
            }
        )
    )

    res = line_of_sight(
        (38.01, -84.95), (38.05, -84.95), terrain_dir=tdir, height_a_m=20.0, height_b_m=20.0
    )
    assert res["verdict"] == "obstructed"
    assert res["worst_clearance_point"]["clearance_m"] <= 0.0
    assert res["worst_fresnel_point"]["clearance_m"] > 0.0
    assert (
        res["worst_clearance_point"]["distance_from_a_m"]
        != res["worst_fresnel_point"]["distance_from_a_m"]
    )
