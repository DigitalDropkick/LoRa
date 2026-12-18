"""Passive station console. Only local read-only SQLite connections, no radio client."""

from __future__ import annotations

import asyncio
import sqlite3
import threading
import time
from contextlib import closing
from zoneinfo import ZoneInfo

from rich.text import Text
from textual import on
from textual.app import App
from textual.containers import Horizontal, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, DataTable, Input, RichLog, Static

from meshdeck.diagnostics import DiagnosticsStore, finite
from meshdeck.fleet_history import report
from meshdeck.model import MeshError, display, node_id
from meshdeck.navigation import Navigation
from meshdeck.station_config import load_station_config, local_station_id
from meshdeck.ui_format import configured_tz_name, fmt_age

RADIOS = ("rook", "solar")
COLORS = ("#74e4c1", "#ffca85")
VIEWS = {"observations": "Packets", "coverage": "RF nodes", "traces": "Traces", "jobs": "Sweeps"}
WINDOWS = {1: "1 hour", 24: "24 hours", 168: "7 days"}
HEADERS = {
    "observations": ("Time", "Radio", "Node", "Event", "Path", "SNR dB", "RSSI dBm", "Hops"),
    "coverage": ("Last", "Radio", "Node", "Also heard", "Packets", "Direct", "SNR dB", "Name"),
    "traces": ("Time", "Radio", "Destination", "Outcome", "Seconds", "Transport", "Full route"),
    "jobs": ("Time", "Radio", "State", "Completed", "Left", "Total", "Hops"),
}


def station_ids():
    config = load_station_config()
    ids = {
        "rook": node_id(local_station_id(config), broadcast=False),
        "solar": node_id(config.get("radio_chat", {}).get("solar"), broadcast=False),
    }
    if ids["rook"] == ids["solar"]:
        raise MeshError("Rook and Solar need distinct station IDs.")
    return ids


class HistoryReader(DiagnosticsStore):
    """Reuse the same limited history reports as the operator, without Store migrations."""

    def __init__(self, db):
        self.db = db
        self.db.row_factory = sqlite3.Row
        self.lock = threading.RLock()


def read_history(path, stations, view, radio, hours, page, end):
    if path.is_symlink() or not path.is_file():
        raise MeshError("Station history is unavailable.")
    now = time.time()
    until = end or int(now) + 1
    start = until - hours * 3600
    summary = {}
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.4)) as db:
        reader = HistoryReader(db)
        for name, ident in stations.items():
            scope = "radio:" + ident
            beat = db.execute(
                "SELECT connected,last_seen FROM monitor_stations WHERE scope=?", (scope,)
            ).fetchone()
            state = "unknown"
            if beat:
                state = (
                    "offline"
                    if not beat["connected"]
                    else ("online" if 0 <= now - beat["last_seen"] <= 120 else "stale")
                )
            bins = [0] * 12
            for slot, count in db.execute(
                "SELECT CAST((observed-?)/? AS INTEGER),count(*) FROM network_observations "
                "WHERE scope=? AND observed>=? AND observed<? GROUP BY 1",
                (start, hours * 300, scope, start, until),
            ):
                bins[min(slot, 11)] = count
            last = db.execute(
                "SELECT max(observed) FROM network_observations WHERE scope=?", (scope,)
            ).fetchone()[0]
            summary[name] = (state, bins, last)
        selected = stations if radio == "both" or view == "coverage" else {radio: stations[radio]}
        data = report(reader, selected, view, hours, None, page, until)
    return summary, data


def number(value):
    return f"{value:g}" if finite(value) else "—"


