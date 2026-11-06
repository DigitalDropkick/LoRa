"""Network diagnostics panel; all refreshes read local history, never transmit."""

import json
import math
import time
from datetime import UTC, datetime

from rich.text import Text
from textual import on
from textual.containers import Horizontal, VerticalScroll
from textual.widgets import Button, Collapsible, DataTable, Input, Label, Select, Static

from meshdeck.diagnostics import SUCCESS, finite, transport
from meshdeck.model import MeshError, display
from meshdeck.presentation import _coordinates, heard_age

STATES = (
    "submitted",
    "acknowledged",
    "responded",
    "late-response",
    "timed-out",
    "failed",
    "unconfirmed",
)
SYMBOLS = {
    "submitted": "◌",
    "acknowledged": "◇",
    "responded": "●",
    "late-response": "◕",
    "timed-out": "?",
    "failed": "×",
    "unconfirmed": "?",
}


def state_text(state):
    color = "green" if state in SUCCESS else "red" if state == "failed" else "yellow"
    suffix = " (unconfirmed)" if state == "timed-out" else ""
    return Text(f"{SYMBOLS.get(state, '·')} {state}{suffix}", style=color)


def stamp(value):
    return datetime.fromtimestamp(value, UTC).strftime("%Y-%m-%d %H:%M:%S UTC") if value else "—"


def number(value, unit=""):
    return f"{value:g}{unit}" if finite(value) else "?"


def spark(values):
    """Relative scale within this series; no invented signal-quality thresholds."""
    present = [v for v in values if finite(v)]
    if not present:
        return "?"
    lo, hi = min(present), max(present)
    bars = "▁▂▃▄▅▆▇█"
    return (
        "".join(
            "?" if not finite(v) else bars[round(7 * (v - lo) / (hi - lo))] if hi > lo else "▄"
            for v in values
        )
        + f" [{lo:g}…{hi:g} dB]"
    )


def route_text(route, names):
    if not route or not route["reported"]:
        return "Path not reported · directness unknown"

    def name(ident):
        return f"{display(names.get(ident, 'Unknown name'))} ({ident})" if ident else "Unknown hop"

    lines = [name(route["nodes"][0])]
    for ident, snr in zip(route["nodes"][1:], route["snr_db"], strict=True):
        lines.append(f"  └─ {number(snr, ' dB')} → {name(ident)}")
    count = route["intermediates"]
    lines.append(
        f"{route['hops']} radio link(s), {count} intermediate(s) · "
        + ("direct reported path" if count == 0 else "multi-hop reported path")
    )
    if route["warnings"]:
        lines.append("Incomplete: " + "; ".join(route["warnings"]))
    if any(v is None for v in route["snr_db"]):
        lines.append("? dB = missing, sentinel or invalid measurement")
    lines.append("SNR profile " + spark(route["snr_db"]))
    return "\n".join(lines)


def distance_km(base, node):
    a, b = _coordinates(base), _coordinates(node)
    if a is None or b is None:
        return None
    x, y, u, v = map(math.radians, (*a, *b))
    h = math.sin((u - x) / 2) ** 2 + math.cos(x) * math.cos(u) * math.sin((v - y) / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(min(1, max(0, h))))


