import json
import sqlite3
import time
from contextlib import closing

import pytest

from meshdeck.lab import compare, sector
from meshdeck.live_ui import LabScreen, LiveApp
from meshdeck.observations import SCHEMA
from meshdeck.station_questions import context
from meshdeck.workspace import preferences

IDS = {"rook": "!00000001", "solar": "!00000002"}
NODE = "!00000003"
B = int(time.time()) - 30
A = B - 3600


@pytest.fixture
def path(tmp_path):
    p = tmp_path / "history.sqlite3"
    with closing(sqlite3.connect(p)) as db, db:
        db.executescript(SCHEMA)

        def add(rx, t, n, snr, kind="packet", mqtt=False):
            db.execute(
                "insert into network_observations values (?,?,?,?,?,?,?,?,?)",
                (
                    "radio:" + IDS[rx],
                    str(db.total_changes),
                    n,
                    kind,
                    t,
                    t,
                    None,
                    json.dumps(
                        dict(
                            snr=snr,
                            rssi=snr - 100,
                            position={"latitude": 39.12345, "longitude": -84.22},
                        )
                        if kind == "position"
                        else dict(snr=snr, rssi=snr - 100)
                    ),
                    json.dumps(
                        dict(
                            packet_id=t,
                            transport=5 if mqtt else 1,
                            hop_start=3,
                            hop_limit=3,
                            channel=0,
                        )
                    ),
                ),
            )

        for t, snr in [(A - 60, 1), (A, 4), (B, 20)]:
            add("rook", t, NODE, 0)
            add("solar", t, NODE, snr)
        add("rook", A + 1, "!00000004", 5, mqtt=True)
        add("rook", A + 2, "!00000005", 5, kind="position")
    return p


def test_matched_windows(path):
    d = compare(path, IDS, A, B, 1)
    out = context(d)["comparison"]
    assert out["before"]["direct"]["snr"] == 1
    assert out["after"]["direct"]["snr"] == 4
    assert out["after"]["mqtt"] == 1
    assert out["after"]["rf"] == 3
    assert out["solar_minus_rook_direct_change"]["snr"] == 3
    assert out["senders"] == {"both": 1, "B only": 1}
    assert "!" not in json.dumps(out)
    assert "39.12345" not in json.dumps(d)
    assert "39.12345" in json.dumps(compare(path, IDS, A, B, 1, True))
    assert not out["overlap"]
    assert compare(path, IDS, A, B, 2)["analytics"]["overlap"]
    assert sector([0, 0], [1, 0]) == ("N", "10+ km")
    for args in [(B, A, 1), (A, B, 721), (A, B + 600, 1)]:
        with pytest.raises(ValueError):
            compare(path, IDS, *args)


def test_journal(tmp_path):
    k = "hardware:1234567890123"
    v = {"at": A, "note": "Raised antenna"}
    preferences(tmp_path, (k, v))
    assert preferences(tmp_path)[k] == v
    with pytest.raises(ValueError):
        preferences(tmp_path, (k, dict(v, note="")))


async def test_live_lab(path):
    app = LiveApp(path, IDS)
    async with app.run_test() as pilot:
        await pilot.press("a")
        await pilot.pause()
        assert isinstance(app.screen, LabScreen)
        assert app.screen.report["analytics"]["after"]["rf"] == 7
        await pilot.press("escape")
        assert app.screen is app.viewer
