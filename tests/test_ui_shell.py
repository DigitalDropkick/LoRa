"""Cockpit actions against an in-memory daemon; no serial, RF, or sandbox calls."""

import asyncio
import copy
import time

from textual.widgets import Button, DataTable, Input, RichLog, Select, Static, TabbedContent

from meshdeck.demo import DemoRadio
from meshdeck.model import ConnectionSpec
from meshdeck.storage import Store
from meshdeck.ui import Confirm, MeshDeckApp


async def ready(predicate, seconds=3):
    for _ in range(int(seconds * 20)):
        if predicate():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("UI did not finish expected operation")


class CockpitSession:
    def __init__(self):
        self.spec = ConnectionSpec("socket")
        self.connected = True
        self.scope = "test:cockpit"
        self.calls = []
        self.events = []
        radio = DemoRadio(ConnectionSpec("demo"), lambda event: None)
        self.snapshot = radio.snapshot()
        radio.close()
        self.snapshot.update(demo=False, scope=self.scope, mqtt_proxy="connected")
        self.snapshot["nodes"][1].update(shell_pinned=True, has_public_key=True, hops=0)
        self.status = {
            "enabled": True,
            "execution_enabled": True,
            "pinned_node": self.snapshot["nodes"][1]["id"],
            "fingerprint_prefix": "123456abcdef",
            "sandbox_ok": True,
            "sandbox": "verified",
            "queue_size": 0,
            "ledger_count": 8,
            "rejected": 2,
            "queue_full": 1,
            "scripts": [{"name": "vitals", "language": "python"}],
        }

    def call(self, operation, **args):
        self.calls.append((operation, args))
        if operation == "shell_status":
            return copy.deepcopy(self.status)
        if operation == "snapshot":
            return self.snapshot
        if operation == "shell_test_script":
            response = "completed; exit=0\nCPU:42C\n"
            return {
                "output": "CPU:42C\n",
                "response": response,
                "exit_code": 0,
                "byte_length": len(response.encode()),
                "chunks": ["[localtst 1/1] " + response],
            }
        if operation == "send":
            return {"packet_id": 123, "status": "queued"}
        raise AssertionError(f"Unexpected RPC: {operation}")

    def drain(self):
        events, self.events = self.events, []
        return events

    def close(self):
        self.connected = False


def log_text(log):
    return "\n".join(line.text for line in log.lines)


def install_session(app):
    app.session = CockpitSession()
    app.snap = app.session.snapshot
    app.render_snapshot()
    app.refresh_shell_status()


async def test_shell_refresh_waits_for_busy_operation_then_resumes(tmp_path):
    store = Store(tmp_path)
    app = MeshDeckApp(store)
    async with app.run_test(size=(100, 36)) as pilot:
        app.busy = True
        install_session(app)
        await ready(lambda: app.shell_refresh_pending)
        app.poll_events()
        await pilot.pause()
        assert not app.session.calls
        assert not app.shell_state
        app.busy = False
        app.poll_events()
        # A second poll before the worker starts must not enqueue a duplicate.
        assert not app.shell_refresh_pending
        app.poll_events()
        await ready(lambda: app.shell_state.get("sandbox_ok"))
        assert app.session.calls == [("shell_status", {})]
        assert not app.shell_refresh_pending
    store.close()


