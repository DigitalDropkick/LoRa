import datetime
import hashlib
import json
import struct

import pytest

from meshdeck.delivery import MAX_QUEUE_TOTAL, hourly_history
from meshdeck.model import MeshError
from meshdeck.storage import Store
from meshdeck.terrain import HGT_SAMPLES, resolve_antenna_heights

SCOPE = "radio:!00000001"
LOCAL = "!00000001"
TARGET_A = "!000000aa"
TARGET_B = "!000000bb"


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


def test_c1_send_when_heard_queue_caps_attempts_and_delivery_stop(tmp_path):
    store = Store(tmp_path)
    now = 10000.0

    # Per-target cap of 3
    q1 = store.enqueue_when_heard(SCOPE, TARGET_A, "msg 1", now=now)
    q2 = store.enqueue_when_heard(SCOPE, TARGET_A, "msg 2", now=now + 1)
    q3 = store.enqueue_when_heard(SCOPE, TARGET_A, "msg 3", now=now + 2)
    with pytest.raises(MeshError, match="already has 3"):
        store.enqueue_when_heard(SCOPE, TARGET_A, "msg 4", now=now + 3)

    # Cancel one item and verify summary omits text
    store.cancel_queue_item(SCOPE, q3["ident"])
    summary = store.queue_summary(SCOPE, now=now + 4)
    assert summary["queued"] == 2 and summary["cancelled"] == 1
    assert "msg 1" not in json.dumps(summary)

    # Due check requires LoRa RF when rf_only=True
    assert store.due_queue_items_for_sender(SCOPE, TARGET_A, is_lora_rf=False, now=now + 5) == []
    due = store.due_queue_items_for_sender(SCOPE, TARGET_A, is_lora_rf=True, now=now + 5)
    assert len(due) == 2 and due[0]["ident"] == q1["ident"]

    # Attempt 1 recorded in delivery_tests with label='send-when-heard'
    store.record_queue_attempt(SCOPE, q1["ident"], packet_id=901, now=now + 5)
    d_tests = store.delivery_tests(SCOPE)
    assert any(r["label"] == "send-when-heard" and r["packet_id"] == 901 for r in d_tests)

    # Within 10m (600s), q1 is not due again
    due_soon = store.due_queue_items_for_sender(SCOPE, TARGET_A, is_lora_rf=True, now=now + 100)
    assert [it["ident"] for it in due_soon] == [q2["ident"]]

    # Relay ACK (sender != TARGET_A) does not mark q1 delivered
    store.record(
        SCOPE,
        {
            "kind": "ack",
            "ident": "ack-relay-901",
            "event_id": "ack-relay-901",
            "sender": "!00000130",
            "target": LOCAL,
            "request_id": 901,
            "error": "NONE",
            "time": now + 10,
            "observed_at": now + 10,
        },
    )
    assert store.queue_items(SCOPE, ident=q1["ident"], now=now + 11)[0]["state"] == "queued"

    # Destination ACK (sender == TARGET_A) marks q1 delivered and stops further attempts
    store.record(
        SCOPE,
        {
            "kind": "ack",
            "ident": "ack-dest-901",
            "event_id": "ack-dest-901",
            "sender": TARGET_A,
            "target": LOCAL,
            "request_id": 901,
            "error": "NONE",
            "time": now + 15,
            "observed_at": now + 15,
        },
    )
    q1_after = store.queue_items(SCOPE, ident=q1["ident"], now=now + 16)[0]
    assert q1_after["state"] == "delivered" and q1_after["delivered_at"] == now + 15
    assert q1["ident"] not in [
        it["ident"]
        for it in store.due_queue_items_for_sender(SCOPE, TARGET_A, is_lora_rf=True, now=now + 900)
    ]

    # Verify total queue cap of 20
    for idx in range(MAX_QUEUE_TOTAL - 1):
        nid = f"!000001{idx:02x}"
        store.enqueue_when_heard(SCOPE, nid, f"hello {idx}", now=now + 20)
    with pytest.raises(MeshError, match=f"max {MAX_QUEUE_TOTAL}"):
        store.enqueue_when_heard(SCOPE, "!00000299", "overflow", now=now + 21)
    store.close()


def test_c2_hourly_history_local_time_and_insufficient_threshold(tmp_path):
    store = Store(tmp_path)
    tz = datetime.timezone(datetime.timedelta(hours=-5))
    base_dt = datetime.datetime(2026, 11, 11, 14, 15, tzinfo=tz)
    ts_14 = base_dt.timestamp()
    ts_15 = (base_dt + datetime.timedelta(hours=1)).timestamp()

    store.record_local_utilization(SCOPE, 10.0, 1.5, observed=ts_14)
    store.record_local_utilization(SCOPE, 20.0, 2.5, observed=ts_14 + 60)
    store.record_local_utilization(SCOPE, 30.0, 3.5, observed=ts_14 + 120)

    # 4 settled tests at 14:00 (< 5 -> insufficient) and 5 settled tests at 15:00 (>= 5 -> measured)
    dels = [
        {"requested": ts_14 + i, "state": "delivered" if i < 3 else "timed-out"} for i in range(4)
    ] + [{"requested": ts_15 + i, "state": "delivered" if i < 4 else "relay-ack"} for i in range(5)]
    utils = store.local_utilization_history(SCOPE, since=ts_14 - 3600)
    rep = hourly_history(dels, utils, now=ts_15 + 100, days=7.0, tz=tz)

    by_hr = {h["hour"]: h for h in rep["hours"]}
    assert len(by_hr) == 24
    assert by_hr[14]["channel_utilization"] == {
        "min": 10.0,
        "median": 20.0,
        "max": 30.0,
        "samples": 3,
    }
    assert by_hr[14]["settled_tests"] == 4
    assert by_hr[14]["status"] == "insufficient"
    assert by_hr[14]["delivered_fraction"] is None

    assert by_hr[15]["settled_tests"] == 5
    assert by_hr[15]["status"] == "measured"
    assert by_hr[15]["delivered_fraction"] == 0.8
    store.close()


