"""Synthetic private-history fixtures. No Pocket writer or real radio required."""

import json
import sqlite3
import zlib
from contextlib import closing

import pytest

from meshdeck import home_signals
from meshdeck.pocket_evidence import LORA, USB, packet
from meshdeck.pocket_history import PocketHistory

NOW = 1700000000
RECEIVER = "!0000abcd"
ORIGIN = "!000000ab"
BLE = "Bluetooth LE"


@pytest.fixture
def history(tmp_path):
    with closing(sqlite3.connect(tmp_path / "history.sqlite3")) as db:
        db.executescript("""
          PRAGMA user_version=1;
          CREATE TABLE reading(id INTEGER PRIMARY KEY,installation,cursor,source,category,session,
            address,recorded,event,journal,rssi,receiver,latitude,longitude,accuracy,block,offset);
          CREATE TABLE block(id PRIMARY KEY,data);
          CREATE TABLE survey(installation,session,kind,started,ended,receiver,antenna,body);
          CREATE TABLE context(installation,kind,ident,body);
          CREATE TABLE capture_reading(ident,capture);
          CREATE TABLE association(installation,session,site,evidence);
          CREATE TABLE segment(installation,session,lo,hi,site);
          CREATE TABLE refresh(installation,last_success,outcome,session);
          CREATE TABLE home_signal_day(installation,day,protocol,address,source,samples,
                                       first_ms,last_ms,evidence_id);
          CREATE TABLE home_signal_checkpoint(installation,high_id,assignment_digest);
          CREATE TABLE registry_status(installation,protocol,address,status);
          CREATE TABLE review_status(installation,site,protocol,address);
          CREATE TABLE expected(installation,site,protocol,address);
        """)
        yield db, PocketHistory(tmp_path)


def insert(db, ident, source, data, session="run", inst="phone", event=None, recorded=None):
    event = event or int(data["rx_time"] * (1000 if source == USB else 1))
    recorded = recorded or event
    addr = data.get("addr", data.get("source", "")).upper()
    coord = data.get("observer_gps", data)
    rec = {
        "record_id": f"{inst}/{ident}",
        "cursor": ident,
        "source": source,
        "original_session_id": session,
        "measurement": {"retained_original": data},
    }
    db.execute("INSERT INTO block VALUES(?,?)", (ident, zlib.compress(json.dumps(rec).encode())))
    db.execute(
        "INSERT INTO reading VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            ident,
            inst,
            ident,
            source,
            data.get("class"),
            session,
            addr,
            recorded,
            event,
            event,
            data.get("rssi"),
            data.get("receiver_node", ""),
            coord.get("lat"),
            coord.get("lon"),
            coord.get("accuracy_m"),
            ident,
            0,
        ),
    )


def radio(pid=101, when=NOW, **extra):
    return {
        "source": ORIGIN,
        "receiver_node": RECEIVER,
        "via_mqtt": False,
        "transport": 1,
        "class": "fresh",
        "time": when + 1,
        "rx_time": when,
        "rssi": -110,
        "snr": -10.5,
        "hop_start": 3,
        "hop_limit": 2,
        "packet_id": pid,
        "arrival_phase": "listening",
        "relay_node": 0xA0,
        **extra,
    }


def normalized(row):
    replica = dict(
        row,
        addr=row["source"],
        src=LORA,
        received=int(row["time"] * 1000),
        rx_time=int(row["rx_time"] * 1000),
        ingested_at=(NOW + 3600) * 1000,
    )
    del replica["source"], replica["time"]
    return replica


def test_predecessor_over_40_rows_matches_filtered_page_and_detail(history):
    db, reader = history
    insert(db, 1, USB, radio())
    for i in range(2, 43):
        insert(
            db,
            i,
            BLE,
            {"src": BLE, "class": "advertisement", "addr": "B", "rssi": -50},
            event=(NOW + i) * 1000,
        )
    insert(db, 43, USB, radio(102, NOW + 43, relay_node=0xB1, hop_limit=1, rssi=-48))
    db.commit()
    first = reader.explore({"session": "run"})
    assert first["total"] == 43 and len(first["rows"]) == 40
    assert reader.explore({"session": "run", "page": "1"})["rows"][-1]["id"] == 1
    expected = {"packet": 101, "relay": "0xA0", "hops": 1, "rssi": -110}
    for row in [
        first["rows"][0],
        reader.record(43),
        reader.explore({"address": ORIGIN.upper()})["rows"][0],
    ]:
        assert row["link"]["path_change"] == expected
        assert row["link"]["rssi"] == -48 and row["link"]["hops"] == 2
        assert "changed since packet 101" in row["evidence"]
    assert packet({"relay_node": 0})["relay"] is None


def test_only_eligible_same_receiver_survey_event_order_is_compared(history):
    db, reader = history
    insert(db, 1, USB, radio())
    insert(db, 2, USB, radio(102, NOW + 1, relay_node=10), session="other")
    insert(db, 3, USB, radio(103, NOW + 2, relay_node=11), inst="other")
    insert(db, 4, USB, radio(104, NOW + 3, relay_node=12, receiver_node="!00001234"))
    insert(db, 5, USB, radio(105, NOW + 4, relay_node=13, via_mqtt=True))
    insert(db, 6, USB, radio(106, NOW + 5, relay_node=14, transport=5))
    insert(db, 7, USB, radio(107, NOW + 6, relay_node=15, **{"class": "historical"}))
    insert(db, 8, USB, radio(108, NOW + 7, relay_node=16), recorded=(NOW - 20) * 1000)
    insert(db, 9, USB, radio(109, NOW + 7, relay_node=17))
    db.commit()
    for ident in range(1, 8):
        assert "path_change" not in reader.record(ident)["link"]
    assert reader.record(8)["link"]["path_change"]["packet"] == 101
    assert reader.record(9)["link"]["path_change"]["packet"] == 108


def test_linkage_does_not_guess_or_count_twice(history):
    db, reader = history
    raw = radio()
    insert(db, 1, USB, raw)
    insert(db, 2, LORA, normalized(raw), recorded=(NOW + 3600) * 1000)
    db.commit()
    result = reader.explore({"session": "run"})
    assert result["total"] == 2 and result["usb_packets"] == 1
    assert reader.record(1)["link"]["counterpart"]["id"] == 2
    assert reader.record(2)["link"]["counterpart"]["id"] == 1
    insert(db, 3, USB, raw)
    db.commit()
    for ident in range(1, 4):
        assert reader.record(ident)["link"]["counterpart"] is None

    db.executescript("""
        CREATE TABLE packet_ref(ident PRIMARY KEY,installation,session,source,event_seq);
        INSERT INTO packet_ref VALUES(1,'phone','run','USB receiving radio',91),
            (2,'phone','run','LoRa',91),
            (3,'phone','run','USB receiving radio',92);
    """)
    assert reader.record(2)["link"]["counterpart"]["method"] == "event sequence"
    assert reader.record(2)["link"]["counterpart"]["id"] == 1
    assert reader.record(3)["link"]["counterpart"] is None
    db.execute("UPDATE packet_ref SET event_seq=91 WHERE ident=3")
    db.commit()
    assert "ambiguous" in reader.record(1)["link"]["pairing"]


