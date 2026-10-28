"""Keyboard-first terminal UI. All driver operations run away from Textual's event loop."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime

from rich.text import Text
from textual import on, work
from textual.app import App, ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import (
    Button,
    DataTable,
    Footer,
    Header,
    Input,
    Label,
    RichLog,
    Select,
    Static,
    TabbedContent,
    TabPane,
)

from meshdeck.connection import Session, prepare_worker_runtime
from meshdeck.model import ConnectionSpec, MeshError, display, terminal_map


class Confirm(ModalScreen[bool]):
    DEFAULT_CSS = """
    Confirm { align: center middle; background: $background 70%; }
    Confirm > Vertical { width: 64; height: auto; max-height: 90%; padding: 1 2;
        border: thick $warning; background: $surface; }
    Confirm Horizontal { height: auto; align-horizontal: right; margin-top: 1; }
    Confirm Button { margin-left: 1; }
    """

    def __init__(self, text):
        super().__init__()
        self.text = text

    def compose(self):
        with Vertical():
            yield Label("Confirm radio change", markup=False)
            yield Static(Text(display(self.text)))
            with Horizontal():
                yield Button("Cancel", id="cancel")
                yield Button("Apply", variant="warning", id="apply")


    def on_mount(self):
        self.query_one("#cancel", Button).focus()

    def on_button_pressed(self, event: Button.Pressed):
        self.dismiss(event.button.id == "apply")

    def key_escape(self):
        self.dismiss(False)


class MeshDeckApp(App):
    TITLE = "MeshDeck"
    SUB_TITLE = "Meshtastic terminal companion"
    BINDINGS = [
        ("ctrl+q", "quit", "Quit"),
        ("ctrl+r", "refresh", "Refresh"),
        ("ctrl+d", "disconnect", "Disconnect"),
        ("1", "tab_messages", "Msg"),
        ("2", "tab_nodes", "Nodes"),
        ("3", "tab_channels", "Channels"),
        ("4", "tab_map", "Map"),
        ("5", "tab_settings", "Settings"),
        ("6", "tab_device", "Device"),
        ("m", "quick_message", "Compose"),
        ("t", "quick_telemetry", "Telemetry"),
        ("r", "quick_trace", "Trace"),
        ("p", "quick_position", "Pos"),
        ("f", "quick_favorite", "Fav"),
    ]
    CSS = """
    Screen { background: #0b141b; }
    Header { background: #152832; color: #66e3b0; }
    #connection-bar { height: 3; padding: 0 1; background: #152832; }
    #transport { width: 17; }
    #target { width: 1fr; }
    #connection-bar Button { min-width: 11; }
    #status { height: 2; padding: 0 2; color: #66e3b0; }
    TabbedContent { height: 1fr; }
    TabPane { padding: 0 1; }
    .toolbar { height: 3; }
    .toolbar Button { margin-right: 1; min-width: 10; }
    .toolbar Input { width: 1fr; }
    #conversation { width: 1fr; }
    #reply-id { width: 22; }
    #messages-log { height: 1fr; border: round #244a54; padding: 0 1; }
    #composer { height: 3; }
    #message { width: 1fr; }
    #byte-count { height: 1; color: #9babb2; }
    #nodes-table, #channels-table, #settings-table { height: 1fr; }
    #node-detail { height: 5; background: #152832; padding: 0 1; }
    #settings-detail { height: 3; color: #9babb2; }
    #activity-log { height: 1fr; }
    .hint { height: auto; margin: 1 0; color: #9babb2; }
    #map-view { height: auto; }
    #device-content { padding: 1; }
    #device-content Input { margin-bottom: 1; }
    #device-info { height: auto; margin-bottom: 1; }
    #channel-name { width: 1fr; }
    """

    def __init__(self, store, spec=None):
        self._spawn_ready = prepare_worker_runtime()
        super().__init__()
        self.store, self.initial_spec = store, spec
        self.session = None
        self.snap = {}
        self.busy = False
        self.generation = 0
        self.selected_node = None
        self.selected_channel = None
        self.selected_setting = None
        self.last_messages = None
        self.root_screen = None

    def action_tab_messages(self):
        self.view("#tabs", TabbedContent).active = "messages-tab"

    def action_tab_nodes(self):
        self.view("#tabs", TabbedContent).active = "nodes-tab"

    def action_tab_channels(self):
        self.view("#tabs", TabbedContent).active = "channels-tab"

    def action_tab_map(self):
        self.view("#tabs", TabbedContent).active = "map-tab"

    def action_tab_settings(self):
        self.view("#tabs", TabbedContent).active = "settings-tab"

    def action_tab_device(self):
        self.view("#tabs", TabbedContent).active = "device-tab"

    def action_quick_message(self):
        if self.selected_node:
            try:
                self.view("#conversation", Select).value = self.selected_node
            except Exception:
                pass
        self.view("#tabs", TabbedContent).active = "messages-tab"
        self.view("#message", Input).focus()

    def action_quick_telemetry(self):
        if not self.selected_node:
            self.notify("Select a node row first.", severity="warning")
            return
        self.run_command("telemetry", {"to": self.selected_node})
        self.view("#tabs", TabbedContent).active = "activity-tab"

    def action_quick_trace(self):
        if not self.selected_node:
            self.notify("Select a node row first.", severity="warning")
            return
        self.run_command("traceroute", {"to": self.selected_node})
        self.view("#tabs", TabbedContent).active = "activity-tab"

    def action_quick_position(self):
        if not self.selected_node:
            self.notify("Select a node row first.", severity="warning")
            return
        self.run_command("position_request", {"to": self.selected_node})
        self.view("#tabs", TabbedContent).active = "activity-tab"

    def action_quick_favorite(self):
        if not self.selected_node:
            self.notify("Select a node row first.", severity="warning")
            return
        node = next((n for n in self.snap.get("nodes", []) if n.get("id") == self.selected_node), None)
        if node:
            self.ask_change(
                "favorite",
                {"to": self.selected_node, "enabled": not node.get("favorite", False)},
                f"Toggle favorite for {node.get('name', self.selected_node)} on the connected radio?",
            )

    def compose(self) -> ComposeResult:
        yield Header()
        with Horizontal(id="connection-bar"):
            yield Select(
                [
                    ("Daemon (24/7)", "socket"),
                    ("USB serial", "serial"),
                    ("Wi-Fi / TCP", "tcp"),
                    ("Bluetooth", "ble"),
                    ("Demo", "demo"),
                ],
                value=self.initial_spec.kind if self.initial_spec else "serial",
                allow_blank=False,
                id="transport",
            )
            yield Input(
                value=self.initial_spec.target if self.initial_spec else "",
                placeholder="USB device path (Frankenstein), hostname, or BLE address",
                id="target",
            )
            yield Button("Connect", variant="success", id="connect")
            yield Button("Disconnect", id="disconnect")
        yield Static("Disconnected · Choose a USB port, or select Demo to explore.", id="status")
        with TabbedContent(initial="messages-tab", id="tabs"):
            with TabPane("Messages", id="messages-tab"):
                with Horizontal(classes="toolbar"):
                    yield Select([], prompt="Connect to choose a conversation", id="conversation")
                    yield Input(placeholder="Reply packet ID (optional)", id="reply-id")
                yield RichLog(id="messages-log", wrap=True, markup=False, max_lines=2000)
                yield Static(
                    "0 / 233 bytes · Acknowledgments are not read receipts.", id="byte-count"
                )
                with Horizontal(id="composer"):
                    yield Input(
                        placeholder="Type a message; Enter sends to the selected conversation",
                        id="message",
                    )
                    yield Button("Send", variant="success", id="send")
            with TabPane("Nodes", id="nodes-tab"):
                yield Input(placeholder="Filter nodes by name or ID", id="node-filter")
                yield DataTable(id="nodes-table", cursor_type="row")
                yield Static("Select a node for details and actions.", id="node-detail")
                with Horizontal(classes="toolbar"):
                    yield Button("Message", id="node-message")
                    yield Button("Telemetry", id="telemetry")
                    yield Button("Trace", id="traceroute")
                    yield Button("Position", id="position-request")
                    yield Button("Favorite", id="favorite")
            with TabPane("Channels", id="channels-tab"):
                yield Static(
                    "Channel keys stay hidden. Select an enabled channel to rename it.",
                    classes="hint",
                )
                yield DataTable(id="channels-table", cursor_type="row")
                with Horizontal(classes="toolbar"):
                    yield Input(
                        placeholder="New channel name (up to 11 UTF-8 bytes)", id="channel-name"
                    )
                    yield Button("Rename", id="channel-rename")
            with TabPane("Positions", id="map-tab"):
                with VerticalScroll():
                    yield Static("No position data yet.", id="map-view")
                    yield Static(
                        "Offline plot of reported coordinates. Refresh reads the local "
                        "node cache; it does not request new positions over the mesh.",
                        classes="hint",
                    )
            with TabPane("Settings", id="settings-tab"):
                yield Input(
                    placeholder="Filter settings, e.g. lora, telemetry, display",
                    id="setting-filter",
                )
                yield DataTable(id="settings-table", cursor_type="row")
                yield Static(
                    "Select a setting. Changes show a preview before you apply them.",
                    id="settings-detail",
                )
                with Horizontal(classes="toolbar"):
                    yield Input(placeholder="New value", id="setting-value")
                    yield Button("Review change", id="setting-review")
            with TabPane("Device", id="device-tab"):
                with VerticalScroll(id="device-content"):
                    yield Static("Connect to see radio information.", id="device-info")
                    yield Label("Radio display names", markup=False)
                    yield Input(placeholder="Long name", id="owner-name")
                    yield Input(placeholder="Short name (4 UTF-8 bytes)", id="owner-short")
                    yield Button("Change names", id="owner")
                    yield Static(
                        "Device changes can interrupt the connection. Reconnect to verify "
                        "the radio's actual settings after a write.",
                        classes="hint",
                    )
                    with Horizontal(classes="toolbar"):
                        yield Button("Reboot radio", variant="warning", id="reboot")
                        yield Button("Shut down radio", variant="error", id="shutdown")
            with TabPane("Activity", id="activity-tab"):
                yield Static(
                    "Received events and request results. Admin payloads and keys are hidden.",
                    classes="hint",
                )
                yield RichLog(id="activity-log", markup=False, wrap=True, max_lines=1000)
        yield Footer()

    def on_mount(self):
        self.root_screen = self.screen
        self.view("#nodes-table", DataTable).add_columns(
            "Name", "ID", "Battery", "SNR", "Hops", "Last heard"
        )
        self.view("#channels-table", DataTable).add_columns(
            "Index", "Name", "Role", "Encryption", "MQTT up/down"
        )
        self.view("#settings-table", DataTable).add_columns("Setting", "Value", "Editable")
        self.poll_timer = self.set_interval(0.2, self.poll_events)
        self.refresh_timer = self.set_interval(8, self.refresh_if_idle)
        if self.initial_spec:
            self.connect(self.initial_spec)

    def view(self, selector, expect_type=None):
        return self.root_screen.query_one(selector, expect_type)

    def view_available(self):
        return self.root_screen is not None and bool(self.root_screen.query("#status"))

    def status(self, text):
        if not self.view_available():
            return
        self.view("#status", Static).update(Text(display(text)))

    def activity(self, text):
        if not self.view_available():
            return
        self.view("#activity-log", RichLog).write(Text(display(text)))

    def error(self, exc):
        message = (
            str(exc) if isinstance(exc, MeshError) else "Operation failed; reconnect and retry."
        )
        self.notify(display(message), severity="error", timeout=8)
        self.activity(message)

    @work
    async def connect(self, spec):
        if self.busy:
            return
        self.busy = True
        self.generation += 1
        generation = self.generation
        self.status("Connecting…")
        try:
            if self.session:
                await asyncio.to_thread(self.session.close)
            session = Session(spec, self.store)
            self.session = session
            snapshot = await asyncio.to_thread(session.start)
            if generation != self.generation:
                await asyncio.to_thread(session.close)
                return
            self.snap = snapshot
            self.render_snapshot()
            self.activity(
                "DEMO session started — all radio activity is simulated."
                if snapshot["demo"]
                else "Connected to " + snapshot["local_id"]
            )
        except (MeshError, OSError) as exc:
            self.error(exc)
            self.status("Disconnected · Connection failed.")
        finally:
            self.busy = False

    @work
    async def run_command(self, operation, args=None, callback=None):
        if self.busy:
            self.notify("A radio operation is already in progress.")
            return
        if not self.session or not self.session.connected:
            self.notify("Connect to a radio first.", severity="warning")
            return
        self.busy = True
        generation = self.generation
        try:
            result = await asyncio.to_thread(self.session.call, operation, **(args or {}))
            if generation != self.generation:
                return
            if callback:
                callback(result)
            elif operation != "snapshot":
                self.activity(json.dumps(result, ensure_ascii=False))
                self.notify(
                    result.get("status", "Request submitted; watch Activity for the response.")
                )
        except (MeshError, OSError) as exc:
            self.error(exc)
        finally:
            self.busy = False

    def ask_change(self, operation, args, description):
        generation = self.generation

        def apply(confirmed):
            if not confirmed:
                return
            if generation != self.generation:
                self.notify("Connection changed. Review the change again.", severity="warning")
                return
            self.run_command(operation, args)

        self.push_screen(Confirm(description), apply)

    def action_refresh(self):
        self.run_command("snapshot", callback=self.accept_snapshot)

    def refresh_if_idle(self):
        if not self.view_available():
            return
        if (
            self.session
            and self.session.connected
            and not self.busy
            and not isinstance(self.screen, Confirm)
        ):
            self.action_refresh()

    def accept_snapshot(self, snapshot):
        self.snap = snapshot
        self.render_snapshot()

    def action_messages(self):
        self.view("#tabs", TabbedContent).active = "messages-tab"
        self.view("#message", Input).focus()

    @work
    async def action_disconnect(self):
        self.generation += 1
        if self.session:
            await asyncio.to_thread(self.session.close)
        self.status("Disconnected · Reconnect when ready.")

    async def on_unmount(self):
        self.poll_timer.stop()
        self.refresh_timer.stop()
        if self.session:
            await asyncio.to_thread(self.session.close)

    def render_snapshot(self):
        if not self.view_available():
            return
        mode = (
            "DEMO — simulated radio"
            if self.snap["demo"]
            else f"{self.session.spec.kind.upper()} connected"
        )
        self.status(
            f"{mode} · {self.snap['local_id']} · {len(self.snap['nodes'])} nodes · "
            "Ctrl+R refresh · Ctrl+D disconnect"
        )
        select = self.view("#conversation", Select)
        old = select.value
        options = [
            (f"CH {c['index']} · {display(c['name'])}", f"ch:{c['index']}")
            for c in self.snap["channels"]
            if c["role"] != "DISABLED"
        ] + [(f"DM · {display(n['name'])}", n["id"]) for n in self.snap["nodes"] if not n["local"]]
        select.set_options(options)
        values = [v for _, v in options]
        if values:
            select.value = old if old in values else values[0]
        self.render_nodes()
        table = self.view("#channels-table", DataTable)
        table.clear()
        for channel in self.snap["channels"]:
            table.add_row(
                str(channel["index"]),
                Text(display(channel["name"])),
                channel["role"],
                channel["encryption"],
                f"{channel['uplink']} / {channel['downlink']}",
                key=str(channel["index"]),
            )
        self.render_settings()
        self.view("#map-view", Static).update(Text(terminal_map(self.snap["nodes"])))
        self.view("#device-info", Static).update(
            Text(json.dumps({"node": self.snap["local_id"], **self.snap["metadata"]}, indent=2))
        )
        own = next((n for n in self.snap["nodes"] if n["local"]), {})
        for selector, value in (
            ("#owner-name", own.get("name", "")),
            ("#owner-short", own.get("short_name", "")),
        ):
            field = self.view(selector, Input)
            if not field.value:
                field.value = value
        self.render_messages()

    def render_nodes(self):
        table = self.view("#nodes-table", DataTable)
        query = self.view("#node-filter", Input).value.lower()
        table.clear()
        for node in self.snap.get("nodes", []):
            if query not in f"{node['id']} {node['name']}".lower():
                continue
            battery = node["metrics"].get("batteryLevel")
            battery = "—" if battery is None else "External" if battery > 100 else f"{battery}%"
            seen = (
                datetime.fromtimestamp(node["last_heard"]).strftime("%H:%M:%S")
                if node.get("last_heard")
                else "—"
            )
            name = ("★ " if node["favorite"] else "") + node["name"]
            table.add_row(
                Text(display(name)),
                node["id"],
                battery,
                str(node.get("snr", "—")),
                str(node.get("hops", "—")),
                seen,
                key=node["id"],
            )

    def render_settings(self):
        table = self.view("#settings-table", DataTable)
        query = self.view("#setting-filter", Input).value.lower()
        table.clear()
        for field in self.snap.get("fields", []):
            if query in field["path"]:
                table.add_row(
                    field["path"],
                    Text(display(field["value"])),
                    "yes" if field["editable"] else "read only",
                    key=field["path"],
                )

    def render_messages(self):
        if not self.view_available() or not self.session or not self.session.scope:
            return
        value = self.view("#conversation", Select).value
        if not isinstance(value, str):
            return
        rows = self.store.history(
            self.session.scope,
            channel=int(value[3:]) if value.startswith("ch:") else None,
            peer=value if not value.startswith("ch:") else None,
        )
        fingerprint = (self.session.scope, value, rows)
        if fingerprint == self.last_messages:
            return
        self.last_messages = fingerprint
        log = self.view("#messages-log", RichLog)
        log.clear()
        names = {n["id"]: n["name"] for n in self.snap.get("nodes", [])}
        if not rows:
            log.write(
                Text(
                    "No messages in this conversation yet. History is saved on this computer.",
                    style="dim",
                )
            )
        for row in rows:
            who = "You" if row["direction"] == "out" else names.get(row["sender"], row["sender"])
            stamp = datetime.fromtimestamp(row["time"]).strftime("%m-%d %H:%M")
            log.write(
                Text(
                    f"{stamp}  {display(who)}  · {row['status']}  · #{row['packet_id']}",
                    style="#66e3b0" if row["direction"] == "out" else "#80bfff",
                )
            )
            if row.get("reply_id"):
                log.write(Text(f"↳ reply to #{row['reply_id']}", style="dim"))
            log.write(Text(display(row["text"])))
            log.write("")

    def poll_events(self):
        if not self.view_available() or not self.session:
            return
        events = self.session.drain()
        for event in events:
            if event["kind"] == "message":
                self.activity(
                    f"Message #{event['packet_id']} · {event['sender']} → {event['target']}"
                )
            elif event["kind"] == "connection":
                self.status("Disconnected · Use Connect to reopen the radio.")
            else:
                self.activity(json.dumps(event, ensure_ascii=False))
        if events:
            self.render_messages()
        if not self.session.connected and not self.busy:
            self.status("Disconnected · Use Connect to reopen the radio.")

    @on(Select.Changed, "#conversation")
    def conversation_changed(self):
        self.render_messages()

    @on(Input.Changed, "#node-filter")
    def node_filter_changed(self):
        self.render_nodes()

    @on(Input.Changed, "#setting-filter")
    def setting_filter_changed(self):
        self.render_settings()

    @on(Input.Changed, "#message")
    def message_changed(self, event):
        count = len(event.value.encode("utf-8"))
        self.view("#byte-count", Static).update(
            f"{count} / 233 bytes · Acknowledgments are not read receipts."
        )
        self.view("#send", Button).disabled = count > 233 or not event.value.strip()

    @on(Input.Submitted, "#message")
    def message_submitted(self):
        self.send_message()

    def send_message(self):
        value = self.view("#conversation", Select).value
        if not isinstance(value, str):
            self.notify("Select a conversation first.", severity="warning")
            return
        message = self.view("#message", Input).value
        reply = self.view("#reply-id", Input).value.strip()
        if reply and not reply.isdecimal():
            self.notify("Reply ID must be a packet number.", severity="error")
            return
        is_channel = value.startswith("ch:")
        args = {
            "text": message,
            "to": "^all" if is_channel else value,
            "channel": int(value[3:]) if is_channel else 0,
            "reply_id": int(reply) if reply else None,
        }

        def sent(result):
            # Preserve a new draft typed while the previous send was in flight.
            if self.view("#message", Input).value == message:
                self.view("#message", Input).value = ""
                self.view("#reply-id", Input).value = ""
            self.render_messages()

        self.run_command("send", args, sent)

    def on_data_table_row_selected(self, event: DataTable.RowSelected):
        key = event.row_key.value
        if event.data_table.id == "nodes-table":
            self.selected_node = key
            node = next(n for n in self.snap["nodes"] if n["id"] == key)
            self.view("#node-detail", Static).update(
                Text(
                    display(
                        json.dumps(
                            {
                                "name": node["name"],
                                "position": node["position"],
                                "metrics": node["metrics"],
                            },
                            indent=2,
                        )
                    )
                )
            )
        elif event.data_table.id == "channels-table":
            self.selected_channel = int(key)
            channel = next(c for c in self.snap["channels"] if c["index"] == int(key))
            self.view("#channel-name", Input).value = channel["name"]
        elif event.data_table.id == "settings-table":
            self.selected_setting = next(f for f in self.snap["fields"] if f["path"] == key)
            field = self.selected_setting
            self.view("#settings-detail", Static).update(
                Text(
                    display(
                        key
                        + "\n"
                        + (
                            "Choices: " + ", ".join(field["choices"])
                            if field["choices"]
                            else "Edit one value; all other settings in the group are preserved."
                        )
                    )
                )
            )
            self.view("#setting-value", Input).value = str(field["value"])
            self.view("#setting-review", Button).disabled = not field["editable"]

    def on_button_pressed(self, event: Button.Pressed):
        ident = event.button.id
        if ident == "connect":
            try:
                previous = self.initial_spec
                self.connect(
                    ConnectionSpec(
                        str(self.view("#transport", Select).value),
                        self.view("#target", Input).value.strip(),
                        previous.port if previous else 4403,
                        previous.timeout if previous else 20,
                    )
                )
            except MeshError as exc:
                self.error(exc)
        elif ident == "disconnect":
            self.action_disconnect()
        elif ident == "send":
            self.send_message()
        elif ident in {"telemetry", "traceroute", "position-request", "node-message", "favorite"}:
            if not self.selected_node:
                self.notify("Select a node row with Enter or click first.", severity="warning")
                return
            if ident == "node-message":
                try:
                    self.view("#conversation", Select).value = self.selected_node
                    self.action_messages()
                except Exception:
                    self.notify("Choose another node; you cannot message the local radio here.")
            elif ident == "favorite":
                node = next(n for n in self.snap["nodes"] if n["id"] == self.selected_node)
                self.ask_change(
                    "favorite",
                    {"to": self.selected_node, "enabled": not node["favorite"]},
                    f"Toggle favorite for {node['name']} on the connected radio?",
                )
            else:
                self.run_command(ident.replace("-", "_"), {"to": self.selected_node})
                self.view("#tabs", TabbedContent).active = "activity-tab"
        elif ident == "setting-review" and self.selected_setting:
            args = {
                "path": self.selected_setting["path"],
                "value": self.view("#setting-value", Input).value,
            }
            self.run_command(
                "config_preview",
                args,
                lambda preview: self.ask_change(
                    "config_set",
                    args,
                    f"{preview['path']}\n\n{preview['before']} → {preview['after']}\n\n"
                    "The radio may reboot or disconnect. Reconnect to verify the applied value.",
                ),
            )
        elif ident == "channel-rename" and self.selected_channel is not None:
            name = self.view("#channel-name", Input).value
            self.ask_change(
                "channel_rename",
                {"index": self.selected_channel, "name": name},
                f"Rename channel {self.selected_channel} to {name}? "
                "Changing a channel name can affect communication with other nodes.",
            )
        elif ident == "owner":
            args = {
                "name": self.view("#owner-name", Input).value,
                "short": self.view("#owner-short", Input).value,
            }
            self.ask_change(
                "owner", args, f"Set the local radio name to {args['name']} / {args['short']}?"
            )
        elif ident in {"reboot", "shutdown"}:
            self.ask_change(
                ident,
                {},
                f"Request radio {ident} in five seconds? This interrupts the radio connection.",
            )
