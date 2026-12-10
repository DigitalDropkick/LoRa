"""Read-only projection for the optional dashboard. No Session or radio worker."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import socket
import sqlite3
import threading
import time
from pathlib import Path

from meshdeck.advisor import next_actions
from meshdeck.coverage import coverage_report
from meshdeck.delivery import DeliveryStore, delivery_summary
from meshdeck.diagnostics import DiagnosticsStore, classify_rf_evidence
from meshdeck.intelligence import intelligence_report
from meshdeck.links import (
    LinkStore,
    backbone,
    best_paths,
    critical_nodes,
    link_summary,
    tester_arrival_class,
    tester_summary,
)
from meshdeck.monitoring_storage import MonitoringStore
from meshdeck.observations import ObservationStore
from meshdeck.observatory import (
    antenna_configuration_comparisons,
    connection_topology_analysis,
    node_rows,
    overview,
    per_radio_statistics,
    power_state,
    safe_snapshot,
    session_comparisons,
    snr_rssi_history,
)
from meshdeck.planning import PlanningStore
from meshdeck.presentation import _coordinates as usable_coordinates
from meshdeck.reach import frontier_list, reach_report
from meshdeck.station_config import hub_node_id
from meshdeck.survey import SurveyStore
from meshdeck.sweeps import load_sweep
from meshdeck.telemetry_collection import CollectionStore
from meshdeck.terrain import (
    default_terrain_dir,
    display_profile,
    evaluate_site,
    height_values_map,
    profile,
    resolve_antenna_heights,
    search_sites,
)


def _build_recent_events_and_tiles(
    history_store, scope: str | None, result: dict, now: float
) -> None:
    from meshdeck.ui_format import (
        arrival_word,
        configured_tz_name,
        fmt_age,
        fmt_count_of,
        fmt_distance,
        fmt_percent,
        fmt_time,
        fmt_voltage,
        message_word,
        node_display_name,
    )

    tz_name = result.get("timezone") or configured_tz_name()
    nodes = result.get("nodes") or []
    node_map = {n["id"]: n for n in nodes if isinstance(n, dict) and n.get("id")}

    def _nname(nid: str | None) -> str:
        if not nid:
            return "Unknown"
        rec = node_map.get(nid)
        return node_display_name(rec) if rec else str(nid)

    local_node = next((n for n in nodes if n.get("local")), None) or {}
    local_m = local_node.get("metrics") or {}
    s = result.get("summary") or {}

    # Backbone, critical, reach, and queue summaries for the 8 Mesh Now tiles
    bb_count = 0
    crit_count = 0
    far_dist_disp = "—"
    far_qual = "no round trips yet"
    q_waiting = 0
    q_qual = "none queued"
    if scope:
        try:
            lrep = history_store.links_report(scope, now=now)
            bb_count = len(lrep.get("backbone") or [])
            crit_count = len(lrep.get("critical_nodes") or [])
        except Exception:
            pass
        try:
            from meshdeck.reach import confirmed_reach

            cr = confirmed_reach(nodes, result.get("history") or [], now=now)
            far = cr.get("overall_farthest")
            if far:
                far_dist_disp = fmt_distance(far.get("distance_km"))
                fh = far.get("forward_hops")
                hops_lbl = f"{fh} hop{'' if fh == 1 else 's'}" if isinstance(fh, int) else "? hops"
                far_qual = f"{far.get('sector') or ''} · {hops_lbl}".strip(" ·")
        except Exception:
            pass
        try:
            qsum = history_store.queue_summary(scope, now=now)
            q_waiting = int(qsum.get("queued") or 0)
            w_reasons = qsum.get("waiting_reasons") or {}
            top_r = next((k for k, v in w_reasons.items() if v > 0), "")
            q_qual = (
                top_r
                if (q_waiting > 0 and top_r)
                else (f"{qsum.get('delivered', 0)} delivered" if qsum.get("delivered") else "")
            )
        except Exception:
            pass

    sw = result.get("sweep") or {}
    sw_state = str(sw.get("state") or "idle").lower()
    sw_done = int(sw.get("completed") or 0)
    sw_tot = int(sw.get("total") or 0)
    sw_qual = f"last: {sw_done} of {sw_tot}" if sw_tot > 0 else "no sweeps run"

    ch_disp = fmt_percent(local_m.get("channelUtilization"))
    tx_disp = fmt_percent(local_m.get("airUtilTx"))
    volt_disp = fmt_voltage(local_m.get("voltage"))
    power = power_state(local_m)
    pwr_qual = (
        "external"
        if power["external_power"]
        else fmt_percent(power["battery_percent"])
        if power["battery_percent"] is not None
        else "no telemetry"
    )
    up_sec = local_m.get("uptimeSeconds")
    uptime_disp = fmt_age(up_sec) if isinstance(up_sec, (int, float)) and up_sec >= 0 else "—"

    short_lbl = local_node.get("short_name") or local_node.get("name") or "STATION"
    status_word = (
        "online"
        if result.get("connected")
        else ("cached" if result.get("daemon_available") else "offline")
    )
    window = result.get("window_minutes", 60)
    if window % 1440 == 0:
        window_label = f"{window // 1440}d"
    elif window % 60 == 0:
        window_label = f"{window // 60}h"
    else:
        window_label = f"{window}m"
    result["station_pill_display"] = (
        f"● {short_lbl} {status_word} · {s.get('recent', 0)} heard in {window_label} · channel {ch_disp}"
    )
    result["station_row_display"] = (
        f"{node_display_name(local_node)} · {local_node.get('hardware') or 'Meshtastic'} · "
        f"uptime {uptime_disp} · {result.get('total_observations', 0)} observations stored"
    )
    result["overview_tiles"] = [
        {
            "id": "tile-heard",
            "label": f"Heard {window_label}",
            "value": str(s.get("recent", 0)),
            "qualifier": f"of {s.get('known', 0)}",
            "href": "#/nodes",
        },
        {
            "id": "tile-answering",
            "label": "Answering",
            "value": f"{s.get('responding_nodes', 0)} node{'' if s.get('responding_nodes') == 1 else 's'}",  # noqa: E501
            "qualifier": fmt_count_of(s.get("responses"), s.get("tests")),
            "href": "#/tests",
        },
        {
            "id": "tile-backbone",
            "label": "Backbone",
            "value": f"{bb_count} link{'' if bb_count == 1 else 's'}",
            "qualifier": f"{crit_count} critical",
            "href": "#/network/links",
        },
        {
            "id": "tile-farthest",
            "label": "Farthest",
            "value": far_dist_disp,
            "qualifier": far_qual,
            "href": "#/network/reach",
        },
        {
            "id": "tile-channel",
            "label": "Channel",
            "value": ch_disp,
            "qualifier": f"TX {tx_disp}",
            "href": "#/network/hours",
        },
        {
            "id": "tile-power",
            "label": "Base power",
            "value": volt_disp,
            "qualifier": pwr_qual,
            "href": "#/power",
        },
        {
            "id": "tile-queue",
            "label": "Queue",
            "value": f"{q_waiting} waiting",
            "qualifier": q_qual,
            "href": "#/network/hours",
        },
        {
            "id": "tile-sweep",
            "label": "Sweep",
            "value": sw_state,
            "qualifier": sw_qual,
            "href": "#/tests",
        },
    ]

    # Build merged newest-first Recent activity list (last 15 events, NEVER message text)
    events = []
    for h in (result.get("history") or [])[:30]:
        if h.get("state") in {"responded", "late-response"}:
            t_ev = float(h.get("response_time") or h.get("requested") or 0)
            el = h.get("elapsed")
            el_s = f" in {round(float(el))}s" if isinstance(el, (int, float)) else ""
            events.append(
                {
                    "time": t_ev,
                    "time_display": fmt_time(t_ev, now=now, tz_name=tz_name),
                    "kind": "test",
                    "text": f"Route test to {_nname(h.get('destination'))} answered{el_s}",
                    "href": "#/tests",
                    "target_id": h.get("ident"),
                }
            )
    if scope:
        try:
            for tr in history_store.tester_reports(scope, limit=15):
                t_ev = float(tr.get("observed") or 0)
                hs, hl = tr.get("hop_start"), tr.get("hop_limit")
                _, arrival = tester_arrival_class(tr.get("transport"), hs, hl)
                arr_w = (
                    arrival_word(arrival)["word"] if arrival != "Unknown" else "transport unknown"
                )
                if arrival == "RF relayed":
                    hops = hs - hl
                    arr_w += f", {hops} hop{'' if hops == 1 else 's'}"
                rt_w = (
                    " · round trip answered"
                    if tr.get("roundtrip_outcome") == "roundtrip_replied"
                    else ""
                )
                events.append(
                    {
                        "time": t_ev,
                        "time_display": fmt_time(t_ev, now=now, tz_name=tz_name),
                        "kind": "tester",
                        "text": f"{_nname(tr.get('sender'))} tested · {arr_w}{rt_w}",
                        "href": "#/tests/testers",
                        "target_id": tr.get("sender"),
                    }
                )
        except Exception:
            pass
        try:
            with history_store.lock:
                msg_rows = history_store.db.execute(
                    "SELECT packet_id, sender, target, direction, status, time "
                    "FROM messages WHERE scope=? ORDER BY time DESC, rowid DESC LIMIT 15",
                    (scope,),
                ).fetchall()
            for mr in msg_rows:
                t_ev = float(mr["time"] or 0)
                if mr["direction"] == "out":
                    who = "channel" if mr["target"] == "^all" else _nname(mr["target"])
                    mw = message_word(mr["status"])["word"]
                    txt = f"Message sent to {who} · {mw}"
                else:
                    # Message history has no per-packet transport evidence.
                    txt = f"Message from {_nname(mr['sender'])}"
                events.append(
                    {
                        "time": t_ev,
                        "time_display": fmt_time(t_ev, now=now, tz_name=tz_name),
                        "kind": "message",
                        "text": txt,
                        "href": f"#/nodes/{mr['sender'] if mr['direction'] == 'in' else mr['target']}",  # noqa: E501
                        "target_id": str(mr["packet_id"]),
                    }
                )
        except Exception:
            pass
    for n in nodes:
        if n.get("local") or not n.get("recent"):
            continue
        obs = n.get("observation") or {}
        t_ev = float(obs.get("observed_at") or n.get("last_heard") or 0)
        if t_ev > 0 and n.get("reception_display") in {"heard direct", "heard relayed"}:
            events.append(
                {
                    "time": t_ev,
                    "time_display": fmt_time(t_ev, now=now, tz_name=tz_name),
                    "kind": "node",
                    "text": f"Node heard over radio: {n.get('display_name') or n.get('name')} · {n.get('reception_display')}",  # noqa: E501
                    "href": f"#/nodes/{n['id']}",
                    "target_id": n["id"],
                }
            )
    events.sort(key=lambda x: -float(x.get("time") or 0))
    result["recent_events"] = events[:15]


def _enrich_state_display(result: dict, now: float) -> dict:
    from meshdeck.ui_format import (
        arrival_word,
        configured_tz_name,
        fmt_age,
        fmt_count_of,
        fmt_distance,
        fmt_percent,
        fmt_rssi,
        fmt_snr,
        fmt_time,
        fmt_voltage,
        node_display_name,
        route_summary_word,
        signal_word,
        test_word,
    )

    tz_name = configured_tz_name()
    result["timezone"] = tz_name
    result["generated_at_display"] = fmt_time(now, now=now, tz_name=tz_name)
    result["generated_at_detail_display"] = fmt_time(now, detail=True, now=now, tz_name=tz_name)
    snap_at = result.get("snapshot_at")
    result["snapshot_age_display"] = (
        fmt_age(now - float(snap_at)) if isinstance(snap_at, (int, float)) else "—"
    )
    s = result.get("summary") or {}
    s["known_of_total_display"] = fmt_count_of(s.get("recent"), s.get("known"))
    s["responses_of_tests_display"] = fmt_count_of(s.get("responses"), s.get("tests"), "answered")
    s["rf_verified_display"] = (
        f"{s['rf_verified']} radio-only round trip{'' if s['rf_verified'] == 1 else 's'}"
        if s.get("rf_verified")
        else "none yet"
    )
    for n in result.get("nodes") or []:
        is_loc = bool(n.get("local"))
        n["display_name"] = node_display_name(n)
        n["age_display"] = "online" if is_loc else fmt_age(n.get("age"))
        n["last_heard_display"] = (
            "now" if is_loc else fmt_time(n.get("last_heard"), now=now, tz_name=tz_name)
        )
        n["distance_display"] = "0 ft" if is_loc else fmt_distance(n.get("distance"))
        n["snr_display"] = fmt_snr(n.get("snr"))
        n["rssi_display"] = fmt_rssi(n.get("rssi"))
        n["signal"] = signal_word(n.get("snr"))
        arr = arrival_word(n.get("reception"), local=is_loc)
        n["arrival"] = arr
        n["reception_display"] = arr["word"]
        tw = test_word(n.get("state"), local=is_loc)
        n["test"] = tw
        n["state_display"] = tw["word"]
        m = n.get("metrics") or {}
        n["voltage_display"] = fmt_voltage(m.get("voltage"))
        n["channel_utilization_display"] = fmt_percent(m.get("channelUtilization"))
        n["air_util_tx_display"] = fmt_percent(m.get("airUtilTx"))
        n["uptime_display"] = fmt_age(m.get("uptimeSeconds"))
        power = power_state(m)
        if power["external_power"]:
            n["power_display"] = "On external power"
        elif power["battery_percent"] is not None:
            n["power_display"] = fmt_percent(power["battery_percent"])
        else:
            n["power_display"] = "No telemetry yet"

    for r in result.get("history") or []:
        r["requested_display"] = fmt_time(r.get("requested"), now=now, tz_name=tz_name)
        r["requested_detail_display"] = fmt_time(
            r.get("requested"), detail=True, now=now, tz_name=tz_name
        )
        r["response_time_detail_display"] = fmt_time(
            r.get("response_time"), detail=True, now=now, tz_name=tz_name
        )
        tw = test_word(r.get("state"))
        r["test"] = tw
        r["state_display"] = tw["word"]
        r["route_summary_display"] = route_summary_word(
            r.get("transport"), r.get("forward"), r.get("back")
        )
        r["response_snr_display"] = fmt_snr(r.get("response_snr"))
        r["response_rssi_display"] = fmt_rssi(r.get("response_rssi"))

    for c in result.get("comparisons") or []:
        c["responses_of_settled_display"] = fmt_count_of(c.get("responses"), c.get("settled"))
        c["response_pct_display"] = (
            fmt_percent((c.get("response_fraction") or 0) * 100) if c.get("settled") else "—"
        )
        c["median_min_forward_snr_display"] = fmt_snr(c.get("median_min_forward_snr"))

    for a in result.get("antenna_comparisons") or []:
        a["started_at_display"] = fmt_time(a.get("started_at"), now=now, tz_name=tz_name)
        a["responses_of_settled_display"] = fmt_count_of(a.get("responses"), a.get("settled"))
        a["response_pct_display"] = (
            fmt_percent((a.get("response_fraction") or 0) * 100) if a.get("settled") else "—"
        )
        a["median_forward_snr_display"] = fmt_snr(a.get("median_forward_snr_db"))
        a["median_return_snr_display"] = fmt_snr(a.get("median_return_snr_db"))
    return result


def _enrich_analysis_display(value: dict, now: float, local_id: str | None = None) -> dict:
    from meshdeck.ui_format import (
        configured_tz_name,
        fmt_age,
        fmt_count_of,
        fmt_percent,
        fmt_time,
        fmt_voltage,
        test_word,
    )

    tz_name = configured_tz_name()
    value["timezone"] = tz_name
    value["generated_at_display"] = fmt_time(now, now=now, tz_name=tz_name)
    for p in value.get("power") or []:
        p["voltage_display"] = fmt_voltage(p.get("voltage")) if p.get("voltage") is not None else ""
        p["percent_display"] = (
            fmt_percent(p.get("reported_percent")) if p.get("reported_percent") is not None else ""
        )
        p["telemetry_age_display"] = (
            fmt_age(p.get("telemetry_age")) if p.get("last_telemetry") else "No telemetry yet"
        )
        p["last_telemetry_display"] = fmt_time(
            p.get("last_telemetry"), detail=True, now=now, tz_name=tz_name
        )
        p["measurement_at_display"] = fmt_time(
            p.get("measurement_at"), detail=True, now=now, tz_name=tz_name
        )
        if p.get("external_power"):
            p["status_display"] = "On external power"
            p["status_tone"] = "good"
            p["status_symbol"] = "●"
        elif (
            not p.get("last_telemetry")
            and p.get("voltage") is None
            and p.get("reported_percent") is None
        ):
            p["status_display"] = "No telemetry yet"
            p["status_tone"] = "dim"
            p["status_symbol"] = "?"
        else:
            tw = test_word(p.get("status"))
            p["status_display"] = tw["word"]
            p["status_tone"] = tw["tone"]
            p["status_symbol"] = tw["symbol"]

    for h in value.get("critical_nodes") or []:
        is_loc = bool(h.get("local") or h.get("node") == local_id)
        h["last_observation_display"] = (
            "now" if is_loc else fmt_time(h.get("last_observation"), now=now, tz_name=tz_name)
        )
        h["last_response_display"] = (
            "" if is_loc else fmt_time(h.get("last_response"), now=now, tz_name=tz_name)
        )
        if is_loc:
            h["state_display"] = "This station · online"
            h["state_tone"] = "good"
            h["state_symbol"] = "●"
        else:
            tw = test_word(h.get("state"))
            h["state_display"] = tw["word"]
            h["state_tone"] = tw["tone"]
            h["state_symbol"] = tw["symbol"]

    power_labels = {p["node"]: p["status_display"] for p in value.get("power") or []}
    for h in value.get("health") or []:
        is_loc = bool(h.get("local") or h.get("node") == local_id)
        h["last_observation_display"] = (
            "now" if is_loc else fmt_time(h.get("last_observation"), now=now, tz_name=tz_name)
        )
        h["last_response_display"] = (
            "—" if is_loc else fmt_time(h.get("last_response"), now=now, tz_name=tz_name)
        )
        h["responses_of_settled_display"] = (
            "—" if is_loc else fmt_count_of(h.get("responses"), h.get("settled"))
        )
        if is_loc:
            h["state_display"] = "this station · online"
            h["state_tone"] = "good"
            h["power_status_display"] = power_labels.get(h.get("node"), "No telemetry yet")
        else:
            tw = test_word(h.get("state"))
            h["state_display"] = tw["word"]
            h["state_tone"] = tw["tone"]
            pw = str(h.get("power_status") or "")
            h["power_status_display"] = (
                "normal"
                if pw in {"OBSERVED-NORMAL", "healthy"}
                else ("No telemetry yet" if pw in {"UNKNOWN", "unknown", ""} else pw.lower())
            )

    for st_item in value.get("stations") or []:
        st_item["age_display"] = (
            fmt_age(now - float(st_item["last_seen"]))
            if isinstance(st_item.get("last_seen"), (int, float))
            else "—"
        )
    return value


class ReadOnlyHistory(
    DiagnosticsStore,
    ObservationStore,
    MonitoringStore,
    CollectionStore,
    LinkStore,
    DeliveryStore,
    SurveyStore,
    PlanningStore,
):
    def __init__(self, path):
        self.path = Path(path).resolve()
        self.root = self.path.parent
        self.lock = threading.RLock()
        self._local = threading.local()
        self._connections = []
        required = {
            "diagnostic_requests",
            "diagnostic_events",
            "network_observations",
            "diagnostic_sweeps",
            "monitor_policies",
            "monitor_alerts",
            "monitor_alert_events",
            "monitor_stations",
            "station_receipts",
            "readiness_paths",
            "field_tests",
            "outage_drills",
        }
        present = {
            r[0] for r in self.db.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        if not required <= present:
            self.close()
            raise RuntimeError(
                "Daemon observatory storage upgrade required. Web never migrates databases."
            )

    @property
    def db(self):
        # FastAPI serves reports on worker threads. Give each its own read-only
        # connection so concurrent cursors and SQLite transactions cannot interleave.
        conn = getattr(self._local, "connection", None)
        if conn is None:
            conn = sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True,
                                   check_same_thread=False, timeout=2)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA query_only=ON")
            with self.lock:
                self._connections.append(conn)
            self._local.connection = conn
        return conn

    def close(self):
        with self.lock:
            for conn in self._connections:
                conn.close()
            self._connections.clear()


def cached_daemon_snapshot(path):
    """Exactly one fixed read RPC; ignore unsolicited events and never request reconnect."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(2)
        sock.connect(str(path))
        sock.sendall(b'{"id":"observatory","operation":"observatory_snapshot","args":{}}\n')
        buffer, received = b"", 0
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            data = sock.recv(65536)
            if not data:
                break
            received += len(data)
            if received > 4 * 1024 * 1024:
                raise RuntimeError("Daemon response exceeded read limit")
            buffer += data
            while b"\n" in buffer:
                line, buffer = buffer.split(b"\n", 1)
                reply = json.loads(line)
                if reply.get("id") != "observatory":
                    continue
                result = reply.get("result") or {}
                if result.get("observatory_version") != 1:
                    raise RuntimeError("Incompatible daemon observatory protocol")
                return safe_snapshot(result)
        raise RuntimeError("Daemon cached snapshot unavailable")