async def test_shell_tab_refresh_preview_and_sanitized_audit(tmp_path):
    store = Store(tmp_path)
    app = MeshDeckApp(store)
    async with app.run_test(size=(110, 44)) as pilot:
        install_session(app)
        await ready(lambda: app.shell_state.get("sandbox_ok"))
        app.action_tab_nodes()
        await pilot.pause()
        app.query_one("#nodes-table", DataTable).focus()
        await pilot.pause()
        assert app.query_one("#tabs", TabbedContent).active == "nodes-tab"
        assert app.focused.id == "nodes-table"
        await pilot.press("7")
        await pilot.pause()
        assert app.query_one("#tabs", TabbedContent).active == "shell-tab"
        summary = str(app.query_one("#shell-summary", Static).render())
        assert "ARMED" in summary and "123456abcdef" in summary and "Ledger: 8" in summary
        table = app.query_one("#scripts-table", DataTable)
        assert table.row_count == 1 and "!sh .vitals" in str(table.get_row("vitals"))
        table.focus()
        await pilot.press("enter")
        await ready(lambda: any(op == "shell_test_script" for op, _ in app.session.calls))
        await pilot.pause()
        preview = log_text(app.query_one("#shell-preview", RichLog))
        assert "CPU:42C" in preview and "Exit: 0" in preview and "[localtst 1/1]" in preview
        assert ("shell_test_script", {"name": "vitals"}) in app.session.calls
        assert not any(op == "send" for op, _ in app.session.calls)
        await pilot.click("#shell-test")
        await ready(lambda: sum(op == "shell_test_script" for op, _ in app.session.calls) == 2)
        app.session.events.append(
            {
                "kind": "shell_event",
                "timestamp": time.time(),
                "sender": "!12340002",
                "request_id": "1234abcd",
                "category": "script:vitals",
                "outcome": "done",
                "exit_code": 0,
                "chunk_count": 1,
                "output": "DO_NOT_RENDER",
                "private_key": "SECRET",
            }
        )
        app.poll_events()
        await pilot.pause()
        audit = log_text(app.query_one("#shell-audit", RichLog))
        assert "script:vitals" in audit and "done" in audit
        assert "DO_NOT_RENDER" not in audit and "SECRET" not in audit
        assert "CPU:42C" not in log_text(app.query_one("#activity-log", RichLog))
        app.session.status["ledger_count"] = 9
        await pilot.click("#shell-refresh")
        await ready(lambda: app.shell_state.get("ledger_count") == 9)
    store.close()


async def test_node_filter_radar_quick_dm_and_message_history(tmp_path):
    store = Store(tmp_path)
    app = MeshDeckApp(store)
    async with app.run_test(size=(110, 40)) as pilot:
        install_session(app)
        await ready(lambda: app.shell_state.get("sandbox_ok"))
        app.action_tab_nodes()
        table = app.query_one("#nodes-table", DataTable)
        table.focus()
        await pilot.press("/")
        field = app.query_one("#node-filter", Input)
        assert field.has_focus
        field.value = "Trail"
        await pilot.pause()
        assert table.row_count == 1
        row = str(table.get_row("!12340002"))
        assert "PINNED" in row and "ago" in row and "mi " in row
        table.focus()
        await pilot.press("enter")
        await pilot.pause()
        assert app.query_one("#tabs", TabbedContent).active == "messages-tab"
        assert app.query_one("#conversation", Select).value == "!12340002"
        composer = app.query_one("#message", Input)
        assert composer.has_focus
        for message in ("first", "second"):
            composer.value = message
            await pilot.press("enter")
            await ready(lambda: not app.busy and composer.value == "")
        composer.value = "draft"
        await pilot.press("up")
        assert composer.value == "second"
        await pilot.press("up")
        assert composer.value == "first"
        await pilot.press("down", "down")
        assert composer.value == "draft"
        composer.value = ""
        await pilot.press("7")
        assert (
            composer.value == "7" and app.query_one("#tabs", TabbedContent).active == "messages-tab"
        )
        app.message_history.extend(str(i) for i in range(30))
        assert len(app.message_history) == 25
        composer.value = "!sh .vitals"
        app.query_one("#conversation", Select).value = "ch:0"
        await pilot.pause()
        assert composer.value == ""
        composer.value = "!sh .other"
        await pilot.pause()
        assert "Public text" in str(app.query_one("#byte-count", Static).render())
        sends = sum(op == "send" for op, _ in app.session.calls)
        await pilot.press("enter")
        assert isinstance(app.screen, Confirm)
        await pilot.press("escape")
        assert sum(op == "send" for op, _ in app.session.calls) == sends
        assert composer.value == "!sh .other"
        app.query_one("#conversation", Select).value = "!12340002"
        await pilot.pause()
        assert composer.value == "!sh .vitals"
        assert "Run word: vitals" in str(app.query_one("#byte-count", Static).render())
    store.close()


