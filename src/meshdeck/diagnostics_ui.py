"""Network diagnostics panel; all refreshes read local history, never transmit."""

import json
import math
import time
from datetime import UTC, datetime

from rich.text import Text
from textual import on
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import Button, Collapsible, DataTable, Input, Label, Select, Static

from meshdeck.diagnostics import SUCCESS, finite
from meshdeck.intelligence import intelligence_report
from meshdeck.model import MeshError, display
from meshdeck.observatory import (  # re-export
    node_rows,
    power_text,
    session_comparisons,
)
from meshdeck.presentation import heard_age
from meshdeck.sweeps import load_sweep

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


class DiagnosticsPane(VerticalScroll):
    BINDINGS = [
        ("n", "next_panel", "Next panel"),
        ("x", "maximize", "Expand panel"),
        ("f10", "maximize", "Expand panel"),
        ("escape", "restore", "Restore panels"),
    ]
    DEFAULT_CSS = """
    DiagnosticsPane { height: 1fr; }
    DiagnosticsPane .diag-line { height: 1; margin-bottom: 1; }
    DiagnosticsPane .diag-line Button { min-width: 5; padding: 0; width: 1fr; }
    #diag-subnav { margin: 0; }
    #diag-subnav Button.current { background: #285847; color: #9dffda; text-style: bold; }
    #diag-subview-box { height: auto; color: #a5dafa; }
    #diag-preview { height: auto; color: #ffc87b; }
    DiagnosticsPane .diag-line Input { margin-right: 1; }
    DiagnosticsPane .diag-line Input, DiagnosticsPane .diag-line Select {
        width: 1fr; min-width: 8;
    }
    DiagnosticsPane Button { min-width: 8; }
    #diag-summary { height: auto; padding: 0 1; }
    #diag-next { height: auto; max-height: 8; padding: 0 1; }
    #diag-health, #diag-sweep-status { height: auto; padding: 0 1; }
    #diag-controls { height: auto; padding: 0; }
    #diag-panels { height: 1fr; min-height: 24; }
    DiagnosticsPane .diag-panel { height: 1fr; min-height: 8; border: round #244a54; }
    DiagnosticsPane .diag-panel:focus-within { border: round #70e3cf; }
    DiagnosticsPane .panel-title { height: 1; }
    DiagnosticsPane .panel-title Label { width: 1fr; padding: 0 1; }
    DiagnosticsPane .panel-title Button { width: 10; min-width: 8; }
    #diag-nodes, #diag-history, #diag-route-scroll { height: 1fr; }
    #diag-detail, #diag-raw, #diag-compare { height: auto; padding: 0 1; }
    DiagnosticsPane.compact #diag-route-panel { display: block; }
    DiagnosticsPane.compact.expanded #diag-route-panel.maximized { display: block; }
    DiagnosticsPane.compact .panel-title { height: 1; }
    #diag-monitor-scroll { height: auto; max-height: 12; }
    DiagnosticsPane.compact .panel-title Label { padding: 0 1; }
    DiagnosticsPane.compact .panel-title Button { height: 1; border: none; padding: 0; }
    DiagnosticsPane.compact #diag-panels { min-height: 24; }
    DiagnosticsPane.expanded #diag-summary, DiagnosticsPane.expanded #diag-health,
    DiagnosticsPane.expanded #diag-controls, DiagnosticsPane.expanded #diag-sweep-status,
    DiagnosticsPane.expanded #diag-monitoring, DiagnosticsPane.expanded #diag-next-panel,
    DiagnosticsPane.expanded #diag-subnav, DiagnosticsPane.expanded #diag-subview-box {
        display: none;
    }
    DiagnosticsPane.expanded #diag-panels { min-height: 5; }
    DiagnosticsPane.expanded .diag-panel,
    DiagnosticsPane.compact.expanded #diag-route-panel { display: none; }
    DiagnosticsPane.expanded .diag-panel.maximized { display: block; }
    """

    def __init__(self):
        super().__init__(id="diagnostics")
        self.selected = None
        self.selected_request = None
        self.rows = []
        self.last_signature = None
        self.active_label = ""
        self.visible_targets = []
        self.preview = None
        self.preview_revision = 0
        self.subview = "all"
        self.job_id = None
        self.maximized = None
        self.monitor_at = 0

    def compose(self):
        yield Static("Connect to inspect diagnostics.", id="diag-summary", markup=False)

        with Horizontal(classes="diag-line", id="diag-subnav"):
            yield Button("All", id="diag-sub-all", classes="current")
            yield Button("Links", id="diag-sub-links")
            yield Button("Reach", id="diag-sub-reach")
            yield Button("Tests", id="diag-sub-tests")
            yield Button("Sweeps", id="diag-sub-sweeps")
            yield Button("Terrain", id="diag-sub-terrain")
            yield Button("Planning", id="diag-sub-planning")
        yield Static("", id="diag-subview-box", markup=False)
        with Collapsible(
            title="Network stats & suggested actions", collapsed=True, id="diag-next-panel"
        ):
            yield Static("", id="diag-stats", markup=False)
            yield Static("Do next: awaiting diagnostics…", id="diag-next", markup=False)
        with Collapsible(title="Power · critical nodes · local alerts", id="diag-monitoring"):
            with VerticalScroll(id="diag-monitor-scroll"):
                yield Static("", id="diag-health", markup=False)
                yield Static("Monitoring not configured.", id="diag-monitor-detail", markup=False)
        with Collapsible(
            title="Filters · session · sweep controls", collapsed=True, id="diag-controls"
        ):
            with Horizontal(classes="diag-line"):
                yield Input(placeholder="Node name / ID", id="diag-filter")
                yield Input(placeholder="Max age, minutes (all)", id="diag-age")
                yield Input(placeholder="Max cached hops", id="diag-hops")
                yield Input(placeholder="Max distance km", id="diag-distance")
            with Horizontal(classes="diag-line"):
                yield Select(
                    [("All states", "all")] + [(s, s) for s in STATES],
                    value="all",
                    allow_blank=False,
                    id="diag-status",
                )
                yield Select(
                    [(s, s) for s in ("status", "last heard", "name", "hops", "distance")],
                    value="status",
                    allow_blank=False,
                    id="diag-sort",
                )
                yield Select(
                    [(s, s) for s in ("balanced", "nodes", "history", "routes")],
                    value="balanced",
                    allow_blank=False,
                    id="diag-layout",
                    tooltip="Allocate extra height to a panel",
                )
                yield Button("Clear node", id="diag-clear")
            with Horizontal(classes="diag-line"):
                yield Input(placeholder="Session / configuration label", id="diag-label")
                yield Button("Save session", id="diag-save")
                yield Button("Trace selected", id="diag-trace", variant="primary")
            with Horizontal(classes="diag-line"):
                yield Button("Preview", id="diag-sweep")
                yield Button("Start", id="diag-start", variant="warning", disabled=True)
                yield Button("Pause", id="diag-pause")
                yield Button("Resume", id="diag-resume")
                yield Button("Cancel", id="diag-cancel", variant="error")
            yield Static("", id="diag-preview", markup=False)
        yield Static(
            "Sweep idle · no automatic transmissions", id="diag-sweep-status", markup=False
        )
        with Vertical(id="diag-panels"):
            with Vertical(id="diag-node-panel", classes="diag-panel"):
                with Horizontal(classes="panel-title"):
                    yield Label("Known nodes · cache ≠ reachability")
                    yield Button("Expand", id="diag-expand-node")
                yield DataTable(id="diag-nodes", cursor_type="row")
            with Vertical(id="diag-test-panel", classes="diag-panel"):
                with Horizontal(classes="panel-title"):
                    yield Label("Route tests · Enter to inspect")
                    yield Button("Expand", id="diag-expand-test")
                yield DataTable(id="diag-history", cursor_type="row")
            with Vertical(id="diag-route-panel", classes="diag-panel"):
                with Horizontal(classes="panel-title"):
                    yield Label("Paths & session comparison")
                    yield Button("Expand", id="diag-expand-route")
                with VerticalScroll(id="diag-route-scroll"):
                    yield Static(
                        "Select a test for forward/return paths and evidence.",
                        id="diag-detail",
                        markup=False,
                    )
                    yield Static("", id="diag-compare", markup=False)
                    with Collapsible(
                        title="Raw diagnostics evidence (allowlisted metadata)", collapsed=True
                    ):
                        yield Static("", id="diag-raw", markup=False)

    def on_resize(self, event):
        self.set_class(event.size.height < 32, "compact")

    PANEL_TARGETS = {"node": "diag-nodes", "test": "diag-history", "route": "diag-route-scroll"}

    def focus_panel(self, kind=None):
        self.query_one("#" + self.PANEL_TARGETS[kind or self.maximized or "node"]).focus()

    def action_next_panel(self):
        targets = list(self.PANEL_TARGETS.values())
        current = getattr(self.app.focused, "id", None)
        index = targets.index(current) + 1 if current in targets else 0
        kind = list(self.PANEL_TARGETS)[index % len(targets)]
        if self.maximized and self.maximized != kind:
            self.expand_panel(kind)
        else:
            self.focus_panel(kind)

    def action_maximize(self):
        focused = self.app.focused
        kind = (
            "node"
            if focused and focused.id == "diag-nodes"
            else "test"
            if focused and focused.id == "diag-history"
            else "route"
        )
        self.expand_panel(kind)

    def expand_panel(self, kind):
        if self.maximized == kind:
            self.action_restore()
            return
        self.maximized = kind
        self.add_class("expanded")
        for name in ("node", "test", "route"):
            self.query_one(f"#diag-{name}-panel").set_class(name == kind, "maximized")
            self.query_one(f"#diag-expand-{name}", Button).label = (
                "Restore" if name == kind else "Expand"
            )
        self.focus_panel(kind)

    def action_restore(self):
        self.maximized = None
        self.remove_class("expanded")
        for name in ("node", "test", "route"):
            self.query_one(f"#diag-expand-{name}", Button).label = "Expand"

    def reset_session(self):
        self.selected = self.selected_request = self.last_signature = self.job_id = None
        self.active_label = ""
        self.query_one("#diag-label", Input).value = ""
        self.visible_targets = []
        self.monitor_at = 0
        self.invalidate_preview()
        for table in self.query(DataTable):
            table.clear()
        for ident in (
            "summary",
            "stats",
            "health",
            "subview-box",
            "next",
            "monitor-detail",
            "sweep-status",
            "detail",
            "raw",
            "compare",
        ):
            self.query_one("#diag-" + ident, Static).update("")
        self.query_one("#diag-summary", Static).update("Connect to inspect diagnostics.")

    def invalidate_preview(self):
        self.preview_revision += 1
        self.preview = None
        self.query_one("#diag-start", Button).disabled = True
        self.query_one("#diag-preview", Static).update("")

    def sweep_result(self, result):
        if result["state"] == "preview":
            self.preview = result
            count = result["total"]
            self.query_one("#diag-start", Button).disabled = not count
            self.query_one("#diag-preview", Static).update(
                f"{count} targets · {result['options']['interval']}s spacing · Start transmits\n"
                + ", ".join(t["node"] for t in result["targets"])
            )
            self.app.notify(
                f"Preview: {count} filtered targets, closest first, ≥60s spacing. "
                "Start preview transmits.",
                timeout=10,
            )
        else:
            self.invalidate_preview()
            self.app.notify("Sweep " + result["state"])
        self.refresh_data()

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
            "State",
            "Session",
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
        self.invalidate_preview()
        if event.control.id == "diag-layout":
            for kind, choice in (("node", "nodes"), ("test", "history"), ("route", "routes")):
                self.query_one(f"#diag-{kind}-panel").styles.height = (
                    "3fr" if event.value == choice else "1fr"
                )
        if event.control.id != "diag-label":
            self.last_signature = None
            self.refresh_data()

    @on(Button.Pressed)
    def clicked(self, event):
        event.stop()
        session = self.app.session
        if event.button.id.startswith("diag-sub-"):
            sub = event.button.id.removeprefix("diag-sub-")
            self.subview = sub
            for button in self.query("#diag-subnav Button"):
                button.set_class(button == event.button, "current")
            self._render_subview(sub)
            return
        if event.button.id.startswith("diag-expand-"):
            self.expand_panel(event.button.id.removeprefix("diag-expand-"))
            return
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
        elif event.button.id in {
            "diag-sweep",
            "diag-start",
            "diag-pause",
            "diag-resume",
            "diag-cancel",
        }:
            if not session or session.spec.kind not in {"socket", "daemon"}:
                self.app.notify(
                    "Sweeps require the persistent daemon; individual traces remain available."
                )
                return
            action = {
                "diag-sweep": "preview",
                "diag-start": "start",
                "diag-pause": "pause",
                "diag-resume": "resume",
                "diag-cancel": "cancel",
            }[event.button.id]
            args = {"action": action}
            if action == "preview":
                self.invalidate_preview()
                self.refresh_data()
                if not self.visible_targets:
                    self.app.notify("No eligible rows. Check the filters.")
                    return
                args.update(
                    targets=self.visible_targets[:250],
                    label=self.query_one("#diag-label", Input).value.strip()
                    or self.active_label
                    or "Sweep (closest-out)",
                )
            elif action == "start":
                if not self.preview:
                    return
                args.update(
                    self.preview["options"], targets=[t["node"] for t in self.preview["targets"]]
                )
            else:
                if not self.job_id:
                    self.app.notify("No sweep to control.")
                    return
                args["ident"] = self.job_id
            revision = self.preview_revision

            def finished(result):
                if action != "preview" or revision == self.preview_revision:
                    self.sweep_result(result)
                    self.app.render_home()

            if action in {"start", "resume", "cancel"}:
                count = (
                    len(args["targets"])
                    if action == "start"
                    else load_sweep(self.app.store, session.scope)["remaining"]
                )
                warning = (
                    "This stops the job." if action == "cancel" else "This sends radio traffic."
                )
                self.app.ask_change(
                    "sweep",
                    args,
                    f"{action.title()} sweep for {count} targets? {warning}",
                    callback=finished,
                )
            else:
                self.app.run_command("sweep", args, callback=finished)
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
            if self.has_class("compact") or self.maximized:
                self.expand_panel("route")
        self.last_signature = None
        self.refresh_data()

    def _render_subview(self, sub: str) -> None:
        from meshdeck.ui_format import fmt_count_of, fmt_distance, fmt_snr, fmt_time

        session, store = self.app.session, self.app.store
        if not session or not session.scope:
            return
        scope = session.scope
        now = time.time()
        nodes = self.app.snap.get("nodes", [])
        names = {n["id"]: n.get("name", n["id"]) for n in nodes}
        box = self.query_one("#diag-subview-box", Static)
        if sub == "all":
            box.update(Text(""))
            return
        if sub == "links":
            lrep = store.links_report(scope, now=now)
            st_sum = store.stations_summary(primary_scope=scope)
            lines = [
                f"BACKBONE & OBSERVED LINKS ({len(lrep.get('backbone', []))} backbone / {len(lrep.get('links', []))} total · {st_sum.get('station_count', 1)} station(s))"  # noqa: E501
            ]
            for c in lrep.get("critical_nodes") or []:
                lines.append(
                    f"  ✕ Critical bridge: {names.get(c['node'], c['node'])} ({c['dependent_count']} dependent nodes)"  # noqa: E501
                )
            for lk in (lrep.get("links") or [])[:12]:
                na, nb = (
                    names.get(lk["node_a"], lk["node_a"]),
                    names.get(lk["node_b"], lk["node_b"]),
                )
                lines.append(
                    f"  {'↔' if lk['directionality'] == 'two-way' else '→'} {na} / {nb} · {lk['directionality']} · {fmt_snr(lk.get('median_snr_db'))} · {lk['occasion_count']}x · {','.join(lk.get('sources') or [])}"  # noqa: E501
                )
            box.update(Text("\n".join(lines)))
        elif sub == "reach":
            from meshdeck.reach import reach_report

            hist = store.diagnostic_history(scope, limit=1000)
            obs = store.observation_history(scope, limit=1000)
            d_obs = store.diagnostic_observations(scope)
            rr = reach_report(nodes, hist, obs, d_obs, now=now)
            cr = rr.get("confirmed_reach") or {}
            far = cr.get("overall_farthest")
            adv = rr.get("hop_advisor") or {}
            lines = [
                f"CONFIRMED REACH — Farthest: {names.get(far['node'], far['node']) + ' (' + fmt_distance(far.get('distance_km')) + ' ' + str(far.get('sector')) + ')' if far else 'none yet'}"  # noqa: E501
            ]
            if adv.get("recommended_hop_limit"):
                lines.append(
                    f"  Hop advisor: {adv['recommended_hop_limit']} hops reaches >=95% of answered destinations"  # noqa: E501
                )
            for f in (rr.get("frontier") or [])[:8]:
                wt = " [worth testing]" if f.get("worth_testing") else ""
                lines.append(
                    f"  ? Frontier: {f.get('name')} · {fmt_distance(f.get('distance_km'))} {f.get('sector')} · {f.get('hops_when_heard')} hops · heard {fmt_time(f.get('last_heard'), now=now)}{wt}"  # noqa: E501
                )
            box.update(Text("\n".join(lines)))
        elif sub == "tests":
            reps = store.tester_reports(scope, limit=20)
            lines = [f"TESTER REPORTS ({len(reps)} recent)"]
            for r in reps[:10]:
                lines.append(
                    f"  • {names.get(r['sender'], r['sender'])} · {fmt_time(r['observed'], now=now)} · {fmt_snr(r.get('snr'))} · {r.get('outcome')}"  # noqa: E501
                )
            box.update(Text("\n".join(lines)))
        elif sub == "sweeps":
            sw = load_sweep(store, scope)
            lines = [
                f"SWEEP STATUS: {sw.get('state', 'idle')} · {fmt_count_of(sw.get('completed', 0), sw.get('total', 0), 'completed')} · {sw.get('remaining', 0)} remaining · {sw.get('skipped', 0)} skipped"  # noqa: E501
            ]
            lines.append(f"  Phase: {sw.get('phase', 'No active sweep.')}")
            box.update(Text("\n".join(lines)))
        elif sub == "terrain":
            from meshdeck.terrain import calibrate_terrain

            lrep = store.links_report(scope, now=now)
            cal = calibrate_terrain(nodes, lrep.get("links") or [])
            tw, ow = cal.get("two_way_links") or {}, cal.get("one_way_links") or {}
            lines = [
                "TERRAIN CALIBRATION (terrain only — does not prove RF coverage)",
                f"  Two-way links: clear={tw.get('clear', 0)} marginal={tw.get('marginal', 0)} obstructed={tw.get('obstructed', 0)}",  # noqa: E501
                f"  One-way links: clear={ow.get('clear', 0)} marginal={ow.get('marginal', 0)} obstructed={ow.get('obstructed', 0)}",  # noqa: E501
            ]
            box.update(Text("\n".join(lines)))
        elif sub == "planning":
            sites = store.list_sites(scope)
            gaps = store.gaps_report(scope)
            cen = store.census_report(scope, window_days=30.0)
            lines = [
                f"PLANNING — Sites: {len(sites)} saved · Gaps: {gaps.get('gap_count', 0)} ({gaps.get('confirmed_gap_count', 0)} confirmed) · Active 30d nodes: {cen.get('active_node_count', 0)}",  # noqa: E501
            ]
            for s in sites[:5]:
                lines.append(
                    f"  △ Site {s['name']} ({s['status']}) · {s['height_m']}m · {s.get('notes', '')}"  # noqa: E501
                )
            for w in (cen.get("well_placed_clients") or [])[:5]:
                lines.append(
                    f"  ★ Well-placed client: {w['name']} · {w['measured_link_count']} measured links ({fmt_snr(w.get('median_snr_db'))})"  # noqa: E501
                )
            box.update(Text("\n".join(lines)))

    def refresh_data(self):
        if (
            not self.is_mounted
            or not self.app.snap
            or not self.app.session
            or not self.app.session.scope
        ):
            return
        # Hidden panes need no database scans or redraws.
        if not self.display or self.app.view("#tabs").active != "diagnostics-tab":
            return
        session, store = self.app.session, self.app.store
        if time.monotonic() - self.monitor_at >= 30:
            self.monitor_at = time.monotonic()
            report = intelligence_report(store, dict(self.app.snap, scope=session.scope))
            lines = ["Power monitoring · notifications disabled · cache ≠ current power"]
            collection = report.get("collection", {})
            targets = [t for t in collection.get("targets", []) if t["enabled"]]
            if targets:
                state = collection.get("collector") or {}
                lines.append(
                    f"Stale-only collection: {len(targets)} enrolled · "
                    f"last check {stamp(state.get('checked'))} · "
                    f"{state.get('state', 'not checked')}"
                )
                for target in targets:
                    lines.append(
                        f"  {target['node']} ≥{target['interval_seconds'] // 60} min · "
                        f"next eligible {stamp(target['next_eligible'])}"
                    )
            else:
                lines.append("Automatic collection disabled; listening for telemetry.")
            for power in report["power"]:
                if not (power["policy"]["enabled"] or power["policy"]["critical"]):
                    continue
                level = (
                    "Powered (charge unknown)"
                    if power["external_power"]
                    else number(power["reported_percent"], "% reported")
                )
                lines.append(
                    f"{power['name']} · {power['status']} · {number(power['voltage'], ' V')} · "
                    f"{level} · telemetry {stamp(power['last_telemetry'])}"
                )
            for path in report["paths"]:
                lines.append(f"{path['label']}: {path['status']}")
            for alert in report["alerts"]:
                if alert["resolved"] is None:
                    lines.append(
                        f"[{alert['severity']}] {alert['node']} {alert['rule']}: "
                        + alert["evidence"]["detail"]
                    )
            self.query_one("#diag-monitor-detail", Static).update(Text("\n".join(lines)))
        history = store.diagnostic_history(session.scope)
        observations = store.diagnostic_observations(session.scope)
        nodes = self.app.snap.get("nodes", [])
        job = load_sweep(store, session.scope)
        self.job_id = job.get("ident")
        for action, states in (
            ("pause", ("running",)),
            ("resume", ("paused",)),
            ("cancel", ("running", "paused")),
        ):
            self.query_one("#diag-" + action, Button).disabled = job["state"] not in states
        summary = (
            f"Sweep {job['state']} · {job['completed']} done · "
            f"{job['remaining']} left · {job['skipped']} skipped"
        )
        self.query_one("#diag-sweep-status", Static).update(Text(summary))
        self.query_one("#diag-sweep-status").tooltip = Text(
            " · ".join(filter(None, (summary, job.get("current"), job.get("phase"))))
        )
        names = {n["id"]: n["name"] for n in nodes}
        try:
            age_text = self.query_one("#diag-age", Input).value.strip()
            window = float(age_text) * 60 if age_text else 3600
            hop_text = self.query_one("#diag-hops", Input).value.strip()
            max_hops = int(hop_text) if hop_text else None
            distance_text = self.query_one("#diag-distance", Input).value.strip()
            max_distance = float(distance_text) if distance_text else None
            if max_distance is not None and (not finite(max_distance) or max_distance < 0):
                raise ValueError
            if (
                window <= 0
                or not math.isfinite(window)
                or window > 1e12
                or (max_hops is not None and max_hops < 0)
            ):
                raise ValueError
        except ValueError:
            self.visible_targets = []
            self.invalidate_preview()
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
        self.query_one("#diag-stats", Static).update(
            Text(
                f"Known {len(nodes)} · Recently heard {recent} · Direct indications {direct} · "
                f"Relayed {relayed} · MQTT reports {mqtt}\n"
                f"Responding nodes {len({r['destination'] for r in successes})} · "
                f"Verified RF-only {sum(bool(r.get('rf_verified')) for r in successes)} · "
                f"Responses {len(successes)}/{len(history)} · "
                f"Complete routes {sum(r['route_complete'] for r in successes)} · "
                f"Pending {len(pending)} · Unconfirmed {len(unconfirmed)}\n"
                f"Session: {self.active_label or 'Unlabeled'} · "
                "Recent window: " + str(round(window / 60)) + "m · cache ≠ RF. Latest 500 tests."
            )
        )
        self.query_one("#diag-summary", Static).update(
            Text(
                f"{recent}/{len(nodes)} heard in {round(window / 60)}m  ·  "
                f"{len(successes)}/{len(history)} tests answered",
                style="bold #8ce9cc",
            )
        )
        from meshdeck.advisor import next_actions

        nxt = next_actions(
            nodes,
            history,
            store.observation_history(session.scope, limit=1000),
            observations,
            store.link_rows(session.scope) if hasattr(store, "link_rows") else [],
            store.delivery_tests(session.scope, limit=500)
            if hasattr(store, "delivery_tests")
            else [],
            scope=session.scope,
        )
        self.query_one("#diag-next", Static).update(
            Text("DO NEXT (≤6 actions)\n" + "\n".join(nxt["lines"][:6]))
        )
        local = next((n for n in nodes if n.get("local")), {})
        metrics = local.get("metrics", {})
        self.query_one("#diag-health", Static).update(
            Text(
                f"Radio cache: battery {power_text(metrics)} · "
                f"{metrics.get('voltage'):.2f} V · "
                f"Channel {metrics.get('channelUtilization'):.1f}% · "
                f"TX airtime {metrics.get('airUtilTx'):.1f}% · "
                if finite(metrics.get("voltage"))
                and finite(metrics.get("channelUtilization"))
                and finite(metrics.get("airUtilTx"))
                else f"Radio cache: battery {power_text(metrics)} · "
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
        targets = [r["id"] for r in visible if not r.get("local")]
        if targets != self.visible_targets:
            self.invalidate_preview()
            self.visible_targets = targets
        if self.selected and self.selected not in targets:
            self.selected = self.selected_request = None
        sort = self.query_one("#diag-sort", Select).value
        key = {"last heard": "age", "hops": "hops", "distance": "distance"}.get(sort)
        visible.sort(
            key=lambda r: (
                (r.get(key) is None, r.get(key) or 0)
                if key
                else (
                    str(r["state"]).lower()
                    if sort == "status"
                    else (1 if str(r["name"]).startswith("!") else 0, str(r["name"]).lower())
                )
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
        # Round age for freshness updates without rebuilding tables every second.
        signature = json.dumps(
            [
                [
                    {k: (int(v / 60) if k == "age" and v is not None else v) for k, v in r.items()}
                    for r in visible
                ],
                tests,
                self.selected,
                self.selected_request,
            ],
            default=str,
        )
        if signature == self.last_signature:
            return
        self.last_signature = signature
        self._render_subview(self.subview)
        table = self.query_one("#diag-nodes", DataTable)
        cursor = table.cursor_row
        cursor_key = (
            table.ordered_rows[cursor].key.value
            if table.row_count and cursor < table.row_count
            else None
        )
        sx, sy = table.scroll_x, table.scroll_y
        table.clear()
        for r in visible:
            success = r["success"]
            path = success["forward"] if success else None
            table.add_row(
                Text(
                    display(r["id"]) if r["name"] == r["id"] else display(r["name"]) + " " + r["id"]
                ),
                heard_age(time.time() - r["age"]) if r["age"] is not None else "?",
                r["reception"],
                state_text(r["state"]),
                str(r.get("hops", "?")),
                f"{r['distance'] * 0.621371:.1f} mi" if finite(r.get("distance")) else "—",
                number(r.get("snr"), " dB"),
                number(r.get("rssi"), " dBm"),
                stamp(success["response_time"]) if success else "—",
                " → ".join(names.get(n, n or "?") for n in path["nodes"])
                if path and path["reported"]
                else "Unknown",
                "".join(SYMBOLS[x["state"]] for x in reversed(r["history"][:20])),
                key=r["id"],
            )
        table.move_cursor(
            row=next(
                (i for i, r in enumerate(visible) if r["id"] == cursor_key),
                min(cursor, max(0, len(visible) - 1)),
            ),
            scroll=False,
        )
        self.call_after_refresh(table.scroll_to, x=sx, y=sy, animate=False)
        table = self.query_one("#diag-history", DataTable)
        cursor = table.cursor_row
        cursor_key = (
            table.ordered_rows[cursor].key.value
            if table.row_count and cursor < table.row_count
            else None
        )
        hsx, hsy = table.scroll_x, table.scroll_y
        table.clear()
        for r in tests:
            hops = "/".join(
                str(r[k]["hops"]) if r[k] and r[k]["hops"] else "?" for k in ("forward", "back")
            )
            table.add_row(
                stamp(r["requested"]),
                Text(display(names.get(r["destination"], r["destination"]))),
                state_text(r["state"]),
                Text(display(r["label"]) or "Unlabeled"),
                hops,
                number(r["elapsed"]),
                r["transport"],
                str(r["ack_count"]),
                str(r["packet_id"]),
                key=r["ident"],
            )
        table.move_cursor(
            row=next(
                (i for i, r in enumerate(tests) if r["ident"] == cursor_key),
                min(cursor, max(0, len(tests) - 1)),
            ),
            scroll=False,
        )
        self.call_after_refresh(table.scroll_to, x=hsx, y=hsy, animate=False)
        selected = next(
            (r for r in tests if r["ident"] == self.selected_request), tests[0] if tests else None
        )
        self.rows = tests
        comparisons = session_comparisons(
            [r for r in history if not self.selected or r["destination"] == self.selected]
        )
        lines = [
            "SESSION COMPARISONS · same destination · responses / settled tests (pending excluded)"
        ]
        for c in comparisons:
            lines.append(
                f"{c['label'] or 'Unlabeled'} · {names.get(c['destination'], c['destination'])}: "
                f"{c['responses']}/{c['settled']} · median {number(c['median_seconds'], 's')} · "
                f"min-forward SNR median {number(c['median_min_forward_snr'], 'dB')} · "
                f"links {number(c['median_forward_links'])}/{number(c['median_return_links'])}"
            )
        if hasattr(store, "links_report"):
            lrep = store.links_report(session.scope)
            lines.append("")
            lines.append(
                f"OBSERVED LINKS (7d) · {len(lrep['links'])} pairs · "
                f"{len(lrep['backbone'])} backbone (≥3 occasions) · "
                f"{len(lrep['critical_nodes'])} critical bridge node(s)"
            )
            for lk in lrep["links"][:10]:
                na = names.get(lk["node_a"], lk["node_a"])
                nb = names.get(lk["node_b"], lk["node_b"])
                lines.append(
                    f"  {na} ↔ {nb} · {lk['directionality']} · {lk['occasion_count']} occ · "
                    f"median {number(lk['median_snr_db'], 'dB')} · {','.join(lk['sources'])}"
                )
        from meshdeck.reach import reach_report

        rrep = reach_report(
            nodes, history, store.observation_history(session.scope, limit=1000), observations
        )
        far = (rrep["confirmed_reach"] or {}).get("overall_farthest")
        lines.append("")
        lines.append(
            "CONFIRMED REACH & FRONTIER · farthest round trip: "
            + (
                f"{names.get(far['node'], far['node'])} ({far['distance_km']} km {far['sector']}, {far['repeatability']})"  # noqa: E501
                if far
                else "none established"
            )
            + f" · frontier untested/unreached: {len(rrep['frontier'])} · lopsided paths (≥6 dB policy): {len(rrep['lopsided_paths'])}"  # noqa: E501
        )
        self.query_one("#diag-compare", Static).update(Text("\n".join(lines)))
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
            f"Destination cache: battery {power_text(metrics)} · "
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