class ObservatoryData:
    def __init__(self, database, socket_path, *, snapshot_reader=cached_daemon_snapshot):
        self.history = ReadOnlyHistory(database)
        self.socket_path, self.snapshot_reader = socket_path, snapshot_reader
        self.lock = threading.Lock()
        self.snapshot = {}
        self.cached = {}
        self.last_poll = 0
        self.daemon_available = False
        self.analysis_cache = {}
        self.analysis_lock = threading.Lock()

    def state(self, window_minutes=60):
        with self.lock:
            now = time.time()
            if now - self.last_poll >= 5:
                try:
                    self.snapshot = self.snapshot_reader(self.socket_path)
                    self.daemon_available = True
                except (OSError, ValueError, RuntimeError):
                    self.daemon_available = False
                self.last_poll = now
                self.cached.clear()
            if window_minutes in self.cached:
                return self.cached[window_minutes]
            scope = self.snapshot.get("scope")
            if not scope:
                with self.history.lock:
                    row = self.history.db.execute(
                        "SELECT scope FROM diagnostic_requests ORDER BY requested DESC LIMIT 1"
                    ).fetchone()
                    scope = row[0] if row else None
                    if not scope:
                        station = self.history.db.execute(
                            "SELECT scope,snapshot FROM monitor_stations "
                            "ORDER BY last_seen DESC LIMIT 1"
                        ).fetchone()
                        if station:
                            scope = station["scope"]
                            self.snapshot = json.loads(station["snapshot"])
            history = self.history.diagnostic_history(scope, limit=1000) if scope else []
            observations = self.history.diagnostic_observations(scope) if scope else {}
            nodes = list(self.snapshot.get("nodes", []))
            ids = {n["id"] for n in nodes}
            for ident in {r["destination"] for r in history} - ids:
                nodes.append(dict(id=ident, name=ident, position={}, metrics={}))
            rows = node_rows(nodes, history, observations, window_minutes * 60, now)
            summary = overview(rows, history)
            for node in rows:
                node.pop("history", None)
                success = node.pop("success", None)
                node["last_response"] = success["response_time"] if success else None
                node["last_success_id"] = success["ident"] if success else None
                node["observation"] = observations.get(node["id"])
            with self.history.lock:
                total = self.history.db.execute(
                    "SELECT count(*) FROM diagnostic_requests WHERE scope=?", (scope,)
                ).fetchone()[0]
                sessions = [
                    dict(r)
                    for r in self.history.db.execute(
                        "SELECT label,created FROM diagnostic_sessions WHERE scope=? "
                        "ORDER BY created",
                        (scope,),
                    )
                ]
                observed_total = self.history.db.execute(
                    "SELECT count(*) FROM network_observations WHERE scope=?", (scope,)
                ).fetchone()[0]
            for result in history:
                response = next(
                    (
                        e
                        for e in result["events"]
                        if e["kind"] == "traceroute" and e.get("sender") == result["destination"]
                    ),
                    {},
                )
                result["response_rssi"] = response.get("rssi")
                result["response_snr"] = response.get("snr")
                result.pop("events", None)
                result.pop("submission", None)
            samples = self.history.observation_history(scope, limit=500) if scope else []
            radio_stats = per_radio_statistics(scope, rows, samples, observations) if scope else []
            topology = connection_topology_analysis(rows, history, observations)
            antenna_sessions = antenna_configuration_comparisons(history, samples)
            signal_series = snr_rssi_history(samples, limit=500)
            result = dict(
                schema_version=1,
                scope=scope,
                generated_at=now,
                daemon_available=self.daemon_available,
                connected=self.daemon_available and self.snapshot.get("connected", False),
                snapshot_at=self.snapshot.get("snapshot_at"),
                local_id=self.snapshot.get("local_id"),
                hub_id=hub_node_id() or self.snapshot.get("local_id"),
                demo=self.snapshot.get("demo", False),
                mqtt_proxy=self.snapshot.get("mqtt_proxy", "Unknown"),
                monitoring_status=self.snapshot.get("monitoring_status", "Unknown"),
                summary=summary,
                per_radio_stats=radio_stats,
                topology=topology,
                antenna_comparisons=antenna_sessions,
                signal_history=signal_series,
                nodes=rows,
                history=history,
                sessions=sessions,
                comparisons=session_comparisons(history),
                observations=samples,
                sweep=load_sweep(self.history, scope),
                window_minutes=window_minutes,
                total_tests=total,
                total_observations=observed_total,
                history_limit=1000,
                observation_limit=500,
            )
            _enrich_state_display(result, now)
            _build_recent_events_and_tiles(self.history, scope, result, now)
            self.cached[window_minutes] = result
            return result

    def evidence(self, ident):
        state = self.state()
        return next(
            (
                r
                for r in self.history.diagnostic_history(state["scope"], limit=5000)
                if r["ident"] == ident
            ),
            None,
        )

    def analysis(self, days=7):
        state = self.state()
        with self.analysis_lock:
            now = time.time()
            key = (state["scope"], days)
            cached = self.analysis_cache.get(key)
            if cached and now - cached["generated_at"] < 30:
                return cached
            snapshot = dict(self.snapshot, scope=state["scope"])
            if not snapshot.get("nodes"):
                station = next(
                    (s for s in self.history.stations() if s["scope"] == state["scope"]), None
                )
                if station:
                    snapshot = station["snapshot"]
            value = intelligence_report(self.history, snapshot, now, days)
            value["generated_at"] = now
            value["coverage"] = coverage_report(self.history, snapshot, now)
            # Station snapshots contain private positions; expose heartbeat metadata here.
            value["stations"] = [
                dict(
                    station_id=s["station_id"],
                    label=s["label"],
                    last_seen=s["last_seen"],
                    connected=bool(s["connected"]),
                    fresh=0 <= now - s["last_seen"] <= 90,
                )
                for s in value["stations"]
            ]
            for power in value["power"]:
                power["total_samples"] = len(power["samples"])
                # Bounded plots preserve first/last and local voltage/percentage extrema per bucket.
                power["samples"] = plot_samples(power["samples"])
            if len(self.analysis_cache) >= 4:
                self.analysis_cache.clear()
            _enrich_analysis_display(value, now, local_id=state.get("local_id"))
            self.analysis_cache[key] = value
            return value

    def hours(self, days: float = 7.0) -> dict:
        state = self.state()
        scope = state.get("scope")
        if not scope:
            return {"scope": None, "days": days, "hours": []}
        return self.history.hours_report(scope, days=days, now=state.get("generated_at"))

    def testers(self, days: float = 7.0, precise: bool = False) -> dict:
        state = self.state()
        scope = state.get("scope")
        reps = self.history.tester_reports(scope, limit=2000) if scope else []
        priv = "precise" if precise else "generalized"
        items = tester_summary(
            reps,
            state.get("history", []),
            state.get("nodes", []),
            now=state.get("generated_at"),
            days=days,
            privacy=priv,
        )
        from meshdeck.ui_format import arrival_word, fmt_distance, fmt_snr, fmt_time

        now_t = state.get("generated_at")
        for it in items:
            it["last_seen_display"] = fmt_time(it.get("last_seen"), now=now_t)
            it["distance_display"] = fmt_distance(it.get("distance_km"))
            it["best_snr_display"] = fmt_snr(it.get("best_snr_db"))
            arrival = it.get("best_arrival_class")
            it["arrival_display"] = (
                arrival_word(arrival)["word"]
                if arrival and arrival != "Unknown"
                else "transport unknown"
            )
        return {"scope": scope, "days": days, "privacy": priv, "testers": items}

    def next(self) -> dict:
        state = self.state()
        scope = state.get("scope")
        obs = self.history.observation_history(scope, limit=5000) if scope else []
        diag_obs = self.history.diagnostic_observations(scope) if scope else {}
        lks = self.history.link_rows(scope) if scope else []
        dels = self.history.delivery_tests(scope, limit=1000) if scope else []
        return next_actions(
            state.get("nodes", []),
            state.get("history", []),
            obs,
            diag_obs,
            lks,
            dels,
            scope=scope,
            now=state.get("generated_at"),
        )

    def reach(self):
        state = self.state()
        scope = state.get("scope")
        obs = self.history.observation_history(scope, limit=5000) if scope else []
        diag_obs = self.history.diagnostic_observations(scope) if scope else {}
        rep = reach_report(
            state.get("nodes", []),
            state.get("history", []),
            obs,
            diag_obs,
            now=state.get("generated_at"),
        )
        rep["delivery_summary"] = delivery_summary(
            self.history.delivery_tests(scope, limit=1000) if scope else []
        )
        reps = self.history.tester_reports(scope, limit=2000) if scope else []
        rep["outbound_queue"] = (
            self.history.queue_summary(scope, now=state.get("generated_at"))
            if scope
            else {"queued": 0, "delivered": 0, "expired": 0, "cancelled": 0, "by_target": {}}
        )
        rep["hours"] = (
            self.history.hours_report(scope, days=7.0, now=state.get("generated_at"))
            if scope
            else {"hours": []}
        )
        rep["tester_reports"] = tester_summary(
            reps,
            state.get("history", []),
            state.get("nodes", []),
            now=state.get("generated_at"),
            days=7.0,
            privacy="generalized",
        )
        from meshdeck.ui_format import fmt_distance, fmt_time

        now_t = state.get("generated_at")
        cr = rep.get("confirmed_reach") or {}
        if cr.get("overall_farthest"):
            cr["overall_farthest"]["distance_display"] = fmt_distance(
                cr["overall_farthest"].get("distance_km")
            )
        for s in cr.get("sectors") or []:
            if s.get("farthest"):
                s["farthest"]["distance_display"] = fmt_distance(s["farthest"].get("distance_km"))
                s["farthest"]["last_response_display"] = fmt_time(
                    s["farthest"].get("last_response"), now=now_t
                )
        for f in rep.get("frontier") or []:
            f["distance_display"] = fmt_distance(f.get("distance_km"))
            f["last_heard_display"] = fmt_time(f.get("last_heard"), now=now_t)
        return rep

    def survey(self, *, node=None, label=None, precise=False):
        state = self.state()
        scope = state.get("scope")
        if not scope:
            return {"scope": None, "enrolled_nodes": [], "windows": [], "surveys": []}
        priv = "precise" if precise else "generalized"
        return self.history.survey_report(scope, node=node, label=label, privacy=priv)

    def site_search(
        self,
        south: float,
        west: float,
        north: float,
        east: float,
        height: float = 10.0,
        step: float = 250.0,
    ) -> dict:
        state = self.state()
        scope = state.get("scope")
        nodes = state.get("nodes", [])
        obs = self.history.observation_history(scope, limit=5000) if scope else []
        diag_obs = self.history.diagnostic_observations(scope) if scope else {}
        lrep = (
            self.history.links_report(scope, now=state.get("generated_at"))
            if scope
            else {"links": [], "backbone": [], "critical_nodes": []}
        )
        front = frontier_list(nodes, state.get("history", []), obs, diag_obs)
        db_root = self.history.path.parent if getattr(self.history, "path", None) else None
        tdir = default_terrain_dir(db_root)
        heights = height_values_map(
            resolve_antenna_heights(
                nodes, [r for r in obs if r.get("kind") == "position"], terrain_dir=tdir
            )
        )
        link_ver = f"{len(lrep['links'])}:{lrep['links'][0]['last_seen'] if lrep['links'] else 0}"
        return search_sites(
            (south, west, north, east),
            height,
            nodes,
            lrep["links"],
            lrep["backbone"],
            lrep["critical_nodes"],
            front,
            terrain_dir=tdir,
            step_m=step,
            heights=heights,
            link_version=link_ver,
        )

    def site(self, lat: float, lon: float, height_m: float = 2.0, target: str | None = None):
        state = self.state()
        scope = state.get("scope")
        nodes = state.get("nodes", [])
        local_id = state.get("local_id") or (
            scope.split(":", 1)[1] if isinstance(scope, str) and ":" in scope else ""
        )
        tdir = default_terrain_dir(self.history.root)
        if target:
            # Evaluate only the two legs of this proposal. Network-wide comparisons
            # and calibration belong to the unscoped site report.
            nodes = [node for node in nodes if node.get("id") in {target, local_id}]
            if not any(n["id"] == target and usable_coordinates(n.get("position")) for n in nodes):
                raise ValueError("The selected radio has no usable position in this station snapshot.")
            sum_links, bb_links, crit, front = [], [], [], []
            with self.history.lock:
                rows = self.history.db.execute(
                    "SELECT node, measurements FROM network_observations "
                    "WHERE scope=? AND kind='position' AND node IN (?, ?) "
                    "ORDER BY observed DESC LIMIT 5000", (scope, local_id, target)
                ).fetchall()
            obs = [
                {"kind": "position", "node": r["node"], "measurements": json.loads(r["measurements"])}
                for r in rows
            ]
        else:
            obs = self.history.observation_history(scope, limit=5000) if scope else []
            raw_links = self.history.link_rows(scope) if scope else []
            sum_links = link_summary(raw_links)
            bb_links = backbone(raw_links)
            crit = critical_nodes(raw_links, local_id) if local_id else []
            diag_obs = self.history.diagnostic_observations(scope) if scope else {}
            front = frontier_list(nodes, state.get("history", []), obs, diag_obs)
        heights = height_values_map(resolve_antenna_heights(
            nodes, [r for r in obs if r.get("kind") == "position"], terrain_dir=tdir
        ))
        result = evaluate_site(lat, lon, height_m, nodes, sum_links, bb_links, crit, front,
                               terrain_dir=tdir, heights=heights)
        if target:
            positions = {n["id"]: usable_coordinates(n.get("position")) for n in nodes}
            for entries in result["nodes_by_verdict"].values():
                for entry in entries:
                    points = profile((lat, lon), positions[entry["node"]], terrain_dir=tdir)
                    entry["profile_km_ground_m_sight_m"] = display_profile(
                        points, height_m, entry["node_height_m"]
                    )
            fields = ("candidate", "freq_mhz", "freq_source", "nodes_by_verdict", "counts", "note", "dataset")
            return {key: result[key] for key in fields}
        return result

    def links(self, days=7, destination=None, include_gateway_reports: bool = False):
        state = self.state()
        scope = state.get("scope")
        if not scope:
            return {
                "scope": None,
                "include_gateway_reports": bool(include_gateway_reports),
                "source_counts": {},
                "links": [],
                "backbone": [],
                "critical_nodes": [],
                "inbound_relays": [],
                "gateway_links": [],
            }
        report = self.history.links_report(
            scope,
            window_days=days,
            include_gateway_reports=include_gateway_reports,
        )
        if destination:
            report["best_paths"] = best_paths(
                state.get("history", []), destination, window_days=days
            )
        return report

    def gateways(self, days=7):
        state = self.state()
        scope = state.get("scope")
        if not scope:
            return {
                "scope": None,
                "evidence_label": "gateway-reported, unverified",
                "gateway_count": 0,
                "populated_fields": [],
                "gateway_link_count": 0,
                "duplicates_measured_count": 0,
                "gateways": [],
                "gateway_links": [],
            }
        return self.history.gateways_report(scope, window_days=days)

    def stations(self):
        state = self.state()
        return self.history.stations_summary(primary_scope=state.get("scope"))

    def sites(self, status: str | None = None):
        state = self.state()
        scope = state.get("scope")
        if not scope:
            return {"scope": None, "sites": []}
        return {"scope": scope, "sites": self.history.list_sites(scope, status=status)}

    def what_if(self, site_names: list[str]):
        state = self.state()
        scope = state.get("scope")
        if not scope:
            return {
                "scope": None,
                "sites": [],
                "measured_unlocked_nodes": [],
                "gateway_reported_unlocked_nodes": [],
            }
        return self.history.what_if_sites(scope, site_names)

    def gaps(self, suggest: bool = False, precise: bool = False):
        state = self.state()
        scope = state.get("scope")
        if not scope:
            return {"scope": None, "gap_count": 0, "gaps": [], "suggestions": []}
        priv = "precise" if precise else "generalized"
        return self.history.gaps_report(scope, suggest=suggest, privacy=priv)

    def census(self, days: float = 30.0):
        state = self.state()
        scope = state.get("scope")
        if not scope:
            return {
                "scope": None,
                "active_node_count": 0,
                "by_role": {},
                "by_firmware": {},
                "by_hardware": {},
                "by_evidence_source": {},
                "well_placed_clients": [],
                "fleet_firmware_audit": [],
            }
        return self.history.census_report(scope, window_days=days)

    def node_dossier(self, node: str, limit: int = 100) -> dict:
        from meshdeck.model import node_id
        nid = node_id(node, broadcast=False)
        with self.history.lock:
            row_s = self.history.db.execute("SELECT scope FROM diagnostic_requests ORDER BY requested DESC LIMIT 1").fetchone()
            scope = (self.snapshot or {}).get("scope") or (row_s[0] if row_s else "radio:!cba00f77")
            rec = {}
            ar = self.history.db.execute("SELECT record, updated FROM node_archive WHERE scope=? AND node=?", (scope, nid)).fetchone()
            if ar:
                try: rec = json.loads(ar["record"])
                except Exception: rec = {}
            if not rec:
                snap_nodes = (self.snapshot or {}).get("nodes") or []
                rec = next((n for n in snap_nodes if isinstance(n, dict) and n.get("id") == nid), {"id": nid, "name": nid})
            obs_rows = self.history.db.execute(
                "SELECT ident, kind, observed, ingested, measurement_time, measurements, evidence "
                "FROM network_observations WHERE scope=? AND node=? ORDER BY observed DESC LIMIT ?",
                (scope, nid, int(limit)),
            ).fetchall()
            all_times = [r[0] for r in self.history.db.execute(
                "SELECT observed FROM network_observations WHERE scope=? AND node=? ORDER BY observed ASC", (scope, nid)
            ).fetchall()]
            msg_rows = self.history.db.execute(
                "SELECT packet_id, sender, target, channel, text, direction, status, time, reply_id "
                "FROM messages WHERE scope=? AND (sender=? OR target=?) ORDER BY time DESC LIMIT 40",
                (scope, nid, nid),
            ).fetchall()
            q_rows = self.history.db.execute(
                "SELECT * "
                "FROM outbound_queue WHERE scope=? AND target=? ORDER BY rowid DESC LIMIT 15",
                (scope, nid),
            ).fetchall()
            low_byte = int(nid[-2:], 16)
            relayed_by_node = self.history.db.execute(
                "SELECT COUNT(*) FROM network_observations WHERE scope=? AND node!=? AND evidence LIKE ?",
                (scope, nid, f'%"{nid}"%'),
            ).fetchone()[0]
        sessions = []
        if all_times:
            s_start = s_end = all_times[0]
            s_cnt = 1
            for t in all_times[1:]:
                if t - s_end > 7200:
                    sessions.append({"start": s_start, "end": s_end, "duration_seconds": round(s_end - s_start), "packet_count": s_cnt})
                    s_start = s_end = t
                    s_cnt = 1
                else:
                    s_end = t
                    s_cnt += 1
            sessions.append({"start": s_start, "end": s_end, "duration_seconds": round(s_end - s_start), "packet_count": s_cnt})
        sessions.reverse()
        packets = []
        for r in obs_rows:
            try: ms = json.loads(r["measurements"] or "{}")
            except Exception: ms = {}
            try: ev = json.loads(r["evidence"] or "{}")
            except Exception: ev = {}
            hs, hl = ev.get("hop_start"), ev.get("hop_limit")
            hops_used = (hs - hl) if (isinstance(hs, int) and isinstance(hl, int) and hs >= hl) else None
            rr = ev.get("relay_resolution") or {}
            packets.append({
                "ident": r["ident"], "kind": r["kind"], "observed": r["observed"],
                "from": ev.get("sender") or nid, "to": ev.get("target") or "^all",
                "id": ev.get("packet_id"), "hop_start": hs, "hop_limit": hl, "hops_used": hops_used,
                "relay_node": ev.get("relay_node"), "relay_resolved": rr.get("node"),
                "rx_rssi": ms.get("rssi", ev.get("rssi")), "rx_snr": ms.get("snr", ev.get("snr")),
                "rx_time": ev.get("time") or r["measurement_time"] or round(r["observed"]),
                "via_mqtt": bool(ev.get("via_mqtt")) or (ev.get("transport") == "TRANSPORT_MQTT"),
                "transport": ev.get("transport"),
            })
        hex_tail = nid[1:].lower()
        mac_tail = ":".join([hex_tail[i:i+2] for i in range(0, len(hex_tail), 2)])
        ble_last = f"{(int(hex_tail[-2:], 16) + 2) & 0xFF:02x}"
        ble_tail = mac_tail[:-2] + ble_last
        return {
            "node": nid, "name": rec.get("name") or nid, "short_name": rec.get("short_name") or "",
            "hardware": rec.get("hardware") or "UNKNOWN", "role": rec.get("role") or "CLIENT",
            "has_public_key": bool(rec.get("has_public_key")),
            "public_key_fingerprint": rec.get("public_key_fingerprint") or "",
            "mac_suffix_hint": f"..:{mac_tail}", "esp32_ble_suffix_hint": f"..:{ble_tail}",
            "meshtastic_ble_service_uuid": "6ba1b218-15a8-461f-9fa8-5dcae273eafd",
            "relay_low_byte_dec": low_byte, "relay_low_byte_hex": f"0x{low_byte:02x}",
            "packets_relayed_by_node": relayed_by_node, "total_observations": len(all_times),
            "first_heard": all_times[0] if all_times else None,
            "last_heard": all_times[-1] if all_times else rec.get("last_heard"),
            "sessions": sessions[:25], "packets": packets,
            "messages": [dict(m) for m in msg_rows], "queued_messages": [dict(q) for q in q_rows],
        }

    def daemon_action(self, operation: str, args: dict) -> dict:
        allowed_ops = {"traceroute", "telemetry", "request_nodeinfo", "position_request", "send", "queue_send"}
        if operation not in allowed_ops:
            raise ValueError(f"Operation {operation} is not enabled from Web UI.")
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(12.0)
        try:
            s.connect(str(self.socket_path))
            buf = b""
            while chr(10).encode() not in buf:
                chunk = s.recv(65536)
                if not chunk: break
                buf += chunk
            req_id = f"web-{int(time.time()*1000)}"
            payload = json.dumps({"id": req_id, "operation": operation, "args": args}) + chr(10)
            s.sendall(payload.encode())
            rem = buf.split(chr(10).encode(), 1)[1] if chr(10).encode() in buf else b""
            deadline = time.time() + 11.0
            while time.time() < deadline:
                while chr(10).encode() in rem:
                    line, rem = rem.split(chr(10).encode(), 1)
                    if not line.strip(): continue
                    obj = json.loads(line.decode())
                    if obj.get("id") == req_id:
                        if "error" in obj: raise RuntimeError(str(obj["error"]))
                        return {"ok": True, "result": obj.get("result")}
                chunk = s.recv(65536)
                if not chunk: break
                rem += chunk
            raise RuntimeError("Timed out waiting for daemon response.")
        finally:
            s.close()


    def close(self):
        self.history.close()