async def test_unread_snapshot_tags_and_offline_shell_at_80_columns(tmp_path):
    store = Store(tmp_path)
    app = MeshDeckApp(store)
    async with app.run_test(size=(80, 24)) as pilot:
        assert app.query_one("#transport", Select).value == "socket"
        app.action_tab_shell()
        await pilot.pause()
        assert app.query_one("#shell-test", Button).disabled
        install_session(app)
        await ready(lambda: app.shell_state.get("sandbox_ok"))
        app.action_tab_nodes()
        await pilot.pause()
        app.session.events.append(
            {
                "kind": "message",
                "direction": "in",
                "sender": "!12340002",
                "target": "!12340001",
                "packet_id": 56,
            }
        )
        app.poll_events()
        tabs = app.query_one("#tabs", TabbedContent)
        assert "Messages (1)" in str(tabs.get_tab("messages-tab").label)
        app.action_tab_messages()
        await pilot.pause()
        assert app.unread_messages == 0 and str(tabs.get_tab("messages-tab").label) == "Messages"
        fresh = copy.deepcopy(app.snap)
        fresh["kind"] = "snapshot"
        fresh["shell_status"] = dict(app.session.status, execution_enabled=False)
        app.session.events.append(fresh)
        app.poll_events()
        assert "DISABLED" in str(app.query_one("#status", Static).render())
        assert "MQTT: connected" in str(app.query_one("#status", Static).render())
        tags = app.message_tags(
            {
                "direction": "in",
                "pki_encrypted": True,
                "snr": 8.5,
                "rssi": -90,
                "status": "acknowledged",
            }
        )
        assert "🔒 PKI" in tags and "SNR:8.5" in tags and "RSSI:-90" in tags and "✓ ACK" in tags
        unknown = app.message_tags({"direction": "out", "target": "!12340002", "status": "queued"})
        assert "encryption unconfirmed" in unknown and "⏳" in unknown
        assert "✕" in app.message_tags({"status": "failed: timeout", "channel": 0})
        assert app.query_one("#send").region.right <= 80
    store.close()


async def test_private_draft_survives_lost_peer_and_reappears_only_for_that_peer(tmp_path):
    store = Store(tmp_path)
    app = MeshDeckApp(store)
    async with app.run_test(size=(50, 20)) as pilot:
        install_session(app)
        await pilot.pause()
        selection = app.view("#conversation", Select)
        composer = app.view("#message", Input)
        reply = app.view("#reply-id", Input)
        selection.value = "!12340002"
        await pilot.pause()
        composer.value = "DM draft"
        reply.value = "42"
        fresh = copy.deepcopy(app.snap)
        fresh["nodes"].pop(1)
        app.accept_snapshot(fresh)
        await pilot.pause()
        assert not isinstance(selection.value, str)
        assert composer.value == reply.value == ""
        assert app.view("#send", Button).disabled
        app.send_message()
        selection.value = "ch:0"
        await pilot.pause()
        assert composer.value == reply.value == ""
        app.accept_snapshot(app.session.snapshot)
        selection.value = "!12340002"
        await pilot.pause()
        assert (composer.value, reply.value) == ("DM draft", "42")
        composer.focus()
        reply.value = "9" * 5000
        await pilot.press("enter")
        reply.value = ""
        composer.value = "é" * 117
        await pilot.press("enter")
        assert not any(op == "send" for op, _ in app.session.calls)
    store.close()


async def test_navigation_resize_focus_and_refresh(tmp_path):
    store = Store(tmp_path)
    app = MeshDeckApp(store)
    async with app.run_test(size=(50, 20)) as pilot:
        install_session(app)
        await pilot.pause()
        for width in (50, 80, 120):
            await pilot.resize_terminal(width, 25)
            await pilot.pause()
            for button in app.view("#five-nav").query(Button):
                assert button.region.width >= len(str(button.label))
                assert button.region.right <= width
            assert len(app.query("#five-nav Button.current")) == 1
        await pilot.click("#nav-nodes")
        await pilot.press("/", "r", "escape")
        assert app.focused.id == "nodes-table"
        assert app.view("#node-filter", Input).value == "r"
        await pilot.press("9", "r", "p", "t", "5", "/")
        assert app.focused.id == "setting-filter"
        await pilot.press("l", "o", "r", "a", "escape", "enter")
        await pilot.pause()
        assert app.selected_setting
        app.render_snapshot()
        await pilot.pause()
        assert app.selected_setting
        await pilot.press("down")
        assert app.selected_setting is None
        assert app.view("#setting-review", Button).disabled
        assert not any(
            op in {"traceroute", "position_request", "telemetry"} for op, _ in app.session.calls
        )
    store.close()
