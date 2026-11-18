import asyncio
import time

from textual.widgets import Button, DataTable, Input, Select, Static, TabbedContent

from meshdeck.model import ConnectionSpec
from meshdeck.storage import Store
from meshdeck.ui import Confirm, MeshDeckApp


async def until(predicate, seconds=6):
    for _ in range(int(seconds * 20)):
        if predicate():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("UI condition did not become true before deadline")


async def test_ui_demo_conversation_send_and_navigation(tmp_path):
    store = Store(tmp_path)
    app = MeshDeckApp(store, ConnectionSpec("demo"))
    async with app.run_test(size=(120, 42)) as pilot:
        await until(lambda: bool(app.snap) and not app.busy)
        await pilot.pause()
        assert app.query_one("#conversation", Select).value == "ch:0"
        field = app.query_one("#message", Input)
        field.value = "Hello from the terminal"
        field.focus()
        await pilot.press("enter")
        await until(lambda: len(store.history("demo:frankenstein", channel=0)) >= 2)
        assert field.value == ""
        app.query_one("#conversation", Select).value = "!12340002"
        await pilot.pause()
        field.value = "Private demo conversation"
        field.focus()
        await pilot.press("enter")
        await until(lambda: len(store.history("demo:frankenstein", peer="!12340002")) >= 2)
        assert len(store.history("demo:frankenstein", channel=0)) == 2
        for tab in (
            "nodes-tab",
            "channels-tab",
            "map-tab",
            "settings-tab",
            "device-tab",
            "activity-tab",
        ):
            app.query_one("#tabs", TabbedContent).active = tab
            await pilot.pause()
        app.action_disconnect()
        await until(lambda: not app.session.connected)
        assert not app.session.client.process.is_alive()
    store.close()


async def test_ui_starts_offline_and_runs_at_80_columns(tmp_path):
    store = Store(tmp_path)
    app = MeshDeckApp(store)
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()
        assert app.session is None
        app.query_one("#transport", Select).value = "demo"
        await pilot.click("#connect")
        await until(lambda: bool(app.snap) and not app.busy)
        await pilot.pause()
        assert app.query_one("#send").region.right <= 80
    store.close()


async def test_modal_keeps_event_polling_and_cancel_does_not_write(tmp_path):
    store = Store(tmp_path)
    app = MeshDeckApp(store, ConnectionSpec("demo"))
    async with app.run_test(size=(100, 35)) as pilot:
        await until(lambda: bool(app.snap) and not app.busy)
        app.ask_change("config_set", {"path": "lora.hop_limit", "value": "4"}, "Change hop limit?")
        await pilot.pause(0.3)
        assert isinstance(app.screen, Confirm)
        app.session._event({"kind": "notice", "message": "synthetic incoming event"})
        await pilot.pause(0.3)
        await pilot.click("#cancel")
        await pilot.pause()
        assert not isinstance(app.screen, Confirm)
        assert app.snap["config"]["radio"]["lora"]["hop_limit"] == 3
    store.close()


async def test_node_filter_and_note_editor_follow_the_highlight(tmp_path):
    store = Store(tmp_path)
    app = MeshDeckApp(store, ConnectionSpec("demo"))
    try:
        async with app.run_test(size=(120, 42)) as pilot:
            await until(lambda: bool(app.snap) and not app.busy)
            app.action_tab_nodes()
            local, recent, stale, missing = app.snap["nodes"][:4]
            app.snap["nodes"] = [local, recent, stale, missing]
            local["last_heard"] = missing["last_heard"] = None
            local["metrics"]["batteryLevel"] = 37
            recent["last_heard"] = time.time() - 60
            stale["last_heard"] = time.time() - 8 * 86400
            scope = app.session.scope
            store.set_node_note(scope, recent["id"], "stored recent note")
            store.set_node_note(scope, stale["id"], "stored old note")
            app.render_snapshot()
            await pilot.pause()
            table = app.query_one("#nodes-table", DataTable)
            note = app.query_one("#node-note-input", Input)
            assert [r.key.value for r in table.ordered_rows] == [local["id"], recent["id"]]
            assert "37%" in str(app.query_one("#home-tiles", Static).render())
            table.move_cursor(row=1)
            await pilot.pause()
            assert note.value == "stored recent note"
            note.value = "edited recent note"
            app.render_nodes()
            await pilot.pause()
            assert note.value == "edited recent note"
            app.query_one("#node-note-save", Button).press()
            await pilot.pause()
            app.query_one("#nodes-7d-btn", Button).press()
            await pilot.pause()
            assert table.row_count == 4
            table.move_cursor(row=2)
            await pilot.pause()
            assert note.value == "stored old note"
            assert store.node_notes(scope)[recent["id"]]["note"] == "edited recent note"
            app.query_one("#node-filter", Input).value = "no such node"
            await pilot.pause()
            assert table.row_count == 0 and note.disabled and note.value == ""
    finally:
        store.close()
