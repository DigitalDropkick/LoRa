"""Terminal UI Release 1: Rich demo fixture verification and baseline screen snapshots at iPad portrait and desktop sizes."""  # noqa: E501

from __future__ import annotations

import asyncio
from pathlib import Path

from textual.widgets import TabbedContent

from meshdeck.advisor import next_actions
from meshdeck.demo import DEMO_NODE_SPECS, DemoRadio, seed_demo_store
from meshdeck.model import ConnectionSpec
from meshdeck.storage import Store
from meshdeck.sweeps import load_sweep
from meshdeck.ui import MeshDeckApp


def test_rich_demo_fixture_has_40_nodes_conversations_traces_paused_sweep_and_do_next(tmp_path):
    assert len(DEMO_NODE_SPECS) == 40
    radio = DemoRadio(ConnectionSpec("demo"), lambda _ev: None)
    snap = radio.snapshot()
    radio.close()
    assert len(snap["nodes"]) == 40

    st = Store(tmp_path)
    now = 1794440000.0
    seed_demo_store(st, now=now)
    scope = "demo:frankenstein"
    ch0_msgs = st.history(scope, channel=0)
    dm_msgs = st.history(scope, peer="!12340002")
    assert len(ch0_msgs) >= 4
    assert len(dm_msgs) >= 3
    statuses = {m["status"] for m in ch0_msgs + dm_msgs}
    assert {"received", "acknowledged"} <= statuses and bool({"queued", "unconfirmed"} & statuses)
    assert any(s.startswith("failed") for s in statuses)

    hist = st.diagnostic_history(scope, now=now)
    states = {h["state"] for h in hist}
    assert {"responded", "timed-out"} <= states

    sw = load_sweep(st, scope)
    assert sw["state"] == "paused"
    assert sw["completed"] == 12 and sw["remaining"] == 28

    obs = st.observation_history(scope)
    diag_obs = st.diagnostic_observations(scope)
    lks = st.link_rows(scope)
    nxt = next_actions(snap["nodes"], hist, obs, diag_obs, lks, [], scope=scope, now=now)
    assert nxt["action_count"] >= 1
    st.close()


async def test_ui_baseline_snapshots_ipad_portrait_and_desktop(tmp_path):
    snap_dir = Path(__file__).resolve().parent / "snapshots" / "baseline"
    for size_name, (cols, rows) in (("ipad_portrait", (100, 68)), ("desktop", (160, 45))):
        st = Store(tmp_path / size_name)
        seed_demo_store(st, now=1794440000.0)
        app = MeshDeckApp(st, ConnectionSpec("demo"))
        try:
            async with app.run_test(size=(cols, rows)) as pilot:
                for _ in range(120):
                    if app.snap and not app.busy:
                        break
                    await asyncio.sleep(0.05)
                assert app.snap
                app.render_messages()
                await pilot.pause(0.1)
                tabs = app.query_one("#tabs", TabbedContent)
                for screen_name, tab_id in (
                    ("home", "home-tab"),
                    ("messages", "messages-tab"),
                    ("nodes", "nodes-tab"),
                    ("channels", "channels-tab"),
                    ("map", "map-tab"),
                    ("settings", "settings-tab"),
                    ("device", "device-tab"),
                    ("shell", "shell-tab"),
                    ("diagnostics", "diagnostics-tab"),
                ):
                    tabs.active = tab_id
                    await pilot.pause(0.1)
                    svg = app.export_screenshot()
                    assert "<svg" in svg and "MeshDeck" in svg
                    baseline_file = snap_dir / f"{screen_name}-{size_name}.svg"
                    assert baseline_file.is_file(), f"Missing baseline {baseline_file}"
        finally:
            st.close()


async def test_ui_starts_and_works_at_50x20_short_compact_and_help_modal(tmp_path):
    from meshdeck.ui import HelpModal

    st = Store(tmp_path)
    seed_demo_store(st, now=1794440000.0)
    app = MeshDeckApp(st, ConnectionSpec("demo"))
    try:
        async with app.run_test(size=(50, 20)) as pilot:
            for _ in range(120):
                if app.snap and not app.busy:
                    break
                await asyncio.sleep(0.05)
            assert app.snap
            assert app.size_class == "compact"
            assert app.root_screen.has_class("compact")
            assert app.root_screen.has_class("short")
            await pilot.press("0")
            await pilot.pause(0.1)
            assert app.query_one("#tabs", TabbedContent).active == "home-tab"
            await pilot.press("?")
            await pilot.pause(0.1)
            assert isinstance(app.screen, HelpModal)
            await pilot.press("escape")
            await pilot.pause(0.1)
            assert not isinstance(app.screen, HelpModal)
    finally:
        st.close()