def test_legacy_link_checks_arrival_and_explicit_conflict(history):
    db, reader = history
    raw = radio()
    insert(db, 1, USB, raw)
    insert(db, 2, LORA, normalized(radio(time=NOW + 2)))
    insert(db, 3, LORA, normalized(raw), session="other")
    db.commit()
    assert reader.record(1)["link"]["counterpart"] is None
    insert(db, 4, LORA, normalized(raw))
    db.executescript("""
        CREATE TABLE packet_ref(ident PRIMARY KEY,installation,session,source,event_seq);
        INSERT INTO packet_ref VALUES(1,'phone','run','USB receiving radio',41),
            (4,'phone','run','LoRa',42);
    """)
    assert reader.record(1)["link"]["counterpart"] is None
    assert reader.record(4)["link"]["counterpart"] is None
    db.execute("UPDATE packet_ref SET event_seq=41 WHERE ident=4")
    db.execute("INSERT INTO packet_ref VALUES(2,'phone','run','LoRa',91)")
    db.commit()
    assert reader.record(4)["link"]["counterpart"]["id"] == 1


def test_map_only_paired_fresh_packet_and_no_session_body_leak(history):
    db, reader = history
    fix = {"lat": 0.01, "lon": 0.02, "time": NOW, "accuracy_m": 7}
    raw = radio(observer_gps=fix, gps_reason="paired")
    insert(db, 1, USB, raw)
    insert(db, 2, LORA, normalized(raw))
    insert(db, 3, "Handset location provider", fix, event=NOW * 1000)
    for ident, update in enumerate(
        [
            {"source": RECEIVER},
            {"receiver_node": "!0000ffff"},
            {"transport": 5},
            {"via_mqtt": True},
            {"rx_time": 0},
            {"time": NOW - 3},
            {"observer_gps": dict(fix, mock=True)},
            {"observer_gps": dict(fix, time=NOW - 15)},
            {"gps_reason": "gps_off"},
            {"observer_gps": dict(fix, accuracy_m=-1)},
            {"rssi": 10},
            {"snr": 129},
            {"rx_time": NOW + 16},
        ],
        start=4,
    ):
        insert(db, ident, USB, dict(raw, **update), event=NOW * 1000)
    db.commit()
    assert reader.route("phone", "run")["packets"] == []
    body = json.dumps({"id": "run", "body": json.dumps({"node": RECEIVER, "gps": 1})})
    db.execute(
        "INSERT INTO survey VALUES('phone','run','receiver_run',0,1,?,'test',?)", (RECEIVER, body)
    )
    db.commit()
    route = reader.route("phone", "run")
    assert route["total"] == 2
    assert [p["id"] for p in route["packets"]] == [1]
    assert [p["id"] for p in route["fixes"]] == [3]
    assert sum(route["excluded"].values()) == 13
    assert "body" not in route["survey"]
    with reader.open() as connection:
        assert connection.execute("PRAGMA query_only").fetchone()[0] == 1


def test_corrected_measurement_phases_reference_drift_and_open_intervals(
    history, monkeypatch, capsys
):
    from meshdeck.pocket_history import main, phase_lines

    db, reader = history
    t = NOW * 1000
    trial = {
        "id": "case",
        "session": "run",
        "started": t,
        "timed": True,
        "items": ["Test sensor", "Absent"],
        "targets": {"0": "A", "1": "M"},
        "references": ["R", "S", "T"],
        "marks": [
            {"at": t, "label": "Baseline"},
            {"at": t + 20000, "kind": "receiver", "label": "Receiver moved"},
            {"at": t + 59000, "label": "Away", "basis": "planned", "planned_at": t + 59000},
            {"at": t + 120000, "label": "Returned", "basis": "planned", "cue_at": t + 120600},
            {"at": t + 180000, "label": "Second move", "basis": "planned"},
        ],
        "edits": [
            {"index": 2, "action": "correct", "actual_at": t + 60000, "at": t + 120700},
            {"index": 3, "action": "missed", "at": t + 130000},
            {"index": 3, "action": "undo", "at": t + 130010},
        ],
    }
    db.execute(
        "INSERT INTO context VALUES('phone','receipt','isolation/v1/case',?)",
        (json.dumps({"row": json.dumps(trial)}),),
    )
    for ident, (addr, ms, value) in enumerate(
        [
            ("A", 0, -40),
            ("A", 20, -40),
            ("A", 30000, -63),
            ("A", 59999, -50),
            ("A", 60000, -75),
            ("A", 60050, -85),
            ("A", 119999, -90),
            ("A", 120000, -55),
            ("R", 59990, -70),
            ("R", 119990, -64),
            ("S", 59990, -70),
            ("S", 119990, -78),
            ("T", 10, -70),
            ("T", 119950, -80),
            ("U", 80000, -30),
        ],
        start=1,
    ):
        insert(
            db,
            ident,
            BLE,
            {"src": BLE, "class": "advertisement", "rssi": value, "addr": addr},
            event=t + ms,
            recorded=t + 900000,
        )
    db.commit()
    result = reader.explore({"session": "run", "address": "A"})
    baseline, away, back, open_phase = result["isolation"][0]["phases"]
    assert "Simultaneous" in " ".join(result["markers"])
    assert baseline["receiver_moved"] and away["index"] == 2
    assert away["actual_at"] == t + 60000 and away["planned_at"] == t + 59000
    assert away["shifted"] == 2 and away["usable_refs"] == 2
    assert away["references_incomplete"] and away["samples"] == 7
    series = {s["address"]: s for s in away["series"]}
    assert series["M"]["missing"] and series["M"]["delta"] is None
    assert series["A"]["n"] == 3 and series["A"]["median"] == -85
    assert series["A"]["min"] == -90 and series["A"]["max"] == -75
    assert series["A"]["delta"] == -40 and series["A"]["lag_ms"] == 1
    assert series["A"]["points"] == [[0, -80.0, 2], [59, -90.0, 1]]
    assert series["A"]["bins"] == 2 and not series["A"]["supported"]
    assert back["basis"] == "planned" and back["actual_at"] is None
    assert "unconfirmed" in back["issue"] and back["samples"] == 1
    assert open_phase["end_ms"] is None and open_phase["series"] == []
    plain = list(phase_lines(away))
    assert not any("+000s" in line or "None" in line for line in plain)
    assert any("reference R · n=1" in line and "reference changed" in line for line in plain)
    assert any("target Absent · M · missing · n=0" in line for line in plain)
    assert any("raw median -85 dBm" in line for line in plain)
    assert any("Reference coverage incomplete" in line for line in plain)
    detail = [s for s in phase_lines(away, True) if s.startswith("  +")]
    assert len(detail) == 60
    assert "[4] -80.0 (2)" in detail[0] and "[5] missing" in detail[0]
    assert detail[1].count("missing") == 5
    half = dict(series["A"], points=[[0, -61.25, 4]])
    assert any("-61.3 (4)" in line for line in phase_lines(dict(away, series=[half]), True))
    assert "[4] -90.0 (1)" in detail[-1]
    assert not any("One-second" in line for line in phase_lines(open_phase, True))
    command = ["history", "--folder", str(reader.folder), "--session", "run", "--phase-traces"]
    monkeypatch.setattr("sys.argv", command)
    main()
    output = capsys.readouterr().out
    assert detail[0] in output and detail[-1] in output and "Receiver moved" in output
    insert(db, 80, BLE, {"class": "advertisement", "addr": "A", "rssi": -42}, inst="other", event=t)
    db.commit()
    assert not reader.explore({"session": "run"})["isolation"]


