"""Three fabricated one-minute stops on two independent receivers."""

import json
import sqlite3
import zlib
from contextlib import closing
from types import SimpleNamespace

import pytest

from meshdeck import pocket_stations as st
from meshdeck.pocket_history import PocketHistory

MARKS = ["2026-01-03T10:00:00", "2026-01-03T10:02:00", "2026-01-03T10:04:00"]
WALK = dict(a="alpha", b="beta", first=MARKS[0], away=MARKS[1], back=MARKS[2])
MAC = "02:00:00:00:00:01"


def populate(base, name, levels, offset=0, identity=None):
    folder = base / "receivers" / name
    folder.mkdir(parents=True)
    with closing(sqlite3.connect(folder / "history.sqlite3")) as db:
        db.executescript("""
        PRAGMA user_version=1;
        CREATE TABLE collector_slice(started,ended,received,rows,issues,sequence,series);
        CREATE TABLE reading(id PRIMARY KEY,installation,cursor,session,source,category,address,
            journal,rssi,block,offset);
        CREATE TABLE block(id PRIMARY KEY,data);
        CREATE TABLE survey(installation,session,kind,started,ended);
        """)
        inst = identity or name
        t = st.mark(MARKS[0]) + offset
        db.execute(
            "INSERT INTO survey VALUES(?,?,?,?,?)", (inst, "run", "field_run", t, t + 300000)
        )
        rows = []
        for i, rssi in enumerate(levels):
            for n in range(4):
                at = t + 120000 * i + 10000 * n
                for addr, level, shift, kind in (
                    (MAC, rssi, 0, "advertisement"),
                    ("02:00:00:00:00:02", -70, 0, "advertisement"),
                    (MAC, -12, 3000, "advertisement"),
                    (MAC, -8, 0, "platform_cache"),
                ):
                    seq = len(rows) + 1
                    v = dict(
                        at=at,
                        addr=addr,
                        session="run",
                        src=st.BLE,
                        rssi=level,
                        wall_change_ms=shift,
                    )
                    v["class"] = kind
                    db.execute(
                        "INSERT INTO reading VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                        (seq, inst, seq, "run", st.BLE, kind, addr, at, level, 1, len(rows)),
                    )
                    rows.append(
                        json.dumps(
                            dict(record_id=f"{inst}/{seq}", measurement=dict(retained_original=v))
                        ).encode()
                    )
        db.execute("INSERT INTO block VALUES(1,?)", (zlib.compress(b"\n".join(rows)),))
        db.execute(
            "INSERT INTO collector_slice VALUES(?,?,?,?,0,3,'group')",
            (t, t + 300000, t + 301000, len(rows)),
        )
        db.commit()


@pytest.fixture
def root(tmp_path):
    populate(tmp_path, "alpha", [-40, -80, -42])
    populate(tmp_path, "beta", [-81, -41, -80], -1200)
    return PocketHistory(tmp_path)


def test_only_shared_bins_clock_shift_and_missed_archives(root):
    report = st.compare(root, {**WALK, "b_minus_a_ms": "-1200"})
    x, y = report["rows"]
    assert x["address"] == MAC and x["changes"] == [80, 77] and y["changes"] == [0, 0]
    assert [r["paired"] for r in x["phases"]] == [4, 4, 4]
    assert report["coverage"][1][1]["excluded"] == 4
    assert x["phases"][0]["a"] == {"samples": 4, "median": -40, "mad": 0}
    assert st.compare(root, WALK)["rows"][0]["phases"][0]["paired"] == 3
    assert st.inventory(root)["stations"][0]["missing"] == 2
    assert st.compare(root, {**WALK, "source": st.WIFI})["rows"] == []
    assert st.compare(root, {**WALK, "back": "2026-01-03T10:09"})["rows"][0]["changes"] is None


def test_same_phone_ambiguous_clocks_and_unapproved_paths(root):
    populate(root.folder, "gamma", [-60, -70, -60], identity="alpha")
    for change in [
        {"b": "alpha"},
        {"b": "gamma"},
        {"b": "../beta"},
        {"first": "2026-11-01T01:30"},
        {"back": MARKS[1]},
        {"b_minus_a_ms": "45000"},
    ]:
        with pytest.raises(ValueError):
            st.compare(root, {**WALK, **change})
    with pytest.raises(ValueError):
        st.mark("2026-03-08T02:30")
    (root.folder / "receivers" / "fake").symlink_to(root.folder / "receivers" / "alpha")
    assert "fake" not in st.catalog(root)


def test_web_terminal_boundaries(root, monkeypatch, capsys):
    from fastapi.testclient import TestClient

    from meshdeck import pocket_history
    from meshdeck.web import create_app

    auth = SimpleNamespace(allowed=lambda req: False)
    app = create_app(
        SimpleNamespace(close=lambda: None), auth, pocket_dir=root.folder, maps_dir=root.folder
    )
    with TestClient(app) as c:
        url = "/api/pocket/walk"
        assert c.get(url, params=WALK).status_code == 403
        auth.allowed = lambda req: True
        assert c.post(url).status_code == 405
        assert c.get("/api/pocket/stations").json()["stations"][1]["name"] == "beta"
        assert c.get("/api/pocket/home-roster?collector=alpha").status_code == 400
        assert c.get("/api/pocket/options?collector=../alpha").status_code == 400
        assert c.get(url).status_code == 400
        response = c.get(url, params=WALK)
        assert "no-store" in response.headers["cache-control"]
        assert response.json()["rows"][0]["address"] == MAC
    monkeypatch.setattr(
        "sys.argv", ["history", "--folder", str(root.folder), "--walk", "alpha", "beta", *MARKS]
    )
    pocket_history.main()
    assert "A/B counts" in capsys.readouterr().out