def node_rows(nodes, history, observations, window, now):
    base = next((n.get("position", {}) for n in nodes if n.get("local")), {})
    result = []
    for node in nodes:
        ident = node["id"]
        observation = observations.get(ident, {})
        h = [r for r in history if r["destination"] == ident]
        last = max(
            (
                x
                for x in [
                    node.get("last_heard"),
                    observation.get("observed_at"),
                    h[0]["requested"] if h else None,
                ]
                if finite(x)
            ),
            default=0,
        )
        recent = 0 <= now - last <= window if last else False
        successes = [r for r in h if r["state"] in SUCCESS]
        start, limit = observation.get("hop_start"), observation.get("hop_limit")
        lora = transport(observation).startswith("LoRa reception")
        valid_hops = type(start) is int and type(limit) is int and 0 <= limit <= start <= 7
        observed_recent = finite(observation.get("observed_at")) and (
            0 <= now - observation["observed_at"] <= window
        )
        reception = (
            ("Direct indication" if start == limit else "Relayed indication")
            if (observed_recent and lora and valid_hops)
            else "Unknown"
        )
        if observed_recent and transport(observation) == "MQTT-assisted":
            reception = "MQTT-reported"
        result.append(
            dict(
                node,
                age=now - last if last else None,
                recent=recent,
                reception=reception,
                history=h,
                success=successes[0] if successes else None,
                state=h[0]["state"] if h else "Known",
                distance=distance_km(base, node.get("position", {})),
            )
        )
    return result