def test_home_drilldown_uses_newest_measurement_and_only_its_installation(history):
    db, reader = history
    db.executescript("""
        INSERT INTO home_signal_checkpoint VALUES('phone',99,'digest');
        INSERT INTO association VALUES('phone','run','home','reviewed'),
                                      ('other','run','home','reviewed');
        INSERT INTO home_signal_day VALUES
            ('phone','2026-12-01','wifi','A','Native Wi-Fi',1,5000,5000,1),
            ('phone','2026-12-01','wifi','A','Android Wi-Fi',1,4000,4000,2),
            ('other','2026-12-01','wifi','A','Android Wi-Fi',1,3000,3000,3);
    """)
    insert(db, 1, "Native Wi-Fi", {"class": "beacon", "addr": "A"}, event=5000)
    insert(db, 2, "Android Wi-Fi", {"class": "platform_update", "addr": "A"}, event=4000)
    insert(
        db, 3, "Android Wi-Fi", {"class": "platform_update", "addr": "A"}, event=3000, inst="other"
    )
    db.commit()
    with reader.open() as conn:
        (row,) = home_signals.report(conn, {"end": "2026-12-01"})["rows"]
    assert row["evidence_id"] == 1 and row["samples"] == 3
    with reader.open() as conn:
        recordings = home_signals.recordings(conn, {"id": 1})["rows"]
    assert len(recordings) == 2 and {r["installation"] for r in recordings} == {"phone"}


def test_explicit_sequence_handles_absent_packet_id_but_never_conflicting_hops(history):
    db, reader = history
    raw = radio()
    del raw["packet_id"]
    insert(db, 1, USB, raw)
    insert(db, 2, LORA, dict(normalized(raw), packet_id=0))
    db.commit()
    assert reader.record(1)["link"]["counterpart"] is None
    db.executescript("""
        CREATE TABLE packet_ref(ident PRIMARY KEY,installation,session,source,event_seq);
        INSERT INTO packet_ref VALUES(1,'phone','run','USB receiving radio',23),
            (2,'phone','run','LoRa',23);
    """)
    assert reader.record(1)["link"]["counterpart"]["id"] == 2
    insert(db, 3, LORA, dict(normalized(raw), packet_id=0, hop_limit=1))
    db.execute("UPDATE packet_ref SET ident=3 WHERE ident=2")
    db.commit()
    assert "conflicts" in reader.record(1)["link"]["pairing"]


def test_unknown_radio_time_and_exhausted_predecessors_remain_unknown(history):
    db, reader = history
    insert(db, 1, USB, radio())
    for ident in range(2, 35):
        insert(db, ident, USB, radio(ident, NOW + ident, via_mqtt=True))
    insert(db, 35, USB, radio(35, NOW + 35, relay_node=10))
    insert(db, 36, USB, radio(36, NOW + 36, relay_node=11, rx_time=None), event=(NOW + 36) * 1000)
    db.commit()
    for ident in (35, 36):
        row = reader.record(ident)
        assert "Path comparison unavailable" in row["evidence"]
        assert "path_change" not in row["link"]


def test_bounded_phase_points_retain_raw_statistics_and_long_gaps():
    from meshdeck.pocket_evidence import measure

    series = measure(
        "A",
        ("target", "Test"),
        [(0, -40), (10000, -41), (20000, -42), (200000, -60)],
        0,
        201000,
        {},
    )
    assert series["max_gap_ms"] == 180000 and not series["supported"]
    assert series["truncated"] and len(series["points"]) == 3
    assert series["n"] == 4 and series["median"] == -41.5 and series["lag_ms"] == 1000
    assert not series["stale"]


def test_review_attaches_only_the_selected_session_receiver_and_clock(history):
    db, reader = history
    db.executemany(
        "INSERT INTO association VALUES('phone',?,'home','reviewed')", [("run",), ("else",)]
    )
    target = {
        "class": "advertisement",
        "addr": "A",
        "receiver_node": "one",
        "metadata": {"raw_hex": "07ff4c0010020300"},
    }
    other = dict(target, receiver_node="two", metadata={"raw_hex": "03032818"})
    insert(db, 1, BLE, target, event=800, recorded=900)
    insert(db, 2, BLE, other, session="else", event=700, recorded=900)
    db.commit()
    for filters in ({"session": "run"}, {"receiver": "one"}):
        (row,) = reader.review({"site": "home", **filters})["rows"]
        assert row["evidence_id"] == 1 and row["samples"] == 1
        assert row["interpretation"]["title"] == "Apple Nearby Info"
        assert row["interpretation"]["measured"] == 800
    (recording,) = reader.review({"site": "home"})["rows"]
    assert recording["evidence_id"] == 2 and recording["last"] == 900
    assert recording["sessions"] == 2 and recording["samples"] == 2
    for clock in ("event", "journal"):
        (row,) = reader.review({"site": "home", "clock": clock})["rows"]
        assert (row["first"], row["last"], row["evidence_id"]) == (700, 800, 1)


def test_route_installation_never_comes_from_filtered_page(history):
    db, reader = history
    insert(db, 1, USB, radio())
    db.commit()
    selection = {"session": "run", "address": ORIGIN.upper()}
    assert reader.explore(selection)["resolved_installation"] == "phone"
    # A second installation may have a survey header before its readings arrive.
    db.execute("INSERT INTO survey VALUES('other','run','receiver_run',1,2,'','','{}')")
    db.commit()
    result = reader.explore(selection)
    assert result["ambiguous_session"] and result["resolved_installation"] is None
    assert result["total"] == 1
    insert(db, 2, USB, radio(source="!0000fedc"), inst="other")
    db.commit()
    assert reader.explore(selection)["resolved_installation"] is None
    resolved = reader.explore({**selection, "installation": "phone"})
    assert resolved["resolved_installation"] == "phone" and not resolved["ambiguous_session"]
    assert reader.explore({"installation": "phone"})["resolved_installation"] is None


def test_legacy_pair_uses_only_matched_closed_session_and_never_invents_receiver(history):
    db, reader = history
    row = radio()
    del row["receiver_node"]
    other = normalized(row)
    del other["via_mqtt"]
    insert(db, 1, USB, row)
    insert(db, 2, LORA, other)
    db.commit()
    assert reader.record(1)["link"]["counterpart"] is None
    db.execute("INSERT INTO survey VALUES('phone','run','receiver_run',1,2,?,'','{}')", (RECEIVER,))
    db.commit()
    for ident in (1, 2):
        item = reader.record(ident)["link"]
        assert item["receiver"] is None
        assert item["counterpart"]["id"] == 3 - ident
        assert "session receiver only" in item["pairing"]
    insert(db, 3, USB, dict(row))
    db.commit()
    assert reader.record(2)["link"]["counterpart"] is None