def export_report(state, *, identities=False, coordinates="omit", session=None):
    """Explicit portable schema. Default exports omit precise location and real identities."""
    aliases = {}

    def alias(value, prefix="node"):
        if value is None:
            return None
        if identities:
            return value
        key = (prefix, value)
        if key not in aliases:
            aliases[key] = f"{prefix}-{sum(k[0] == prefix for k in aliases) + 1:03}"
        return aliases[key]

    nodes = []
    for node in state["nodes"]:
        row = dict(
            id=alias(node["id"]),
            name=node["name"] if identities else alias(node["id"]),
            last_heard=node.get("last_heard"),
            reception=node["reception"],
            metrics=node.get("metrics", {}),
        )
        pos = node.get("position", {})
        if coordinates != "omit" and "latitude" in pos and "longitude" in pos:
            row["position"] = {
                k: round(pos[k], 2) if coordinates == "coarse" else pos[k]
                for k in ("latitude", "longitude")
            }
        nodes.append(row)
    tests = []
    for row in state["history"]:
        if session is not None and row["label"] != session:
            continue
        item = {
            k: row.get(k)
            for k in (
                "requested",
                "response_time",
                "elapsed",
                "state",
                "transport",
                "rf_verified",
                "route_complete",
                "response_rssi",
                "response_snr",
            )
        }
        item.update(
            source=alias(row["source"]),
            destination=alias(row["destination"]),
            session=alias(row["label"], "session"),
        )
        for direction in ("forward", "back"):
            route = row[direction]
            item[direction] = (
                dict(route, nodes=[alias(n) for n in route["nodes"]]) if route else None
            )
        tests.append(item)
    measurements = []
    for observation in state.get("observations", []):
        values = dict(observation["measurements"])
        position = values.pop("position", None)
        if position and coordinates != "omit":
            values["position"] = {
                k: round(v, 2) if coordinates == "coarse" else v
                for k, v in position.items()
                if k in {"latitude", "longitude"}
            }
        from meshdeck.diagnostics import transport

        ev = observation.get("evidence") or {}
        rf_ev = classify_rf_evidence(ev)
        obs_at = observation.get("observed")
        src_at = observation.get("measurement_time")
        skew = (
            (obs_at - src_at)
            if (type(obs_at) in (int, float) and type(src_at) in (int, float) and src_at > 0)
            else None
        )
        measurements.append(
            dict(
                node=alias(observation["node"]),
                kind=observation["kind"],
                observed=observation["observed"],
                ingested=observation["ingested"],
                measurement_time=observation["measurement_time"],
                clock_uncertain=bool(skew is not None and (skew < -60 or skew > 300)),
                values=values,
                transport=transport(ev),
                rf_class=rf_ev["rf_class"],
                hops_traversed=rf_ev["hops_traversed"],
                hop_start=rf_ev["hop_start"],
                hop_limit=rf_ev["hop_limit"],
            )
        )
    return dict(
        schema_version=1,
        exported_at=state["generated_at"],
        antenna_comparisons=[
            dict(s, label=alias(s["label"], "session"))
            for s in state.get("antenna_comparisons", [])
        ],
        observer=alias(state["scope"], "observer"),
        identities=identities,
        coordinate_precision=coordinates,
        total_stored_tests=state["total_tests"],
        included_tests=len(tests),
        measurements=measurements,
        measurement_window="Latest 500 observations; not restricted to test session labels",
        history_limit=state["history_limit"],
        nodes=nodes,
        tests=tests,
        interpretation="Responses confirm exchanges at recorded times, "
        "not current RF-only reachability. "
        "Pseudonyms and coarse positions are privacy aids, not guaranteed anonymity.",
    )


