"""Scriptable commands and entry point for the terminal application."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from rich.console import Console
from rich.table import Table
from rich.text import Text

from meshdeck import __version__
from meshdeck.connection import Session
from meshdeck.daemon import RadioDaemon, default_socket_path
from meshdeck.model import ConnectionSpec, MeshError, display, geojson, node_id, terminal_map
from meshdeck.storage import Store, private_create


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="meshdeck", description="MeshDeck — Meshtastic in your terminal"
    )
    p.add_argument("--version", action="version", version=f"MeshDeck {__version__}")
    conn = p.add_mutually_exclusive_group()
    conn.add_argument("--serial", metavar="PORT", help="USB path, preferably /dev/serial/by-id/…")
    conn.add_argument("--host", help="Radio TCP hostname/IP (port 4403)")
    conn.add_argument("--ble", help="Bluetooth address or device name")
    conn.add_argument("--demo", action="store_true", help="Simulated radio; no hardware access")
    conn.add_argument("--socket", help="Connect via Unix domain socket path")
    conn.add_argument("--profile", help="Saved connection profile")
    p.add_argument("--tcp-port", type=int, default=4403)
    p.add_argument("--timeout", type=float, default=20, help="Radio operation deadline, seconds")
    p.add_argument("--data-dir", type=Path, help="Private local data directory")
    p.add_argument("--json", action="store_true", help="Machine-readable output")
    sub = p.add_subparsers(dest="command")
    sub.add_parser("live", help="Read shared Rook and Solar station history")
    sub.add_parser("ui", help="Open the interactive terminal client (default)")
    sub.add_parser("health", help="Check the daemon, collection and responder without transmitting")
    daemon_p = sub.add_parser("daemon", help="Run 24/7 radio background service with IPC socket")
    daemon_p.add_argument(
        "--listen", dest="listen_socket", type=Path, help="Custom socket path to listen on"
    )
    sub.add_parser("devices", help="List USB serial ports without opening them")
    scripts = sub.add_parser(
        "scripts", help="Manage local scripts for authenticated radio commands"
    )
    scripts.add_argument("--directory", type=Path, help="Alternate local script library")
    actions = scripts.add_subparsers(dest="script_action", required=True)
    actions.add_parser("list", help="List available run words without opening the radio")
    new_script = actions.add_parser("new", help="Create a script template; never overwrite")
    new_script.add_argument("name")
    new_script.add_argument("--language", choices=["sh", "python"], default="sh")
    check_script = actions.add_parser("check", help="Validate scripts without executing them")
    check_script.add_argument("name", nargs="?")
    sub.add_parser("info", help="Read connected radio identity and firmware")
    nodes = sub.add_parser(
        "nodes",
        help="Read node list, signal and device metrics, or manage private local node notes",
    )
    nodes.add_argument(
        "node_action", nargs="?", choices=["note", "notes"], help="Optional local note action"
    )
    nodes.add_argument("target_node", nargs="?", help="Target node ID (!hex) for note")
    nodes.add_argument("note_text", nargs="?", default="", help="Local operator note text")
    nodes.add_argument("--scope", help="Radio scope for local notes")
    nodes.add_argument("--search", default="")
    channels = sub.add_parser("channels", help="Inspect channels; keys are never displayed")
    cs = channels.add_subparsers(dest="action")
    rename = cs.add_parser("rename", help="Rename an enabled channel")
    rename.add_argument("index", type=int)
    rename.add_argument("name")
    rename.add_argument("--yes", action="store_true", help="Confirm writing to the radio")
    send = sub.add_parser("send", help="Send a channel message or direct message")
    send.add_argument("text", nargs="?", help="Message text; omit with --stdin")
    send.add_argument("--stdin", action="store_true", help="Read message from standard input")
    send.add_argument("--to", default="^all", help="Destination ID, or ^all for the channel")
    send.add_argument("--channel", type=int, default=0)
    send.add_argument("--reply", type=int, dest="reply_id")
    send.add_argument("--wait", type=float, default=15, help="Seconds to await acknowledgment")
    listen = sub.add_parser("listen", help="Receive messages and packet metadata")
    listen.add_argument("--seconds", type=float, default=0, help="0 = until Ctrl+C")
    history = sub.add_parser("history", help="Read local history without connecting to a radio")
    history.add_argument("--scope", required=True, help="radio:!12345678 or demo:frankenstein")
    history.add_argument("--channel", type=int)
    history.add_argument("--peer")
    history.add_argument("--limit", type=int, default=200)
    from meshdeck.monitor_cli import add_parser as add_monitor_parser

    add_monitor_parser(sub)
    diagnostics = sub.add_parser("diagnostics", help="Read local diagnostics without radio traffic")
    diagnostics.add_argument("--scope", required=True)
    diagnostics.add_argument("--to")
    diagnostics.add_argument("--label")
    diagnostics.add_argument("--evidence", action="store_true")
    links_p = sub.add_parser(
        "links", help="Read observed radio links and backbone graph without radio traffic"
    )
    links_p.add_argument("--scope", help="Radio scope (defaults to local_node_id in station.toml)")
    links_p.add_argument("--days", type=float, default=7.0)
    links_p.add_argument(
        "--include-gateway-reports",
        action="store_true",
        help="Include gateway-reported, unverified MQTT links in link/backbone summaries",
    )
    gw_p = sub.add_parser(
        "gateways",
        help="Read MQTT gateway-reported, unverified link and header statistics without radio traffic",  # noqa: E501
    )
    gw_p.add_argument("--scope", help="Radio scope")
    gw_p.add_argument("--days", type=float, default=7.0)
    st_p = sub.add_parser(
        "stations",
        help="List primary and imported secondary listening posts with observation and link counts",
    )
    st_p.add_argument("--scope", help="Primary radio scope")
    path_p = sub.add_parser(
        "path", help="Read best observed traceroute paths to a node without radio traffic"
    )
    path_p.add_argument("to")
    path_p.add_argument("--scope", required=True)
    path_p.add_argument("--days", type=float, default=7.0)
    reach_p = sub.add_parser(
        "reach", help="Read confirmed round-trip reach by sector, hops, and lopsided paths"
    )
    reach_p.add_argument("--scope", required=True)
    frontier_p = sub.add_parser(
        "frontier", help="Read frontier nodes heard over LoRa with no responded test"
    )
    frontier_p.add_argument("--scope", required=True)
    probe_p = sub.add_parser(
        "probe", help="Enroll or send a measured DM delivery test to an enrolled node"
    )
    probe_p.add_argument("to", nargs="?")
    probe_p.add_argument("--enroll", metavar="NODE", help="Enroll a node for delivery probes")
    probe_p.add_argument(
        "--summary",
        action="store_true",
        help="Read local delivery test summary without transmitting",
    )
    probe_p.add_argument("--scope", help="Radio scope for local-only --enroll / --summary")
    probe_p.add_argument("--label", default="")
    probe_p.add_argument("--hops", type=int, default=3)
    probe_p.add_argument("--channel", type=int, default=0)
    probe_p.add_argument("--wait", type=float, default=60.0)
    sweep = sub.add_parser("sweep", help="Traceroute all discovered nodes from closest to farthest")
    sweep.add_argument(
        "--interval", type=float, default=60.0, help="Seconds between sends (minimum 60)"
    )
    sweep.add_argument(
        "--action",
        choices=["start", "preview", "status", "pause", "resume", "cancel"],
        default="start",
    )
    sweep.add_argument("--target", action="append", help="Select explicit node IDs (repeatable)")
    sweep.add_argument(
        "--wait", type=float, default=60.0, help="Response timeout window in seconds"
    )
    sweep.add_argument("--hops", type=int, default=7, help="Hop limit (0-7)")
    sweep.add_argument("--channel", type=int, default=0, help="Channel index")
    sweep.add_argument("--label", default="Sweep (closest-out)", help="Diagnostic session label")
    sweep.add_argument(
        "--max-age-minutes", type=float, default=None, help="Only nodes heard within N minutes"
    )
    sweep.add_argument("--limit", type=int, default=None, help="Max number of nodes to trace")
    sweep.add_argument(
        "--frontier", type=int, default=None, help="Preview top N frontier nodes not tested in 24h"
    )
    sweep.add_argument(
        "--escalate",
        action="store_true",
        help="Preview non-responders from last sweep at hop limit 5",
    )
    sweep.add_argument(
        "--include-mqtt-only",
        action="store_true",
        help="Include nodes without LoRa reception evidence in the last 30 days",
    )
    sweep.add_argument(
        "--dry-run", action="store_true", help="Preview ordered node list without transmitting"
    )
    survey_p = sub.add_parser(
        "survey",
        help="Manage GPS drive-test survey nodes and labeled windows without radio traffic",
    )
    survey_p.add_argument("--scope", help="Radio scope")
    survey_p.add_argument("--enroll", metavar="NODE", help="Enroll a GPS node as a survey node")
    survey_p.add_argument("--start", metavar="LABEL", help="Start a labeled survey window")
    survey_p.add_argument("--finish", action="store_true", help="Finish an open survey window")
    survey_p.add_argument("--ident", help="Survey window identifier")
    survey_p.add_argument("--label", default="", help="Survey label filter")
    survey_p.add_argument("--node", help="Filter breadcrumbs to one enrolled survey node")
    survey_p.add_argument("--precise", action="store_true", help="Include exact coordinates")
    los_p = sub.add_parser(
        "los", help="Offline terrain line-of-sight check between two node IDs or LAT,LON points"
    )
    los_p.add_argument("point_a", help="Node ID (!12345678) or LAT,LON")
    los_p.add_argument("point_b", help="Node ID (!12345678) or LAT,LON")
    los_p.add_argument("--scope", help="Radio scope")
    los_p.add_argument("--height-a", type=float, default=None)
    los_p.add_argument("--height-b", type=float, default=None)
    los_p.add_argument("--freq-mhz", type=float, default=None)
    site_p = sub.add_parser(
        "site", help="Offline terrain candidate repeater site evaluation and calibration"
    )
    site_p.add_argument("latitude", type=float)
    site_p.add_argument("longitude", type=float)
    site_p.add_argument(
        "--height", type=float, default=2.0, help="Candidate antenna height in metres"
    )
    site_p.add_argument("--scope", help="Radio scope")
    site_p.add_argument("--freq-mhz", type=float, default=None)
    advise_p = sub.add_parser(
        "advise", help="Display-only hop-limit advisor or prioritized do-next actions"
    )
    advise_p.add_argument("topic", choices=["hops", "next"], nargs="?", default="hops")
    advise_p.add_argument("--scope", help="Radio scope")
    testers_p = sub.add_parser(
        "testers", help="Read summarized responder tester reports without radio traffic"
    )
    testers_p.add_argument("--days", type=float, default=7.0, help="Window in days (default 7)")
    testers_p.add_argument("--scope", help="Radio scope")
    testers_p.add_argument("--precise", action="store_true", help="Include exact coordinates")
    for operation in ("telemetry", "traceroute", "position-request"):
        request = sub.add_parser(operation, help=f"Request {operation} from a specific node")
        request.add_argument("to")
        request.add_argument("--channel", type=int, default=0)
        request.add_argument("--hops", type=int, default=3)
        request.add_argument("--wait", type=float, default=30)
        if operation == "traceroute":
            request.add_argument("--label", default="")
        if operation == "telemetry":
            request.add_argument(
                "--metric",
                default="device_metrics",
                choices=[
                    "device_metrics",
                    "environment_metrics",
                    "power_metrics",
                    "air_quality_metrics",
                    "local_stats",
                ],
            )
    config = sub.add_parser("config", help="Inspect or edit supported radio/module settings")
    cf = config.add_subparsers(dest="action", required=True)
    cf.add_parser("show")
    fields = cf.add_parser("fields")
    fields.add_argument("--search", default="")
    setting = cf.add_parser("set")
    setting.add_argument("path")
    setting.add_argument("value")
    setting.add_argument("--yes", action="store_true", help="Apply; otherwise only preview")
    export = cf.add_parser("export", help="Export a redacted reference, not a restorable backup")
    export.add_argument("path", type=Path)
    owner = sub.add_parser("owner", help="Change the local radio's display names")
    owner.add_argument("name")
    owner.add_argument("short")
    owner.add_argument("--yes", action="store_true")
    for operation in ("favorite", "ignore"):
        favorite = sub.add_parser(operation, help=f"Set or clear a node's {operation} flag")
        favorite.add_argument("to")
        favorite.add_argument("--off", action="store_true")
        favorite.add_argument("--yes", action="store_true")
    pos = sub.add_parser("position-set", help="Set the local radio's fixed GPS position")
    pos.add_argument("latitude", type=float)
    pos.add_argument("longitude", type=float)
    pos.add_argument("--altitude", type=int, default=0)
    pos.add_argument("--yes", action="store_true")
    waypoint = sub.add_parser("waypoint", help="Broadcast a waypoint on a channel")
    waypoint.add_argument("name")
    waypoint.add_argument("latitude", type=float)
    waypoint.add_argument("longitude", type=float)
    waypoint.add_argument("--description", default="")
    waypoint.add_argument("--channel", type=int, default=0)
    waypoint.add_argument("--yes", action="store_true")
    map_parser = sub.add_parser("map", help="Offline coordinate plot or GeoJSON")
    map_parser.add_argument("--geojson", action="store_true")
    for operation in ("reboot", "shutdown"):
        s = sub.add_parser(operation, help=f"Request local radio {operation}")
        s.add_argument("--yes", action="store_true")
    ss_cmd = sub.add_parser(
        "site-search",
        help="Search a bounding box grid (<=2500 pts) for top 10 candidate repeater sites",
    )
    ss_cmd.add_argument(
        "--bbox",
        nargs=4,
        type=float,
        metavar=("S", "W", "N", "E"),
        help="Bounding box: south west north east",
    )
    ss_cmd.add_argument("--height", type=float, default=10.0, help="Candidate antenna height (m)")
    ss_cmd.add_argument(
        "--step", type=float, default=250.0, help="Grid step in meters (default: 250)"
    )
    ss_cmd.add_argument("--terrain-dir", type=Path, help="Terrain .hgt directory")
    ss_cmd.add_argument("--cancel", action="store_true", help="Cancel running daemon site search")
    ss_cmd.add_argument("--status", action="store_true", help="Check daemon site search status")
    ss_cmd.add_argument("--scope", help="Radio scope")
    ss_cmd.add_argument(
        "--save",
        type=int,
        default=0,
        metavar="N",
        help="Save top N (1..10) candidates into sites table as idea",
    )
    sites_p = sub.add_parser(
        "sites", help="Manage candidate repeater sites and run what-if simulations"
    )
    sites_sub = sites_p.add_subparsers(dest="site_action", required=True)
    s_add = sites_sub.add_parser("add", help="Add or update a candidate repeater site")
    s_add.add_argument("name")
    s_add.add_argument("latitude", type=float)
    s_add.add_argument("longitude", type=float)
    s_add.add_argument("--height", type=float, default=10.0)
    s_add.add_argument("--status", default="idea")
    s_add.add_argument("--notes", default="")
    s_add.add_argument("--scope", help="Radio scope")
    s_list = sites_sub.add_parser("list", help="List saved candidate repeater sites")
    s_list.add_argument("--status", default=None)
    s_list.add_argument("--scope", help="Radio scope")
    s_note = sites_sub.add_parser("note", help="Append or replace notes on a saved site")
    s_note.add_argument("name")
    s_note.add_argument("notes")
    s_note.add_argument("--replace", action="store_true")
    s_note.add_argument("--scope", help="Radio scope")
    s_stat = sites_sub.add_parser("status", help="Update status of a saved site")
    s_stat.add_argument("name")
    s_stat.add_argument("status")
    s_stat.add_argument("--scope", help="Radio scope")
    s_rem = sites_sub.add_parser("remove", help="Remove a saved candidate site")
    s_rem.add_argument("name")
    s_rem.add_argument("--scope", help="Radio scope")
    s_wi = sites_sub.add_parser("what-if", help="Simulate single or multi-site repeater build-out")
    s_wi.add_argument("names", nargs="+", help="One or more saved site names")
    s_wi.add_argument("--terrain-dir", type=Path, help="Terrain .hgt directory")
    s_wi.add_argument("--scope", help="Radio scope")
    gaps_p = sub.add_parser(
        "gaps", help="Find coverage gaps from drive-test surveys and suggest repeater locations"
    )
    gaps_p.add_argument(
        "--suggest", action="store_true", help="Search terrain around gaps for repeater suggestions"
    )
    gaps_p.add_argument(
        "--save", action="store_true", help="Save top suggested gap-filler sites into sites table"
    )
    gaps_p.add_argument("--height", type=float, default=10.0, help="Candidate antenna height (m)")
    gaps_p.add_argument(
        "--step", type=float, default=500.0, help="Grid step in meters (default: 500)"
    )
    gaps_p.add_argument("--precise", action="store_true", help="Include exact coordinates")
    gaps_p.add_argument("--terrain-dir", type=Path, help="Terrain .hgt directory")
    gaps_p.add_argument("--scope", help="Radio scope")
    cen_p = sub.add_parser(
        "census", help="30-day mesh census by role, firmware, hardware, and evidence source"
    )
    cen_p.add_argument("--days", type=float, default=30.0, help="Window in days (default: 30)")
    cen_p.add_argument("--scope", help="Radio scope")

    exp_obs = sub.add_parser(
        "export-observations",
        help="Export allowlisted JSONL observations and links since timestamp (no radio needed)",
    )
    exp_obs.add_argument(
        "--since", type=float, default=0.0, help="Unix timestamp lower bound (default: 0)"
    )
    exp_obs.add_argument("--output", type=Path, help="Output file path (optional; default stdout)")
    exp_obs.add_argument("--scope", help="Radio scope")

    imp_obs = sub.add_parser(
        "import-observations",
        help="Idempotently import allowlisted JSONL observations from a second listening post",
    )
    imp_obs.add_argument("file", type=Path, help="JSONL file to import")
    imp_obs.add_argument("--station", required=True, help="Station label (stored as station:LABEL)")

    swh_cmd = sub.add_parser(
        "send-when-heard",
        help="Queue a direct message to send within 5s when the target node is heard over LoRa",
    )
    swh_cmd.add_argument("to", help="Target node ID (!hex)")
    swh_cmd.add_argument("text", help="Message text (<= 200 UTF-8 bytes)")
    swh_cmd.add_argument(
        "--expires",
        type=float,
        default=24.0,
        help="Expiration in hours (default: 24, max: 72)",
    )
    swh_cmd.add_argument(
        "--rf-only",
        action="store_true",
        default=True,
        help="Trigger only on direct/relayed LoRa reception (default: true)",
    )
    swh_cmd.add_argument("--channel", type=int, default=0, help="Channel index (default: 0)")
    swh_cmd.add_argument("--scope", help="Radio scope")

    q_cmd = sub.add_parser("queue", help="List or cancel send-when-heard queued messages")
    q_cmd.add_argument("--cancel", metavar="ID", help="Cancel queued message by ID")
    q_cmd.add_argument("--scope", help="Radio scope")

    hr_cmd = sub.add_parser(
        "hours", help="Show 24-hour local-time utilization and delivery probe strip"
    )
    hr_cmd.add_argument("--days", type=float, default=7.0, help="Window in days (default: 7)")
    hr_cmd.add_argument("--scope", help="Radio scope")

    dg_cmd = sub.add_parser(
        "digest", help="Print network digest and evaluate alerts (no radio needed)"
    )
    dg_cmd.add_argument("--scope", help="Radio scope (default: latest observed scope)")
    dg_cmd.add_argument("--days", type=float, default=7.0, help="Window in days (default: 7)")
    dg_cmd.add_argument(
        "--notify",
        action="store_true",
        help="Pipe digest to configured local notification command",
    )
    profile = sub.add_parser("profiles", help="Save or list connection profiles")
    profile.add_argument("--save", metavar="NAME", help="Save the selected transport as NAME")
    return p


def connection_spec(args, store: Store, default_to_socket: bool = True) -> ConnectionSpec | None:
    if getattr(args, "command", None) != "daemon" and getattr(args, "socket", None):
        return ConnectionSpec("socket", str(args.socket))
    if getattr(args, "profile", None):
        profiles = store.profiles()
        if args.profile not in profiles:
            raise MeshError("No profile by that name. Run 'meshdeck profiles'.")
        return ConnectionSpec(**profiles[args.profile])
    for key, kind in (("serial", "serial"), ("host", "tcp"), ("ble", "ble"), ("demo", "demo")):
        if value := getattr(args, key, None):
            return ConnectionSpec(
                kind, "" if kind == "demo" else value, args.tcp_port, args.timeout
            )
    if default_to_socket:
        sock_p = default_socket_path()
        if sock_p.exists():
            try:
                import socket

                s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                s.connect(str(sock_p))
                s.close()
                return ConnectionSpec("socket", str(sock_p))
            except OSError:
                pass
        devs = list_devices()
        serial_devs = [
            d["port"]
            for d in devs
            if "ttyACM" in d["device"] or "ttyUSB" in d["device"] or "usb" in d["port"]
        ]
        if serial_devs:
            return ConnectionSpec("serial", serial_devs[0])
    return None


def emit(value, *, as_json=False):
    if as_json:
        print(json.dumps(value, ensure_ascii=False, allow_nan=False), flush=True)
        return
    console = Console(highlight=False)
    if isinstance(value, list) and value and isinstance(value[0], dict):
        table = Table()
        keys = list(value[0])
        for key in keys:
            table.add_column(key.replace("_", " "))
        for row in value:
            table.add_row(*(Text(display(row.get(key, ""))) for key in keys))
        console.print(table)
    else:
        console.print(
            Text(
                display(
                    value
                    if isinstance(value, str)
                    else json.dumps(value, indent=2, ensure_ascii=False)
                )
            )
        )


def list_devices():
    from serial.tools.list_ports import comports

    stable = {}
    directory = Path("/dev/serial/by-id")
    if directory.exists():
        stable = {str(p.resolve()): str(p) for p in directory.iterdir()}
    return [
        {"port": stable.get(p.device, p.device), "device": p.device, "description": p.description}
        for p in comports()
    ]


def confirmed(args):
    if not args.yes:
        raise MeshError("This changes the radio. Repeat with --yes to apply the requested change.")


def execute(args, store, output=emit) -> int:
    out = lambda value: output(value, as_json=args.json)  # noqa: E731
    command = args.command or "ui"
    if command == "monitor":
        from meshdeck.monitor_cli import execute as monitor_execute

        out(monitor_execute(args, store))
        return 0
    if command == "sweep":
        from meshdeck.trace_sweep import run_sweep

        sweep_argv = [
            "--action",
            args.action,
            "--interval",
            str(args.interval),
            "--timeout",
            str(args.wait),
            "--hops",
            str(args.hops),
            "--channel",
            str(args.channel),
            "--label",
            args.label,
        ]
        if args.socket:
            sweep_argv.extend(["--socket", str(args.socket)])
        if args.data_dir:
            sweep_argv.extend(["--data-dir", str(args.data_dir)])
        if args.max_age_minutes is not None:
            sweep_argv.extend(["--max-age-minutes", str(args.max_age_minutes)])
        if args.limit is not None:
            sweep_argv.extend(["--limit", str(args.limit)])
        if getattr(args, "frontier", None) is not None:
            sweep_argv.extend(["--frontier", str(args.frontier)])
        if getattr(args, "escalate", False):
            sweep_argv.append("--escalate")
        if getattr(args, "include_mqtt_only", False):
            sweep_argv.append("--include-mqtt-only")
        for target in args.target or []:
            sweep_argv.extend(["--target", target])
        if args.dry_run:
            sweep_argv.append("--dry-run")
        return run_sweep(sweep_argv)
    if command == "diagnostics":
        rows = store.diagnostic_history(args.scope)
        if args.to:
            rows = [r for r in rows if r["destination"] == args.to]
        if args.label is not None:
            rows = [r for r in rows if r["label"] == args.label]
        out(
            {"requests": rows, "evidence": store.diagnostic_unmatched(args.scope)}
            if args.evidence
            else rows
        )
        return 0
    if command == "links":
        from meshdeck.station_config import local_station_id

        loc = local_station_id()
        scope = args.scope or (f"radio:{loc}" if loc else None)
        if not scope:
            raise MeshError("Supply --scope or configure local_node_id in station.toml.")
        store.backfill_links(scope)
        out(
            store.links_report(
                scope,
                window_days=args.days,
                include_gateway_reports=bool(getattr(args, "include_gateway_reports", False)),
            )
        )
        return 0
    if command == "gateways":
        from meshdeck.station_config import local_station_id

        loc = local_station_id()
        scope = args.scope or (f"radio:{loc}" if loc else None)
        if not scope:
            raise MeshError("Supply --scope or configure local_node_id in station.toml.")
        out(store.gateways_report(scope, window_days=args.days))
        return 0
    if command == "stations":
        out(store.stations_summary(primary_scope=args.scope))
        return 0
    if command == "path":
        from meshdeck.links import best_paths

        dest = node_id(args.to, broadcast=False)
        hist = store.diagnostic_history(args.scope, limit=5000)
        out(best_paths(hist, dest, window_days=args.days))
        return 0
    if command == "survey":
        from meshdeck.station_config import local_station_id

        loc = local_station_id()
        scope = args.scope or (f"radio:{loc}" if loc else None)
        if not scope:
            raise MeshError("Supply --scope or configure local_node_id in station.toml.")
        if args.enroll:
            out(store.enroll_survey_node(scope, args.enroll, label=args.label))
        elif args.start:
            out(store.start_survey(scope, args.start))
        elif args.finish:
            out(store.finish_survey(scope, ident=args.ident, label=args.label or None))
        else:
            priv = "precise" if args.precise else "generalized"
            out(store.survey_report(scope, node=args.node, label=args.label or None, privacy=priv))
        return 0
    if command == "export-observations":
        from meshdeck.station_config import local_station_id

        loc = local_station_id()
        scope = args.scope or (f"radio:{loc}" if loc else None)
        if not scope:
            raise MeshError("Supply --scope or configure local_node_id in station.toml.")
        jsonl = store.export_observations_jsonl(scope, since=args.since)
        if args.output:
            private_create(args.output, jsonl)
            out({"exported": str(args.output), "scope": scope, "since": args.since})
        else:
            sys.stdout.write(jsonl)
        return 0
    if command == "import-observations":
        if not args.file.is_file() or args.file.is_symlink():
            raise MeshError("Import file must be an existing regular file.")
        content = args.file.read_text(encoding="utf-8")
        out(store.import_observations_jsonl(content, station_label=args.station))
        return 0
    if command == "site-search":
        from meshdeck.reach import frontier_list
        from meshdeck.station_config import local_station_id
        from meshdeck.terrain import height_values_map, resolve_antenna_heights, search_sites

        if args.cancel or args.status:
            spec = connection_spec(args, store, default_to_socket=True)
            with Session(spec, store) as session:
                session.start()
                act = "cancel" if args.cancel else "status"
                out(session.call("site_search", action=act))
            return 0
        if not args.bbox:
            raise MeshError("Provide --bbox S W N E (or --status / --cancel).")
        loc = local_station_id()
        scope = args.scope or (f"radio:{loc}" if loc else None)
        if not scope:
            raise MeshError("Supply --scope or configure local_node_id in station.toml.")
        st_rows = [s for s in store.stations() if s["scope"] == scope]
        snap_nodes = st_rows[0]["snapshot"].get("nodes", []) if st_rows else []
        merged = store.sync_node_archive({"scope": scope, "nodes": snap_nodes})
        nodes = merged.get("nodes", [])
        hist = store.diagnostic_history(scope, limit=5000)
        obs = store.observation_history(scope, limit=5000)
        diag_obs = store.diagnostic_observations(scope)
        lrep = store.links_report(scope)
        front = frontier_list(nodes, hist, obs, diag_obs)
        heights = height_values_map(
            resolve_antenna_heights(
                nodes,
                [r for r in obs if r.get("kind") == "position"],
                terrain_dir=args.terrain_dir,
            )
        )
        link_ver = f"{len(lrep['links'])}:{lrep['links'][0]['last_seen'] if lrep['links'] else 0}"
        res = search_sites(
            tuple(args.bbox),
            args.height,
            nodes,
            lrep["links"],
            lrep["backbone"],
            lrep["critical_nodes"],
            front,
            terrain_dir=args.terrain_dir,
            step_m=args.step,
            heights=heights,
            link_version=link_ver,
        )
        if getattr(args, "save", 0) and int(args.save) > 0:
            res["saved_sites"] = store.save_search_candidates(scope, res, int(args.save))
        out(res)
        return 0
    if command == "sites":
        from meshdeck.station_config import local_station_id

        loc = local_station_id()
        scope = getattr(args, "scope", None) or (f"radio:{loc}" if loc else None)
        if not scope:
            raise MeshError("Supply --scope or configure local_node_id in station.toml.")
        act = args.site_action
        if act == "add":
            out(
                store.save_site(
                    scope,
                    args.name,
                    args.latitude,
                    args.longitude,
                    height_m=args.height,
                    status=args.status,
                    notes=args.notes,
                )
            )
        elif act == "list":
            out(store.list_sites(scope, status=args.status))
        elif act == "note":
            out(store.update_site_note(scope, args.name, args.notes, replace=args.replace))
        elif act == "status":
            out(store.update_site_status(scope, args.name, args.status))
        elif act == "remove":
            out(store.remove_site(scope, args.name))
        elif act == "what-if":
            out(store.what_if_sites(scope, args.names, terrain_dir=args.terrain_dir))
        return 0
    if command == "gaps":
        from meshdeck.station_config import local_station_id

        loc = local_station_id()
        scope = args.scope or (f"radio:{loc}" if loc else None)
        if not scope:
            raise MeshError("Supply --scope or configure local_node_id in station.toml.")
        priv = "precise" if args.precise else "generalized"
        out(
            store.gaps_report(
                scope,
                suggest=args.suggest,
                save_suggestions=args.save,
                height_m=args.height,
                step_m=args.step,
                privacy=priv,
                terrain_dir=args.terrain_dir,
            )
        )
        return 0
    if command == "census":
        from meshdeck.station_config import local_station_id

        loc = local_station_id()
        scope = args.scope or (f"radio:{loc}" if loc else None)
        if not scope:
            raise MeshError("Supply --scope or configure local_node_id in station.toml.")
        out(store.census_report(scope, window_days=args.days))
        return 0
    if command == "nodes" and getattr(args, "node_action", None) in {"note", "notes"}:
        from meshdeck.station_config import local_station_id

        loc = local_station_id()
        scope = getattr(args, "scope", None) or (f"radio:{loc}" if loc else None)
        if not scope:
            raise MeshError("Supply --scope or configure local_node_id in station.toml.")
        if args.node_action == "note":
            if not args.target_node:
                raise MeshError("Usage: mesh nodes note NODE TEXT")
            out(store.set_node_note(scope, args.target_node, args.note_text or ""))
        else:
            out(store.node_notes(scope))
        return 0
    if command == "send-when-heard":
        from meshdeck.station_config import local_station_id

        loc = local_station_id()
        scope = args.scope or (f"radio:{loc}" if loc else None)
        if not scope:
            raise MeshError("Supply --scope or configure local_node_id in station.toml.")
        item = store.enqueue_when_heard(
            scope,
            args.to,
            args.text,
            channel=args.channel,
            expires_hours=args.expires,
            rf_only=args.rf_only,
        )
        out(item)
        return 0
    if command == "queue":
        from meshdeck.station_config import local_station_id

        loc = local_station_id()
        scope = args.scope or (f"radio:{loc}" if loc else None)
        if not scope:
            raise MeshError("Supply --scope or configure local_node_id in station.toml.")
        if args.cancel:
            out(store.cancel_queue_item(scope, args.cancel))
        else:
            out(store.queue_summary(scope))
        return 0
    if command == "hours":
        from meshdeck.station_config import local_station_id

        loc = local_station_id()
        scope = args.scope or (f"radio:{loc}" if loc else None)
        if not scope:
            raise MeshError("Supply --scope or configure local_node_id in station.toml.")
        out(store.hours_report(scope, days=args.days))
        return 0
    if command == "digest":
        from meshdeck.digest import build_digest, evaluate_alerts, send_notification
        from meshdeck.station_config import local_station_id

        loc = local_station_id()
        scope = args.scope or (f"radio:{loc}" if loc else "radio:local")
        st_rows = [s for s in store.stations() if s["scope"] == scope]
        snap_nodes = st_rows[0]["snapshot"].get("nodes", []) if st_rows else []
        snap = store.sync_node_archive({"scope": scope, "nodes": snap_nodes})
        rep = build_digest(store, scope, snap, days=args.days)
        rep["alerts"] = evaluate_alerts(store, scope, snap, notify=args.notify)
        if args.notify:
            rep["digest_notification"] = send_notification(rep["text"])
        if args.json:
            out(rep)
        else:
            print(rep["text"])
        return 0
    if command == "testers":
        from meshdeck.links import tester_summary
        from meshdeck.station_config import local_station_id

        loc = local_station_id()
        scope = args.scope or (f"radio:{loc}" if loc else None)
        if not scope:
            raise MeshError("Supply --scope or configure local_node_id in station.toml.")
        st_rows = [s for s in store.stations() if s["scope"] == scope]
        snap_nodes = st_rows[0]["snapshot"].get("nodes", []) if st_rows else []
        merged = store.sync_node_archive({"scope": scope, "nodes": snap_nodes})
        hist = store.diagnostic_history(scope, limit=5000)
        reps = store.tester_reports(scope, limit=2000)
        priv = "precise" if args.precise else "generalized"
        out(tester_summary(reps, hist, merged.get("nodes", []), days=args.days, privacy=priv))
        return 0
    if command == "advise":
        from meshdeck.advisor import next_actions
        from meshdeck.reach import advise_hops
        from meshdeck.station_config import local_station_id

        loc = local_station_id()
        scope = args.scope or (f"radio:{loc}" if loc else None)
        if not scope:
            raise MeshError("Supply --scope or configure local_node_id in station.toml.")
        hist = store.diagnostic_history(scope, limit=5000)
        if args.topic == "next":
            st_rows = [s for s in store.stations() if s["scope"] == scope]
            snap_nodes = st_rows[0]["snapshot"].get("nodes", []) if st_rows else []
            merged = store.sync_node_archive({"scope": scope, "nodes": snap_nodes})
            obs = store.observation_history(scope, limit=5000)
            diag_obs = store.diagnostic_observations(scope)
            lks = store.link_rows(scope)
            dels = store.delivery_tests(scope, limit=1000)
            out(next_actions(merged.get("nodes", []), hist, obs, diag_obs, lks, dels, scope=scope))
        else:
            out(advise_hops(hist))
        return 0
    if command in {"los", "site"}:
        from meshdeck.links import backbone, critical_nodes, link_summary
        from meshdeck.presentation import _coordinates
        from meshdeck.reach import frontier_list
        from meshdeck.station_config import antenna_heights, local_station_id
        from meshdeck.terrain import default_terrain_dir, evaluate_site, line_of_sight

        loc = local_station_id()
        scope = args.scope or (f"radio:{loc}" if loc else None)
        st_rows = [s for s in store.stations() if not scope or s["scope"] == scope]
        if not scope and st_rows:
            scope = st_rows[0]["scope"]
        snap_nodes = st_rows[0]["snapshot"].get("nodes", []) if st_rows else []
        merged = (
            store.sync_node_archive({"scope": scope, "nodes": snap_nodes})
            if scope
            else {"nodes": []}
        )
        nodes = merged.get("nodes", [])
        node_map = {n["id"]: n for n in nodes if isinstance(n, dict) and n.get("id")}
        heights = antenna_heights()
        tdir = default_terrain_dir(store.root)

        if command == "los":

            def _resolve_pt(val, override_h):
                if "," in val:
                    lat_s, lon_s = val.split(",", 1)
                    return (
                        (float(lat_s), float(lon_s)),
                        float(override_h if override_h is not None else 2.0),
                        None,
                    )
                nid = node_id(val, broadcast=False)
                n = node_map.get(nid, {})
                c = _coordinates(n.get("position"))
                if not c:
                    raise MeshError(f"Position unknown for node {nid}.")
                h = float(override_h if override_h is not None else heights.get(nid, 2.0))
                return c, h, nid

            ca, ha, id_a = _resolve_pt(args.point_a, args.height_a)
            cb, hb, id_b = _resolve_pt(args.point_b, args.height_b)
            res = line_of_sight(
                ca, cb, terrain_dir=tdir, height_a_m=ha, height_b_m=hb, freq_mhz=args.freq_mhz
            )
            if scope and id_a and id_b:
                pair = tuple(sorted((id_a, id_b)))
                lks = link_summary(store.link_rows(scope), window_days=7)
                res["measured_link"] = next(
                    (lk for lk in lks if (lk["node_a"], lk["node_b"]) == pair), None
                )
            out(res)
            return 0

        raw_links = store.link_rows(scope) if scope else []
        sum_links = link_summary(raw_links)
        bb_links = backbone(raw_links)
        local_id = (
            scope.split(":", 1)[1] if isinstance(scope, str) and ":" in scope else (loc or "")
        )
        crit = critical_nodes(raw_links, local_id) if local_id else []
        hist = store.diagnostic_history(scope, limit=5000) if scope else []
        obs = store.observation_history(scope, limit=5000) if scope else []
        diag_obs = store.diagnostic_observations(scope) if scope else {}
        front = frontier_list(nodes, hist, obs, diag_obs)
        out(
            evaluate_site(
                args.latitude,
                args.longitude,
                args.height,
                nodes,
                sum_links,
                bb_links,
                crit,
                front,
                terrain_dir=tdir,
                heights=heights,
                freq_mhz=args.freq_mhz,
            )
        )
        return 0
    if command in {"reach", "frontier"}:
        from meshdeck.reach import frontier_list, reach_report

        st_rows = [s for s in store.stations() if s["scope"] == args.scope]
        snap_nodes = st_rows[0]["snapshot"].get("nodes", []) if st_rows else []
        merged_snap = store.sync_node_archive({"scope": args.scope, "nodes": snap_nodes})
        hist = store.diagnostic_history(args.scope, limit=5000)
        obs = store.observation_history(args.scope, limit=5000)
        diag_obs = store.diagnostic_observations(args.scope)
        if command == "frontier":
            out(frontier_list(merged_snap.get("nodes", []), hist, obs, diag_obs))
        else:
            out(reach_report(merged_snap.get("nodes", []), hist, obs, diag_obs))
        return 0
    if command == "probe" and (args.enroll or args.summary):
        from meshdeck.delivery import delivery_summary
        from meshdeck.station_config import local_station_id

        loc = local_station_id()
        scope = args.scope or (f"radio:{loc}" if loc else None)
        if not scope:
            raise MeshError("Supply --scope or configure local_node_id in station.toml.")
        if args.enroll:
            out(store.enroll_probe_target(scope, args.enroll, label=args.label))
        else:
            store.reconcile_delivery_probes(scope)
            rows = store.delivery_tests(scope, limit=1000)
            out(
                {
                    "summary": delivery_summary(rows),
                    "tests": rows[:50],
                    "targets": store.probe_targets(scope),
                }
            )
        return 0
    if command == "traceroute":
        from meshdeck.diagnostics import timeout_value

        timeout_value(args.wait)
    if command == "scripts":
        from meshdeck.shell_scripts import main as scripts_main

        options = ["--directory", str(args.directory)] if args.directory else []
        options.append(args.script_action)
        if args.script_action == "new":
            options.extend([args.name, "--language", args.language])
        elif args.script_action == "check" and args.name:
            options.append(args.name)
        return scripts_main(options, as_json=args.json)
    if command == "daemon":
        radio_spec = connection_spec(args, store, default_to_socket=False)
        if not radio_spec:
            devs = list_devices()
            serial_devs = [
                d["port"]
                for d in devs
                if "ttyACM" in d["device"] or "ttyUSB" in d["device"] or "usb" in d["port"]
            ]
            if serial_devs:
                radio_spec = ConnectionSpec("serial", serial_devs[0])
            else:
                raise MeshError("No radio detected. Connect a USB radio or pass --serial.")
        sock_path = getattr(args, "listen_socket", None)
        daemon = RadioDaemon(radio_spec, store, socket_path=sock_path)
        daemon.start()
        import signal

        def _term(sig, frame):
            daemon.stop()
            sys.exit(0)

        signal.signal(signal.SIGINT, _term)
        signal.signal(signal.SIGTERM, _term)
        try:
            while daemon.running.is_set():
                time.sleep(1)
        except (KeyboardInterrupt, SystemExit):
            daemon.stop()
        return 0
    if command == "devices":
        out(list_devices())
        return 0
    if command == "history":
        out(
            store.history(
                args.scope,
                channel=args.channel,
                peer=node_id(args.peer, broadcast=False) if args.peer else None,
                limit=args.limit,
            )
        )
        return 0
    spec = connection_spec(args, store)
    if command == "profiles":
        if args.save:
            if not spec:
                raise MeshError("Choose --serial, --host, --ble, or --demo when saving a profile.")
            store.save_profile(args.save, spec)
        out(store.profiles())
        return 0
    if command == "ui":
        if args.json:
            raise MeshError("--json is for scriptable commands, not the terminal interface.")
        from meshdeck.ui import MeshDeckApp

        MeshDeckApp(store, spec).run()
        return 0
    if not spec:
        raise MeshError(
            "Choose --serial PORT, --host HOST, --ble ADDRESS, --profile NAME, or --demo."
        )
    if command in {"owner", "favorite", "ignore", "position-set", "waypoint", "reboot", "shutdown"}:
        confirmed(args)
    if command == "channels" and args.action == "rename":
        confirmed(args)
    if hasattr(args, "wait") and not 0 <= args.wait <= 600:
        raise MeshError("--wait must be between 0 and 600 seconds.")
    if command == "listen" and not 0 <= args.seconds <= 86400:
        raise MeshError("--seconds must be between 0 and 86400 (0 means until Ctrl+C).")
    with Session(spec, store) as session:
        snap = session.snapshot
        if command == "info":
            out({k: snap[k] for k in ("scope", "local_id", "demo", "connected", "metadata")})
        elif command == "nodes":
            out([n for n in snap["nodes"] if args.search.lower() in str(n).lower()])
        elif command == "channels":
            out(
                session.call("channel_rename", index=args.index, name=args.name)
                if args.action == "rename"
                else snap["channels"]
            )
        elif command == "map":
            out(geojson(snap["nodes"]) if args.geojson else terminal_map(snap["nodes"]))
        elif command == "send":
            if args.stdin and args.text is not None:
                raise MeshError("Use either text or --stdin, not both.")
            text = sys.stdin.read(4096).rstrip("\n") if args.stdin else args.text or ""
            result = session.call(
                "send", text=text, to=args.to, channel=args.channel, reply_id=args.reply_id
            )
            deadline = time.monotonic() + args.wait
            status = result["status"]
            while status == "queued" and time.monotonic() < deadline and session.connected:
                time.sleep(0.05)
                status = store.message_status(session.scope, result["packet_id"]) or "queued"
            if status == "queued" and args.wait > 0:
                store.unconfirmed(session.scope, result["packet_id"])
                status = store.message_status(session.scope, result["packet_id"])
            # Do not echo the message body into automation logs.
            out(
                {
                    "packet_id": result["packet_id"],
                    "status": status,
                    "note": "An acknowledgment is not a read receipt.",
                }
            )
            return 3 if status == "unconfirmed" else 4 if status.startswith("failed") else 0
        elif command == "probe":
            import datetime

            from meshdeck.delivery import delivery_summary

            if not args.to:
                raise MeshError("Specify a target node ID or use --enroll / --summary.")
            dest = node_id(args.to, broadcast=False)
            now = time.time()
            probe_row = store.create_delivery_probe(
                session.scope,
                dest,
                label=args.label,
                hop_limit=args.hops,
                now=now,
                timeout=args.wait,
                reserve_cooldown=True,
            )
            hhmm = datetime.datetime.fromtimestamp(now, datetime.UTC).strftime("%H:%M")
            msg_text = f"MeshDeck delivery test {hhmm}"
            sent_res = session.call("send", text=msg_text, to=dest, channel=args.channel)
            pkt_id = sent_res.get("packet_id")
            if isinstance(pkt_id, int):
                store.bind_delivery_probe_packet(
                    session.scope, probe_row["ident"], pkt_id, now=time.time()
                )
            deadline = time.monotonic() + args.wait
            while time.monotonic() < deadline and session.connected:
                store.reconcile_delivery_probes(session.scope, now=time.time())
                cur = store.delivery_tests(session.scope, ident=probe_row["ident"])[0]
                if cur["state"] in {"delivered", "failed"}:
                    break
                time.sleep(0.2)
            store.reconcile_delivery_probes(
                session.scope, now=time.time() if args.wait > 0 else now
            )
            final_row = store.delivery_tests(session.scope, ident=probe_row["ident"])[0]
            if final_row["state"] in {"reserved", "submitted"} and args.wait > 0:
                store.reconcile_delivery_probes(session.scope, now=final_row["deadline"] + 1)
                final_row = store.delivery_tests(session.scope, ident=probe_row["ident"])[0]
            out(
                {
                    "probe": final_row,
                    "summary": delivery_summary(store.delivery_tests(session.scope, limit=500)),
                }
            )
            return 0
        elif command in {"telemetry", "traceroute", "position-request"}:
            result = session.call(
                command.replace("-", "_"),
                to=args.to,
                channel=args.channel,
                hops=args.hops,
                metric=getattr(args, "metric", "device_metrics"),
                **(
                    {"trace_timeout": args.wait, "label": args.label}
                    if command == "traceroute"
                    else {}
                ),
            )
            out(session.await_response(result, args.wait))
        elif command == "config":
            if args.action == "show":
                out(snap["config"])
            elif args.action == "fields":
                out([f for f in snap["fields"] if args.search.lower() in f["path"]])
            elif args.action == "set":
                result = session.call(
                    "config_set" if args.yes else "config_preview", path=args.path, value=args.value
                )
                if not args.yes:
                    result["status"] = "preview only; add --yes to apply"
                out(result)
            else:
                private_create(args.path, json.dumps(snap["config"], indent=2) + "\n")
                out(
                    {
                        "saved": str(args.path),
                        "note": "Redacted reference; not a restorable backup.",
                    }
                )
        elif command == "listen":
            deadline = time.monotonic() + args.seconds if args.seconds else float("inf")
            while time.monotonic() < deadline:
                if not session.connected:
                    raise MeshError("Radio disconnected. Reconnect to continue listening.")
                for event in session.drain():
                    out(event)
                time.sleep(0.1)
        else:
            values = vars(args).copy()
            values["enabled"] = not values.get("off", False)
            out(session.call(command.replace("-", "_"), **values))
        if (
            command
            in {
                "owner",
                "favorite",
                "ignore",
                "position-set",
                "waypoint",
                "reboot",
                "shutdown",
            }
            or (command == "config" and args.action == "set" and args.yes)
            or (command == "channels" and args.action == "rename")
        ):
            # Allow serial output to drain before the client disconnects.
            time.sleep(1)
    return 0


def main(argv=None):
    args = parser().parse_args(argv)
    store = None
    try:
        if args.command == "health":
            from meshdeck.connection import SocketClient

            if args.serial or args.host or args.ble or args.demo or args.profile:
                raise MeshError("Health uses the daemon socket only. Use --socket PATH.")
            spec = ConnectionSpec("socket", args.socket or "", timeout=args.timeout)
            client = SocketClient(spec, lambda _event: None)
            try:
                client.ready()
                health = client.call("health")
            finally:
                client.close()
            emit(health, as_json=args.json)
            age = health["snapshot_age_seconds"]
            return (
                0
                if (
                    health["connected"]
                    and health["responder_worker"]
                    and age is not None
                    and age < 90
                )
                else 1
            )
        if args.command == "live":
            from platformdirs import user_data_path

            from meshdeck.live_ui import LiveApp, station_ids

            if args.json or args.demo or args.serial or args.host or args.ble or args.profile:
                raise MeshError("Live reads local history. Use ui for a separate radio connection.")
            root = args.data_dir or user_data_path("meshdeck", appauthor=False)
            if not LiveApp(root / "history.sqlite3", station_ids()).run():
                return 0
            args.command = "ui"
            args.socket = args.socket or str(default_socket_path())
        store = Store(args.data_dir)
        return execute(args, store)
    except KeyboardInterrupt:
        return 130
    except MeshError as exc:
        message = display(str(exc))
    except FileExistsError:
        message = "That file already exists. Choose a new export path."
    except (PermissionError, OSError):
        message = "Could not access a required file or device. Check its path and permissions."
    finally:
        if store:
            store.close()
    if args.json:
        print(json.dumps({"error": message}), file=sys.stderr)
    else:
        print(f"MeshDeck: {message}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
