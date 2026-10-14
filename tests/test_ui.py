import asyncio

from textual.widgets import Input, Select, TabbedContent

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