@pytest.mark.parametrize(
    "source,category,invalid",
    [
        ("Bluetooth LE", "advertisement", -159),
        ("Bluetooth Classic", "classic_response", 127),
        ("Android Wi-Fi", "platform_update", 66),
        ("Native Wi-Fi", "beacon", 1),
    ],
)
def test_same_ms_median_respects_immutable_order_and_source_bounds(
    history, source, category, invalid
):
    db, reader = history
    for ident, level in enumerate((-9, invalid, -60, -62), 1):
        insert(
            db,
            ident,
            source,
            {"src": source, "addr": "A", "class": category, "rssi": level},
            event=NOW,
        )
    # A later cursor arrived via a manual backfill before the selected row.
    db.execute("UPDATE reading SET cursor=5 WHERE id=1")
    db.commit()
    samples = reader.record(4)["nearby_samples"]
    assert samples["median"] == -61 and samples["n"] == 2 and samples["checked"] == 2


@pytest.mark.parametrize(
    "source,category", [("Android Wi-Fi", "platform_cache"), ("Native Wi-Fi", "dwell")]
)
def test_cached_or_aggregate_signal_is_not_current_raw_history(history, source, category):
    db, reader = history
    insert(db, 1, source, {"src": source, "addr": "A", "class": category, "rssi": -55}, event=NOW)
    db.commit()
    assert "nearby_samples" not in reader.record(1)


def recorder_report():
    return {
        "state": "capture_summary",
        "receipt_id": "capture_summary-run",
        "at": NOW,
        "class": "receipt",
        "capture": {
            "version": 1,
            "source": BLE,
            "session": "run",
            "state": "complete",
            "listener_registered": False,
            "interrupted": False,
            "active_ms": 4000,
            "intervals": [[NOW - 9000, NOW - 7000, 2000], [NOW - 2000, NOW, 2000]],
            "omitted_intervals": 0,
            "callbacks": 4,
            "filtered_callbacks": 2,
            "accepted": 2,
            "inserted": 2,
            "cached": 0,
            "duplicates": 2,
            "rejected": 0,
            "failed": 0,
            "queue_peak": 1,
            "commit_lag_count": 2,
            "commit_lag_total_ms": 305,
            "max_commit_lag_ms": 200,
            "last_callback_ms": NOW - 100,
            "last_commit_ms": NOW - 50,
            "committed_measurement_ms": NOW - 200,
            "detail": "private diagnostic",
            "rf_loss": "untrusted claim",
        },
    }


def operating_sample(tick):
    return {
        "class": "receipt",
        "state": "sweep_health",
        "version": 1,
        "at": NOW - 60_000 + tick,
        "elapsed_ms": tick,
        "anchor": BLE,
        "sources": {BLE: {"detail": "unlisted-health-field"}},
        "battery_deci_c": 371,
        "battery_pct": 59,
        "thermal_status": 0,
        "reported_current_ua": -31200,
        "app_cpu_ms": 3000,
        "interval_ms": 30_000,
    }


def test_phone_cost_is_scoped_and_shared_by_reader_and_terminal(history, monkeypatch, capsys):
    import sys

    from meshdeck.pocket_history import main

    db, reader = history
    insert(db, 1, BLE, {"class": "advertisement", "addr": "A"}, event=NOW - 300)
    for i, tick in enumerate((40_000, 10_000), 2):
        row = operating_sample(tick)
        row.update(plugged=1, interactive=tick == 10_000, battery_pct=62 if tick == 40_000 else 59)
        insert(db, i, "Receiver journal", row, event=row["at"])
    insert(db, 4, "Receiver journal", recorder_report(), event=NOW)
    insert(db, 5, "Receiver journal", operating_sample(10_000), session="other", event=NOW)
    db.commit()
    result = reader.explore({"session": "run", "source": BLE})
    cost = result["capture"]["instrument"]
    assert cost["count"] == 2 and cost["app_cpu_one_core_pct"] == 10
    assert "unlisted-health-field" not in str(cost)
    assert result["capture"]["retained"] == 1
    assert "instrument" not in reader.explore({"session": "run", "address": "A"})["capture"]
    lines = result["coverage_lines"]
    assert "battery peak 37.1 °C" in str(lines) and "10.0% of one core" in str(lines)
    assert "external power 2/2" in str(lines) and "noninteractive 1/2" in str(lines)
    assert "median current sign disagree" in str(lines)
    cmd = ["pocket-history", "--folder", str(reader.folder), "--source", BLE, "--session", "run"]
    monkeypatch.setattr(sys, "argv", cmd)
    main()
    terminal = capsys.readouterr().out
    assert all(line in terminal for line in lines)


@pytest.mark.parametrize(
    "delta,current,warning",
    [(2, -550, True), (-3, 560, True), (1, -580, False), (3, 540, False), (-5, 0, False)],
)
def test_power_check_separates_measurements_from_missing_states(history, delta, current, warning):
    db, reader = history
    for i, (power, awake) in enumerate(((0, False), (2, True), (False, 0), (42, None)), 1):
        row = operating_sample(i * 10_000)
        row.update(plugged=power, interactive=awake, reported_current_ua=current)
        if i == 4:
            row["battery_pct"] += delta
        insert(db, i, "Receiver journal", row, event=row["at"])
    insert(db, 5, "Receiver journal", recorder_report(), event=NOW)
    db.commit()
    result = reader.explore({"session": "run"})
    lines = str(result["coverage_lines"])
    assert "external power 1/2 (2 unknown)" in lines
    assert "noninteractive 1/2 (2 unknown)" in lines
    assert ("median current sign disagree" in lines) == warning


def test_missing_current_cannot_support_sign_check_or_screen_coverage(history):
    db, reader = history
    for i in range(1, 4):
        row = operating_sample(i * 10_000)
        row["battery_pct"] += i
        if i == 2:
            del row["reported_current_ua"]
        insert(db, i, "Receiver journal", row, event=row["at"])
    insert(db, 4, "Receiver journal", recorder_report(), event=NOW)
    db.commit()
    lines = str(reader.explore({"session": "run"})["coverage_lines"])
    assert "external power unknown" in lines and "noninteractive unknown" in lines
    assert "median current sign disagree" not in lines


@pytest.mark.parametrize("edits", [{"anchor": "another"}, {"version": True}, {"at": -1}])
def test_invalid_diagnostic_preserves_listener_receipt(history, edits):
    db, reader = history
    row = operating_sample(10000)
    insert(db, 1, "Receiver journal", row | edits, event=row["at"])
    insert(db, 2, "Receiver journal", recorder_report(), event=NOW)
    db.commit()
    result = reader.explore({"session": "run"})
    assert result["capture"]["instrument"] == {"unverified": True}
    assert result["capture"]["callbacks"] == 4


def test_cache_only_terminal_preserves_the_listener_evidence(history):
    db, reader = history
    raw = recorder_report()
    raw["capture"].update(
        source="Android Wi-Fi",
        state="insufficient",
        accepted=0,
        inserted=0,
        cached=2,
        filtered_callbacks=0,
        commit_lag_count=0,
        commit_lag_total_ms=0,
        max_commit_lag_ms=-1,
    )
    insert(db, 1, "Receiver journal", raw, event=NOW)
    db.commit()
    result = reader.explore({"session": "run"})
    assert result["capture"]["state"] == "insufficient"
    assert "No fresh commits" in str(result["coverage_lines"])


