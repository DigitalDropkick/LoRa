import sqlite3
import time
from collections import Counter
from contextlib import closing

import pytest

from meshdeck import relay_plan as rp
from meshdeck.live_ui import LiveApp, PlanScreen
from meshdeck.observations import SCHEMA
from meshdeck.workspace import preferences

ROOK, SOLAR, RELAY, SENDER = [f"!{i:08x}" for i in range(1, 5)]
IDS = dict(rook=ROOK, solar=SOLAR)


def test_no_splicing_or_bypass():
    routes = Counter(
        {
            ("trace return", (SENDER, RELAY, SOLAR)): 2,
            ("mqtt", (SENDER, ROOK)): 1,
            ("direct", (RELAY, ROOK)): 1,
        }
    )
    data = rp.scenario(routes, {ROOK, SOLAR}, [SOLAR], True)
    assert data["critical"] == {RELAY: 1}
    assert data["states"] == {"no path": 1, "retained": 1}
    assert rp.scenario(routes, {ROOK, SOLAR}, [RELAY])["states"] == {"removed": 1, "MQTT only": 1}
    routes["direct", (SENDER, ROOK)] += 1
    s = rp.scenario(routes, {ROOK, SOLAR}, [SOLAR], True)
    assert not s["critical"]
    assert s["states"]["alternate"] == 1
    assert rp.scenario(routes, {ROOK, SOLAR}, [ROOK, SOLAR])["states"]["no path"] == 2


def test_priorities_and_workflow(tmp_path):
    now = time.time()
    points = [
        dict(lat=i, lon=0, at=now, type=k)
        for i, k in enumerate(["sample", "down", "roundtrip", "timeout"])
    ]
    tasks = rp.priorities(points, now, True)
    assert [t["position"][0] for t in tasks] == [3, 1, 0]
    key = "assignment:1234567890123"
    value = dict(lat=0, lon=0, label="Check", state="Planned", at=now)
    for state in ["Planned", "In progress", "Done"]:
        preferences(tmp_path, (key, dict(value, state=state)))
        assert preferences(tmp_path)[key]["state"] == state
    with pytest.raises(ValueError):
        preferences(tmp_path, (key, dict(value, lat=91)))


def test_site_grid_and_missing_terrain(monkeypatch, tmp_path):
    d = dict(bases=IDS, positions={SOLAR: [0, 0.001]}, nodes=[], tasks=[])
    monkeypatch.setattr(rp.terrain, "elevation", lambda *args, **kw: 100)

    def flat(a, b, **kw):
        return [dict(distance_m=x, elevation_m=100, latitude=0, longitude=0) for x in (0, 50, 100)]

    monkeypatch.setattr(rp.terrain, "profile", flat)
    args = (tmp_path, 12, 2, 915, 20, 3, 1, -130)
    r = rp.rank(d, (0, 0, 0.01, 0.01), *args)
    assert r["tested"] == 25 and len(r["sites"]) == 5
    site = r["sites"][0]
    assert site["score"] == 10 and site["links"][0]["required"] > 0
    assert rp.rank(d, (0, 0, 0, 0), *args)["tested"] == 1
    assert not rp.evaluate([0, 0], [1, 1], tmp_path, 12, 2, 915, -30, -30, 60, -50)["clear"]
    with pytest.raises(ValueError):
        rp.rank(d, (0, 0, 2, 1), *args)
    monkeypatch.setattr(rp.terrain, "elevation", lambda *args, **kw: None)
    assert not rp.rank(d, (0, 0, 0.01, 0.01), *args)["sites"]


async def test_planning_console(tmp_path):
    p = tmp_path / "history.sqlite3"
    with closing(sqlite3.connect(p)) as db:
        db.executescript(SCHEMA)
    app = LiveApp(p, IDS)
    async with app.run_test() as pilot:
        await pilot.press("p")
        await pilot.pause()
        assert isinstance(app.screen, PlanScreen)
        await pilot.press("1", "2", "3", "0", "escape")
        assert app.screen is app.viewer
