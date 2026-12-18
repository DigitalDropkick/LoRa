from textual.widgets import DataTable, OptionList

from meshdeck.live_ui import LiveApp
from meshdeck.storage import Store
from meshdeck.ui import MeshDeckApp


async def test_keyboard_menus_and_scroll(tmp_path):
    store = Store(tmp_path)
    try:
        app = MeshDeckApp(store)
        async with app.run_test(size=(40, 16)) as pilot:
            await pilot.press("g", "down", "down", "enter")
            await pilot.pause()
            assert app.view("#tabs").active == "nodes-tab"
            assert app.focused.id == "nodes-table"
            await pilot.click("#menu-btn")
            await pilot.press("end", "up", "up", "enter")
            await pilot.pause()
            assert app.view("#diag-route-scroll").has_focus
            assert app.view("#disconnect").region.right <= 40
        live = LiveApp(tmp_path / "history.sqlite3", {"rook": "!00000001", "solar": "!00000002"})
        async with live.run_test(size=(40, 16)) as pilot:
            await pilot.click("#live-menu")
            assert isinstance(live.focused, OptionList)
            await pilot.press("down", "enter")
            await pilot.pause()
            assert live.viewer.view == "coverage"
            await pilot.press("g", "home", "down", "down", "down", "down", "down", "enter")
            await pilot.pause()
            pane = live.screen.query_one("#live-detail-scroll")
            assert pane.has_focus
            live.screen.query_one("#live-detail").update("line\n" * 100)
            await pilot.pause()
            await pilot.press("pagedown")
            await pilot.pause()
            assert pane.scroll_y > 0
            live.screen.query_one(DataTable).focus()
            await pilot.press("g", "end", "enter")
        assert live.return_value
    finally:
        store.close()