def test_whole_receipt_is_scoped_separately_from_observations(history):
    db, reader = history
    for i in range(1, 3):
        insert(db, i, BLE, {"class": "advertisement", "addr": "A"}, event=NOW - 500 * i)
    insert(db, 3, "Receiver journal", recorder_report(), event=NOW)
    db.commit()
    result = reader.explore({"session": "run", "source": BLE})
    assert len(result["rows"]) == result["total"] == 2
    c = result["capture"]
    assert c["retained"] == c["inserted"] == 2
    assert c["rf_loss"] == "unknown" and c["mean_commit_lag_ms"] == 152.5
    assert c["active_ms"] == 4000 and c["duplicates"] == 2
    assert "private diagnostic" not in str(c) and "private diagnostic" not in str(
        result["coverage_lines"]
    )
    assert "source" not in reader.explore({"session": "run", "address": "A"})["capture"]
    assert reader.explore({})["capture"] is None
    insert(db, 4, "Receiver journal", recorder_report(), event=NOW)
    db.commit()
    assert "Conflicting" in reader.explore({"session": "run"})["capture"]["status"]


@pytest.mark.parametrize(
    "edits",
    [
        {"version": True},
        {"source": "LoRa"},
        {"state": ["complete"]},
        {"session": "other"},
        {"callbacks": 1},
        {"active_ms": 3000},
        {"commit_lag_count": 7},
        {"commit_lag_count": True},
        {"max_commit_lag_ms": 120},
        {"intervals": [[0, None, 1]]},
        {"last_commit_ms": 10**30},
        {"last_commit_ms": 253402214400000},
        {"interval_modes": ["low_power"]},
        {"interval_modes": ["operator secret", "balanced"]},
        {"interval_modes": [[], "balanced"]},
        {"ble_scan_gaps": True},
    ],
)
def test_invalid_recorder_timings_have_no_fallback_to_previous_session(history, edits):
    db, reader = history
    value = recorder_report()
    value["capture"].update(edits)
    insert(db, 1, "Receiver journal", value, event=NOW)
    db.commit()
    assert "Unverified" in reader.explore({"session": "run"})["capture"]["status"]


def test_clock_change_keeps_elapsed_duration_and_missing_rows_visible(history):
    db, reader = history
    value = recorder_report()
    value["capture"].update(interrupted=True, intervals=[[NOW + 20000, NOW, 4000]])
    insert(db, 1, "Receiver journal", value, event=NOW)
    db.commit()
    result = reader.explore({"session": "run"})
    assert result["capture"]["clock_changed"] and result["capture"]["interrupted"]
    assert result["capture"]["active_ms"] == 4000
    assert "Counts differ" in str(result["coverage_lines"])


def test_station_raw_median_uses_five_minutes_through_selected_row(history, monkeypatch, capsys):
    from meshdeck.pocket_history import main

    db, reader = history
    for i in range(1, 260):
        insert(
            db,
            i,
            BLE,
            {"class": "advertisement", "addr": "A", "rssi": -49 if i > 3 else -90},
            event=NOW - 260 + i,
        )
    db.commit()
    d = reader.record(259)["nearby_samples"]
    assert d["truncated"] and d["n"] == 256
    monkeypatch.setattr(
        "sys.argv", ["pocket-history", "--folder", str(reader.folder), "--record", "259"]
    )
    main()
    assert "raw median -49" in capsys.readouterr().out
    db.execute("UPDATE reading SET journal=? WHERE id<258", (NOW - 300010,))
    db.commit()
    assert reader.record(259)["nearby_samples"]["n"] == 2


def test_selected_session_counts_roles_and_distinguishes_latest_labels(history):
    db, reader = history
    model = "1eff4c000719011020" + "00" * 22
    for ident, addr, frame in (
        (1, "A", model),
        (2, "A", "020106"),
        (3, "B", model),
        (4, "C", model),
    ):
        insert(
            db,
            ident,
            BLE,
            {"class": "advertisement", "addr": addr, "metadata": {"raw_hex": frame}},
            event=NOW + ident,
        )
    insert(db, 5, "Android Wi-Fi", {"class": "platform_cache", "addr": "C"}, event=NOW)
    insert(
        db, 6, "Native Wi-Fi", {"class": "beacon", "addr": "D", "role": "client_heard"}, event=NOW
    )
    insert(db, 7, BLE, {"class": "advertisement", "addr": "E"}, event=NOW)
    insert(db, 8, BLE, {"class": "advertisement", "addr": "G"}, session="before", event=NOW)
    for addr, status in (("B", "verified"), ("C", "disputed"), ("D", "verified")):
        proto = "wifi" if addr == "D" else "ble"
        db.execute(
            "INSERT INTO registry_status VALUES ('phone',?,?,?)",
            (proto, addr, status + " equipment association"),
        )
        db.execute(
            "INSERT INTO context VALUES ('phone','asset_identity',?,?)",
            (addr, json.dumps({"addr": addr, "protocol": proto, "asset_id": addr})),
        )
    db.commit()
    result = reader.explore({"session": "run"})
    stats = result["broadcast_counts"]
    assert stats["measurements"] == 6
    assert stats["exact"] == stats["checked"] == stats["lanes"] == 5
    assert stats["models"] == 1 and stats["formats"] == 1 and stats["unknown"] == 1
    assert stats["verified_registry"] == 1
    assert reader.explore({"session": "run", "address": "A"})["broadcast_counts"]["models"] == 0
    assert reader.explore({"session": "run", "source": "Android Wi-Fi"})["broadcast_counts"] is None
    assert reader.explore({"session": "run", "page": "2"})["broadcast_counts"] == stats
    assert reader.explore({})["broadcast_counts"] is None


def test_paired_listener_modes_are_requests_and_gaps_are_explicit(history):
    db, reader = history
    value = recorder_report()
    value["capture"].update(
        state="partial",
        interval_modes=["balanced", "low_power"],
        ble_balanced_requests=1,
        ble_low_power_requests=1,
        ble_scan_gaps=1,
    )
    insert(db, 1, "Receiver journal", value, event=NOW)
    db.commit()
    result = reader.explore({"session": "run"})
    assert result["capture"]["interval_modes"] == ["balanced", "low_power"]
    assert "1 balanced" in str(result["coverage_lines"])
    assert "Known BLE scan gaps · 1" in str(result["coverage_lines"])
    assert result["capture"]["rf_loss"] == "unknown"