class DiagnosticsPane(VerticalScroll):
    DEFAULT_CSS = """
    DiagnosticsPane { height: 1fr; }
    DiagnosticsPane .diag-line { height: 3; }
    DiagnosticsPane .diag-line Input, DiagnosticsPane .diag-line Select { width: 1fr; }
    DiagnosticsPane Button { min-width: 12; }
    #diag-summary, #diag-health, #diag-detail, #diag-raw { height: auto; padding: 0 1; }
    #diag-nodes { height: 9; }
    #diag-history { height: 8; }
    #diag-detail { border: round #244a54; }
    """

    def __init__(self):
        super().__init__(id="diagnostics")
        self.selected = None
        self.selected_request = None
        self.rows = []
        self.last_signature = None
        self.active_label = ""
        self.sweep_proc = None

    def compose(self):
        yield Static("Connect to inspect diagnostics.", id="diag-summary", markup=False)
        yield Static("", id="diag-health", markup=False)
        with Horizontal(classes="diag-line"):
            yield Input(placeholder="Node name / ID", id="diag-filter")
            yield Input(
                value="",
                placeholder="Freshness window (minutes, blank=all)",
                id="diag-age",
                tooltip="Recent window in minutes; blank includes all ages",
            )
            yield Input(placeholder="Max cached hops", id="diag-hops")
            yield Input(placeholder="Max distance km", id="diag-distance")
        with Horizontal(classes="diag-line"):
            yield Select(
                [("All response states", "all")] + [(s, s) for s in STATES],
                value="all",
                allow_blank=False,
                id="diag-status",
            )
            yield Select(
                [(s, s) for s in ("name", "last heard", "hops", "distance", "status")],
                value="name",
                allow_blank=False,
                id="diag-sort",
            )
            yield Button("Clear node", id="diag-clear")
        with Horizontal(classes="diag-line"):
            yield Input(
                placeholder="Session: Indoor/window, Solar M6, Alfa antenna…", id="diag-label"
            )
            yield Button("Save session", id="diag-save")
            yield Button("Trace selected", id="diag-trace", variant="primary")
            yield Button("Sweep closest → out", id="diag-sweep", variant="success")
        yield Label("Known node cache · cached hops/distance do not establish reachability")
        yield DataTable(id="diag-nodes", cursor_type="row")
        yield Label("Tests across sessions · select a node to compare, then a test to expand")
        yield DataTable(id="diag-history", cursor_type="row")
        yield Static(
            "Select a test for forward/return paths and evidence.", id="diag-detail", markup=False
        )
        with Collapsible(title="Raw diagnostics evidence (allowlisted metadata)", collapsed=True):
            yield Static("", id="diag-raw", markup=False)

    def on_mount(self):
        self.query_one("#diag-nodes", DataTable).add_columns(
            "Node",
            "Freshness",
            "Reception",
            "State",
            "Hops*",
            "Distance*",
            "SNR",
            "RSSI",
            "Last response",
            "Last successful forward path",
            "History",
        )
        self.query_one("#diag-history", DataTable).add_columns(
            "Requested UTC",
            "Destination",
            "Session",
            "State",
            "Fwd/Back links",
            "Response s",
            "Transport",
            "ACK events",
            "Packet ID",
        )
        self.set_interval(1, self.refresh_data)

    @on(Input.Changed)
    @on(Select.Changed)
    def filters_changed(self, event):
        event.stop()
        if event.control.id != "diag-label":
            self.last_signature = None
            self.refresh_data()

    @on(Button.Pressed)
    def clicked(self, event):
        event.stop()
        session = self.app.session
        if event.button.id == "diag-clear":
            self.selected = self.selected_request = None
        elif event.button.id == "diag-save":
            if not session or not session.scope:
                self.app.notify("Connect first to scope this session to a radio.")
                return
            try:
                self.active_label = self.app.store.save_diagnostic_session(
                    session.scope, self.query_one("#diag-label", Input).value
                )
                self.app.notify("Saved diagnostic session: " + (self.active_label or "Unlabeled"))
            except MeshError as exc:
                self.app.notify(str(exc), severity="error")
        elif event.button.id == "diag-trace":
            if not self.selected:
                self.app.notify("Select a destination node first.")
                return
            self.app.run_command("traceroute", {"to": self.selected, "label": self.active_label})
        elif event.button.id == "diag-sweep":
            import subprocess, sys
            if self.sweep_proc and self.sweep_proc.poll() is None:
                self.sweep_proc.terminate()
                self.sweep_proc = None
                self.app.notify("Stopped active traceroute sweep.")
            else:
                label = self.query_one("#diag-label", Input).value.strip() or self.active_label or "Sweep (closest-out)"
                self.active_label = label
                self.query_one("#diag-age", Input).value = ""
                self.selected = None
                cmd = [sys.executable, "-m", "meshdeck.trace_sweep", "--label", label, "--interval", "35"]
                self.sweep_proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                self.app.notify(f"Started full closest-out sweep of all nodes (35s interval, session: {label}).")
        self.last_signature = None
        self.refresh_data()

    @on(DataTable.RowSelected)
    def selected_row(self, event):
        event.stop()
        if event.data_table.id == "diag-nodes":
            self.selected = event.row_key.value
            self.selected_request = None
        else:
            self.selected_request = event.row_key.value
        self.last_signature = None
        self.refresh_data()

    def refresh_data(self):
        if not self.is_mounted or not self.app.session or not self.app.session.scope:
            return
        # Hidden panes need no database scans or redraws.
        if not self.display or self.app.view("#tabs").active != "diagnostics-tab":
            return
        session, store = self.app.session, self.app.store
        history = store.diagnostic_history(session.scope)
        observations = store.diagnostic_observations(session.scope)
        nodes = self.app.snap.get("nodes", [])
        names = {n["id"]: n["name"] for n in nodes}
        try:
            age_text = self.query_one("#diag-age", Input).value.strip()
            window = float(age_text) * 60 if age_text else math.inf
            hop_text = self.query_one("#diag-hops", Input).value.strip()
            max_hops = int(hop_text) if hop_text else None
            distance_text = self.query_one("#diag-distance", Input).value.strip()
            max_distance = float(distance_text) if distance_text else None
            if max_distance is not None and (not finite(max_distance) or max_distance < 0):
                raise ValueError
            if window <= 0 or math.isnan(window) or (max_hops is not None and max_hops < 0):
                raise ValueError
        except ValueError:
            self.query_one("#diag-summary", Static).update(
                "Use positive minutes and nonnegative hops/distance."
            )
            return
        rows = node_rows(nodes, history, observations, window, time.time())
        successes = [r for r in history if r["state"] in SUCCESS]
        pending = [r for r in history if r["state"] in {"submitted", "acknowledged"}]
        unconfirmed = [r for r in history if r["state"] in {"timed-out", "unconfirmed"}]
        recent = sum(r["recent"] for r in rows)
        direct = sum(r["reception"] == "Direct indication" for r in rows)
        relayed = sum(r["reception"] == "Relayed indication" for r in rows)
        mqtt = sum(r["reception"] == "MQTT-reported" for r in rows)
        self.query_one("#diag-summary", Static).update(
            Text(
                f"Known {len(nodes)} · Recently heard {recent} · Direct indications {direct} · "
                f"Relayed {relayed} · MQTT reports {mqtt}\n"
                f"Responding nodes {len({r['destination'] for r in successes})} · "
                "Verified RF-only 0 (not established) · "
                f"Responses {len(successes)}/{len(history)} · "
                f"Complete routes {sum(r['route_complete'] for r in successes)} · "
                f"Pending {len(pending)} · Unconfirmed {len(unconfirmed)}\n"
                f"Session: {self.active_label or 'Unlabeled'} · No automatic transmissions. "
                "Recent/cache visibility ≠ RF connectivity. Latest 500 tests."
            )
        )
        local = next((n for n in nodes if n.get("local")), {})
        metrics = local.get("metrics", {})
        self.query_one("#diag-health", Static).update(
            Text(
                f"Radio cache: battery {number(metrics.get('batteryLevel'), '%')} · "
                f"{number(metrics.get('voltage'), ' V')} · "
                f"Channel {number(metrics.get('channelUtilization'), '%')} · "
                f"TX airtime {number(metrics.get('airUtilTx'), '%')} · "
                f"MQTT {self.app.snap.get('mqtt_proxy', 'Unknown')}"
            )
        )
        needle = self.query_one("#diag-filter", Input).value.lower()
        status = self.query_one("#diag-status", Select).value
        visible = [
            r
            for r in rows
            if needle in (r["name"] + r["id"]).lower()
            and (not age_text or r["recent"])
            and (max_hops is None or (finite(r.get("hops")) and r["hops"] <= max_hops))
            and (
                max_distance is None
                or (r["distance"] is not None and r["distance"] <= max_distance)
            )
        ]
        eligible = {r["id"] for r in visible}
        visible = [r for r in visible if status == "all" or r["state"] == status]
        sort = self.query_one("#diag-sort", Select).value
        key = {"last heard": "age", "hops": "hops", "distance": "distance"}.get(sort)
        visible.sort(
            key=lambda r: (
                (r.get(key) is None, r.get(key) or 0)
                if key
                else str(r["state"] if sort == "status" else r["name"]).lower()
            )
        )
        metric_filter = bool(age_text or hop_text or distance_text)
        tests = [
            r
            for r in history
            if (not self.selected or r["destination"] == self.selected)
            and (not metric_filter or r["destination"] in eligible)
            and (status == "all" or r["state"] == status)
            and (
                not needle or needle in (names.get(r["destination"], "") + r["destination"]).lower()
            )
        ]
        # Preserve keyboard and scroll position unless actual diagnostic state changes.
        signature = (
            json.dumps([
                (
                    r["id"],
                    r["state"],
                    r["reception"],
                    r.get("hops"),
                    r.get("snr"),
                    r.get("rssi"),
                    len(r["history"]),
                    r["success"]["response_time"] if r["success"] else None,
                )
                for r in visible
            ])
            + json.dumps([
                (t["ident"], t["state"], t["ack_count"], t["response_time"])
                for t in tests
            ])
            + str(self.selected)
            + str(self.selected_request)
        )
        if signature == self.last_signature:
            return
        self.last_signature = signature
        table = self.query_one("#diag-nodes", DataTable)
        cursor = table.cursor_row
        sx, sy = table.scroll_x, table.scroll_y
        table.clear()
        for r in visible:
            success = r["success"]
            path = success["forward"] if success else None
            table.add_row(
                Text(display(r["name"]) + " " + r["id"]),
                heard_age(time.time() - r["age"]) if r["age"] is not None else "?",
                r["reception"],
                state_text(r["state"]),
                str(r.get("hops", "?")),
                number(r["distance"], " km"),
                number(r.get("snr"), " dB"),
                number(r.get("rssi"), " dBm"),
                stamp(success["response_time"]) if success else "—",
                " → ".join(names.get(n, n or "?") for n in path["nodes"])
                if path and path["reported"]
                else "Unknown",
                "".join(SYMBOLS[x["state"]] for x in reversed(r["history"][:20])),
                key=r["id"],
            )
        table.move_cursor(row=min(cursor, max(0, len(visible) - 1)), scroll=False)
        table.scroll_to(x=sx, y=sy, animate=False)
        table = self.query_one("#diag-history", DataTable)
        cursor = table.cursor_row
        hsx, hsy = table.scroll_x, table.scroll_y
        table.clear()
        for r in tests:
            hops = "/".join(
                str(r[k]["hops"]) if r[k] and r[k]["hops"] else "?" for k in ("forward", "back")
            )
            table.add_row(
                stamp(r["requested"]),
                Text(display(names.get(r["destination"], r["destination"]))),
                Text(display(r["label"]) or "Unlabeled"),
                state_text(r["state"]),
                hops,
                number(r["elapsed"]),
                r["transport"],
                str(r["ack_count"]),
                str(r["packet_id"]),
                key=r["ident"],
            )
        table.move_cursor(row=min(cursor, max(0, len(tests) - 1)), scroll=False)
        table.scroll_to(x=hsx, y=hsy, animate=False)
        selected = next(
            (r for r in tests if r["ident"] == self.selected_request), tests[0] if tests else None
        )
        self.rows = tests
        if not selected:
            self.query_one("#diag-detail", Static).update("No recorded tests for this selection.")
            self.query_one("#diag-raw", Static).update(
                Text(json.dumps(store.diagnostic_unmatched(session.scope), indent=2))
            )
            return
        r = selected
        series = [
            x for x in reversed(history) if x["destination"] == r["destination"] and x["forward"]
        ]
        readings = [
            min([v for v in x["forward"]["snr_db"] if v is not None], default=None) for x in series
        ][-30:]
        detail = Text(
            f"{r['state']} · #{r['packet_id']} · {display(r['label']) or 'Unlabeled'}\n",
            style="bold",
        )
        detail.append(
            f"Request {stamp(r['requested'])}\nResponse {stamp(r['response_time'])} · "
            f"{number(r['elapsed'], ' s')}\n{r['transport']} · "
            f"Route measurements {'complete' if r['route_complete'] else 'incomplete/unknown'}\n"
        )
        if r.get("correlation_warning"):
            detail.append(r["correlation_warning"] + "\n", style="yellow")
        detail.append("Forward\n", style="cyan")
        detail.append(route_text(r["forward"], names) + "\n")
        detail.append("Return\n", style="magenta")
        detail.append(route_text(r["back"], names) + "\n")
        node = next((n for n in nodes if n["id"] == r["destination"]), {})
        metrics = node.get("metrics", {})
        detail.append(
            f"Destination cache: battery {number(metrics.get('batteryLevel'), '%')} · "
            f"{number(metrics.get('voltage'), ' V')} · "
            f"Channel {number(metrics.get('channelUtilization'), '%')} · "
            f"TX {number(metrics.get('airUtilTx'), '%')}\n"
        )
        detail.append(
            "Minimum reported forward SNR/test, oldest → newest: " + spark(readings) + "\n"
        )
        detail.append(
            "Relative scale; paths may differ. One measurement is not a reliability rating.\n"
            "Compare sessions in the table; weather, placement and traffic can also change results."
        )
        self.query_one("#diag-detail", Static).update(detail)
        self.query_one("#diag-raw", Static).update(
            Text(json.dumps({"submission": r["submission"], "events": r["events"]}, indent=2))
        )
