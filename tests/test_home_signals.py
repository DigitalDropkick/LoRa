"""Synthetic source and enrollment evidence for the read-only Home signals tab."""

import json
import sqlite3
from contextlib import closing
from datetime import date

import pytest

from meshdeck import home_signals
from meshdeck.pocket_history import PocketHistory, midnight


def make_fixture(folder, split_walk=False):
    db = sqlite3.connect(folder / "history.sqlite3")
    db.executescript("""
        PRAGMA user_version=1;
        CREATE TABLE home_signal_day(installation,day,protocol,address,source,samples,
                                     first_ms,last_ms,evidence_id);
        CREATE TABLE home_signal_checkpoint(installation,high_id,assignment_digest);
        CREATE TABLE reading(id INTEGER PRIMARY KEY,installation,session,source,category,address,
                             recorded,journal,rssi,receiver);
        CREATE TABLE association(installation,session,site);
        CREATE TABLE capture_reading(ident,capture);
        CREATE TABLE segment(installation,session,lo,hi,site);
        CREATE TABLE context(installation,kind,body,ident);
        CREATE TABLE registry_status(installation,protocol,address,status);
        CREATE TABLE expected(installation,site,protocol,address);
        CREATE TABLE refresh(last_success);
        INSERT INTO home_signal_checkpoint VALUES('test',100,'synthetic');
        INSERT INTO association VALUES('test','s','home'),('test','outside','car');
        INSERT INTO registry_status VALUES('test','ble','A','verified equipment association'),
            ('test','ble','B','disputed equipment assignment'),
            ('test','wifi','A','operator familiarity');
        INSERT INTO expected VALUES('test','home','ble','A'),('test','home','network_client','A');
    """)
    case = [
        ("asset", {"id": "x", "name": "Bench sensor"}),
        ("asset", {"id": "y", "name": "Quiet asset"}),
        ("asset_identity", {"protocol": "ble", "addr": "A", "asset_id": "x"}),
        ("asset_identity", {"protocol": "ble", "addr": "B", "asset_id": "x"}),
        ("familiar_identity", {"protocol": "ble", "addr": "A", "relationship": "My device"}),
        ("familiar_identity", {"protocol": "ble", "addr": "B", "relationship": "My device"}),
    ]
    db.executemany(
        "INSERT INTO context(installation,kind,body) VALUES('test',?,?)",
        [(k, json.dumps(v)) for k, v in case],
    )
    base = midnight(date(2026, 12, 9))
    for i, (day, proto, addr, src, samples) in enumerate(
        [
            ("2026-11-01", "wifi", "A", "Android Wi-Fi", 1),
            ("2026-12-09", "wifi", "A", "Android Wi-Fi", 4),
            ("2026-12-09", "wifi", "A", "Native Wi-Fi", 3),
            ("2026-12-09", "ble", "A", "Bluetooth LE", 3),
            ("2026-12-09", "ble", "B", "Bluetooth LE", 1),
        ],
        1,
    ):
        db.execute(
            "INSERT INTO home_signal_day VALUES('test',?,?,?,?,?,?,?,?)",
            (day, proto, addr, src, samples, base, base + 5000, i),
        )
    for i, (offset, category, sig, sid) in enumerate(
        [
            (0, "advertisement", -50, "s"),
            (500, "advertisement", -60, "s"),
            (20_000, "advertisement", -80, "s"),
            (30_000, "advertisement", 127, "s"),
            (1_000_000, "advertisement", -60, "s"),
            (400, "cached", -35, "s"),
            (600, "advertisement", -25, "outside"),
        ],
        1,
    ):
        db.execute(
            "INSERT INTO reading VALUES(?, 'test',?, 'Bluetooth LE',?, 'A',?,?,?, 'one')",
            (i, sid, category, base + offset, base + offset, sig),
        )
    walk_segments = ["controlled", "return"] if split_walk else ["controlled"]
    for sid in walk_segments:
        db.execute("INSERT INTO association VALUES('test',?,'home')", (sid,))
        if split_walk:
            key = f"coverage-owner/synthetic-walk/{sid}"
            body = json.dumps({"name": key, "row": json.dumps({"source": "Bluetooth LE"})})
            db.execute("INSERT INTO context VALUES('test','receipt',?,?)", (body, key))
    for index in range(30):
        level = -53 if index < 10 or index >= 20 else -78
        sid = walk_segments[-1] if index >= 20 else "controlled"
        t = base + 120000 + index * 1000 + (30000 if split_walk and index >= 20 else 0)
        db.execute(
            "INSERT INTO reading VALUES(?, 'test',?,'Bluetooth LE','advertisement',"
            "'A',?,?,?, 'one')",
            (30 + index, sid, t, t, level),
        )
    db.commit()
    db.close()
    return PocketHistory(folder)