def test_channel_timing_is_per_capture_and_installation(history, monkeypatch, capsys):
    import hashlib

    from meshdeck.pocket_history import main

    db, reader = history
    start = NOW * 1000
    native = reader.folder / "native"
    native.mkdir()
    db.execute("CREATE TABLE native_file(installation,capture,name,digest,bytes)")
    for ident, time in enumerate((start - 2, start, start + 60000), 1):
        raw = {"class": "beacon", "mhz": 2412, "survey": "bench", "at": time, "addr": "A"}
        insert(db, ident, "Native Wi-Fi", raw, event=time)
        db.execute("INSERT INTO capture_reading VALUES(?, 'bench')", (ident,))

    def report(mhz, ms, state="complete", inst="phone"):
        data = json.dumps(
            dict(
                frequency_mhz=mhz,
                started_ms=start,
                listening_ms=ms,
                requested_seconds=60,
                state=state,
            )
        ).encode()
        digest = hashlib.sha256(data).hexdigest()
        (native / digest).write_bytes(data)
        db.execute(
            "INSERT INTO native_file VALUES(?, 'bench', ?, ?, ?)",
            (inst, f"{mhz}.dwell.json", digest, len(data)),
        )
        db.commit()
        return native / digest

    report(2412, 2300, "cancelled", "second")
    assert not reader.record(2)["dwell"]["verified"]
    current = report(2412, 60000)
    report(5180, 8315, "cancelled")
    assert "-2 ms" in reader.record(1)["dwell"]["line"]
    assert reader.record(2)["dwell"]["inside"]
    assert not reader.record(3)["dwell"]["inside"]
    found = reader.explore({"session": "run"})
    assert found["total"] == 3
    assert "2.300 s" not in str(found["dwell_lines"])
    assert "5180 MHz" in str(found["dwell_lines"])  # No beacon required.
    assert "shorter than requested" in str(found["dwell_lines"])
    for args, word in [
        (["--native"], "8.315 s"),
        (["--record", "1"], "-2 ms"),
        (["--session", "run"], "5180 MHz"),
    ]:
        monkeypatch.setattr("sys.argv", ["pocket-history", "--folder", str(reader.folder), *args])
        main()
        assert word in capsys.readouterr().out
    current.write_bytes(b"x" * current.stat().st_size)
    assert "failed verification" in reader.record(2)["dwell"]["line"]
    # An unavailable sidecar may never hide the original or substitute another installation.
    current.unlink()
    assert reader.record(2)["original"]["measurement"]["retained_original"]["mhz"] == 2412
    assert not reader.record(2)["dwell"]["verified"]


def test_malformed_channel_duration_cannot_be_promoted(tmp_path):
    import hashlib

    from meshdeck.pocket_dwell import evidence

    (tmp_path / "native").mkdir()
    for edits in (
        dict(frequency_mhz=2437),
        dict(requested_seconds=True),
        dict(listening_ms=-1),
        dict(state="listening"),
        dict(started_ms=None),
    ):
        raw = dict(
            frequency_mhz=2412,
            started_ms=NOW,
            listening_ms=60000,
            requested_seconds=60,
            state="complete",
        )
        raw.update(edits)
        data = json.dumps(raw).encode()
        digest = hashlib.sha256(data).hexdigest()
        (tmp_path / "native" / digest).write_bytes(data)
        row = dict(name="2412.dwell.json", digest=digest, bytes=len(data))
        assert not evidence(tmp_path, row)["verified"]


def test_session_scope_uses_entire_installation_before_filtered_counts(history):
    db, reader = history
    row = {"class": "advertisement", "addr": "A"}
    for i in range(1, 43):
        insert(db, i, BLE, row, event=NOW + i)
    db.execute("INSERT INTO association VALUES('phone','run','home','reviewed')")
    db.execute("INSERT INTO segment VALUES('phone','run',?,?, 'car')", (NOW + 1, NOW + 5))
    db.commit()
    small = {"session": "run", "page": "1", "source": BLE}
    whole = reader.explore(small)
    assert whole == reader.explore(dict(small, installation="phone"))
    assert whole["total"] == 42 and len(whole["rows"]) == 2
    assert all(r["site"] == "car" for r in whole["rows"])
    assert sum(n for _, n in whole["timeline"]) == 42
    subset = reader.explore({"session": "run", "site": "home"})
    assert subset["total"] == 38 and subset["broadcast_counts"]["measurements"] == 38
    assert sum(n for _, n in subset["timeline"]) == 38
    # A second pending header creates a collision even with zero readings on this page.
    db.execute("INSERT INTO survey VALUES('other','run','field',0,0,'','','{}')")
    db.commit()
    collision = reader.explore(small)
    assert collision["ambiguous_session"] and not collision["resolved_installation"]
    assert not collision["broadcast_counts"] and not collision["capture"]
    assert reader.explore(dict(small, installation="phone")) == whole
    assert reader.explore(dict(small, installation="other"))["total"] == 0


def test_mirrored_ble_callbacks_do_not_relabel_legacy_rows(history):
    db, reader = history
    prior = recorder_report()
    insert(db, 1, "Receiver journal", prior, event=NOW)
    db.commit()
    old = reader.explore({"session": "run"})
    assert "may include overlapping" in str(old["coverage_lines"])
    assert "ble_overlap_callbacks" not in old["capture"]
    fresh = recorder_report()
    fresh["receipt_id"] = "capture_summary-other"
    fresh["capture"].update(
        session="other",
        ble_overlap_version=1,
        ble_overlap_callbacks=2,
        ble_overlap_max_skew_ns=350000,
        duplicates=0,
    )
    insert(db, 2, "Receiver journal", fresh, session="other", event=NOW)
    db.commit()
    current = reader.explore({"session": "other"})
    assert current["capture"]["ble_overlap_callbacks"] == 2
    assert "2 probable overlaps counted once" in str(current["coverage_lines"])
    assert reader.explore({"session": "run"}) == old


@pytest.mark.parametrize(
    "change",
    [
        {"ble_overlap_max_skew_ns": 5000001},
        {"ble_overlap_callbacks": 3},
        {"ble_overlap_version": True},
        {"ble_overlap_callbacks": 0},
        {"ble_overlap_max_skew_ns": False},
        {"duplicates": 1},
    ],
)
def test_reject_impossible_overlap_receipts(history, change):
    db, reader = history
    entry = recorder_report()
    entry["capture"].update(
        ble_overlap_version=1, ble_overlap_callbacks=2, ble_overlap_max_skew_ns=230000, duplicates=0
    )
    entry["capture"].update(change)
    insert(db, 1, "Receiver journal", entry, event=NOW)
    db.commit()
    assert "Unverified" in reader.explore({"session": "run"})["capture"]["status"]


def test_trace_limit_preserves_unplotted_sample_count():
    from meshdeck.pocket_evidence import measure
    from meshdeck.pocket_history import phase_lines

    item = measure("B", ("target", "Beacon"), [(0, -32), (190000, -78)], 0, 190001, {})
    phase = dict(
        at=0, end_ms=190001, series=[item], receiver_moved=False, references_incomplete=False
    )
    lines = list(phase_lines(phase, True))
    assert sum(line.startswith("  +") for line in lines) == 180
    assert any("n=2 · raw median -55" in line for line in lines)
    assert "179s" in lines[-1] and "missing" in lines[-1]
    assert any("first 180 seconds" in line for line in lines)


def gps_header(db, enabled=1, start=1000, end=61000, inst="phone", session="run", **config):
    private = {"gps": enabled, "id": session, "detail": "private owner note", **config}
    header = {"id": session, "started": start, "ended": end, "body": json.dumps(private)}
    db.execute(
        "INSERT INTO survey VALUES(?,?,'receiver_run',?,?,'','',?)",
        (inst, session, start, end, json.dumps(header)),
    )