def test_c3_real_antenna_heights_precedence_and_agreement(tmp_path):
    tdir = tmp_path / "terrain"
    _write_flat_hgt_tile(tdir, "N38W085.hgt", elev_m=260)

    node_cfg = "!00000001"
    node_derived = "!00000002"
    node_disagree = "!00000003"
    node_out_of_range = "!00000004"

    nodes = [
        {"id": node_cfg, "position": {"latitude": 38.21, "longitude": -84.55, "altitude": 280}},
        {"id": node_derived, "position": {"latitude": 38.21, "longitude": -84.55}},
        {"id": node_disagree, "position": {"latitude": 38.21, "longitude": -84.55}},
        {"id": node_out_of_range, "position": {"latitude": 38.21, "longitude": -84.55}},
    ]
    # Ground is 260m:
    # - node_derived reports altitudes 272, 275, 274 -> AGL 12m, 15m, 14m (within 10m, median 14.0m)
    # - node_disagree reports altitudes 265, 290, 320 -> AGL 5m, 30m, 60m (>10m spread -> default 2.0m)  # noqa: E501
    # - node_out_of_range reports altitudes 500, 502, 505 -> AGL > 150m -> default 2.0m
    pos_obs = [
        {
            "node": node_cfg,
            "measurements": {"position": {"latitude": 38.21, "longitude": -84.55, "altitude": 280}},
        },
        {
            "node": node_cfg,
            "measurements": {"position": {"latitude": 38.21, "longitude": -84.55, "altitude": 281}},
        },
        {
            "node": node_cfg,
            "measurements": {"position": {"latitude": 38.21, "longitude": -84.55, "altitude": 282}},
        },
        {
            "node": node_derived,
            "measurements": {"position": {"latitude": 38.21, "longitude": -84.55, "altitude": 272}},
        },
        {
            "node": node_derived,
            "measurements": {"position": {"latitude": 38.21, "longitude": -84.55, "altitude": 275}},
        },
        {
            "node": node_derived,
            "measurements": {"position": {"latitude": 38.21, "longitude": -84.55, "altitude": 274}},
        },
        {
            "node": node_disagree,
            "measurements": {"position": {"latitude": 38.21, "longitude": -84.55, "altitude": 265}},
        },
        {
            "node": node_disagree,
            "measurements": {"position": {"latitude": 38.21, "longitude": -84.55, "altitude": 290}},
        },
        {
            "node": node_disagree,
            "measurements": {"position": {"latitude": 38.21, "longitude": -84.55, "altitude": 320}},
        },
        {
            "node": node_out_of_range,
            "measurements": {"position": {"latitude": 38.21, "longitude": -84.55, "altitude": 500}},
        },
        {
            "node": node_out_of_range,
            "measurements": {"position": {"latitude": 38.21, "longitude": -84.55, "altitude": 502}},
        },
        {
            "node": node_out_of_range,
            "measurements": {"position": {"latitude": 38.21, "longitude": -84.55, "altitude": 505}},
        },
    ]

    res = resolve_antenna_heights(
        nodes,
        pos_obs,
        terrain_dir=tdir,
        configured_heights={node_cfg: 9.5},
    )
    assert res[node_cfg] == {"height_m": 9.5, "source": "station.toml"}
    assert res[node_derived] == {"height_m": 14.0, "source": "from reported altitude"}
    assert res[node_disagree] == {"height_m": 2.0, "source": "default 2.0 m"}
    assert res[node_out_of_range] == {"height_m": 2.0, "source": "default 2.0 m"}


def test_profile_reads_each_crossed_tile_once_and_keeps_missing_elevations(tmp_path, monkeypatch):
    from meshdeck import terrain

    a, b = (38.001, -84.01), (38.001, -83.99)
    _write_flat_hgt_tile(tmp_path, "N38W085.hgt", 247)
    expected = [
        terrain.elevation(*terrain._interpolate_point(a, b, i / 50), tmp_path)
        for i in range(51)
    ]
    reads = []
    original = terrain._read_verified_tile

    def read(directory, name):
        reads.append(name)
        return original(directory, name)

    monkeypatch.setattr(terrain, "_read_verified_tile", read)
    profile = terrain.profile(a, b, terrain_dir=tmp_path, samples=50)
    assert [p["elevation_m"] for p in profile] == expected
    assert 247 in expected and None in expected
    assert reads == ["N38W085.hgt", "N38W084.hgt"]


def test_display_profile_preserves_ridge_and_both_antenna_heights():
    from meshdeck.terrain import display_profile

    path = [{"distance_m": i * 10, "elevation_m": 100 + (25 if i == 49 else 0)}
            for i in range(101)]
    profile = display_profile(path, 10, 2)
    assert len(profile) <= 34
    assert profile[0] == [0, 100, 110]
    assert profile[-1] == [1, 100, 102]
    assert any(km == 0.49 and ground > sight for km, ground, sight in profile)
    path[10]["elevation_m"] = None
    assert display_profile(path, 10, 2) == []
