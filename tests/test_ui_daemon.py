"""Terminal workflows over a private socket with a simulated radio."""

import asyncio
import time

from textual.widgets import Button, Input, Select

from meshdeck.daemon import RadioDaemon
from meshdeck.demo import seed_demo_store
from meshdeck.model import ConnectionSpec
from meshdeck.storage import Store
from meshdeck.ui import Confirm, MeshDeckApp


async def wait_for(predicate):
    for _ in range(120):
        if predicate():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("Timed out waiting for terminal daemon workflow")


async def test_terminal_socket_sweep_preview_reply_and_queue(tmp_path):
    store = Store(tmp_path / "server")
    seed_demo_store(store, now=time.time())
    path = tmp_path / "radio.sock"
    daemon = RadioDaemon(ConnectionSpec("demo"), store, path)
    daemon.start()
    try:
        app = MeshDeckApp(store, ConnectionSpec("socket", str(path)))
        async with app.run_test(size=(80, 30)) as pilot:
            await wait_for(lambda: app.snap and not app.busy)
            await pilot.press("r")
            assert app.view("#reply-id", Input).value == "90003"
            await pilot.press("escape", "0")
            await pilot.click("#home-resume-sweep")
            await pilot.pause()
            assert isinstance(app.screen, Confirm)
            await pilot.press("escape")
            assert daemon.sweeps.command("status")["state"] == "paused"
            await pilot.press("0")
            await pilot.click("#home-preview-sweep")
            pane = app.view("#diagnostics")
            await wait_for(lambda: pane.preview is not None)
            assert pane.preview["total"] > 0
            assert daemon.sweeps.command("status")["state"] == "paused"
            app.view("#diag-filter", Input).value = "No such peer"
            await pilot.pause()
            assert pane.preview is None and app.view("#diag-start", Button).disabled
            for name in ("links", "reach", "tests", "sweeps", "terrain", "planning", "all"):
                app.view("#diag-sub-" + name, Button).press()
                await pilot.pause()
                assert pane.subview == name
                assert bool(str(app.view("#diag-subview-box").render())) == (name != "all")
            await pilot.press("1")
            app.view("#conversation", Select).value = "!12340002"
            await pilot.pause()
            app.view("#message", Input).value = "Simulated queued text"
            await pilot.pause()
            await pilot.click("#queue-send")
            await wait_for(lambda: not app.view("#message", Input).value)
            assert store.queue_summary(app.session.scope, now=time.time())["queued"] == 1
    finally:
        daemon.stop()
        store.close()