def test_returns_previous_window_and_explicit_membership(tmp_path):
    history = make_fixture(tmp_path)
    with history.open() as db:
        report = home_signals.report(db, {"end": "2026-12-10"})
    assert report["selected"] == "2026-12-09"
    assert report["series"]["wifi"][-2] == {"first": 0, "returning": 1, "rows": 7}
    assert report["series"]["wifi"][-1] is None
    assert report["counts"] == dict(
        all=3, first=2, returning=1, expected=1, verified=1, mine=1, review=1
    )
    records = {(r["protocol"], r["address"]): r for r in report["rows"]}
    assert records["ble", "A"]["name"] == "Bench sensor"
    assert records["ble", "B"]["status"] == "disputed equipment assignment"
    assert not records["ble", "B"]["name"] and not records["ble", "B"]["mine"]
    assert not records["wifi", "A"]["expected"]
    with history.open() as db:
        roster = home_signals.roster(db)
    assert roster["expected"] == 2
    assert any(r["name"] == "Quiet asset" and not r["interfaces"] for r in roster["rows"])
    with history.open() as db:
        assert home_signals.report(db, {"end": "2026-12-10", "group": "mine"})["rows"] == [
            records["ble", "A"]
        ]
    with history.open() as db, pytest.raises(ValueError):
        home_signals.report(db, {"days": "300"})
    with history.open() as db:
        assert not home_signals.report(db, {"end": "2026-12-10", "day": "2026-12-10"})["rows"]


def test_controlled_trace_separates_receiver_session_and_site(tmp_path):
    history = make_fixture(tmp_path)
    base = midnight(date(2026, 12, 9))
    with history.open() as db:
        trace = home_signals.trace(db, {"id": "1"})
    assert trace["bins"] == [[base, -55, 2], [base + 20000, -80, 1]]
    assert trace["previous"] is None and trace["next"] == base + 900000
    with history.open() as db:
        later = home_signals.trace(db, {"id": "1", "at": str(trace["next"])})
    assert later["bins"] == [[base + 1000000, -60, 1]] and later["next"] is None
    with history.open() as db:
        surveys = home_signals.recordings(db, {"id": "4"})
    assert {r["session"] for r in surveys["rows"]} == {"s", "controlled"}
    for ident in ("6", "7"):
        with history.open() as db, pytest.raises(KeyError):
            home_signals.trace(db, {"id": ident})
    with closing(sqlite3.connect(tmp_path / "history.sqlite3")) as db:
        assert db.execute("SELECT count(*) FROM reading").fetchone()[0] == 37


def test_cycle_trace_uses_explicit_ownership_and_keeps_measurement_gaps(tmp_path):
    history = make_fixture(tmp_path)
    base = midnight(date(2026, 12, 9))
    with closing(sqlite3.connect(tmp_path / "history.sqlite3")) as db:

        def link(run, sid, source="Bluetooth LE", installation="test"):
            key = f"coverage-owner/{run}/{sid}"
            body = json.dumps({"name": key, "row": json.dumps({"source": source})})
            db.execute("INSERT INTO context VALUES(?,'receipt',?,?)", (installation, body, key))

        for sid in ("s", "next", "ambiguous", "outside"):
            link("one-cycle", sid)
        link("other-cycle", "ambiguous")
        link("other-cycle", "independent")
        link("one-cycle", "wrong-source", "Bluetooth Classic")
        link("one-cycle", "other-phone", installation="other")
        for i, (sid, receiver, level) in enumerate(
            [
                ("next", "one", -51),
                ("next", "two", -13),
                ("unlinked", "one", -10),
                ("ambiguous", "one", -11),
                ("independent", "one", -12),
                ("wrong-source", "one", -14),
                ("other-phone", "one", -15),
            ],
            100,
        ):
            if sid != "next" or receiver == "one":
                db.execute("INSERT INTO association VALUES('test',?,'home')", (sid,))
            t = base + 60000 + i
            db.execute(
                "INSERT INTO reading VALUES(?,'test',?,'Bluetooth LE','advertisement','A',?,?,?,?)",
                (i, sid, t, t, level, receiver),
            )
        db.commit()
    with history.open() as db:
        trace = home_signals.trace(db, {"id": 1, "scope": "cycle"})
    assert trace["bins"] == [[base, -55, 2], [base + 20000, -80, 1], [base + 60000, -51, 1]]
    assert {s["session"] for s in trace["segments"]} == {"s", "next"}
    with history.open() as db:
        assert home_signals.trace(db, {"id": 1})["bins"] == trace["bins"][:2]
    with history.open() as db, pytest.raises(ValueError):
        home_signals.trace(db, {"id": 103, "scope": "cycle"})


def test_home_classification_does_not_override_a_conflict_and_undo_is_applied(tmp_path):
    reader = make_fixture(tmp_path)

    def receipt(db, seq, change):
        key = "inventory-location/v1/" + seq
        ops = [
            {"kind": "classification", "key": "home\nble|A", "after": change},
            {"kind": "classification", "key": "home\nble|B", "after": "Verified owned"},
        ]
        doc = json.dumps({"name": key, "row": json.dumps({"changes": ops})})
        db.execute("INSERT INTO context VALUES('test','receipt',?,?)", (doc, key))

    with closing(sqlite3.connect(tmp_path / "history.sqlite3")) as db:
        db.execute("DELETE FROM context WHERE kind='familiar_identity'")
        receipt(db, "01", "Verified owned")
        db.commit()
    with reader.open() as db:
        qualified = home_signals.report(db, {"end": "2026-12-09", "group": "mine"})
    assert [x["address"] for x in qualified["rows"]] == ["A"]
    with closing(sqlite3.connect(tmp_path / "history.sqlite3")) as db:
        receipt(db, "02", "")
        db.commit()
    with reader.open() as db:
        assert (
            home_signals.report(db, {"end": "2026-12-09", "group": "mine"})["counts"]["mine"] == 0
        )
