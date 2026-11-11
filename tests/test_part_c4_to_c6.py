import hashlib
import json
import struct
import threading

import pytest

from meshdeck.model import MeshError
from meshdeck.storage import Store
from meshdeck.terrain import (
    HGT_SAMPLES,
    INSUFFICIENT_SNR_MSG,
    MAX_SITE_SEARCH_POINTS,
    build_site_grid,
    fit_snr_models,
    predict_snr_margin,
    search_sites,
)

SCOPE = "radio:!00000001"
LOCAL = "!00000001"


def _write_flat_hgt_tile(tdir, name="N38W085.hgt", elev_m=260):
    tdir.mkdir(parents=True, exist_ok=True)
    row = struct.pack(f">{HGT_SAMPLES}h", *([int(elev_m)] * HGT_SAMPLES))
    raw = row * HGT_SAMPLES
    (tdir / name).write_bytes(raw)
    sha = hashlib.sha256(raw).hexdigest()
    manifest = {
        "dataset": "Test SRTM",
        "version": "v1",
        "license": "Public Domain",
        "tiles": {name: {"sha256": sha}},
    }
    (tdir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")


def test_c4_predicted_signal_margin_least_squares_and_guards(tmp_path):
    tdir = tmp_path / "terrain"
    _write_flat_hgt_tile(tdir, "N38W085.hgt", elev_m=260)

    nodes = [
        {"id": LOCAL, "position": {"latitude": 38.1000, "longitude": -84.5000}},
    ]
    links = []
    # Create 8 two-way clear links with >= 3 observations at increasing distances (1 km to 15 km)
    for i in range(1, 9):
        nid = f"!0000010{i}"
        lat = 38.1000 + i * 0.015
        nodes.append({"id": nid, "position": {"latitude": lat, "longitude": -84.5000}})
        links.append(
            {
                "node_a": LOCAL,
                "node_b": nid,
                "directionality": "two-way",
                "total_observations": 4,
                "occasion_count": 4,
                "median_snr_db": round(8.0 - 2.0 * i, 2),
            }
        )

    heights = {n["id"]: 25.0 for n in nodes}
    # With only 7 links (< 8), must report insufficient
    models_7 = fit_snr_models(nodes, links[:7], terrain_dir=tdir, heights=heights)
    assert models_7["clear"]["status"] == "insufficient"
    pred_7 = predict_snr_margin("clear", 5.0, models_7)
    assert pred_7["estimate"] == INSUFFICIENT_SNR_MSG

    # With 8 links (>= 8), clear is fitted while marginal/obstructed remain insufficient
    models_8 = fit_snr_models(nodes, links, terrain_dir=tdir, heights=heights)
    assert models_8["clear"]["status"] == "fitted"
    assert models_8["clear"]["link_count"] == 8
    max_d = models_8["clear"]["max_distance_km"]

    # Within max_distance_km -> estimated range (fitted +/- 1 SD)
    pred_ok = predict_snr_margin("clear", max_d * 0.5, models_8)
    assert pred_ok["status"] == "estimated"
    assert isinstance(pred_ok["range_db"], list) and len(pred_ok["range_db"]) == 2
    assert pred_ok["range_db"][0] <= pred_ok["expected_snr_db"] <= pred_ok["range_db"][1]

    # Beyond max_distance_km -> insufficient
    pred_far = predict_snr_margin("clear", max_d + 5.0, models_8)
    assert pred_far["status"] == "insufficient"
    assert pred_far["estimate"] == INSUFFICIENT_SNR_MSG


def test_c5_site_search_grid_cap_caching_top10_and_cancel(tmp_path):
    tdir = tmp_path / "terrain"
    _write_flat_hgt_tile(tdir, "N38W085.hgt", elev_m=260)

    # Exceeding 2,500 points raises MeshError
    with pytest.raises(MeshError, match=str(MAX_SITE_SEARCH_POINTS)):
        build_site_grid((38.0, -84.9, 38.5, -84.1), step_m=50.0)

    nodes = [
        {"id": LOCAL, "position": {"latitude": 38.2000, "longitude": -84.5000}},
        {"id": "!00000002", "position": {"latitude": 38.2100, "longitude": -84.5100}},
        {"id": "!00000003", "position": {"latitude": 38.2200, "longitude": -84.5200}},
    ]
    bb = [{"node_a": LOCAL, "node_b": "!00000002"}]
    crits = [{"node": "!00000002", "dependent_nodes": ["!00000003"], "dependent_count": 1}]
    front = [{"id": "!00000003", "node": "!00000003"}]

    bbox = (38.200, -84.510, 38.205, -84.505)
    res1 = search_sites(
        bbox,
        10.0,
        nodes,
        bb,
        bb,
        crits,
        front,
        terrain_dir=tdir,
        step_m=250.0,
        link_version="v1",
    )
    assert res1["state"] == "completed" and res1["cached"] is False
    assert 1 <= len(res1["top_sites"]) <= 10
    assert res1["top_sites"][0]["rank"] == 1
    assert res1["top_sites"][0]["clear_backbone_count"] >= 1

    # Second identical call hits cache
    res2 = search_sites(
        bbox,
        10.0,
        nodes,
        bb,
        bb,
        crits,
        front,
        terrain_dir=tdir,
        step_m=250.0,
        link_version="v1",
    )
    assert res2["cached"] is True

    # Cancel event stops evaluation cleanly
    cancel_ev = threading.Event()
    cancel_ev.set()
    res_cancel = search_sites(
        (38.210, -84.520, 38.215, -84.515),
        10.0,
        nodes,
        bb,
        bb,
        crits,
        front,
        terrain_dir=tdir,
        step_m=250.0,
        link_version="v2",
        cancel_event=cancel_ev,
    )
    assert res_cancel["state"] == "cancelled"


def test_c6_export_and_import_observations_allowlist_and_multiscope(tmp_path):
    store_a = Store(tmp_path / "post_a")
    now = 50000.0

    # Node !000000aa is positioned in node_archive; !000000bb is NOT positioned in node_archive
    store_a.sync_node_archive(
        {
            "scope": SCOPE,
            "nodes": [
                {
                    "id": "!000000aa",
                    "name": "PositionedNode",
                    "position": {"latitude": 38.21, "longitude": -84.55},
                },
                {"id": "!000000bb", "name": "UnpositionedNode", "position": {}},
            ],
        }
    )
    store_a.record_observation(
        SCOPE,
        {
            "kind": "position",
            "event_id": "obs-pos-aa",
            "direction": "in",
            "sender": "!000000aa",
            "observed_at": now - 50,
            "transport": "TRANSPORT_LORA",
            "via_mqtt": False,
            "data": {"latitude": 38.21, "longitude": -84.55, "altitude": 270},
            "text": "SECRET_MESSAGE_TEXT_NEVER_EXPORT",
        },
    )
    store_a.record_observation(
        SCOPE,
        {
            "kind": "position",
            "event_id": "obs-pos-bb",
            "direction": "in",
            "sender": "!000000bb",
            "observed_at": now - 40,
            "transport": "TRANSPORT_LORA",
            "via_mqtt": False,
            "data": {"latitude": 39.99, "longitude": -85.99, "altitude": 300},
        },
    )
    for i in range(3):
        store_a.record_link(
            SCOPE,
            event_id=f"remote-lk-{i}",
            from_node="!000000aa",
            to_node="!000000cc",
            source_kind="traceroute",
            snr=4.5,
            observed=now - 10 * (i + 1),
        )

    jsonl = store_a.export_observations_jsonl(SCOPE, since=now - 100)
    assert "SECRET_MESSAGE_TEXT_NEVER_EXPORT" not in jsonl
    assert "38.21" in jsonl
    # Unpositioned node's coordinates must be stripped
    assert "39.99" not in jsonl and "-85.99" not in jsonl
    store_a.close()

    # Import into second station database and verify idempotency + multi-scope backbone
    store_b = Store(tmp_path / "post_b")
    imp1 = store_b.import_observations_jsonl(jsonl, station_label="north-post")
    assert imp1["station_scope"] == "station:north-post"
    assert imp1["imported_observations"] == 2
    assert imp1["imported_links"] == 3

    # Re-importing the same file is idempotent (0 newly added rows)
    imp2 = store_b.import_observations_jsonl(jsonl, station_label="north-post")
    assert imp2["imported_observations"] == 0 and imp2["imported_links"] == 0

    # Multi-scope links_report on local scope includes imported station:north-post backbone link
    rep = store_b.links_report(SCOPE, now=now)
    bb_pairs = {(b["node_a"], b["node_b"]) for b in rep["backbone"]}
    assert ("!000000aa", "!000000cc") in bb_pairs
    store_b.close()
