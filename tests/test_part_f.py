"""Tests for Part F: F1 (Site log & what-if), F2 (Gap finder), and F3 (Mesh census & private node notes)."""  # noqa: E501

from __future__ import annotations

import json
import struct
from pathlib import Path

from meshdeck.links import GATEWAY_EVIDENCE_LABEL
from meshdeck.planning import SITE_STATUSES, coverage_gaps
from meshdeck.storage import Store


def _write_flat_hgt(terrain_dir: Path, lat_deg: int = 38, lon_deg: int = -85, elev_m: int = 250):
    import hashlib

    terrain_dir.mkdir(parents=True, exist_ok=True)
    ns = "N" if lat_deg >= 0 else "S"
    ew = "E" if lon_deg >= 0 else "W"
    fname = f"{ns}{abs(lat_deg):02d}{ew}{abs(lon_deg):03d}.hgt"
    data = struct.pack(">h", elev_m) * (3601 * 3601)
    (terrain_dir / fname).write_bytes(data)
    digest = hashlib.sha256(data).hexdigest()
    manifest = {
        "dataset": "USGS SRTM 1 Arc-Second Test",
        "version": "test-v1",
        "license": "Public Domain",
        "tiles": {fname: {"sha256": digest, "bytes": len(data)}},
    }
    (terrain_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")


def test_f1_site_log_crud_search_save_and_what_if(tmp_path):
    tdir = tmp_path / "terrain"
    _write_flat_hgt(tdir, 38, -85, 250)
    st = Store(tmp_path)
    scope = "radio:!10000077"
    now = 1794440000.0

    # Verify all required site statuses work
    for st_name in SITE_STATUSES:
        s = st.save_site(
            scope,
            f"site-{st_name}",
            38.005,
            -84.005,
            height_m=12.0,
            status=st_name,
            notes="init",
            now=now,
        )
        assert s["status"] == st_name

    s1 = st.save_site(
        scope,
        "water-tower",
        38.010,
        -84.005,
        height_m=15.0,
        status="idea",
        notes="High ridge",
        now=now,
    )
    st.save_site(  # noqa: E501
        scope,
        "porch-mast",
        38.004,
        -84.004,
        height_m=8.0,
        status="to visit",
        notes="Porch",
        now=now,
    )
    assert s1["name"] == "water-tower"
    upd_note = st.update_site_note(scope, "water-tower", "owner ok", replace=False, now=now + 10)
    assert "High ridge; owner ok" in upd_note["notes"]
    upd_st = st.update_site_status(scope, "water-tower", "permission asked", now=now + 20)
    assert upd_st["status"] == "permission asked"

    # Save top candidates from site-search
    saved_cands = st.save_search_candidates(
        scope,
        {
            "search": {"height_m": 10.0},
            "candidates": [{"latitude": 38.015, "longitude": -84.005, "score": 42}],
        },
        1,
        now=now + 30,
    )
    assert len(saved_cands) == 1 and saved_cands[0]["status"] == "idea"

    # Record a measured node and a gateway-reported node to test what_if_sites separation
    st.sync_node_archive(
        {
            "scope": scope,
            "nodes": [
                {
                    "id": "!10000077",
                    "name": "Base",
                    "local": True,
                    "position": {"latitude": 38.1000, "longitude": -84.1000},
                },
                {
                    "id": "!1000001c",
                    "name": "Pocket V2",
                    "position": {"latitude": 38.0200, "longitude": -84.1100},
                },
            ],
        }
    )
    st.record_link(
        scope,
        event_id="m1",
        from_node="!1000001c",
        to_node="!10000077",
        source_kind="direct",
        snr=7.0,
        observed=now,
    )
    st.record_mqtt_envelope(
        scope,
        {
            "gateway_id": "!99887766",
            "sender": "!11223344",
            "packet_id": 901,
            "hop_start": 3,
            "hop_limit": 3,
            "rx_snr": 5.0,
            "observed_at": now,
            "populated_fields": ["gateway_id", "sender", "packet_id", "map_report"],
            "map_report": {
                "role": 2,
                "firmware_version": "2.7.26",
                "position": {
                    "latitude": 38.0180,
                    "longitude": -84.0120,
                    "source": "self-reported via MQTT",
                },
            },
        },
    )
    wi = st.what_if_sites(scope, ["water-tower", "porch-mast"], terrain_dir=tdir)
    assert len(wi["sites"]) == 2
    assert len(wi["site_to_site_links"]) == 1
    assert wi["measured_unlocked_count"] >= 1
    assert wi["gateway_reported_unlocked_count"] >= 1
    assert wi["gateway_reported_unlocked_nodes"][0]["evidence_label"] == GATEWAY_EVIDENCE_LABEL
    assert wi["gateway_reported_unlocked_nodes"][0]["verified"] is False

    rem = st.remove_site(scope, "porch-mast")
    assert rem["removed"] is True
    st.close()


def test_f2_coverage_gaps_confirmed_vs_unconfirmed_and_suggest(tmp_path):
    tdir = tmp_path / "terrain"
    _write_flat_hgt(tdir, 38, -85, 250)
    survey_rep = {
        "windows": [
            {"ident": "w1", "label": "Run 1", "started": 1000.0, "finished": 2000.0},
            {"ident": "w2", "label": "Run 2", "started": 3000.0, "finished": 4000.0},
        ],
        "surveys": [
            {
                "node": "!1000001c",
                "no_reception": [
                    {
                        "started": 1100.0,
                        "finished": 1450.0,
                        "duration_s": 350.0,
                        "distance_m": 400.0,
                        "start_position": {"latitude": 38.1100, "longitude": -84.1100},
                        "end_position": {"latitude": 38.1110, "longitude": -84.1110},
                    },
                    {
                        "started": 3100.0,
                        "finished": 3450.0,
                        "duration_s": 350.0,
                        "distance_m": 400.0,
                        "start_position": {"latitude": 38.1102, "longitude": -84.1102},
                        "end_position": {"latitude": 38.1112, "longitude": -84.1112},
                    },
                ],
                "breadcrumbs": [
                    {
                        "time": 1600.0,
                        "best_arrival_class": "MQTT only",
                        "position": {"latitude": 38.1500, "longitude": -84.1500},
                    }
                ],
            }
        ],
    }
    nodes = [
        {
            "id": "!10000077",
            "name": "Base",
            "local": True,
            "position": {"latitude": 38.1000, "longitude": -84.1000},
        }
    ]
    rep = coverage_gaps(survey_rep, nodes=nodes, terrain_dir=tdir, suggest=True, step_m=1000.0)
    assert rep["gap_count"] == 2
    assert rep["confirmed_gap_count"] == 1
    assert rep["unconfirmed_gap_count"] == 1
    unconf = [g for g in rep["gaps"] if not g["confirmed"]][0]
    assert unconf["evidence_label"] == "seen once, unconfirmed"
    assert len(rep["suggestions"]) >= 1


def test_f3_mesh_census_and_private_node_notes_never_exported(tmp_path, monkeypatch):
    cfg_file = tmp_path / "station.toml"
    cfg_file.write_text(
        'local_node_id = "!10000077"\nown_node_ids = ["!10000077", "!10000030"]\n',
        encoding="utf-8",
    )
    cfg_file.chmod(0o600)
    monkeypatch.setenv("MESHDECK_STATION_CONFIG", str(cfg_file))

    st = Store(tmp_path)
    scope = "radio:!10000077"
    now = 1794440000.0
    st.sync_node_archive(
        {
            "scope": scope,
            "nodes": [
                {
                    "id": "!10000077",
                    "name": "Base Station",
                    "local": True,
                    "role": "CLIENT",
                    "firmware_version": "2.7.26",
                    "hw_model": "HELTEC_MESH_NODE_T114",
                    "last_heard": now - 10,
                },
                {
                    "id": "!10000030",
                    "name": "Solar Relay",
                    "role": "ROUTER_LATE",
                    "firmware_version": "2.6.11",
                    "hw_model": "THINKNODE_M6",
                    "last_heard": now - 20,
                },
                {
                    "id": "!aabbccdd",
                    "name": "Hilltop Client",
                    "role": "CLIENT",
                    "firmware_version": "2.7.26",
                    "hw_model": "RAK4631",
                    "last_heard": now - 30,
                },
            ],
        }
    )
    st.record_link(
        scope,
        event_id="lk1",
        from_node="!aabbccdd",
        to_node="!10000077",
        source_kind="direct",
        snr=9.0,
        observed=now - 50,
    )
    st.record_link(
        scope,
        event_id="lk2",
        from_node="!aabbccdd",
        to_node="!10000030",
        source_kind="traceroute",
        snr=7.5,
        observed=now - 40,
    )

    # Save a private operator note on !aabbccdd
    st.set_node_note(scope, "!aabbccdd", "PRIVATE_OPERATOR_NOTE_ON_HILLTOP", now=now)
    crep = st.census_report(scope, window_days=30.0, now=now)
    assert crep["active_node_count"] == 3
    assert crep["by_role"]["CLIENT"] == 2
    assert crep["by_role"]["ROUTER_LATE"] == 1
    assert len(crep["well_placed_clients"]) == 1
    assert crep["well_placed_clients"][0]["node"] == "!aabbccdd"
    assert crep["well_placed_clients"][0]["measured_link_count"] == 2
    assert crep["well_placed_clients"][0]["note"] == "PRIVATE_OPERATOR_NOTE_ON_HILLTOP"
    assert len(crep["outdated_fleet_nodes"]) == 1
    assert crep["outdated_fleet_nodes"][0]["node"] == "!10000030"

    # Verify private node note is NEVER included in export_observations_jsonl
    exported_jsonl = st.export_observations_jsonl(scope, since=0.0)
    assert "PRIVATE_OPERATOR_NOTE_ON_HILLTOP" not in exported_jsonl
    st.close()


def test_f4_sweep_default_excludes_mqtt_only_and_flag_includes():
    from meshdeck.sweeps import preview_targets

    now = 1794440000.0
    snap = {
        "nodes": [
            {"id": "!10000077", "name": "Base", "local": True},
            {"id": "!1000001c", "name": "LoRa Node", "last_heard": now - 60, "hops": 0},
            {"id": "!10000099", "name": "MQTT Only Node", "last_heard": now - 60, "hops": 3},
        ]
    }
    raw_obs = [
        {
            "node": "!1000001c",
            "observed": now - 120,
            "evidence": {
                "transport": "TRANSPORT_LORA",
                "via_mqtt": False,
                "hop_start": 3,
                "hop_limit": 3,
            },
        },
        {
            "node": "!10000099",
            "observed": now - 120,
            "evidence": {"transport": "TRANSPORT_MQTT", "via_mqtt": True},
        },
    ]
    clean_def, targets_def = preview_targets(snap, {}, {}, now=now, raw_observations=raw_obs)
    assert [t["node"] for t in targets_def] == ["!1000001c"]
    assert clean_def["excluded_count"] == 1
    assert "no LoRa reception evidence in the last 30 days" in clean_def["exclusion_reason"]

    clean_all, targets_all = preview_targets(
        snap, {}, {"include_mqtt_only": True}, now=now, raw_observations=raw_obs
    )
    assert {t["node"] for t in targets_all} == {"!1000001c", "!10000099"}
    assert clean_all["include_mqtt_only"] is True


def test_planning_reads_saved_station_without_writing_archive(tmp_path):
    store = Store(tmp_path)
    scope = "radio:!10000077"
    now = 1794440000.0
    try:
        store.station_heartbeat(
            {"scope": scope, "nodes": [{"id": "!10000077", "local": True, "last_heard": now}]},
            True,
            now,
        )
        store.save_site(scope, "hill", 38.1, -84.1)
        store.db.execute("PRAGMA query_only=ON")
        assert store.census_report(scope, now=now)["active_node_count"] == 1
        assert store.gaps_report(scope)["gap_count"] == 0
        assert store.what_if_sites(scope, ["hill"])["sites"][0]["name"] == "hill"
        assert store.db.execute("SELECT COUNT(*) FROM node_archive").fetchone()[0] == 0
    finally:
        store.close()