def test_empty_receiver_request_distinct_from_disabled_and_sync_in_progress(history):
    db, reader = history
    gps_header(db)
    gps_header(db, 0, session="off")
    gps_header(db, end=0, session="open")
    gps_header(db, end=995, session="clock")
    db.commit()
    surveys = reader.surveys({})
    labels = {row["session"]: row["gps_summary"] for row in surveys["rows"]}
    assert labels == {
        "run": "GPS requested · 0 fixes in history",
        "off": "GPS off for this survey",
        "open": "GPS requested · no survey end in history",
        "clock": "GPS requested · survey times inconsistent",
    }
    result = reader.explore({"session": "run"})
    assert result["total"] == 0
    assert result["receiver_lines"][0] == labels["run"]
    assert "60.0 s elapsed" in result["receiver_lines"][1]
    assert "Check sync" in result["receiver_lines"][2]
    assert "private owner note" not in json.dumps([surveys, result])


def test_receiver_history_scope_and_fix_rows_only(history):
    db, reader = history
    gps_header(db)
    gps_header(db, inst="other")
    fix = {"class": "fix", "accuracy_m": 99, "mock": True}
    insert(db, 1, "Handset location provider", fix, event=1000, recorded=2000)
    insert(db, 2, "Handset location provider", fix, event=60500, recorded=62000)
    insert(db, 3, "Handset location provider", fix, inst="other", event=5000)
    insert(db, 4, USB, radio(observer_gps=fix))
    insert(db, 5, LORA, dict(radio(), fix=fix))
    db.commit()
    assert not reader.explore({"session": "run"})["receiver_lines"]
    selected = {"session": "run", "installation": "phone"}
    lines = reader.explore(selected)["receiver_lines"]
    assert lines[0] == "GPS requested · 2 fixes in history"
    assert "0.0 s after start" in lines[2] and "0.5 s before end" in lines[2]
    assert "before map quality checks" in lines[3]
    other = reader.explore({**selected, "installation": "other"})
    assert other["receiver_lines"][0] == "GPS requested · 1 fix in history"
    for key, val in (("start", "1970-01-01"), ("site", "home"), ("address", "!a"), ("source", BLE)):
        assert not reader.explore({**selected, key: val})["receiver_lines"]


@pytest.mark.parametrize(("enabled", "at"), [(0, 1000), (1, 999), (1, 61000)])
def test_conflicting_settings_or_fix_outside_receiver_survey(history, enabled, at):
    db, reader = history
    gps_header(db, enabled)
    insert(db, 1, "Handset location provider", {"class": "fix"}, event=at)
    db.commit()
    lines = reader.explore({"session": "run"})["receiver_lines"]
    assert len(lines) == 1 and "conflicting fix records" in lines[0]


@pytest.mark.parametrize("invalid", [None, True, 2, "0", "1", 0.0])
def test_missing_and_unverified_receiver_config(history, invalid):
    db, reader = history
    gps_header(db, invalid)
    gps_header(db, session="other", id="run")
    db.execute("INSERT INTO survey VALUES('phone','z','receiver_run',1,2,'','','truncated')")
    db.commit()
    assert {s["gps_summary"] for s in reader.surveys({})["rows"]} == {"GPS request unavailable"}
    db.execute("ALTER TABLE survey DROP COLUMN body")
    db.commit()
    assert reader.explore({"session": "run"})["receiver_lines"] == ["GPS request unavailable"]


def test_selected_clock_bounds_are_distinct_from_observation_gaps(history):
    db, reader = history
    for ident, t, saved in ((1, 59999, 75000), (2, 60001, 76000)):
        insert(db, ident, BLE, {"class": "advertisement"}, event=t, recorded=saved)
    db.execute("UPDATE reading SET event=event+20000")
    db.commit()
    for clock, bounds in (
        ("recording", (75000, 76000)),
        ("journal", (59999, 60001)),
        ("event", (79999, 80001)),
    ):
        (row,) = reader.explore({"clock": clock, "session": "run"})["counts"]
        assert (row["clock_first"], row["clock_last"]) == bounds
        assert (row["first"], row["last"]) == (59999, 60001)
        assert (row["minutes"], row["max_gap_ms"]) == (2, 2)
    insert(db, 3, BLE, {"class": "advertisement"}, event=99999, inst="other")
    db.commit()
    assert "minutes" not in reader.explore({"session": "run"})["counts"][0]


def test_receiver_and_clock_terminal(history, monkeypatch, capsys):
    import sys

    from meshdeck.pocket_history import main

    db, reader = history
    gps_header(db)
    gps_header(db, inst="other", enabled=0)
    gps_header(db, session="bad\033[2J")
    insert(db, 1, BLE, {"class": "advertisement"}, event=3000, recorded=72000, session="ble")
    db.commit()
    base = ["pocket-history", "--folder", str(reader.folder)]
    monkeypatch.setattr(sys, "argv", base + ["--surveys", "--installation", "phone"])
    main()
    text = capsys.readouterr().out
    assert "Station sync" in text and "GPS requested · 0 fixes in history" in text
    assert "--installation phone --session run" in text
    assert "other" not in text and "bad" not in text and "private owner" not in text
    monkeypatch.setattr(sys, "argv", base + ["--session", "run", "--installation", "phone"])
    main()
    assert "Check sync" in capsys.readouterr().out
    monkeypatch.setattr(sys, "argv", base + ["--session", "ble", "--clock", "recording"])
    main()
    assert "Original journal" in capsys.readouterr().out
    monkeypatch.setattr(sys, "argv", base + ["--session", "ble", "--clock", "event"])
    main()
    assert "Original journal" not in capsys.readouterr().out
    monkeypatch.setattr(sys, "argv", base + ["--surveys", "--clock", "event"])
    with pytest.raises(SystemExit):
        main()


def simultaneous_timers(history, *, ble=None, high=None, frequencies=(2412, 5180)):
    """Separate source sessions, one native capture with a quiet second channel."""
    import hashlib

    db, reader = history
    start = NOW - 100000
    native = reader.folder / "native"
    native.mkdir()
    db.execute("CREATE TABLE native_file(installation,capture,name,digest,bytes)")
    for mhz, offset in zip(frequencies, (1, 40000), strict=False):
        timer = dict(
            frequency_mhz=mhz,
            requested_seconds=30,
            listening_ms=30000,
            state="complete",
            started_ms=start + offset,
        )
        if mhz == 5180:
            timer.update(high or {})
        payload = json.dumps(timer).encode()
        digest = hashlib.sha256(payload).hexdigest()
        dest = native / digest
        dest.write_bytes(payload)
        db.execute(
            "INSERT INTO native_file VALUES('phone','bench',?,?,?)",
            (f"{mhz}.dwell.json", digest, len(payload)),
        )
    insert(db, 1, "Native Wi-Fi", {"class": "beacon"}, session="wifi", event=start + 2300)
    db.execute("INSERT INTO capture_reading VALUES(1,'bench')")
    # Admission time falls outside each hold. Only journal time is eligible.
    offsets = [9999, 10000, 10001, 19999, 30000, 40000, 60000, 70000]
    for i, offset in enumerate(offsets, 2):
        insert(db, i, BLE, {"class": "advertisement"}, event=start + offset, recorded=NOW + 2000)
    insert(db, 10, BLE, {"class": "advertisement"}, session="unrelated", event=start + 40000)
    receipt = recorder_report()
    receipt["capture"].update(
        intervals=[[start, NOW, 100000]],
        active_ms=100000,
        inserted=8,
        accepted=8,
        callbacks=8,
        duplicates=0,
        filtered_callbacks=0,
        ble_scan_gaps=0,
        ble_overlap_version=1,
        ble_overlap_callbacks=0,
        ble_overlap_max_skew_ns=0,
    )
    receipt["capture"].update(ble or {})
    insert(db, 11, "Receiver journal", receipt, event=NOW)
    db.commit()
    return dest