def history_rows(data, view, radio, zone):
    from datetime import datetime

    rows = []
    for name, station in data["stations"].items():
        if radio not in ("both", name):
            continue
        for item in station["rows"]:
            stamp = item.get(
                {
                    "observations": "observed",
                    "coverage": "last",
                    "traces": "requested",
                    "jobs": "created",
                }[view]
            )
            when = datetime.fromtimestamp(stamp, zone).strftime("%H:%M:%S") if stamp else "—"
            date = (
                datetime.fromtimestamp(stamp, zone).strftime("%b %d %H:%M:%S %Z") if stamp else "—"
            )
            node = item.get("node") or item.get("destination")
            detail = f"{date}   ·   {name.title()}"
            if view == "observations":
                path = {
                    "direct_rf": "Direct",
                    "relayed_rf": "Relayed",
                    "lora_hop_unknown": "LoRa",
                    "mqtt_assisted": "MQTT",
                    "simulated": "Demo",
                }.get(item["rf_class"], "Unknown")
                cells = (
                    node,
                    item["kind"],
                    path,
                    number(item.get("snr")),
                    number(item.get("rssi")),
                    number(item.get("hops_traversed")),
                )
                detail += f"   ·   {node}   ·   {path}   ·   {cells[3]} dB / {cells[4]} dBm"
                for group in ("deviceMetrics", "environmentMetrics", "powerMetrics"):
                    metrics = item.get(group) or {}
                    if metrics:
                        detail += "\n" + "   ".join(
                            f"{key} {number(value)}" for key, value in metrics.items()
                        )
            elif view == "coverage":
                peer = "Both" if item["also_seen_by_peer"] else "Only here"
                cells = (
                    node,
                    peer,
                    str(item["packets"]),
                    str(item["direct"]),
                    number(item.get("last_snr")),
                    item.get("advertised_name") or "—",
                )
                detail += f"   ·   {node}   ·   {cells[-1]}   ·   {peer}"
                detail += f"   ·   {cells[2]} LoRa observations"
            elif view == "traces":
                cells = (
                    node,
                    item["state"],
                    number(item.get("elapsed")),
                    item.get("transport") or "—",
                    "Yes" if item.get("route_complete") else "No",
                )
                detail += f"   ·   {node}   ·   {item['state']}"
                for direction in ("forward", "back"):
                    route = (item.get(direction) or {}).get("nodes", [])
                    if route:
                        detail += (
                            "\n" + direction.title() + "   " + " → ".join(n or "?" for n in route)
                        )
            else:
                cells = (
                    item.get("state"),
                    *(number(item.get(k)) for k in ("completed", "remaining", "total", "hops")),
                )
                detail += f"   ·   {cells[0]}   ·   {cells[1]} complete / {cells[3]} total"
            row = [
                Text(when),
                Text(name.title(), style=COLORS[RADIOS.index(name)]),
                *(Text(display(v)) for v in cells),
            ]
            rows.append((stamp or 0, row, Text(display(detail))))
    return sorted(rows, key=lambda row: -row[0])


class QuestionScreen(ModalScreen):
    @on(Input.Submitted)
    async def question(self, event):
        from meshdeck.station_questions import ask

        if not self.report or self.busy or not event.value.strip():
            return
        self.busy = True
        log = self.query_one(RichLog)
        log.write("Waiting for Kestrel…")
        try:
            uid = load_station_config().get("radio_chat", {}).get("agent_uid")
            answer = await asyncio.to_thread(ask, uid, event.value, self.report)
            log.write(Text(display(answer)))
            event.input.value = ""
        except (ValueError, KeyError, OSError):
            log.write("Kestrel unavailable. No radio action taken.")
        finally:
            self.busy = False


