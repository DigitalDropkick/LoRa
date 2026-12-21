"""Keyboard-first terminal UI. All driver operations run away from Textual's event loop."""

from __future__ import annotations

import asyncio
import contextlib
import json
import math
import time
from collections import deque
from datetime import datetime

from rich.text import Text
from textual import on, work
from textual.app import App, ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import (
    Button,
    Collapsible,
    DataTable,
    Input,
    Label,
    RichLog,
    Select,
    Static,
    TabbedContent,
    TabPane,
)

from meshdeck.connection import Session, prepare_worker_runtime
from meshdeck.diagnostics import finite
from meshdeck.diagnostics_ui import DiagnosticsPane
from meshdeck.model import ConnectionSpec, MeshError, display, terminal_map
from meshdeck.navigation import Navigation
from meshdeck.observatory import power_state, power_text
from meshdeck.presentation import distance_bearing, heard_age


class Confirm(ModalScreen[bool]):
    DEFAULT_CSS = """
    Confirm { align: center middle; background: $background 70%; }
    Confirm > Vertical { width: 64; max-width: 96%; height: auto; max-height: 90%; padding: 1 2;
        border: thick $warning; background: $surface; }
    Confirm Horizontal { height: auto; align-horizontal: right; margin-top: 1; }
    Confirm Button { margin-left: 1; }
    """

    def __init__(self, text):
        super().__init__()
        self.text = text

    def compose(self):
        with Vertical():
            yield Label("Review before applying", markup=False)
            with VerticalScroll(classes="dialog-body"):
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


class HelpModal(ModalScreen[None]):
    """Release 2: ? Help overlay listing keys, symbols, colors, and evidence rules."""

    DEFAULT_CSS = """
    HelpModal { align: center middle; background: $background 75%; }
    HelpModal > Vertical { width: 76; max-width: 96%; height: auto; max-height: 90%; padding: 1 2;
        border: round #66e3b0; background: #101e26; }
    """

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Label("MeshDeck   /   Field guide", markup=False)
            with VerticalScroll(classes="dialog-body"):
                yield Static(
                    "MOVE AROUND\n"
                    "G or Ctrl+G Menu   Tab Next field   Shift+Tab Previous\n"
                    "Arrows Scroll   PgUp/PgDn Page   Enter Select\n"
                    "0 or h  Home     1  Messages   2  Nodes     3  Channels\n"
                    "4  Map          5  Settings   6  Device    7  Shell\n"
                    "8  Network      9  Activity   ?  This guide\n"
                    "l opens Rook and Solar history. c returns to controls.\n"
                    "Tab / Shift+Tab moves focus. Esc leaves a text field.\n"
                    "Ctrl+R refreshes, Ctrl+D disconnects, Ctrl+Q quits.\n\n"
                    "MESSAGES\n"
                    "m writes to the current conversation. r replies to the latest "
                    "incoming packet. Up / Down recalls sent text. Enter sends. "
                    "Drafts stay with each conversation until you quit.\n\n"
                    "NODES & SETTINGS\n"
                    "/ filters. Esc returns to the rows. Arrows select a node.\n"
                    "Enter or m opens a DM. t requests telemetry, p requests "
                    "position, r starts a trace and f reviews a favorite change.\n\n"
                    "NETWORK\n"
                    "F10 expands the focused panel. Esc restores it. Preview lists "
                    "targets locally. Starting or resuming a sweep transmits.\n\n"
                    "READING THE DATA\n"
                    "A cached node or heard packet does not prove a return path. "
                    "A channel ACK indicates a relay. A DM ACK does not prove "
                    "someone read the message. A timeout means no answer yet. "
                    "Zero hops is direct. MQTT indicates an internet path. "
                    "SNR below −5 dB is weak and below −12 dB is poor on this display.",
                    markup=False,
                )
            yield Button("Close (Esc)", id="close-help", variant="primary")

    def on_button_pressed(self, _event: Button.Pressed) -> None:
        self.dismiss(None)

    def key_escape(self) -> None:
        self.dismiss(None)


class MessageInput(Input):
    """Composer-only history bindings; printable keys remain ordinary input."""

    BINDINGS = [("up", "history_previous", "Previous"), ("down", "history_next", "Next")]

    def action_history_previous(self):
        self.app.move_message_history(-1)

    def action_history_next(self):
        self.app.move_message_history(1)


# Stable button IDs retain existing automation and the original number keys.
PAGES = [
    ("home", "Home", "Home", "Preview a sweep or open Nodes to inspect a radio"),
    ("messages", "Messages", "Chat", "m Write   r Reply   ↑↓ History   Enter Send"),
    (
        "nodes",
        "Nodes",
        "Nodes",
        "/ Find   Enter DM   t Telemetry   r Trace   p Position   f Favorite",
    ),
    ("radio", "Channels", "Radio", "Enter Select channel   Tab Edit name"),
    ("map", "Map", "Map", "Reported positions   Ctrl+R Refresh cache"),
    ("settings", "Settings", "Setup", "/ Filter   Enter Select   Tab Edit value"),
    ("device", "Device", "Device", "Tab Move between names and radio controls"),
    ("shell", "Shell", "Shell", "Enter Test selected script locally"),
    ("network", "Network", "Net", "n Panel   Arrows Scroll   x Expand/Restore   Enter Inspect"),
    ("activity", "Activity", "Log", "↑↓ Scroll   End Latest event"),
]
PANES = {
    name: {"radio": "channels", "network": "diagnostics"}.get(name, name) + "-tab"
    for name, *_ in PAGES
}