def csv_export(report):
    fields = (
        "requested",
        "response_time",
        "source",
        "destination",
        "session",
        "state",
        "elapsed",
        "transport",
        "forward",
        "back",
        "forward_snr_db",
        "return_snr_db",
        "forward_links",
        "return_links",
    )
    stream = io.StringIO()
    writer = csv.DictWriter(stream, fieldnames=fields)
    writer.writeheader()
    for test in report["tests"]:
        row = {k: test.get(k) for k in fields}
        for direction, snr, hops in (
            ("forward", "forward_snr_db", "forward_links"),
            ("back", "return_snr_db", "return_links"),
        ):
            route = test[direction] or {}
            row[direction] = " → ".join(n or "Unknown hop" for n in route.get("nodes", []))
            row[snr], row[hops] = json.dumps(route.get("snr_db", [])), route.get("hops")
        writer.writerow(
            {
                k: "'" + v
                if isinstance(v, str) and v.lstrip().startswith(("=", "+", "-", "@"))
                else v
                for k, v in row.items()
            }
        )
    return stream.getvalue()


def etag(value):
    return '"' + hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest() + '"'


def plot_samples(samples, buckets=150):
    if len(samples) <= buckets * 4:
        return samples
    width = max(1, (len(samples) + buckets - 1) // buckets)
    result = []
    for start in range(0, len(samples), width):
        part = samples[start : start + width]
        chosen = {0, len(part) - 1}
        for metric in ("voltage", "batteryLevel", "uptimeSeconds"):
            valid = [i for i, s in enumerate(part) if metric in s["metrics"]]
            if valid:
                chosen.add(min(valid, key=lambda i: part[i]["metrics"][metric]))
                chosen.add(max(valid, key=lambda i: part[i]["metrics"][metric]))
        result.extend(part[i] for i in sorted(chosen))
    return result


def monitoring_export(report, *, identities=False, coordinates="omit", session=None):
    """Separate positive-allowlist portable report; private field locations are always omitted."""
    aliases = {}

    def alias(value, prefix="node"):
        if value is None:
            return None
        if identities:
            return value
        key = (prefix, value)
        if key not in aliases:
            aliases[key] = f"{prefix}-{len(aliases) + 1:03}"
        return aliases[key]

    nodes = []
    measurements = []
    for node in report["power"]:
        nodes.append(
            dict(
                node=alias(node["node"]),
                name=node["name"] if identities else alias(node["node"]),
                status=node["status"],
                voltage=node["voltage"],
                reported_percent=node["reported_percent"],
                external_power=node["external_power"],
                charging=None,
                last_telemetry=node["last_telemetry"],
                total_samples=node["total_samples"],
            )
        )
        for row in node["samples"]:
            from meshdeck.diagnostics import transport

            measurements.append(
                dict(
                    node=alias(node["node"]),
                    observed=row["observed"],
                    ingested=row["ingested"],
                    measurement_time=row["measurement_time"],
                    values=row["metrics"],
                    transport=transport(row["evidence"]),
                )
            )
    fields = []
    for field in report["coverage"]["field_tests"]:
        if session is not None and field["label"] != session:
            continue
        item = dict(
            destination=alias(field["destination"]),
            station=alias(field["station_id"], "station"),
            tested=field["tested"],
            outcome=field["outcome"],
            transport=field["transport"],
            session=alias(field["label"], "session"),
            configuration=alias(field["configuration"], "configuration"),
        )
        if coordinates != "omit" and field["privacy"] != "private":
            item["position"] = dict(
                latitude=round(field["latitude"], 2), longitude=round(field["longitude"], 2)
            )
        fields.append(item)
    return dict(
        schema_version=1,
        generated_at=report["generated_at"],
        days=report["days"],
        nodes=nodes,
        measurements=measurements,
        field_tests=fields,
        privacy="Private field locations excluded; shared field locations "
        "generalized to 0.01 degrees.",
        limits="Plot samples retain extrema; at most 50000 source samples. "
        "Telemetry is not session-filtered.",
    )


def monitoring_csv(report):
    stream = io.StringIO()
    fields = (
        "node",
        "observed",
        "ingested",
        "measurement_time",
        "voltage",
        "batteryLevel",
        "uptimeSeconds",
        "transport",
    )
    writer = csv.DictWriter(stream, fieldnames=fields)
    writer.writeheader()
    for sample in report["measurements"]:
        row = {k: sample.get(k, sample["values"].get(k)) for k in fields}
        writer.writerow(
            {
                k: "'" + v
                if isinstance(v, str) and v.lstrip().startswith(("=", "+", "-", "@"))
                else v
                for k, v in row.items()
            }
        )
    return stream.getvalue()