class NodeProfile(QuestionScreen):
    """Cross-station reader. No daemon operations, even when refreshing."""

    BINDINGS = [
        ("escape", "dismiss", "Return"),
        ("right_square_bracket", "page(1)", "Older"),
        ("left_square_bracket", "page(-1)", "Newer"),
    ]
    CSS = """
    NodeProfile {background: #09151f; padding: 1;}
    NodeProfile RichLog {height: 1fr;}
    NodeProfile Input {height: 3;}
    NodeProfile Static {height: auto; color: #74e4c1;}
    """

    def __init__(self, path, stations, target):
        super().__init__()
        self.path, self.stations, self.target = path, stations, target
        self.page = 0
        self.busy = False
        self.report = None
        self.end = int(time.time()) + 1

    def compose(self):
        yield Static("NODE HISTORY   /   [ Newer   ] Older   Esc Back", markup=False)
        yield RichLog(wrap=True, markup=False, highlight=False)
        yield Static("Enter sends question and numeric summary to Kestrel. Omit private data.")
        yield Input(placeholder="Ask Kestrel", max_length=600)

    def on_mount(self):
        self.query_one(RichLog).focus()
        self.run_worker(self.load_report())

    async def load_report(self):
        import json

        from meshdeck.station_history import read, shared_profile

        self.busy = True
        log = self.query_one(RichLog)
        log.clear()
        try:
            d = await asyncio.to_thread(
                read,
                self.path,
                self.stations,
                node=self.target,
                hours=0,
                page=self.page,
                end=self.end,
            )
            self.report = d
            ident = d["archive"].get(self.target, {})
            log.write(
                Text(
                    display(
                        f"{self.target}   {ident.get('name', '')}    "
                        f"{d['count']} observations   page {self.page + 1}"
                    ),
                    style="bold",
                )
            )
            for name, items in [
                ("Identity", ident),
                ("Shared notes", shared_profile(self.target)),
                ("Reception", d["records"]),
                ("Latest", d["latest"]),
                ("Neighbors", d["neighbors"]),
                ("Tests", d["traces"]),
                ("Links", d["links"]),
                ("Delivery", d["deliveries"]),
                ("Alerts", d["alerts"]),
                ("Notes", d["notes"]),
                ("Observations", d["events"]),
            ]:
                if not items:
                    continue
                log.write(Text(name, style="bold cyan"))
                for item in items if isinstance(items, list) else [items]:
                    log.write(Text(display(json.dumps(item, ensure_ascii=False))))
            log.scroll_home(animate=False)
        except (sqlite3.Error, OSError, MeshError, ValueError):
            log.write("History unavailable.")
        finally:
            self.busy = False

    def action_page(self, direction):
        if (
            not self.busy
            and self.report
            and (direction < 0 and self.page or direction > 0 and self.report["more"])
        ):
            self.page += direction
            self.run_worker(self.load_report())


class PlanScreen(ModalScreen):
    BINDINGS = [
        ("escape", "dismiss", "Back"),
        ("1", "scenario('rook')", "Lose Rook"),
        ("2", "scenario('solar')", "Lose Solar"),
        ("3", "scenario('mqtt')", "Offline"),
        ("0", "scenario('')", "Reset"),
    ]
    CSS = """PlanScreen {background:#09151f;padding:1;}
    PlanScreen RichLog {height:1fr;}
    PlanScreen Static {height:auto;color:#74e4c1;}"""

    def __init__(self, path, stations):
        super().__init__()
        self.path, self.stations = path, stations
        self.busy = False

    def compose(self):
        yield Static("PLAN · 7 days    0 Reset   1 Lose Rook   2 Lose Solar   3 No MQTT   Esc Back")
        yield RichLog(wrap=True, markup=False, highlight=False)

    def on_mount(self):
        self.query_one(RichLog).focus()
        self.action_scenario("")

    def action_scenario(self, key):
        if not self.busy:
            self.busy = True
            self.run_worker(self.load(key))

    async def load(self, key):
        from meshdeck.relay_plan import read

        log = self.query_one(RichLog)
        log.clear()
        log.write("Reading recorded paths…")
        try:
            removed = [self.stations[key]] if key in self.stations else []
            d = await asyncio.to_thread(read, self.path, self.stations, 168, removed, key == "mqtt")
            log.clear()
            log.write(
                Text(
                    "Scenario · " + (key or "baseline") + " removed" if key else "Baseline",
                    style="bold cyan",
                )
            )
            log.write("Observed paths only · " + str(dict(d["states"])))
            if d["limited"]:
                log.write("Limited sample")
            log.write("No surviving recorded route is not proof of isolation.")
            log.write("Critical RF relays · " + str(d["critical"]))
            log.write("Survey priorities · approximate locations")
            for t in d["tasks"][:6]:
                log.write(f"{t['reason']} · {t['position']}")
            for r in d["nodes"]:
                log.write(f"{r['node']}   {r['state']}   {len(r['paths'])} paths")
            log.scroll_home(animate=False)
        except (OSError, sqlite3.Error, ValueError):
            log.write("Planning records unavailable")
        finally:
            self.busy = False