class MeshDeckApp(App):
    TITLE = "MeshDeck"
    SUB_TITLE = "Meshtastic terminal companion"
    BINDINGS = [
        ("ctrl+g", "navigate", "Menu"),
        ("f2", "navigate", "Menu"),
        ("g", "navigate", "Menu"),
        ("ctrl+q", "quit", "Quit"),
        ("ctrl+r", "refresh", "Refresh"),
        ("ctrl+d", "disconnect", "Disconnect"),
        ("0", "tab_home", "Home"),
        ("h", "tab_home", "Home"),
        ("?", "open_help", "Help"),
        ("1", "tab_messages", "Msg"),
        ("2", "tab_nodes", "Nodes"),
        ("3", "tab_channels", "Channels"),
        ("4", "tab_map", "Map"),
        ("5", "tab_settings", "Settings"),
        ("6", "tab_device", "Device"),
        ("7", "tab_shell", "Shell"),
        ("8", "tab_diagnostics", "Network"),
        ("9", "tab_activity", "Activity"),
        ("escape", "leave_field", "Back"),
        ("l", "live", "Live history"),
        ("f1", "open_help", "Help"),
        ("/", "focus_node_filter", "Filter"),
        ("m", "quick_message", "Compose"),
        ("t", "quick_telemetry", "Telemetry"),
        ("r", "quick_trace", "Trace"),
        ("p", "quick_position", "Pos"),
        ("f", "quick_favorite", "Fav"),
    ]
    CSS = """
    Screen { background: #09151f; color: #e4eef5; }
    .dialog-body { height: auto; max-height: 43vh; margin: 0; }
    HelpModal Button, Confirm Button { height: 1; border: none; margin-top: 1; }
    #header-bar, #connection-bar, .toolbar, #composer { height: 1; }
    #header-bar { background: #112738; color: #77e3c1; }
    #status { height: 1; width: 1fr; padding: 0 1; }
    #header-bar Button, .toolbar Button, #connection-bar Button, #composer Button,
    #five-nav Button, DiagnosticsPane Button {
        height: 1; min-width: 5; padding: 0 1; border: none;
    }
    Button.-default { background: #20394c; color: #dceaf5; }
    Button.-success { background: #64dfb9; color: #092637; }
    Button:focus, Button:hover { background: #a5d4ff; color: #09151f; text-style: bold; }
    #header-bar Button { padding: 0; }
    #menu-btn { background: #71e1c3; color: #09151f; text-style: bold; }
    #five-nav { layout: grid; grid-size: 10 1; grid-rows: 1; height: 1; background: #142735; }
    Screen.narrow #five-nav { grid-size: 5 2; height: 2; }
    #five-nav Button { width: 1fr; padding: 0; background: #142735; color: #aec7dc; }
    #five-nav Button.current { background: #235248; color: #96ffdc; text-style: bold; }
    #five-nav Button:hover, #five-nav Button:focus { background: #345978; color: white; }
    #tabs > ContentTabs { display: none; }
    DiagnosticsPane Collapsible { margin: 0; padding: 0; border: none; }
    DiagnosticsPane CollapsibleTitle { padding: 0; }
    DiagnosticsPane .diag-line Button { padding: 0; }
    Screen.compact #diag-subnav { layout: grid; grid-size: 4 2; grid-rows: 1; height: 2; }
    Screen.compact #diag-subnav Button { width: 1fr; }
    #guide { height: 1; padding: 0 1; background: #112738; color: #add7f7; }
    #connection-bar.collapsed { display: none; }
    #transport { width: 16; }
    Input, Input:focus, SelectCurrent, Select:focus > SelectCurrent {
        height: 1; border: none; padding: 0 1; background: #142c3b; color: #e8f5ff;
    }
    Input:focus, Select:focus > SelectCurrent { background: #214660; }
    Input > .input--placeholder { color: #9db7ca; }
    Select { height: 1; }
    #target, .toolbar Input, #conversation, #message { width: 1fr; }
    TabbedContent { height: 1fr; }
    TabPane { padding: 1 1; }
    Screen.short TabPane { padding: 0 1; }
    .toolbar Button, #composer Button { margin-left: 1; }
    #reply-id { width: 14; margin-left: 1; }
    #messages-log { height: 1fr; border: round #285064; padding: 0 1; }
    #byte-count { height: auto; color: #acccdc; }
    #nodes-table, #channels-table, #settings-table, #activity-log { height: 1fr; }
    DataTable { background: #09151f; scrollbar-size: 1 1; }
    DataTable > .datatable--header { background: #193649; color: #9fdcff; text-style: bold; }
    DataTable > .datatable--even-row { background: #0d1d29; }
    DataTable > .datatable--cursor { background: #29516b; color: white; text-style: bold; }
    Screen.wide #node-info { height: 5; }
    #node-info { height: 3; background: #102737; padding: 0 1; scrollbar-size: 1 1; }
    #node-detail { height: auto; }
    #node-actions Button, #home-actions Button { width: 1fr; padding: 0; margin: 0; }
    #settings-detail { height: auto; color: #aad0e5; }
    #setting-help { height: 3; }
    .hint { height: auto; margin: 1 0; color: #a1bfd4; }
    #map-view { height: auto; color: #87eaca; }
    #device-content { padding: 1; }
    #device-content Input { margin-bottom: 1; }
    #device-info { height: auto; margin-bottom: 1; }
    #channel-name { width: 1fr; }
    #shell-summary { height: auto; min-height: 3; color: #66e3b0; }
    #scripts-table { height: 7; min-height: 4; }
    #shell-preview { height: 8; border: round #244a54; }
    #shell-audit { height: 8; border: round #244a54; }
    #shell-content { height: 1fr; }
    #shell-refresh { min-width: 10; }
    #shell-test { width: 1fr; }
    #home-tiles, #home-needs-you, #home-recent {
        height: auto; border: round #285064; padding: 0 1; border-title-color: #7fd7ff;
    }
    #home-tiles { background: #0e2532; color: #9af3d6; border-title-color: #85e6c5; }
    #home-needs-you { border-title-color: #ffd291; }
    #home-actions { margin: 1 0; }
    Screen.short #home-actions { margin: 0; }
    Screen.compact .toolbar Button, Screen.compact #composer Button { padding: 0; }
    Screen.compact #reply-id { width: 11; }
    Screen.compact #connection-bar { layout:grid; grid-size:2 2; grid-rows:1; height:2; }
    Screen.compact #connection-bar > * {width:1fr;}
    Screen.compact #header-bar Button {min-width:4;}
    Screen.compact #header-bar #status {min-width:0;}
    Screen.tiny #five-nav {grid-size: 4 3; height:3;}
    Screen.tiny #header-bar #status {display:none;}
    Screen.tiny #header-bar Button {width:1fr;}
    Screen.tiny #byte-count {max-height:1;}
    Screen.tiny .hint {max-height:2;margin:0;}
    Screen.tiny #node-actions { layout:grid; grid-size:3 2;grid-rows:1;height:2;}
    Screen.tiny #node-info {height:2;}
    Screen.tiny #node-actions Button {min-width:4;}
    Screen.tiny #diag-subnav {grid-size:3 3;height:3;}
    Screen.compact #connection-bar.collapsed {display:none;}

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
        self.note_target = None
        self.selected_channel = None
        self.selected_setting = None
        self.last_messages = None
        self.root_screen = None
        self.shell_state = {}
        self.shell_refreshing = False
        self.shell_refresh_pending = False
        self.selected_script = None
        self.message_history = deque(maxlen=25)
        self.history_index = None
        self.history_draft = ""
        self.unread_messages = 0
        self.nodes_7d_only = True
        self.size_class = "regular"
        self.viewport = self.size
        self.drafts = {}
        self.draft_key = None
        self.conversations = []
        self.choose_default = True
        self.note_drafts = {}

    def activate_tab(self, pane_id):
        tabs = self.view("#tabs", TabbedContent)
        if tabs.active != pane_id:
            # Hide a pane only after releasing its focus. Otherwise Textual can
            # focus another child of that pane and immediately select it again.
            self.set_focus(None)
            tabs.active = pane_id
            if pane_id in ("nodes-tab", "settings-tab", "channels-tab"):
                self.view("#" + pane_id.removesuffix("-tab") + "-table").focus()

        if pane_id == "diagnostics-tab":
            self.view("#diagnostics", DiagnosticsPane).focus_panel()
            return
        focus = {
            "messages-tab": "#messages-log",
            "home-tab": "#home-scroll",
            "activity-tab": "#activity-log",
            "device-tab": "#device-content",
            "shell-tab": "#shell-content",
            "map-tab": "#map-tab VerticalScroll",
        }.get(pane_id)
        if focus:
            self.view(focus).focus()

    def on_resize(self, event) -> None:
        self.viewport = event.size
        w, h = event.size.width, event.size.height
        cls = "compact" if w < 70 else ("regular" if w < 120 else "wide")
        self.size_class = cls
        if self.root_screen is not None:
            self.root_screen.set_class(w < 70, "compact")
            self.root_screen.set_class(70 <= w < 120, "regular")
            self.root_screen.set_class(w >= 120, "wide")
            self.root_screen.set_class(h < 30, "short")
            self.root_screen.set_class(w < 120, "narrow")
            self.root_screen.set_class(w < 45, "tiny")
            self.update_navigation()
            self.view("#queue-send", Button).label = "Queue" if w < 70 else "Queue until heard"
            self.view("#toggle-conn-btn", Button).label = "Link" if w < 70 else "Connection"
            self.view("#home-preview-sweep", Button).label = (
                "Preview" if w < 70 else "Preview sweep"
            )
            self.view("#home-resume-sweep", Button).label = "Resume" if w < 70 else "Resume sweep"
            self.view("#telemetry", Button).label = "Metrics" if w < 70 else "Telemetry"
            self.render_map()
            self.update_composer_hint()
            if self.snap:
                self.render_connection_status()
                if self.view("#tabs", TabbedContent).active == "home-tab":
                    self.render_home()

    def render_map(self):
        if self.snap:
            self.view("#map-view", Static).update(
                Text(
                    terminal_map(
                        self.snap["nodes"],
                        width=max(20, min(100, self.viewport.width - 8)),
                        height=max(8, min(32, self.viewport.height - 11)),
                    )
                )
            )

    def update_navigation(self):
        active = self.view("#tabs", TabbedContent).active
        for i, (name, title, short, hint) in enumerate(PAGES):
            button = self.view("#nav-" + name, Button)
            selected = PANES[name] == active
            button.set_class(selected, "current")
            label = short if self.size_class == "compact" else title
            if name == "messages" and self.unread_messages:
                label = f"Msg {min(99, self.unread_messages)}"
            button.label = f"{i} {label}"
            button.tooltip = title + "  ·  " + hint
            if selected:
                if self.viewport.width < 70:
                    hint = {
                        "nodes": "/ Find  m DM  t Data  r Trace  p Pos  f Fav",
                        "home": "Preview a sweep or inspect nearby nodes",
                    }.get(name, hint)
                self.view("#guide", Static).update(
                    hint
                    + (
                        "    ·    ? Help   ^R Refresh   ^Q Quit"
                        if self.viewport.width >= 110
                        else ""
                    )
                )

    def action_live(self):
        from meshdeck.live_ui import LiveScreen, station_ids

        try:
            stations = station_ids()
        except (MeshError, ValueError, OSError, KeyError, TypeError):
            self.notify("Live history needs Rook and Solar in station.toml.")
            return
        self.push_screen(LiveScreen(self.store.root / "history.sqlite3", stations))

    def action_navigate(self):
        if self.screen is not self.root_screen:
            return
        items = [(title, pane) for pane, title, *_ in PAGES]
        items.extend(
            [
                ("Live history", "live"),
                ("Connection selector", "connection"),
                ("Network known nodes", "known"),
                ("Network route tests", "tests"),
                ("Network route detail", "routes"),
                ("Command palette", "commands"),
                ("Help", "help"),
            ]
        )
        self.push_screen(Navigation(items), self.menu_choice)

    def menu_choice(self, key):
        if key in PANES:
            self.activate_tab(PANES[key])
        elif key == "live":
            self.action_live()
        elif key == "connection":
            self.view("#connection-bar").remove_class("collapsed")
            self.view("#transport").focus()
        elif key == "commands":
            self.action_command_palette()
        elif key == "help":
            self.action_open_help()
        elif key in ("known", "tests", "routes"):
            self.activate_tab("diagnostics-tab")
            pane = self.view("#diagnostics", DiagnosticsPane)
            kind = {"known": "node", "tests": "test", "routes": "route"}[key]
            if pane.maximized != kind:
                pane.expand_panel(kind)

    def action_tab_activity(self):
        self.activate_tab("activity-tab")

    def action_leave_field(self):
        if isinstance(self.focused, Input):
            target = {"node-filter": "nodes", "setting-filter": "settings"}.get(self.focused.id)
            self.set_focus(self.view("#" + target + "-table") if target else None)
        else:
            self.set_focus(None)

    def action_open_help(self):
        self.push_screen(HelpModal())

    def action_tab_home(self):
        self.activate_tab("home-tab")

    def action_tab_radio(self):
        self.activate_tab("channels-tab")

    def action_tab_diagnostics(self):
        self.activate_tab("diagnostics-tab")

    def action_tab_messages(self):
        self.activate_tab("messages-tab")

    def action_tab_nodes(self):
        self.activate_tab("nodes-tab")

    def action_tab_channels(self):
        self.activate_tab("channels-tab")

    def action_tab_map(self):
        self.activate_tab("map-tab")

    def action_tab_settings(self):
        self.activate_tab("settings-tab")

    def action_tab_device(self):
        self.activate_tab("device-tab")

    def action_tab_shell(self):
        self.activate_tab("shell-tab")

    def action_focus_node_filter(self):
        if self.view("#tabs", TabbedContent).active == "settings-tab":
            self.view("#setting-filter", Input).focus()
        elif self.view("#tabs", TabbedContent).active == "nodes-tab":
            self.view("#node-filter", Input).focus()

    def action_quick_message(self):
        if self.view("#tabs", TabbedContent).active == "messages-tab":
            self.view("#message", Input).focus()
            return
        if self.selected_node not in {value for _, value in self.conversations}:
            self.notify("Select another node for a direct message.", severity="warning")
            return
        self.view("#conversation", Select).value = self.selected_node
        self.conversation_changed()
        self.action_messages()

    def check_action(self, action, parameters):
        if action.startswith("quick_") and self.view_available():
            active = self.view("#tabs", TabbedContent).active
            return active == "nodes-tab" or (
                active == "messages-tab" and action in {"quick_trace", "quick_message"}
            )
        return super().check_action(action, parameters)

    def action_quick_telemetry(self):
        if not self.selected_node:
            self.notify("Select a node row first.", severity="warning")
            return
        self.run_command("telemetry", {"to": self.selected_node})
        self.activate_tab("activity-tab")

    def action_quick_trace(self):
        if self.view("#tabs", TabbedContent).active == "messages-tab":
            self.reply_latest()
            return
        if not self.selected_node:
            self.notify("Select a node row first.", severity="warning")
            return
        self.run_command("traceroute", {"to": self.selected_node})
        self.activate_tab("diagnostics-tab")

    def action_quick_position(self):
        if not self.selected_node:
            self.notify("Select a node row first.", severity="warning")
            return
        self.run_command("position_request", {"to": self.selected_node})
        self.activate_tab("activity-tab")

    def action_quick_favorite(self):
        if not self.selected_node:
            self.notify("Select a node row first.", severity="warning")
            return
        node = next(
            (n for n in self.snap.get("nodes", []) if n.get("id") == self.selected_node), None
        )
        if node:
            self.ask_change(
                "favorite",
                {"to": self.selected_node, "enabled": not node.get("favorite", False)},
                f"Toggle favorite for {node.get('name', self.selected_node)} "
                "on the connected radio?",
            )

    def compose(self) -> ComposeResult:
        with Horizontal(id="header-bar"):
            yield Button(
                "G Menu", id="menu-btn", tooltip="Navigation · G or Ctrl+G. Commands · Ctrl+P"
            )
            yield Button("L Live", id="open-live", tooltip="Rook and Solar history")
            yield Static(
                "Disconnected · Choose a USB port, or select Demo to explore.", id="status"
            )
            yield Button("Connection", id="toggle-conn-btn")
            yield Button("? Help", id="help-btn")
        with Horizontal(id="five-nav"):
            for name, title, *_ in PAGES:
                yield Button(title, id="nav-" + name)
        with Horizontal(id="connection-bar"):
            yield Select(
                [
                    ("Daemon (24/7)", "socket"),
                    ("USB serial", "serial"),
                    ("Wi-Fi / TCP", "tcp"),
                    ("Bluetooth", "ble"),
                    ("Demo", "demo"),
                ],
                value=self.initial_spec.kind if self.initial_spec else "socket",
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
        with TabbedContent(initial="messages-tab", id="tabs"):
            with TabPane("Home", id="home-tab"):
                with VerticalScroll(id="home-scroll"):
                    yield Static(
                        "Connect to a radio to see the mesh.",
                        id="home-tiles",
                        markup=False,
                    )
                    with Horizontal(classes="toolbar", id="home-actions"):
                        yield Button("Resume sweep", id="home-resume-sweep", disabled=True)
                        yield Button("Preview sweep", id="home-preview-sweep")
                        yield Button("Nodes", id="home-open-nodes")
                        yield Button("Network", id="home-open-network")
                    yield Static(
                        "Connect to see recommendations.", id="home-needs-you", markup=False
                    )
                    yield Static("No recent activity.", id="home-recent", markup=False)
            with TabPane("Messages", id="messages-tab"):
                with Horizontal(classes="toolbar"):
                    yield Select([], prompt="Connect to choose a conversation", id="conversation")
                    yield Input(placeholder="Reply ID", id="reply-id")
                    yield Button("Reply", id="reply-selected-btn")
                yield RichLog(id="messages-log", wrap=True, markup=False, max_lines=2000)
                yield Static(
                    "0 / 233 bytes · Acknowledgments are not read receipts.", id="byte-count"
                )
                with Horizontal(id="composer"):
                    yield MessageInput(
                        placeholder="Write a message…",
                        id="message",
                    )
                    yield Button("Send", variant="success", id="send")
                    yield Button("Queue until heard", id="queue-send")
            with TabPane("Nodes", id="nodes-tab"):
                with Horizontal(classes="toolbar"):
                    yield Input(placeholder="/ Find name or ID", id="node-filter")
                    yield Button("Last 7 days", id="nodes-7d-btn")
                    yield Button("Map (4)", id="nodes-map-btn")
                yield DataTable(id="nodes-table", cursor_type="row")
                with VerticalScroll(id="node-info"):
                    yield Static("Select a node for details and actions.", id="node-detail")
                with Horizontal(classes="toolbar", id="node-actions"):
                    yield Button("Message", id="node-message")
                    yield Button("Telemetry", id="telemetry")
                    yield Button("Trace", id="traceroute")
                    yield Button("Position", id="position-request")
                    yield Button("Favorite", id="favorite")
                with Horizontal(classes="toolbar"):
                    yield Input(
                        placeholder="Private local note",
                        id="node-note-input",
                        max_length=500,
                        disabled=True,
                    )
                    yield Button("Save note", id="node-note-save", disabled=True)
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
                    yield Button("Rename", id="channel-rename", disabled=True)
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
                with VerticalScroll(id="setting-help"):
                    yield Static(
                        "Select a setting. Changes show a preview before you apply them.",
                        id="settings-detail",
                    )
                with Horizontal(classes="toolbar"):
                    yield Input(placeholder="New value", id="setting-value")
                    yield Button("Review change", id="setting-review", disabled=True)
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
            with TabPane("Shell", id="shell-tab"):
                with VerticalScroll(id="shell-content"):
                    yield Static(
                        "Connect through the daemon to inspect the Shell Bridge.",
                        id="shell-summary",
                    )
                    with Horizontal(classes="toolbar"):
                        yield Button("Refresh", id="shell-refresh")
                        yield Button("Test Script in Sandbox", id="shell-test", disabled=True)
                    yield DataTable(id="scripts-table", cursor_type="row")
                    yield Label("Local sandbox preview — no RF transmission", markup=False)
                    yield RichLog(id="shell-preview", markup=False, wrap=True, max_lines=300)
                    yield Label("Shell audit — metadata only", markup=False)
                    yield RichLog(id="shell-audit", markup=False, wrap=True, max_lines=500)
            with TabPane("Network", id="diagnostics-tab"):
                yield DiagnosticsPane()
            with TabPane("Activity", id="activity-tab"):
                yield Static(
                    "Received events and request results. Admin payloads and keys are hidden.",
                    classes="hint",
                )
                yield RichLog(id="activity-log", markup=False, wrap=True, max_lines=1000)
        yield Static("", id="guide", markup=False)

    def on_mount(self):
        self.root_screen = self.screen
        for table in self.query(DataTable):
            table.zebra_stripes = True
        for ident, title in (
            ("tiles", "Mesh now"),
            ("needs-you", "Needs attention"),
            ("recent", "Recent activity"),
        ):
            self.view("#home-" + ident).border_title = title
        self.update_navigation()
        self.conversation_changed()
        self.view("#nodes-table", DataTable).add_columns(
            "Name", "ID", "Distance", "Hops", "Auth", "SNR", "Heard"
        )
        self.view("#channels-table", DataTable).add_columns(
            "Index", "Name", "Role", "Encryption", "MQTT up/down"
        )
        settings = self.view("#settings-table", DataTable)
        settings.add_column("Setting", width=29)
        settings.add_columns("Value", "Editable")
        self.view("#scripts-table", DataTable).add_columns("Run Word", "Language", "Shorthand")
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
        status = self.view("#status", Static)
        status.update(Text(display(text), no_wrap=True, overflow="ellipsis"))
        status.tooltip = Text(display(text))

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
        self.reset_radio_view()
        try:
            if self.session:
                await asyncio.to_thread(self.session.close)
            from platformdirs import user_data_path, user_state_path

            local_socket = user_state_path("meshdeck", appauthor=False) / "meshdeck.sock"
            shared = (
                spec.kind in {"socket", "daemon"}
                and (not spec.target or spec.target == str(local_socket))
                and self.store.root == user_data_path("meshdeck", appauthor=False)
            )
            session = Session(spec, self.store, mirror_events=not shared)
            self.session = session
            snapshot = await asyncio.to_thread(session.start)
            if generation != self.generation:
                await asyncio.to_thread(session.close)
                return
            self.view("#connection-bar").set_class(session.connected, "collapsed")
            self.snap = snapshot
            self.shell_state = snapshot.get("shell_status", {})
            self.unread_messages = 0
            self.update_unread_label()
            self.render_snapshot()
            self.refresh_shell_status()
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
        local_rpc = (
            operation in {"shell_status", "shell_test_script", "sweep"} and self.daemon_session()
        )
        if not self.session or (not self.session.connected and not local_rpc):
            self.notify("Connect to a radio first.", severity="warning")
            return
        self.busy = True
        generation = self.generation
        if operation == "traceroute":
            args = dict(args or {})
            args.setdefault("label", self.view("#diagnostics", DiagnosticsPane).active_label)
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

    def daemon_session(self):
        return self.session is not None and self.session.spec.kind in {"socket", "daemon"}

    @work(group="shell-status")
    async def refresh_shell_status(self):
        if not self.view_available() or self.shell_refreshing:
            return
        if self.busy:
            # A local script can occupy this IPC client's handler longer than a
            # status request deadline. Defer instead of queuing behind that job.
            self.shell_refresh_pending = True
            return
        self.shell_refresh_pending = False
        if not self.daemon_session():
            self.shell_state = {"sandbox": "Connect through Daemon (24/7) for Shell controls."}
            self.render_shell_status()
            return
        session, generation = self.session, self.generation
        self.shell_refreshing = True
        try:
            result = await asyncio.to_thread(session.call, "shell_status")
            if generation == self.generation and session is self.session:
                self.shell_state = result if isinstance(result, dict) else {}
                self.render_shell_status()
        except (MeshError, OSError):
            if generation == self.generation:
                self.shell_state = {"sandbox": "Shell RPC unavailable; check the daemon version."}
                self.render_shell_status()
        finally:
            self.shell_refreshing = False

    def render_shell_status(self):
        if not self.view_available():
            return
        state = self.shell_state
        armed = "ARMED" if state.get("execution_enabled") else "DISABLED"
        counters = state.get("audit", {})
        rejected = state.get("rejected", counters.get("rejected", 0))
        full = state.get("queue_full", counters.get("queue_full", 0))
        banner = (
            f"🔒 Shell: {armed} · Pinned: {state.get('pinned_node') or 'none'} · "
            f"Fingerprint: {state.get('fingerprint_prefix') or '—'}\n"
            f"Sandbox: {state.get('sandbox') or 'unknown'}\n"
            f"Ledger: {state.get('ledger_count', 0)} · Queue: {state.get('queue_size', 0)} · "
            f"Rejected: {rejected} · Queue full: {full}"
        )
        self.view("#shell-summary", Static).update(Text(display(banner)))
        table = self.view("#scripts-table", DataTable)
        table.clear()
        names = []
        for item in state.get("scripts", []):
            name = item.get("name", "")
            if not name:
                continue
            table.add_row(
                Text(display(name)),
                Text(display(item.get("language", ""))),
                Text(display(f"!sh .{name}")),
                key=name,
            )
            names.append(name)
        if self.selected_script not in names:
            self.selected_script = names[0] if names else None
        if self.selected_script:
            table.move_cursor(row=names.index(self.selected_script), animate=False)
        self.view("#shell-test", Button).disabled = (
            not self.daemon_session() or not state.get("sandbox_ok") or not self.selected_script
        )
        self.render_connection_status()
        self.update_composer_hint()

    def test_selected_script(self):
        if not self.selected_script or not self.daemon_session():
            self.notify("Select a script while connected through the daemon.", severity="warning")
            return
        if not self.shell_state.get("sandbox_ok"):
            self.notify("The daemon sandbox is unavailable.", severity="warning")
            return
        self.run_command(
            "shell_test_script", {"name": self.selected_script}, self.render_shell_test
        )

    def render_shell_test(self, result):
        preview = self.view("#shell-preview", RichLog)
        preview.clear()
        preview.write(
            Text(
                f"Exit: {result.get('exit_code')} · "
                f"Output: {result.get('byte_length', 0)} UTF-8 bytes · "
                f"{len(result.get('chunks', []))} RF packet(s) · local test only"
            )
        )
        preview.write(Text("Sandbox stdout/stderr:"))
        preview.write(Text(display(result.get("output", ""))))
        preview.write(Text("Exact LoRa packet preview:"))
        for chunk in result.get("chunks", []):
            preview.write(Text(display(chunk)))
        # Script output stays in this local preview, never the generic activity/audit stream.

    def render_shell_event(self, event):
        fields = {
            key: event.get(key)
            for key in (
                "timestamp",
                "sender",
                "request_id",
                "category",
                "outcome",
                "exit_code",
                "chunk_count",
            )
        }
        self.view("#shell-audit", RichLog).write(
            Text(display(json.dumps(fields, ensure_ascii=False)))
        )

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted):
        key = event.row_key.value
        if event.data_table.id in ("settings-table", "channels-table"):
            table = event.data_table
            if not table.is_valid_row_index(table.cursor_row):
                return
            row = table.coordinate_to_cell_key(table.cursor_coordinate).row_key.value
            if (
                table.id == "settings-table"
                and self.selected_setting
                and self.selected_setting["path"] != row
            ):
                self.selected_setting = None
                self.view("#setting-review", Button).disabled = True
                self.view("#setting-value", Input).value = ""
                self.view("#settings-detail", Static).update("Enter selects a setting for review.")
            if (
                table.id == "channels-table"
                and self.selected_channel is not None
                and str(self.selected_channel) != row
            ):
                self.selected_channel = None
                self.view("#channel-rename", Button).disabled = True
                self.view("#channel-name", Input).value = ""
        elif event.data_table.id == "nodes-table":
            table = event.data_table
            if table.is_valid_row_index(table.cursor_row):
                # Row highlights can arrive after a filter or snapshot rebuilt the table.
                self.select_node(
                    table.coordinate_to_cell_key(table.cursor_coordinate).row_key.value
                )
        elif event.data_table.id == "scripts-table":
            self.selected_script = key
            self.view("#shell-test", Button).disabled = not (
                self.daemon_session() and self.shell_state.get("sandbox_ok") and key
            )

    def ask_change(self, operation, args, description, callback=None):
        generation = self.generation
        draft_key = self.draft_key

        def apply(confirmed):
            if not confirmed:
                return
            if operation == "send" and (
                self.draft_key != draft_key or self.view("#message", Input).value != args["text"]
            ):
                self.notify("Conversation changed. Review the message again.", severity="warning")
                return
            if generation != self.generation:
                self.notify("Connection changed. Review the change again.", severity="warning")
                return
            self.run_command(operation, args, callback)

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
            self.refresh_shell_status()

    def reset_radio_view(self):
        self.snap = {}
        self.choose_default = True
        self.unread_messages = 0
        self.update_unread_label()
        self.shell_state = {}
        self.conversations = []
        self.view("#conversation", Select).set_options([])
        self.conversation_changed()
        self.last_messages = None
        self.view("#connection-bar").remove_class("collapsed")
        self.view("#diagnostics", DiagnosticsPane).reset_session()
        for ident in ("owner-name", "owner-short", "channel-name", "setting-value"):
            self.view("#" + ident, Input).value = ""
        self.selected_channel = self.selected_setting = None
        self.view("#channels-table", DataTable).clear()
        self.view("#channel-rename", Button).disabled = True
        self.view("#home-resume-sweep", Button).disabled = True
        self.render_settings()
        self.render_nodes()
        self.render_shell_status()
        for ident in ("messages-log", "shell-preview", "shell-audit", "activity-log"):
            self.view("#" + ident, RichLog).clear()
        for ident in ("device-info", "map-view", "home-tiles", "home-needs-you", "home-recent"):
            self.view("#" + ident, Static).update("Connect to load radio data.")

    def accept_snapshot(self, snapshot):
        if self.snap and snapshot.get("scope") and snapshot.get("scope") != self.snap.get("scope"):
            self.reset_radio_view()
        self.snap = snapshot
        if isinstance(snapshot.get("shell_status"), dict):
            self.shell_state = snapshot["shell_status"]
            self.render_shell_status()
        self.render_snapshot()

    def action_messages(self):
        self.activate_tab("messages-tab")
        self.view("#message", Input).focus()

    @work
    async def action_disconnect(self):
        self.generation += 1
        if self.session:
            await asyncio.to_thread(self.session.close)
        self.reset_radio_view()
        self.status("Disconnected · Reconnect when ready.")

    async def on_unmount(self):
        self.poll_timer.stop()
        self.refresh_timer.stop()
        if self.session:
            await asyncio.to_thread(self.session.close)

    def render_snapshot(self):
        if not self.view_available():
            return
        self.render_connection_status()
        self.render_home()
        select = self.view("#conversation", Select)
        old = select.value
        first = self.choose_default
        self.choose_default = False
        options = [
            (f"CH {c['index']} · {display(c['name'])}", f"ch:{c['index']}")
            for c in self.snap["channels"]
            if c["role"] != "DISABLED"
        ] + [(f"DM · {display(n['name'])}", n["id"]) for n in self.snap["nodes"] if not n["local"]]
        if self.conversations != options:
            self.conversations = options
            values = {v for _, v in options}
            with select.prevent(Select.Changed):
                select.set_options([(Text(label), v) for label, v in options])
                if old in values:
                    select.value = old
                elif first and options and options[0][1].startswith("ch:"):
                    select.value = options[0][1]
                else:
                    select.prompt = "Choose a conversation"
            self.conversation_changed()
        self.render_nodes()
        table = self.view("#channels-table", DataTable)
        table.clear()
        channels = self.snap["channels"]
        if not any(
            c["index"] == self.selected_channel and c["role"] != "DISABLED" for c in channels
        ):
            self.selected_channel = None
            self.view("#channel-rename", Button).disabled = True
            self.view("#channel-name", Input).value = ""
        for channel in channels:
            table.add_row(
                str(channel["index"]),
                Text(display(channel["name"])),
                channel["role"],
                channel["encryption"],
                f"{channel['uplink']} / {channel['downlink']}",
                key=str(channel["index"]),
            )
        if self.selected_channel is not None:
            table.move_cursor(row=table.get_row_index(str(self.selected_channel)), animate=False)
        self.render_settings()
        self.render_map()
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

    def render_connection_status(self):
        if not self.snap or not self.session:
            return
        mode = "DEMO" if self.snap.get("demo") else self.session.spec.kind.upper()
        nodes = self.snap.get("nodes", [])
        now = time.time()
        from meshdeck.observatory import recently_heard_count

        obs_map = (
            self.store.diagnostic_observations(self.snap["scope"]) if self.snap.get("scope") else {}
        )
        recent = recently_heard_count(nodes, obs_map, window=3600, now=now)
        own = next((node for node in nodes if node.get("local")), {})
        armed = "ARMED" if self.shell_state.get("execution_enabled") else "DISABLED"
        mqtt = self.snap.get("mqtt_proxy", "unknown")
        from meshdeck.ui_format import fmt_percent, fmt_time

        own_m = own.get("metrics") or {}
        ch_str = fmt_percent(own_m.get("channelUtilization"))
        short_nm = own.get("short_name") or own.get("name") or self.snap.get("local_id", "RADIO")
        identity = f"● {mode} {short_nm}"
        info = f"Shell: {armed}  MQTT: {mqtt}"
        detail = f"{recent}/{len(nodes)} in 1h  Ch {ch_str}  {fmt_time(now, now=now)}"
        full = f"{identity}  {info}  {detail}"
        if self.viewport.width < 78:
            self.status(f"{identity}  {armed}" if armed == "ARMED" else identity)
        elif self.viewport.width < 115:
            self.status(f"{identity}  {info}")
        else:
            self.status(full)
        self.view("#status").tooltip = Text(display(full))

    def render_home(self):
        if not self.view_available() or not self.snap:
            return
        from meshdeck.advisor import next_actions
        from meshdeck.observatory import recently_heard_count
        from meshdeck.sweeps import load_sweep
        from meshdeck.ui_format import (
            fmt_count_of,
            fmt_percent,
            fmt_time,
            fmt_voltage,
        )

        scope = (
            (self.session.scope if self.session else None)
            or self.snap.get("scope")
            or "radio:local"
        )
        nodes = self.snap.get("nodes", [])
        now = time.time()
        hist = self.store.diagnostic_history(scope, limit=500) if scope else []
        obs = self.store.observation_history(scope, limit=500) if scope else []
        diag_obs = self.store.diagnostic_observations(scope) if scope else {}
        lks = self.store.link_rows(scope) if scope else []
        dels = self.store.delivery_tests(scope, limit=200) if scope else []
        sw = (
            load_sweep(self.store, scope)
            if scope
            else {"state": "idle", "completed": 0, "remaining": 0}
        )
        self.view("#home-resume-sweep", Button).disabled = not (
            self.daemon_session() and sw["state"] == "paused"
        )
        nxt = next_actions(nodes, hist, obs, diag_obs, lks, dels, scope=scope, now=now)

        needs_lines = []
        if sw.get("state") == "paused":
            needs_lines.append(
                f"▸ Sweep paused, {sw.get('remaining', 0)} of {sw.get('total', 0)} left"  # noqa: E501
            )
        q_sum = self.store.queue_summary(scope, now=now) if scope else {"queued": 0}
        if q_sum.get("queued", 0) > 0:
            needs_lines.append(f"▸ {q_sum['queued']} message(s) waiting in send-when-heard queue")
        for act in (nxt.get("actions") or [])[:5]:
            needs_lines.append(
                f"▸ {act.get('title') or act.get('summary')} — {act.get('reason', '')}"
            )
        needs_body = "\n".join(needs_lines[:5]) if needs_lines else "Nothing needs you right now."
        with contextlib.suppress(LookupError, ValueError, TypeError, AttributeError):
            self.view("#home-needs-you", Static).update(Text(display(needs_body)))

        own = next((n for n in nodes if n.get("local")), {})
        own_m = own.get("metrics") or {}
        rec_cnt = recently_heard_count(nodes, diag_obs, window=3600, now=now)
        ans_runs = [r for r in hist if r.get("state") in {"responded", "late-response"}]
        ans_nodes = len({r.get("destination") for r in ans_runs})
        lrep = (
            self.store.links_report(scope, now=now)
            if scope
            else {"backbone": [], "critical_nodes": []}
        )
        bb_cnt = len(lrep.get("backbone") or [])
        cr_cnt = len(lrep.get("critical_nodes") or [])
        ch_p = fmt_percent(own_m.get("channelUtilization"))
        v_str = fmt_voltage(own_m.get("voltage"))
        power = power_state(own_m)
        pwr_str = "ext pwr" if power["external_power"] else fmt_percent(power["battery_percent"])
        sep = "\n" if self.viewport.width < 76 else "     "
        tiles_text = (
            f"Heard in 1h   {rec_cnt} / {len(nodes)}{sep}Responding   {ans_nodes} nodes"
            f" · {fmt_count_of(len(ans_runs), len(hist))} tests\n"
            f"Backbone      {bb_cnt} links · {cr_cnt} critical{sep}Channel   {ch_p}\n"
            f"Power         {pwr_str} · {v_str}{sep}Queue   {q_sum.get('queued', 0)} waiting"
            f" · Sweep {sw['state']}"
        )
        with contextlib.suppress(LookupError, ValueError, TypeError, AttributeError):
            self.view("#home-tiles", Static).update(Text(display(tiles_text)))

        names = {n["id"]: n.get("name", n["id"]) for n in nodes}
        rec_events = []
        for m in self.store.history(scope, limit=10) if scope else []:
            who = (
                "You"
                if m.get("direction") == "out"
                else names.get(m.get("sender"), m.get("sender"))
            )
            rec_events.append(
                (
                    float(m.get("time") or 0),
                    f"{fmt_time(m.get('time'), now=now)}  {who}: {m.get('text', '')[:42]}  ({m.get('status')})",  # noqa: E501
                )
            )
        for r in ans_runs[:8]:
            t_ev = float(r.get("response_time") or r.get("requested") or 0)
            rec_events.append(
                (
                    t_ev,
                    f"{fmt_time(t_ev, now=now)}  Route test to {names.get(r.get('destination'), r.get('destination'))} answered",  # noqa: E501
                )
            )
        rec_events.sort(key=lambda x: -x[0])
        rec_body = (
            "\n".join(line for _, line in rec_events[:12]) if rec_events else "No recent activity."
        )
        with contextlib.suppress(LookupError, ValueError, TypeError, AttributeError):
            self.view("#home-recent", Static).update(Text(display(rec_body)))

    def render_nodes(self):
        table = self.view("#nodes-table", DataTable)
        query = self.view("#node-filter", Input).value.lower()
        table.clear()
        nodes = self.snap.get("nodes", [])
        base = next((node for node in nodes if node.get("local")), {})
        visible = []
        now = time.time()
        for node in nodes:
            if self.nodes_7d_only and not node.get("local"):
                last_heard = node.get("last_heard")
                if not finite(last_heard) or not 0 <= now - last_heard <= 7 * 86400:
                    continue
            if query not in f"{node['id']} {node['name']} {node.get('short_name', '')}".lower():
                continue
            name = ("★ " if node.get("favorite") else "") + node["name"]
            auth = (
                "📌 PINNED"
                if node.get("shell_pinned") is True
                else "🔒 PKI"
                if node.get("has_public_key") is True
                else "-"
            )
            table.add_row(
                Text(display(name)),
                node["id"],
                distance_bearing(base.get("position"), node.get("position")),
                str(node["hops"]) if node.get("hops") is not None else "—",
                auth,
                str(node["snr"]) if node.get("snr") is not None else "—",
                heard_age(node.get("last_heard")),
                key=node["id"],
            )
            visible.append(node["id"])
        if self.selected_node in visible:
            table.move_cursor(row=visible.index(self.selected_node), animate=False)
        self.select_node(
            self.selected_node if self.selected_node in visible else next(iter(visible), None)
        )

    def select_node(self, node):
        self.selected_node = node
        scope = self.session.scope if self.session else None
        target = (scope, node) if scope and node else None
        current = next((n for n in self.snap.get("nodes", []) if n["id"] == node), None)
        detail = Text("No matches. Clear the filter or switch to All nodes.")
        if current:
            detail = Text(
                display(f"{current['name']}  ·  {node}   {heard_age(current.get('last_heard'))}"),
                style="bold #86e7cd",
            )
            for label, key in (("Position", "position"), ("Metrics", "metrics")):
                values = current.get(key) or {}
                parts = []
                units = {
                    "voltage": ("Voltage", " V"),
                    "channelUtilization": ("Channel", "%"),
                    "airUtilTx": ("TX", "%"),
                    "uptimeSeconds": ("Uptime", " s"),
                    "latitude": ("Lat", "°"),
                    "longitude": ("Lon", "°"),
                    "altitude": ("Altitude", " m"),
                }
                for k, v in values.items():
                    if k == "batteryLevel":
                        parts.append("Battery " + power_text(values))
                    else:
                        name, unit = units.get(k, (k, ""))
                        parts.append(f"{name} {v}{unit}")
                body = "  ·  ".join(parts) or "Unknown"
                detail.append("\n" + label + "   " + display(body), style="#bdd7e7")
        self.view("#node-detail", Static).update(detail)
        for button in self.view("#node-actions").query(Button):
            button.disabled = not current or (current["local"] and button.id == "node-message")
        if target == self.note_target:
            return
        field = self.view("#node-note-input", Input)
        if self.note_target:
            self.note_drafts[self.note_target] = field.value
        self.note_target = target
        self.view("#node-info").scroll_home(animate=False)
        field.disabled = self.view("#node-note-save", Button).disabled = target is None
        field.value = (
            self.note_drafts.get(target, self.store.node_notes(scope).get(node, {}).get("note", ""))
            if target
            else ""
        )

    def render_settings(self):
        table = self.view("#settings-table", DataTable)
        query = self.view("#setting-filter", Input).value.lower()
        table.clear()
        for field in self.snap.get("fields", []):
            if query in field["path"].lower():
                table.add_row(
                    field["path"],
                    Text(display(field["value"])),
                    "yes" if field["editable"] else "read only",
                    key=field["path"],
                )

        if (
            self.selected_setting
            and self.selected_setting in self.snap.get("fields", [])
            and query in self.selected_setting["path"].lower()
        ):
            table.move_cursor(row=table.get_row_index(self.selected_setting["path"]), animate=False)
        else:
            self.selected_setting = None
            self.view("#setting-value", Input).value = ""
            self.view("#setting-review", Button).disabled = True
            self.view("#settings-detail", Static).update("Select a setting to review its value.")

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
        last_day = None
        for row in rows:
            dt = datetime.fromtimestamp(row["time"])
            day_lbl = dt.strftime("%a %b %d")
            if day_lbl != last_day:
                last_day = day_lbl
                log.write(Text(f"── {day_lbl} ──", style="dim"))
            who = "You" if row["direction"] == "out" else names.get(row["sender"], row["sender"])
            stamp = dt.strftime("%H:%M")
            log.write(
                Text(
                    f"{display(who)}  {stamp}  (#{row['packet_id']})",
                    style="#66e3b0" if row["direction"] == "out" else "#80bfff",
                )
            )
            if row.get("reply_id"):
                log.write(Text(f"  ↳ reply to #{row['reply_id']}", style="dim"))
            log.write(Text("  " + display(row["text"])))
            log.write(Text("  " + self.message_tags(row), style="dim"))

    @staticmethod
    def message_tags(row):
        encrypted = row.get("pki_encrypted")
        if encrypted is True or encrypted == 1:
            tag = "[🔒 PKI]"
        elif (
            row.get("direction") == "out"
            and encrypted is None
            and row.get("target") not in (None, "^all")
        ):
            tag = "[DM encryption unconfirmed]"
        else:
            tag = f"[Ch{row.get('channel', 0)}]"
        tags = [tag]
        if row.get("direction") == "in":
            if row.get("snr") is not None:
                tags.append(f"SNR:{row['snr']}dB")
            if row.get("rssi") is not None:
                tags.append(f"RSSI:{row['rssi']}dBm")
        state = row.get("status", "")
        if row.get("direction") == "in":
            snr = row.get("snr")
            qual = (
                "good"
                if (isinstance(snr, (int, float)) and snr >= -5)
                else ("weak" if (isinstance(snr, (int, float)) and snr >= -12) else "poor")
            )
            arr = f"RF direct · {qual}" if isinstance(snr, (int, float)) else "⌁ MQTT"
            tags.append(arr)
            if state == "acknowledged":
                tags.append("✓ ACK")
        else:
            is_ch = row.get("target") in (None, "^all")
            tags.append(
                ("✓ relayed" if is_ch else "✓ delivered")
                if state in {"acknowledged", "simulated"}
                else "⏳ sending"
                if state == "queued"
                else "? no answer"
                if state == "unconfirmed"
                else f"✕ failed ({state})"
                if state.startswith("failed")
                else state
            )
        return " · ".join(tags)

    def update_unread_label(self):
        tabs = self.view("#tabs", TabbedContent)
        label = f"Messages ({self.unread_messages})" if self.unread_messages else "Messages"
        tabs.get_tab("messages-tab").label = label
        self.update_navigation()

    @on(TabbedContent.TabActivated, "#tabs")
    def tab_activated(self, event):
        self.update_navigation()
        if event.pane.id == "home-tab":
            self.render_home()
        if event.pane.id == "diagnostics-tab":
            self.view("#diagnostics", DiagnosticsPane).refresh_data()
        if event.pane.id == "messages-tab":
            self.unread_messages = 0
            self.update_unread_label()
        elif event.pane.id == "shell-tab":
            self.refresh_shell_status()

    def poll_events(self):
        if not self.view_available() or not self.session or not self.snap:
            return
        events = self.session.drain()
        for event in events:
            if event["kind"] == "message":
                self.activity(
                    f"Message #{event['packet_id']} · {event['sender']} → {event['target']}"
                )
                if (
                    event.get("direction") == "in"
                    and self.view("#tabs", TabbedContent).active != "messages-tab"
                ):
                    self.unread_messages += 1
                    self.update_unread_label()
            elif event["kind"] == "shell_event":
                self.render_shell_event(event)
            elif event["kind"] == "snapshot":
                self.accept_snapshot(event)
            elif event["kind"] == "connection":
                if event.get("state") == "connected":
                    self.render_connection_status()
                else:
                    self.status("Disconnected · Use Connect to reopen the radio.")
            else:
                self.activity(json.dumps(event, ensure_ascii=False))
        if events:
            self.render_messages()
        if not self.session.connected and not self.busy:
            if self.view("#connection-bar").has_class("collapsed"):
                self.view("#connection-bar").remove_class("collapsed")
            self.status("Disconnected · Use Connect to reopen the radio.")
        if self.shell_refresh_pending and not self.busy and not self.shell_refreshing:
            # Claim the deferred refresh before scheduling the asynchronous worker.
            self.shell_refresh_pending = False
            self.refresh_shell_status()

    @on(Select.Changed, "#conversation")
    def conversation_changed(self):
        value = self.view("#conversation", Select).value
        scope = self.session.scope if self.session else None
        key = (scope, value) if scope and isinstance(value, str) else None
        for ident in ("message", "reply-id", "reply-selected-btn"):
            self.view("#" + ident).disabled = key is None
        if key != self.draft_key:
            field = self.view("#message", Input)
            reply = self.view("#reply-id", Input)
            if self.draft_key:
                self.drafts[self.draft_key] = (field.value, reply.value, self.message_history)
            self.draft_key = key
            self.history_index = None
            self.history_draft = ""
            field.value, reply.value, self.message_history = self.drafts.pop(
                key, ("", "", deque(maxlen=25))
            )
            self.last_messages = None
            self.view("#messages-log", RichLog).clear()
        self.render_messages()
        self.update_composer_hint()

    @on(Input.Changed, "#node-filter")
    def node_filter_changed(self):
        self.render_nodes()

    @on(Input.Changed, "#setting-filter")
    def setting_filter_changed(self):
        self.render_settings()

    @on(Input.Changed, "#reply-id")
    @on(Input.Changed, "#message")
    def message_changed(self, event):
        self.update_composer_hint()

    def update_composer_hint(self):
        message = self.view("#message", Input).value
        count = len(message.encode("utf-8"))
        packets = math.ceil(count / 233) if count else 0
        hint = "ACKs are not read receipts"
        if message.lstrip().startswith("!sh"):
            conversation = self.view("#conversation", Select).value
            if conversation == "^all" or (
                isinstance(conversation, str) and conversation.startswith("ch:")
            ):
                hint = "⚠ Public text · use a PKI DM for Shell"
            else:
                words = message.lstrip().split()
                name = (
                    words[1][1:]
                    if len(words) > 1 and words[1].startswith(".")
                    else (words[2] if len(words) > 2 and words[1] == "run" else None)
                )
                installed = {script["name"] for script in self.shell_state.get("scripts", [])}
                hint = (
                    f"Run word: {name}"
                    if name in installed
                    else "Shell requires PKI + pinned sender"
                )
        prefix = f"{count}/233 bytes"
        if self.viewport.width >= 70:
            prefix += f" · ~{packets} packet(s)"
        if count > 233:
            hint = f"{count - 233} bytes over the limit"
        self.view("#byte-count", Static).update(
            Text(
                f"{prefix} · {hint}",
                style="#ffca83" if count > 233 or message.lstrip().startswith("!sh") else "",
            )
        )
        self.view("#send", Button).disabled = (
            not self.draft_key or count > 233 or not message.strip()
        )
        conv = self.view("#conversation", Select).value
        is_dm = isinstance(conv, str) and conv.startswith("!")
        self.view("#queue-send", Button).disabled = (
            not is_dm
            or count > 200
            or not message.strip()
            or bool(self.view("#reply-id", Input).value.strip())
        )

    def move_message_history(self, direction):
        if not self.message_history:
            return
        field = self.view("#message", Input)
        if self.history_index is None:
            if direction > 0:
                return
            self.history_draft = field.value
            self.history_index = len(self.message_history)
        self.history_index = max(0, min(len(self.message_history), self.history_index + direction))
        field.value = (
            self.history_draft
            if self.history_index == len(self.message_history)
            else self.message_history[self.history_index]
        )
        field.cursor_position = len(field.value)
        if self.history_index == len(self.message_history):
            self.history_index = None

    @on(Input.Submitted, "#message")
    def message_submitted(self):
        self.send_message()

    def reply_latest(self):
        if self.last_messages and self.draft_key == self.last_messages[:2]:
            for row in reversed(self.last_messages[2]):
                if row.get("direction") == "in" and row.get("packet_id"):
                    self.view("#reply-id", Input).value = str(row["packet_id"])
                    self.view("#message", Input).focus()
                    return
        self.notify("No incoming packet to reply to in this conversation.")

    def queue_message(self):
        value = self.view("#conversation", Select).value
        if not isinstance(value, str) or not value.startswith("!"):
            self.notify("Select a direct-message node to queue until heard.", severity="warning")
            return
        field = self.view("#message", Input)
        text = field.value
        if not text.strip():
            self.notify("Type a message before queuing.", severity="warning")
            return
        if len(text.encode("utf-8")) > 200:
            self.notify("Queued message must be 200 UTF-8 bytes or fewer.", severity="error")
            return
        scope = self.session.scope if self.session else None
        if (
            not scope
            or self.draft_key != (scope, value)
            or self.view("#reply-id", Input).value.strip()
        ):
            self.notify("Choose a DM and clear the reply ID before queuing.", severity="warning")
            return

        def queued(item):
            if self.draft_key == (scope, value):
                if field.value == text:
                    field.value = ""
            elif (scope, value) in self.drafts:
                draft, reply, history = self.drafts[(scope, value)]
                if draft == text:
                    self.drafts[(scope, value)] = ("", reply, history)
            self.notify(f"Queued until {value} is heard over LoRa (ID {item['ident']}).")
            self.activity(f"Queued send-when-heard {item['ident']} -> {value}")

        if self.daemon_session():
            self.run_command("queue_send", {"to": value, "text": text, "rf_only": True}, queued)
        else:
            try:
                queued(self.store.enqueue_when_heard(scope, value, text, rf_only=True))
                self.notify("A daemon using this database must be running for delivery.")
            except MeshError as exc:
                self.error(exc)

    def send_message(self):
        value = self.view("#conversation", Select).value
        if not isinstance(value, str):
            self.notify("Select a conversation first.", severity="warning")
            return
        message = self.view("#message", Input).value
        reply = self.view("#reply-id", Input).value.strip()
        key = self.draft_key
        if (
            not self.session
            or key != (self.session.scope, value)
            or not message.strip()
            or len(message.encode()) > 233
        ):
            self.notify("Choose a conversation and enter 1–233 bytes.", severity="warning")
            return
        if reply and (len(reply) > 10 or not reply.isdecimal() or not 0 < int(reply) <= 0xFFFFFFFF):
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
            if self.draft_key != key:
                if key not in self.drafts:
                    return
                draft, ref, history = self.drafts[key]
                history.append(message)
                if (draft, ref.strip()) == (message, reply):
                    self.drafts[key] = ("", "", history)
                return
            self.message_history.append(message)
            self.history_index = None
            self.history_draft = ""
            # Preserve a new draft typed while the previous send was in flight.
            if (
                self.view("#message", Input).value == message
                and self.view("#reply-id", Input).value.strip() == reply
            ):
                self.view("#message", Input).value = ""
                self.view("#reply-id", Input).value = ""
            self.render_messages()

        if is_channel and message.lstrip().startswith("!sh"):
            self.ask_change(
                "send",
                args,
                f"Broadcast to channel {args['channel']}? Everyone on the channel can see "
                "this shell command. Use a PKI direct message for shell access.",
                callback=sent,
            )
            return
        self.run_command("send", args, sent)

    def on_data_table_row_selected(self, event: DataTable.RowSelected):
        key = event.row_key.value
        table = event.data_table
        if (
            not table.is_valid_row_index(table.cursor_row)
            or table.coordinate_to_cell_key(table.cursor_coordinate).row_key != event.row_key
        ):
            return
        if event.data_table.id == "nodes-table":
            self.select_node(key)
            if key != self.snap.get("local_id"):
                self.action_quick_message()
        elif event.data_table.id == "scripts-table":
            self.selected_script = key
            self.test_selected_script()
        elif event.data_table.id == "channels-table":
            self.selected_channel = int(key)
            channel = next(c for c in self.snap["channels"] if c["index"] == int(key))
            self.view("#channel-name", Input).value = channel["name"]
            self.view("#channel-rename", Button).disabled = channel["role"] == "DISABLED"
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
        if ident == "open-live":
            self.action_live()
            return
        if ident == "help-btn":
            self.action_open_help()
            return
        if ident == "menu-btn":
            self.action_navigate()
            return
        if ident == "toggle-conn-btn":
            bar = self.view("#connection-bar")
            bar.set_class(not bar.has_class("collapsed"), "collapsed")
            return
        if ident and ident.startswith("nav-"):
            self.activate_tab(PANES[ident[4:]])
            return
        if ident in ("home-open-nodes", "home-open-network", "nodes-map-btn"):
            page = "map" if ident == "nodes-map-btn" else ident.removeprefix("home-open-")
            self.activate_tab(PANES[page])
            return
        if ident in ("home-preview-sweep", "home-resume-sweep"):
            self.activate_tab("diagnostics-tab")
            pane = self.view("#diagnostics", DiagnosticsPane)
            pane.action_restore()
            pane.query_one("#diag-controls", Collapsible).collapsed = False

            def open_sweep():
                pane.refresh_data()
                button = pane.query_one(
                    "#diag-sweep" if ident == "home-preview-sweep" else "#diag-resume", Button
                )
                button.focus()
                button.press()

            self.call_after_refresh(open_sweep)
            return
        if ident == "nodes-7d-btn":
            self.nodes_7d_only = not self.nodes_7d_only
            event.button.label = "Last 7 days" if self.nodes_7d_only else "All nodes"
            self.render_nodes()
            return
        if ident == "node-note-save":
            if (
                self.note_target
                and self.session
                and self.note_target == (self.session.scope, self.selected_node)
            ):
                note_txt = self.view("#node-note-input", Input).value
                self.store.set_node_note(self.session.scope, self.selected_node, note_txt)
                self.notify(f"Saved local note for {self.selected_node}.")
            return
        if ident == "reply-selected-btn":
            self.reply_latest()
            return
        if ident == "queue-send":
            self.queue_message()
            return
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
        elif ident == "shell-refresh":
            self.refresh_shell_status()
        elif ident == "shell-test":
            self.test_selected_script()
        elif ident in {"telemetry", "traceroute", "position-request", "node-message", "favorite"}:
            {
                "node-message": self.action_quick_message,
                "favorite": self.action_quick_favorite,
                "telemetry": self.action_quick_telemetry,
                "traceroute": self.action_quick_trace,
                "position-request": self.action_quick_position,
            }[ident]()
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
