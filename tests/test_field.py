import json
import sqlite3
import time
from contextlib import closing

import pytest

from meshdeck.field import groups, nearest, read
from meshdeck.live_ui import FieldScreen, LiveApp
from meshdeck.storage import Store

IDS = {"rook": "!00000001", "solar": "!00000002"}
MOBILE = "!abcdef10"


def test_partial_metadata_mqtt_and_reuse():
    def item(name, t, **kw):
        return dict(rf=True, receiver=name, at=t, node=MOBILE, packet_id=42, kind="packet", **kw)

    a, b, p = item("rook", 10, channel=0), item("solar", 11, channel=0), item("pocket", 12)
    a["kind"] = b["kind"] = "position"
    (group,) = groups([b, p, a])
    assert group["partial"] and group["span"] == 2 and len(group["receivers"]) == 3
    assert not list(groups([a, dict(b, channel=1), p]))
    assert not list(groups([a, dict(b, kind="user")]))
    assert not list(groups([a, dict(p, rf=False)]))
    assert not list(groups([a, dict(b, at=71)]))
    assert not list(groups([a, a]))
    assert nearest({MOBILE: [(10,)]}, MOBILE, 26) is None


@pytest.fixture
def station(tmp_path):
    now = int(time.time()) - 60
    st = Store(tmp_path)
    try:
        for r in IDS.values():
            st.record(
                "radio:" + r,
                dict(
                    event_id=r,
                    kind="packet",
                    packet_id=42,
                    sender="!00000003",
                    observed_at=now,
                    transport=1,
                    snr=0,
                ),
            )
        st.record(
            "radio:" + IDS["solar"],
            dict(
                event_id="mobile",
                kind="packet",
                packet_id=52,
                sender=MOBILE,
                observed_at=now + 1,
                transport=1,
            ),
        )

        def row(key, node, kind, m):
            return dict(
                record_type="observation",
                ident=key,
                node=node,
                kind=kind,
                observed=now,
                measurement_time=now,
                evidence={"transport": 1},
                measurements=dict(m, survey_id="one"),
            )

        entries = [
            row(
                "fix",
                MOBILE,
                "position",
                dict(position=dict(latitude=38.12345, longitude=-84.01234), accuracy_m=6),
            ),
            row("p", "!00000003", "packet", dict(receiver_position_id="fix", packet_id=42)),
            row("r", IDS["rook"], "packet", dict(receiver_position_id="fix", packet_id=46)),
        ]
        st.import_observations_jsonl("\n".join(map(json.dumps, entries)), station_label="dd-pocket")
    finally:
        st.close()
    folder = tmp_path / "pocket-history"
    folder.mkdir()
    with closing(sqlite3.connect(folder / "history.sqlite3")) as db, db:
        db.execute("create table survey(session, receiver, kind)")
        db.execute("insert into survey values('one',?,'receiver_run')", (MOBILE,))
        db.execute("create table reading(session,recorded,latitude,longitude,accuracy,source)")
        db.execute(
            "insert into reading values('one',?,38.12345,-84.01234,6,'Handset location provider')",
            (1000 * now,),
        )
    return tmp_path / "history.sqlite3"


def test_field_directions_and_coordinate_policy(station):
    d = read(station, IDS)
    assert d["counts"] == dict(up=1, down=1, heard=1, sample=1)
    assert d["three"] == d["mobile"] == 1
    assert "38.12345" not in json.dumps(d)
    assert read(station, IDS, precise=True)["points"][0]["lat"] == 38.12345


async def test_field_console(station):
    app = LiveApp(station, IDS)
    async with app.run_test() as pilot:
        await pilot.press("f")
        await pilot.pause()
        assert isinstance(app.screen, FieldScreen)
        await pilot.press("escape")
        assert app.screen is app.viewer