class LabScreen(QuestionScreen):
    BINDINGS = [("escape", "dismiss", "Back")]
    CSS = """LabScreen { background: #09151f; padding: 1; }
    LabScreen RichLog {height:1fr;}
    LabScreen Static {height:auto;color:#74e4c1;}"""

    def __init__(self, path, stations):
        super().__init__()
        self.path, self.stations = path, stations
        self.busy = False
        self.report = None

    def compose(self):
        yield Static("ANTENNA LAB   /   Previous vs last 24 hours   ·   Esc Back")
        yield RichLog(wrap=True, markup=False, highlight=False)
        yield Static(
            "Enter sends your question and aggregate results to Kestrel. Omit private details."
        )
        yield Input(placeholder="How strong is the evidence for a change?", max_length=600)

    def on_mount(self):
        self.query_one(RichLog).focus()
        self.run_worker(self.load())

    async def load(self):
        from meshdeck.lab import compare

        log = self.query_one(RichLog)
        b = int(time.time())
        try:
            d = await asyncio.to_thread(compare, self.path, self.stations, b - 86400, b, 24)
        except (ValueError, OSError, sqlite3.Error):
            log.write("History unavailable")
            return
        a = d["analytics"]
        self.report = {"analytics": a}
        for k in ("before", "after"):
            r = a[k]
            log.write(
                Text(
                    f"{k.upper()} · {r['nodes']} senders · {r['rf']} RF · {r['mqtt']} MQTT"
                    + (" · sampled" if r["limited"] else ""),
                    style="bold cyan",
                )
            )
            for name, v in r["receivers"].items():
                log.write(
                    f"{name} · {v['direct']} direct · {v['nodes']} senders · "
                    f"{v['active_hours']} active UTC hours"
                )
            log.write("Solar − Rook, median dB · " + str(r["paired"]))
            log.write("Solar telemetry · " + str(r["solar"]))
        log.write("Same-sender direct change · " + str(a["solar_minus_rook_direct_change"]))
        log.write("Sender comparison · " + str(a["senders"]))
        log.write("Largest pooled SNR changes (dB) · receiver mix can change")
        for c in sorted(
            (x for x in d["changes"] if "snr_change" in x), key=lambda x: -abs(x["snr_change"])
        )[:10]:
            log.write(f"{c['node']}   {c['snr_change']:+} dB")
        log.scroll_home(animate=False)


class FieldScreen(ModalScreen):
    """Three-receiver evidence without any connection to a radio."""

    BINDINGS = [("escape", "dismiss", "Return"), ("r", "reload", "Refresh")]
    CSS = """FieldScreen { background: #09151f; padding: 1; }
    FieldScreen RichLog { height: 1fr; }
    FieldScreen Static { color: #74e4c1; height: auto; }"""

    def __init__(self, path, stations):
        super().__init__()
        self.path, self.stations = path, stations
        self.busy = False

    def compose(self):
        yield Static("FIELD   /   All retained   ·   R Refresh   ·   Esc Back")
        yield RichLog(wrap=True, markup=False, highlight=False)

    def on_mount(self):
        self.query_one(RichLog).focus()
        self.action_reload()

    def action_reload(self):
        if not self.busy:
            self.busy = True
            self.run_worker(self.load())

    async def load(self):
        from meshdeck.field import read

        log = self.query_one(RichLog)
        log.clear()
        log.write("Reading station and Pocket history…")
        try:
            d = await asyncio.to_thread(read, self.path, self.stations)
            log.clear()
            s = d["sync"]
            stamp = s.get("last_success_ms")
            log.write(
                Text(f"Pocket   {s.get('outcome') or 'No sync'}  ·  {s.get('cursor') or 0:,} rows")
            )
            if stamp:
                log.write(
                    Text(
                        "Last verified  "
                        + time.strftime("%Y-%m-%d %H:%M %Z", time.localtime(stamp / 1000))
                    )
                )
            log.write(
                Text(
                    f"{d['matched']} candidates · {d['mobile']} mobile · {d['three']} all three",
                    style="bold cyan",
                )
            )
            log.write("Same sender and packet ID within 60 s. Times are observed, not relay order.")
            log.write(Text("Coverage   " + str(dict(d["counts"]))))
            log.write(
                "Down = Pocket heard a base. Up = base heard mobile near a GPS fix."
                " Heard = other sender. Sample = GPS only."
            )
            if d["limited"]:
                log.write("Sample limits reached. Use a narrower web interval.")
            for m in d["matches"]:
                log.write(
                    Text(
                        time.strftime("%m-%d %H:%M:%S", time.localtime(m["at"]))
                        + f"  {m['node']}   #{m['packet']}   {m['span']}s",
                        style="bold cyan",
                    )
                )
                for r in m["readings"]:
                    log.write(
                        Text(
                            f"  {r['receiver']:<7}  {r['path']}  "
                            f"SNR {r['snr']}  RSSI {r['rssi']}  hops {r['hops']}"
                        )
                    )
            log.scroll_home(animate=False)
        except (sqlite3.Error, OSError, ValueError):
            log.write("Field history unavailable. R retries.")
        finally:
            self.busy = False