@pytest.mark.parametrize(
    "frequencies,band,total,hits,seconds,typical",
    [
        ((2412,), "2.4 GHz", 3, "1/2", "2/20", 3),
        ((2412, 2437), "2.4 GHz", 5, "3/5", "4/50", 1),
        ((5180, 5240), "5 GHz", 5, "3/5", "4/50", 1),
    ],
)
def test_single_band_ble_summary_keeps_quiet_holds_and_scope(
    history, monkeypatch, capsys, frequencies, band, total, hits, seconds, typical
):
    from meshdeck.pocket_history import main

    _, reader = history
    simultaneous_timers(history, frequencies=frequencies)
    p = {"session": "run"}
    lines = reader.explore(p)["ble_wifi_lines"]
    assert len(lines) == 5
    assert f"{band} · {total} ads · {hits} bins" in lines[3]
    assert f"{seconds} seconds" in lines[3] and f"median {typical}" in lines[3]
    assert f"One band in {len(frequencies)} verified" in lines[4]
    assert "no cross-band comparison" in lines[4] and "Wi-Fi recovery" in lines[4]
    assert reader.explore(dict(p, address="A"))["ble_wifi_lines"] == []
    monkeypatch.setattr(
        "sys.argv", ["pocket-history", "--folder", str(reader.folder), "--session", "run"]
    )
    main()
    text = capsys.readouterr().out
    assert all(line in text for line in lines)


def test_ble_during_wifi_uses_full_measured_bins_and_never_fills_gaps(history, monkeypatch, capsys):
    from meshdeck.pocket_history import main

    db, reader = history
    dest = simultaneous_timers(history)
    p = {"session": "run"}
    result = reader.explore(p)
    lines = result["ble_wifi_lines"]
    assert result["total"] == 9
    assert "2.4 GHz · 3 ads · 1/2 bins" in lines[3]
    assert "2/20 seconds" in lines[3] and "median 3" in lines[3]
    assert "5 GHz · 2 ads · 2/3 bins" in lines[4]
    assert "2/30 seconds" in lines[4] and "median 1" in lines[4]
    assert "private diagnostic" not in str(lines)
    assert "cannot establish interference" in lines[-1]
    for col in ("event", "recording", "journal"):
        assert reader.explore(dict(p, clock=col, page="1", source=BLE))["ble_wifi_lines"] == lines
    for filt in (
        {"address": "A"},
        {"site": "home"},
        {"start": "1970-01-01"},
        {"source": "Receiver journal"},
    ):
        assert not reader.explore(dict(p, **filt))["ble_wifi_lines"]
    monkeypatch.setattr(
        "sys.argv", ["pocket-history", "--folder", str(reader.folder), "--session", "run"]
    )
    main()
    out = capsys.readouterr().out
    assert all(line in out for line in lines)
    insert(db, 12, BLE, {"class": "advertisement"}, inst="other", event=NOW - 60000)
    db.commit()
    assert not reader.explore(p)["ble_wifi_lines"]
    assert reader.explore(dict(p, installation="phone"))["ble_wifi_lines"] == lines
    dest.write_bytes(b"x" * dest.stat().st_size)
    broken = reader.explore(dict(p, installation="phone"))["ble_wifi_lines"]
    assert len(broken) == 1 and "unavailable" in broken[0]


@pytest.mark.parametrize(
    "change",
    [
        {"ble_overlap_version": 0},
        {"ble_scan_gaps": 1},
        {"inserted": 7, "accepted": 7},
        {"accepted": 9},
        {"omitted_intervals": 1},
        {"interrupted": True},
        {"failed": 1},
        {"rejected": 1},
        {"intervals": [[NOW - 110000, NOW, 100000]]},
        {"intervals": [[NOW - 150000, NOW - 100000, 50000], [NOW - 50000, NOW, 50000]]},
    ],
)
def test_exclude_interrupted_incomplete_or_unaccounted_listeners(history, change):
    _, reader = history
    simultaneous_timers(history, ble=change)
    assert reader.explore({"session": "run"})["ble_wifi_lines"] == []


@pytest.mark.parametrize(
    "change",
    [
        {"listening_ms": 29000},
        {"state": "cancelled"},
        {"started_ms": NOW - 1000},
        {"requested_seconds": 5, "listening_ms": 5000},
    ],
)
def test_partial_channel_does_not_create_band_comparison(history, change):
    _, reader = history
    simultaneous_timers(history, high=change)
    assert reader.explore({"session": "run"})["ble_wifi_lines"] == []


def test_band_comparison_rejects_conflicting_timers_and_unrelated_handset(history):
    db, reader = history
    simultaneous_timers(history, high={"started_ms": NOW - 80000})
    lines = reader.explore({"session": "run"})["ble_wifi_lines"]
    assert len(lines) == 1 and "inconsistent" in lines[0]
    db.execute("UPDATE reading SET installation='elsewhere' WHERE id=1")
    db.commit()
    assert not reader.explore({"session": "run"})["ble_wifi_lines"]


def test_no_ble_measurement_is_not_a_zero_median(history):
    db, reader = history
    simultaneous_timers(history)
    db.execute("UPDATE reading SET journal=? WHERE source=? AND session='run'", (NOW - 60000, BLE))
    db.commit()
    lines = reader.explore({"session": "run"})["ble_wifi_lines"]
    assert "0/2 bins with readings" in lines[3] and "median unavailable" in lines[3]
    assert "1/3 bins with readings" in lines[4] and "median 8" in lines[4]


@pytest.mark.parametrize(
    "selection", [BLE, "Bluetooth Classic", "Android Wi-Fi", "BLE + Android Wi-Fi"]
)
def test_survey_picker_distinguishes_requested_field_sources(
    history, selection, monkeypatch, capsys
):
    from meshdeck.pocket_history import main

    db, reader = history
    header = dict(id="run", started=NOW - 1000, ended=NOW, sources=selection, note="private")
    db.execute(
        "INSERT INTO survey VALUES('phone','run','field_run',?,?,?,?,?)",
        (header["started"], NOW, "", "", json.dumps(header)),
    )
    db.commit()
    result = reader.surveys({})
    assert result["rows"][0]["field_source"] == selection
    assert "private" not in str(result) and "body" not in result["rows"][0]
    monkeypatch.setattr("sys.argv", ["pocket-history", "--folder", str(reader.folder), "--surveys"])
    main()
    assert "Field survey · " + selection in capsys.readouterr().out
    # A requested source gives no evidence of reception.
    assert reader.explore({"session": "run"})["total"] == 0
    for change in (
        dict(id="wrong"),
        dict(started=NOW),
        dict(ended=NOW + 1),
        dict(sources="private"),
    ):
        db.execute("UPDATE survey SET body=?", (json.dumps(dict(header, **change)),))
        db.commit()
        rows = reader.surveys({})["rows"]
        assert "field_source" not in rows[0] and "private" not in str(rows)
    db.execute("ALTER TABLE survey DROP COLUMN body")
    db.commit()
    assert "field_source" not in reader.surveys({})["rows"][0]
