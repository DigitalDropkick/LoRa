"""Station console exercises shared history without a radio or a writable connection."""

import asyncio
import time

from textual.widgets import Button, DataTable

from meshdeck.live_ui import LiveApp, read_history
from meshdeck.storage import Store

IDS = {"rook": "!00000001", "solar": "!00000002"}


def add(store):
    for label, nid in IDS.items():
        scope = "radio:" + nid
        for sender in ("!12340001", "!12340002" if label == "solar" else "!12340003"):
            store.record(
                scope,
                {
                    "event_id": label + sender,
                    "kind": "packet",
                    "sender": sender,
                    "transport": 1,
                    "observed_at": time.time() - 60,
                    "snr": 0,
                    "hop_start": 3,
                    "hop_limit": 3,
                },
            )


async def wait_until(predicate):
    async with asyncio.timeout(5):
        while not predicate():
            await asyncio.sleep(0.04)


async def test_live_station_filters_freeze_and_controls(tmp_path):
    st = Store(tmp_path)
    try:
        add(st)
        path = tmp_path / "history.sqlite3"
        _, report = read_history(path, IDS, "coverage", "both", 24, 0, None)
        assert report["counts"] == {"both": 1, "unique": 3, "rook_only": 1, "solar_only": 1}
        app = LiveApp(path, IDS)
        async with app.run_test(size=(50, 20)) as pilot:
            screen = app.viewer
            await wait_until(lambda: len(screen.rows) == 4)
            assert screen.query_one(DataTable).row_count == 4
            await pilot.click("#only-solar")
            await wait_until(lambda: len(screen.rows) == 2)
            assert all(str(r[1][1]) == "Solar" for r in screen.rows)
            await pilot.click("#live-freeze")
            assert screen.end
            for mode in ("coverage", "traces", "jobs", "observations"):
                screen.query_one("#view-" + mode, Button).press()
                await pilot.pause()
                await wait_until(lambda mode=mode: screen.previous and screen.previous[0] == mode)
            await pilot.click("#live-now")
            assert screen.end is None
            await pilot.press("c")
        assert app.return_value is True
    finally:
        st.close()


def test_local_terminal_drains_without_replaying_daemon_writes(tmp_path):
    from meshdeck.connection import Session
    from meshdeck.model import ConnectionSpec

    st = Store(tmp_path)
    try:
        session = Session(ConnectionSpec("socket"), st, mirror_events=False)
        session.scope = "radio:" + IDS["rook"]
        session._event({"kind": "packet", "sender": "!12340001", "transport": 1})
        assert len(session.drain()) == 1
        assert not st.observation_history(session.scope)
    finally:
        st.close()