class LiveScreen(ModalScreen):
    """Closing the reader never closes either collector."""

    BINDINGS = [
        ("g", "navigate", "Menu"),
        ("ctrl+g", "navigate", "Menu"),
        ("f2", "navigate", "Menu"),
        ("n", "profile", "Node profile"),
        ("p", "plan", "Planning"),
        ("a", "lab", "Antenna Lab"),
        ("f", "field", "Field"),
        ("1", "choose('observations')", "Packets"),
        ("2", "choose('coverage')", "RF nodes"),
        ("3", "choose('traces')", "Traces"),
        ("4", "choose('jobs')", "Sweeps"),
        ("c", "controls", "Controls"),
        ("escape", "controls", "Controls"),
        ("space", "freeze", "Freeze"),
        ("q", "quit_live", "Quit"),
        ("ctrl+q", "quit_live", "Quit"),
        ("left_square_bracket", "page(-1)", "Newer"),
        ("right_square_bracket", "page(1)", "Older"),
    ]
    CSS = """
    LiveScreen { background: #09151f; color: #d7e8f1; }
    LiveScreen Horizontal { height: 1; }
    LiveScreen Button { height: 1; min-width: 4;
        width: 1fr; padding: 0; border: none;
        background: #20394c; color: #c7deee; }
    LiveScreen Button.selected { background: #245449; color: #97ffda; text-style: bold; }
    LiveScreen Button:hover, LiveScreen Button:focus { background: #a3d9ff; color: #0a2131; }
    #live-title { height: 1; background: #153447; color: #94edce; padding: 0 1; text-style: bold; }
    #live-heading { width: 1fr; }
    #live-menu {width:9;}
    #live-controls { width: 14; background: #74e4c1; color: #092331; }
    #live-cards { height: 7; }
    #live-cards Static { width: 1fr; height: 1fr; border: round #305568; padding: 0 1;
        background: #0d202e; }
    #live-rook { border-title-color: #74e4c1; }
    #live-solar { border-title-color: #ffca85; }
    #live-info { height: auto; color: #a9d7f4; padding: 0 1; }
    #live-table { height: 1fr; background: #09151f; scrollbar-size: 1 1; }
    #live-table > .datatable--header { background: #183747; color: #b6dffc; text-style: bold; }
    #live-table > .datatable--even-row { background: #10222f; }
    #live-table > .datatable--cursor { background: #28526e; color: white; }
    #live-detail-scroll { height: 3; padding: 0 1; background: #102737; color: #b4dcee;
        overflow-y: auto; scrollbar-size: 1 1; }
    #live-help { height: 1; padding: 0 1; color: #a5c6df; }
    #live-detail {height:auto;}
    LiveScreen.tiny #live-cards {display:none;}
    LiveScreen.tiny #live-info {max-height:1;}
    LiveScreen.short #live-cards { height: 5; }
    LiveScreen.short #live-detail-scroll { height: 2; }
    """

    def __init__(self, path, stations):
        super().__init__()
        self.path = path.absolute()
        self.stations = stations
        self.zone = ZoneInfo(configured_tz_name())
        self.view = "observations"
        self.radio = "both"
        self.hours = 24
        self.page = 0
        self.end = None
        self.reading = False
        self.rows = []
        self.more = False
        self.previous = None

    def compose(self):
        with Horizontal(id="live-title"):
            yield Button("G Menu", id="live-menu")
            yield Static("MeshDeck   /   LIVE", id="live-heading")
            yield Button("C  Controls", id="live-controls")
        with Horizontal(id="live-cards"):
            for name in RADIOS:
                yield Static("Reading…", id="live-" + name)
        with Horizontal():
            for key, (name, label) in enumerate(VIEWS.items(), 1):
                yield Button(f"{key} {label}", id="view-" + name)
        with Horizontal():
            for name in ("both", *RADIOS):
                yield Button(name.title(), id="only-" + name)
            yield Button("24 hours", id="live-window")
            yield Button("Freeze", id="live-freeze")
        yield Static("Opening read-only history…", id="live-info", markup=False)
        yield DataTable(id="live-table", cursor_type="row", zebra_stripes=True)
        with VerticalScroll(id="live-detail-scroll"):
            yield Static("", id="live-detail", markup=False)
        with Horizontal():
            yield Button("[ Newer", id="live-newer", disabled=True)
            yield Button("Live", id="live-now")
            yield Button("Older ]", id="live-older", disabled=True)
        yield Static(
            "P Plan   A Lab   F Field   N Profile   Space Freeze  C Controls  Q Quit",
            id="live-help",
        )

    def on_mount(self):
        for name in RADIOS:
            self.query_one("#live-" + name).border_title = name.title()
        self.query_one(DataTable).focus()
        self.reset_view()
        self.set_interval(5, self.tick)

    def on_resize(self, event):
        self.set_class(event.size.height < 28, "short")
        self.set_class(event.size.height < 18, "tiny")
        self.query_one("#live-help", Static).update(
            "G Menu  Tab Focus  ↑↓ Scroll  Enter Open"
            if event.size.width < 80
            else "G Menu   P Plan   A Lab   F Field   N Profile   Space Freeze  C Controls  Q Quit"
        )
        self.previous = None

    def tick(self):
        if not self.reading and self.app.screen is self:
            self.run_worker(self.refresh_history())

    def options(self):
        return self.view, self.radio, self.hours, self.page, self.end

    async def refresh_history(self):
        if self.reading:
            return
        self.reading = True
        options = self.options()
        try:
            summary, data = await asyncio.to_thread(
                read_history, self.path, self.stations, *options
            )
            if self.is_mounted and options == self.options():
                self.draw_report(summary, data)
        except (sqlite3.Error, OSError, ValueError, KeyError, MeshError, OverflowError):
            if self.is_mounted:
                self.query_one("#live-info", Static).update("History unavailable · retrying in 5s")
                for name in RADIOS:
                    self.query_one("#live-" + name, Static).update("Status unknown")
        finally:
            self.reading = False
            if self.is_mounted and options != self.options():
                self.tick()

    def draw_report(self, summary, data):
        now = time.time()
        scale = max(1, *(max(bins) for _, bins, _ in summary.values()))
        for index, name in enumerate(RADIOS):
            state, bins, last = summary[name]
            graph = "".join("▁▂▃▄▅▆▇█"[min(7, round(v / scale * 7))] if v else "·" for v in bins)
            title = Text(
                state.upper(), style="bold " + (COLORS[index] if state == "online" else "#ff9f88")
            )
            title.append(f"  {sum(bins):,} obs", style="#dfebf2")
            title.append("\n" + graph, style=COLORS[index])
            title.append("\nLast  " + (fmt_age(now - last) if last else "—"), style="#b9d7ef")
            if not self.has_class("short"):
                title.append(
                    f"\n\n{WINDOWS[self.hours]}  ·  {max(bins)} peak / bin", style="#91b4cb"
                )
            self.query_one("#live-" + name, Static).update(title)
        mode = "FROZEN" if self.end else "LIVE"
        self.query_one("#live-heading", Static).update(f"MeshDeck  {mode}  ·  Read only")
        info = f"Page {self.page + 1}  ·  {WINDOWS[self.hours]}  ·  {self.radio.title()}"
        if self.view == "coverage":
            counts = data["counts"]
            info += f"   ·   {counts['unique']} RF nodes   {counts['both']} shared"
            info += f"   {counts['rook_only']} Rook only   {counts['solar_only']} Solar only"
        else:
            info += "  ·  per radio"
        self.more = any(
            section["more"]
            for name, section in data["stations"].items()
            if self.radio in ("both", name)
        )
        self.query_one("#live-older", Button).disabled = not self.more
        self.query_one("#live-newer", Button).disabled = self.page == 0
        signature = (self.view, data["stations"])
        if self.previous != signature:
            self.previous = signature
            self.rows = history_rows(data, self.view, self.radio, self.zone)
            table = self.query_one(DataTable)
            row = table.cursor_row
            table.clear(columns=True)
            table.add_columns(*HEADERS[self.view])
            for _, cells, _ in self.rows:
                table.add_row(*cells)
            if self.rows:
                table.move_cursor(row=min(row, len(self.rows) - 1), animate=False)
            self.show_detail()
        self.query_one("#live-info", Static).update(
            info if self.rows else "No matching records   ·   " + info
        )

    @on(DataTable.RowHighlighted)
    def show_detail(self):
        index = self.query_one(DataTable).cursor_row
        detail = (
            self.rows[index][2]
            if 0 <= index < len(self.rows)
            else "Try a wider window or both radios."
        )
        self.query_one("#live-detail", Static).update(detail)

    def reset_view(self):
        self.previous = None
        self.rows = []
        self.query_one(DataTable).clear(columns=True)
        self.show_detail()
        self.query_one("#live-info", Static).update("Reading history…")
        for name in VIEWS:
            self.query_one("#view-" + name).set_class(name == self.view, "selected")
        for name in ("both", *RADIOS):
            self.query_one("#only-" + name).set_class(name == self.radio, "selected")
        self.query_one("#live-window", Button).label = WINDOWS[self.hours]
        self.query_one("#live-freeze", Button).label = "Resume" if self.end else "Freeze"
        self.query_one("#live-older", Button).disabled = True
        self.query_one("#live-newer", Button).disabled = True
        self.more = False
        self.tick()

    def action_choose(self, view):
        self.view = view
        self.page = 0
        self.reset_view()
        self.query_one(DataTable).focus()

    def action_navigate(self):
        items = [(label, "view-" + name) for name, label in VIEWS.items()]
        items.extend(
            [
                ("Node profile", "profile"),
                ("Scroll selected row details", "detail"),
                ("All receivers", "only-both"),
                ("Rook only", "only-rook"),
                ("Solar only", "only-solar"),
                ("Change history window", "live-window"),
                ("Freeze or resume", "live-freeze"),
                ("Older page", "live-older"),
                ("Newer page", "live-newer"),
                ("Back to now", "live-now"),
                ("Planning", "plan"),
                ("Antenna Lab", "lab"),
                ("Field coverage", "field"),
                ("Radio controls", "controls"),
            ]
        )
        self.app.push_screen(Navigation(items), self.menu_choice)

    def menu_choice(self, key):
        if key is None:
            return
        if key == "detail":
            self.query_one("#live-detail-scroll").focus()
        elif "-" in key:
            b = self.query_one("#" + key, Button)
            if b.disabled:
                self.notify("No further pages in that direction.")
            else:
                b.press()
        else:
            getattr(self, "action_" + key)()

    @on(DataTable.RowSelected, "#live-table")
    def open_row(self, event):
        event.stop()
        if self.view == "jobs":
            self.query_one("#live-detail-scroll").focus()
        else:
            self.action_profile()

    def action_plan(self):
        self.app.push_screen(PlanScreen(self.path, self.stations))

    def action_lab(self):
        self.app.push_screen(LabScreen(self.path, self.stations))

    def action_field(self):
        self.app.push_screen(FieldScreen(self.path, self.stations))

    def action_profile(self):
        i = self.query_one(DataTable).cursor_row
        if self.view != "jobs" and 0 <= i < len(self.rows):
            self.app.push_screen(NodeProfile(self.path, self.stations, self.rows[i][1][2].plain))

    def action_controls(self):
        self.dismiss(True)

    def action_quit_live(self):
        self.app.exit()

    def action_freeze(self):
        self.end = None if self.end else int(time.time()) + 1
        if not self.end:
            self.page = 0
        self.reset_view()

    def action_page(self, direction):
        if (direction > 0 and self.more) or (direction < 0 and self.page):
            self.end = self.end or int(time.time()) + 1
            self.page += direction
            self.reset_view()

    def on_button_pressed(self, event):
        event.stop()
        ident = event.button.id
        if ident == "live-menu":
            self.action_navigate()
            return
        if ident == "live-controls":
            self.action_controls()
            return
        if ident in ("live-older", "live-newer"):
            self.action_page(1 if ident == "live-older" else -1)
            return
        if ident == "live-freeze":
            self.action_freeze()
            return
        if ident.startswith("view-"):
            self.action_choose(ident[5:])
            return
        elif ident.startswith("only-"):
            self.radio = ident[5:]
        elif ident == "live-window":
            self.hours = {1: 24, 24: 168, 168: 1}[self.hours]
        elif ident == "live-now":
            self.end = None
        self.page = 0
        self.reset_view()
        self.query_one(DataTable).focus()


class LiveApp(App):
    TITLE = "MeshDeck"

    def __init__(self, path, stations):
        super().__init__()
        self.viewer = LiveScreen(path, stations)

    def on_mount(self):
        self.push_screen(self.viewer, self.exit)
