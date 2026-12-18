"""Background radio daemon with Unix domain socket IPC, auto-reconnect, and LoRa -> Rook bridge."""

from __future__ import annotations

import contextlib
import datetime
import json
import logging
import math
import os
import queue
import socket
import subprocess
import threading
import time
from pathlib import Path

from platformdirs import user_state_path

from meshdeck.connection import Session
from meshdeck.daemon_support import SocketFanout, enrich_snapshot
from meshdeck.model import ConnectionSpec, MeshError
from meshdeck.storage import Store

logger = logging.getLogger(__name__)
RESPONDER_SENDER_COOLDOWN = 60.0
RESPONDER_PUBLIC_FLOOR = 10.0
FOLLOWUP_COOLDOWN = 6 * 3600.0


def default_socket_path() -> Path:
    state = user_state_path("meshdeck", appauthor=False)
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    return state / "meshdeck.sock"


def _extract_lat_lon(pos: dict | str | None) -> tuple[float, float] | None:
    if not pos:
        return None
    if isinstance(pos, dict):
        lat = pos.get("latitude") or (
            pos.get("latitudeI", 0) / 1e7 if pos.get("latitudeI") else None
        )
        lon = pos.get("longitude") or (
            pos.get("longitudeI", 0) / 1e7 if pos.get("longitudeI") else None
        )
        if lat and lon:
            return float(lat), float(lon)
    return None


def _distance_and_bearing(lat1: float, lon1: float, lat2: float, lon2: float) -> str:
    r_miles = 3958.8
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    miles = 2 * r_miles * math.atan2(math.sqrt(a), math.sqrt(1 - a))

    y = math.sin(dlambda) * math.cos(phi2)
    x = math.cos(phi1) * math.sin(phi2) - math.sin(phi1) * math.cos(phi2) * math.cos(dlambda)
    brng = (math.degrees(math.atan2(y, x)) + 360) % 360
    dirs = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]
    compass = dirs[round(brng / 45) % 8]

    if miles < 0.1:
        return f"{int(miles * 5280)}ft from base"
    return f"{miles:.2f}mi {compass} of base"


class RadioDaemon:
    def __init__(self, spec: ConnectionSpec, store: Store, socket_path: Path | None = None):
        self.spec = spec
        self.store = store
        self.socket_path = socket_path or default_socket_path()
        self.session = Session(self.spec, self.store, on_event=self._on_session_event)
        self.session_lock = threading.RLock()
        self.clients: list[socket.socket] = []
        self.clients_lock = threading.Lock()
        self.running = threading.Event()
        self.server_sock: socket.socket | None = None
        from meshdeck.shell_bridge import create_bridge

        self.fanout = SocketFanout()
        self.shell_stop = threading.Event()
        from meshdeck.sweeps import SweepController

        self.sweeps = SweepController(store, lambda: self.session)
        from meshdeck.intelligence import MonitorEngine

        self.monitor = MonitorEngine(store)
        self.monitor_error = False
        self._responder_lock = threading.Lock()
        self._sender_cooldowns: dict[str, float] = {}
        self._last_public_reply: float = 0.0
        self._own_sent_packet_ids: set[int] = set()
        self._followup_cooldowns: dict[str, float] = {}
        self._roundtrip_reply_cooldowns: dict[str, float] = {}
        self._site_search_lock = threading.Lock()
        self._site_search_cancel = threading.Event()
        self._site_search_state: dict = {
            "state": "idle",
            "evaluated_points": 0,
            "total_points": 0,
            "result": None,
        }
        self._last_opp_probe = 0.0
        self._last_nodeinfo_req = 0.0
        self._nodeinfo_cooldowns: dict[str, float] = {}
        self._opp_probe_lock = threading.Lock()
        self._fleet_cache_mtime: int | None = -1
        self._fleet_cache_ids: set[str] = set()
        self._swh_queue: queue.Queue[dict] = queue.Queue(maxsize=256)
        self._swh_worker_thread = threading.Thread(
            target=self._swh_worker_loop, daemon=True, name="daemon-swh-worker"
        )
        self._swh_worker_thread.start()
        self._responder_queue: queue.Queue[tuple[str, dict]] = queue.Queue(maxsize=256)
        self._responder_dropped = 0
        self._responder_worker_thread = threading.Thread(
            target=self._responder_worker_loop, daemon=True, name="daemon-responder-worker"
        )
        self._responder_worker_thread.start()
        self.shell_bridge = create_bridge(
            self._send_shell_reply,
            on_event=self.fanout.broadcast,
            snapshot_provider=self._shell_snapshot,
            survey_handler=self._handle_shell_survey,
        )
        self.radio_chat = None
        self.fleet = None

    def _hub_id(self) -> str | None:
        from meshdeck.station_config import hub_node_id

        return hub_node_id()

    def _own_fleet_ids(self, local_id: str | None) -> set[str]:
        from meshdeck.station_config import load_station_config, station_config_path

        st_path = station_config_path()
        try:
            mtime = st_path.stat().st_mtime_ns if st_path.exists() else None
        except OSError:
            mtime = None
        if mtime != getattr(self, "_fleet_cache_mtime", -1):
            cfg = load_station_config(st_path)
            st = cfg.get("station") if isinstance(cfg.get("station"), dict) else {}
            cached = set()
            for k in ("local_node_id", "hub_node_id", "mobile_node_id", "pinned_node_id"):
                v = st.get(k)
                if isinstance(v, str) and v.startswith("!"):
                    cached.add(v)
            self._fleet_cache_ids = cached
            self._fleet_cache_mtime = mtime
        base = set(getattr(self, "_fleet_cache_ids", set()))
        if local_id:
            base.add(local_id)
        return base

    def _send_shell_reply(self, text, to, key, reply_id):
        return self.session.call("shell_send", text=text, to=to, key=key, reply_id=reply_id)

    def _on_session_event(self, event: dict):
        if self.shell_bridge.consume(event, (self.session.snapshot or {}).get("local_id")):
            return
        if event.get("kind") == "connection":
            state = event.get("state")
            if self.session.snapshot:
                self.session.snapshot["connected"] = state == "connected"
        elif event.get("kind") == "message" and event.get("direction") == "in":
            text = (event.get("text") or "").strip()
            target = event.get("target", "^all")
            local_id = (self.session.snapshot or {}).get("local_id")
            clean = text.lower().strip(" .?!,;")
            if (
                clean.startswith("ping")
                or clean
                in {
                    "test",
                    "testing",
                    "test 1 2",
                    "test 123",
                    "check",
                    "radio check",
                    "copy",
                    "copy check",
                    "mic check",
                    "signal check",
                    "anyone on",
                    "anyone copy",
                    "can anyone hear me",
                    "anyone hear me",
                }
                or clean.startswith(
                    ("test ", "testing ", "radio check", "copy check", "signal check")
                )
            ):
                self._queue_response("ping", event)
            elif getattr(self, "radio_chat", None) is not None:
                self.radio_chat.offer(event, local_id)
            elif os.environ.get("MESHDECK_DISABLE_AI") != "1" and (
                target in {local_id, self._hub_id()}
                or "rook" in clean.split()
                or clean.startswith(
                    (
                        "@rook",
                        "rook,",
                        "rook:",
                        "rook ",
                        "room,",
                        "room ",
                        "dd rook",
                        "@solar",
                        "solar:",
                        "solar ",
                    )
                )
                or any(
                    phrase in clean
                    for phrase in (
                        "who are you",
                        "who is this",
                        "who is rook",
                        "whos rook",
                        "who's rook",
                        "what is rook",
                        "who is dd rook",
                    )
                )
            ):
                # Justified per-DM thread: _handle_ai_dm is untouched per owner rule ("Do not touch _handle_ai_dm").  # noqa: E501
                threading.Thread(
                    target=self._handle_ai_dm,
                    args=(event,),
                    daemon=True,
                    name="daemon-ai-reply",
                ).start()
        if event.get("kind") == "traceroute" and event.get("direction") != "out":
            self._queue_response("traceroute", event)
        if event.get("direction") != "out" and isinstance(event.get("sender"), str):
            snap = self.session.snapshot or {}
            local_id = snap.get("local_id")
            scope = snap.get("scope") or (f"radio:{local_id}" if local_id else "radio:local")
            if (
                event["sender"] != local_id
                and hasattr(self.store, "has_queued_target")
                and self.store.has_queued_target(scope, event["sender"])
            ):
                with contextlib.suppress(queue.Full):
                    self._swh_queue.put_nowait(event)
        event.pop("chat_proof", None)
        self._maybe_opportunistic_probe(event)
        self._broadcast(event)

    def _queue_response(self, kind, event):
        try:
            self._responder_queue.put_nowait((kind, event))
        except queue.Full:
            self._responder_dropped = getattr(self, "_responder_dropped", 0) + 1

    def _responder_worker_loop(self):
        while not self.shell_stop.is_set():
            try:
                kind, ev = self._responder_queue.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                if kind == "ping":
                    self._handle_ping(ev)
                elif kind == "traceroute":
                    self._handle_traceroute_roundtrip_reply(ev)
            finally:
                self._responder_queue.task_done()

    def _swh_worker_loop(self):
        while not self.shell_stop.is_set():
            try:
                ev = self._swh_queue.get(timeout=0.25)
            except queue.Empty:
                continue
            try:
                self._maybe_dispatch_when_heard(ev, delay=0.1)
            finally:
                self._swh_queue.task_done()

    def _maybe_dispatch_when_heard(self, event: dict, *, delay: float = 0.0):
        """D2 & D3: Claim due queued message before sending; hold only when sweep is running or channel is busy."""  # noqa: E501
        try:
            from meshdeck.diagnostics import classify_rf_evidence, finite
            from meshdeck.sweeps import CHANNEL_HOLD, TX_HOLD

            sender = event.get("sender")
            if not isinstance(sender, str) or not sender.startswith("!"):
                return
            snap = self.session.snapshot or {}
            local_id = snap.get("local_id")
            if sender == local_id:
                return
            scope = snap.get("scope") or (f"radio:{local_id}" if local_id else "radio:local")
            if not self.store.has_queued_target(scope, sender):
                return
            rf = classify_rf_evidence(event)
            is_lora_rf = bool(rf["rf_reception"] and not rf["mqtt_assisted"])

            if delay > 0:
                time.sleep(delay)

            # D3: Hold ONLY while a sweep is running (never when paused)
            sw_state = (
                self.sweeps.command("status").get("state")
                if hasattr(self, "sweeps") and self.sweeps
                else "idle"
            )
            if sw_state == "running":
                self.store.record_queue_hold_reason(scope, sender, "waiting: sweep running")
                return

            nodes = {n.get("id"): n for n in snap.get("nodes", []) if isinstance(n, dict)}
            base_node = nodes.get(local_id, {})
            local_metrics = base_node.get("metrics") or {}
            ch_util = local_metrics.get("channelUtilization")
            tx_util = local_metrics.get("airUtilTx")
            if (finite(ch_util) and ch_util >= CHANNEL_HOLD) or (
                finite(tx_util) and tx_util >= TX_HOLD
            ):
                self.store.record_queue_hold_reason(scope, sender, "waiting: channel busy")
                return

            now = float(event.get("observed_at") or time.time())
            # D2: Atomic claim BEFORE sending
            claimed = self.store.claim_due_queue_item(scope, sender, is_lora_rf=is_lora_rf, now=now)
            if not claimed:
                return

            try:
                with self.session_lock:
                    sent_ev = self.session.call(
                        "send",
                        text=claimed["text"],
                        to=claimed["target"],
                        channel=int(claimed.get("channel") or 0),
                    )
                pkt_id = sent_ev.get("packet_id") if isinstance(sent_ev, dict) else None
                if isinstance(pkt_id, int):
                    self._own_sent_packet_ids.add(pkt_id)
                self.store.bind_claimed_queue_packet(
                    scope,
                    claimed["ident"],
                    claimed["last_probe_ident"],
                    pkt_id,
                    now=time.time(),
                )
            except Exception as send_exc:
                # D2 rule: if send raises, record failure against that attempt; do NOT un-claim
                self.store.record_claimed_queue_failure(
                    scope,
                    claimed["ident"],
                    claimed["last_probe_ident"],
                    str(send_exc) or type(send_exc).__name__,
                    now=time.time(),
                )
        except Exception as exc:
            logger.warning("Send-when-heard dispatch error (%s)", type(exc).__name__)

    def _maybe_opportunistic_probe(self, event: dict, *, config: dict | None = None):
        """D1: Disabled by default behind station.toml (auto_probe_enabled / auto_nodeinfo_enabled).
        When enabled: hop limit 3, reserve_trace cooldown, airtime hold, and daily cap (24 probes / 12 nodeinfo).
        """  # noqa: E501
        from meshdeck.diagnostics import finite
        from meshdeck.station_config import auto_transmitter_config
        from meshdeck.sweeps import CHANNEL_HOLD, TX_HOLD

        tx_cfg = auto_transmitter_config(config)
        if not tx_cfg["auto_probe_enabled"] and not tx_cfg["auto_nodeinfo_enabled"]:
            return

        if event.get("direction") == "out" or event.get("transport") != "TRANSPORT_LORA":
            return
        if event.get("via_mqtt") is True:
            return
        sender = event.get("sender")
        if not isinstance(sender, str) or not sender.startswith("!"):
            return
        snap = self.session.snapshot or {}
        local_id = snap.get("local_id")
        scope = snap.get("scope") or (f"radio:{local_id}" if local_id else "radio:local")
        if sender in self._own_fleet_ids(local_id):
            return

        sw_state = (
            self.sweeps.command("status").get("state")
            if hasattr(self, "sweeps") and self.sweeps
            else "idle"
        )
        if sw_state in {"running", "paused"}:
            return

        nodes_by_id = {n.get("id"): n for n in snap.get("nodes", []) if isinstance(n, dict)}
        base_node = nodes_by_id.get(local_id, {})
        local_metrics = base_node.get("metrics") or {}
        ch_util = local_metrics.get("channelUtilization")
        tx_util = local_metrics.get("airUtilTx")
        if (finite(ch_util) and ch_util >= CHANNEL_HOLD) or (
            finite(tx_util) and tx_util >= TX_HOLD
        ):
            return

        now = float(event.get("observed_at") or time.time())

        # 1. Opportunistic Awake Probe (auto_probe_enabled, default False, hops=3, cap=24/day)
        if tx_cfg["auto_probe_enabled"] and isinstance(event.get("hop_start"), int):
            with self._opp_probe_lock:
                cap = int(tx_cfg["auto_probe_daily_cap"])
                sent_24h = self.store.auto_transmitter_count_24h(scope, "auto_probe", now=now)
                if sent_24h < cap and (now - self._last_opp_probe) >= 180.0:
                    hist = [
                        r
                        for r in self.store.diagnostic_history(scope, now=now, limit=200)
                        if r.get("destination") == sender
                    ]
                    if not hist or (now - float(hist[0].get("requested") or 0)) >= 6 * 3600.0:
                        try:
                            if type(self.session).__name__ != "Session":
                                self.store.reserve_trace(scope, now=now)
                            self._last_opp_probe = now
                            with self.session_lock:
                                self.session.call(
                                    "traceroute",
                                    to=sender,
                                    channel=0,
                                    hops=3,
                                    trace_timeout=120.0,
                                    label="Opportunistic Awake Probe",
                                )
                            self.store.record_auto_transmitter_send(
                                scope, "auto_probe", sender, now=now
                            )
                        except Exception as exc:
                            logger.warning("Auto-probe deferred (%s)", type(exc).__name__)

        # 2. Automatic NodeInfo Request (auto_nodeinfo_enabled, default False, hops=3, cap=12/day)
        node_rec = nodes_by_id.get(sender) or {}
        if tx_cfg["auto_nodeinfo_enabled"] and (
            not node_rec.get("name") or node_rec.get("name") == sender
        ):
            with self._opp_probe_lock:
                cap_ni = int(tx_cfg["auto_nodeinfo_daily_cap"])
                sent_ni = self.store.auto_transmitter_count_24h(scope, "auto_nodeinfo", now=now)
                if (
                    sent_ni < cap_ni
                    and (now - self._last_nodeinfo_req) >= 300.0
                    and (now - self._nodeinfo_cooldowns.get(sender, -1e9)) >= 12 * 3600.0
                ):
                    try:
                        self.store.reserve_trace(scope, now=now)
                        self._last_nodeinfo_req = now
                        self._nodeinfo_cooldowns[sender] = now
                        self.store.record_auto_transmitter_send(
                            scope, "auto_nodeinfo", sender, now=now
                        )
                        with self.session_lock:
                            self.session.call("request_nodeinfo", to=sender, hops=3)
                    except Exception as exc:
                        logger.warning("Auto-nodeinfo deferred (%s)", type(exc).__name__)

    def _handle_ping(self, event: dict):
        try:
            from meshdeck.station_config import responder_config

            rcfg = responder_config()
            if not rcfg.get("responder_enabled", True):
                return
            from meshdeck.diagnostics import classify_rf_evidence, finite, transport
            from meshdeck.links import direct_neighbors_7d, resolve_relay
            from meshdeck.sweeps import CHANNEL_HOLD, TX_HOLD

            sender = event.get("sender")
            target = event.get("target", "^all")
            channel = int(event.get("channel", 0))
            packet_id = event.get("packet_id")
            reply_id = event.get("reply_id")
            snr = event.get("snr")
            rssi = event.get("rssi")
            text = (event.get("text") or "").strip()
            now = float(event.get("observed_at") or time.time())

            snap = self.session.snapshot or {}
            local_id = snap.get("local_id")
            scope = snap.get("scope") or (f"radio:{local_id}" if local_id else "radio:local")
            if not local_id or not sender or sender == local_id or target not in ("^all", local_id):
                return
            # Loop guard: never reply to a reply to our own packet or text starting with PONG or Copy  # noqa: E501
            if reply_id is not None and reply_id in self._own_sent_packet_ids:
                return
            if (
                text.lower().startswith(("pong", "copy "))
                and text.lower().strip(" .?!,;") != "copy check"
            ):
                return

            with self.session_lock:
                if hasattr(self, "_ensure_connected") and not self.session.connected:
                    self._ensure_connected()
                snap = self.session.snapshot or snap

            nodes = {n.get("id"): n for n in snap.get("nodes", []) if isinstance(n, dict)}
            base_node = nodes.get(local_id, {})
            sender_node = nodes.get(sender, {})

            # Resolve relay_node byte against 7-day 0-hop direct neighbors
            recent_obs = (
                self.store.observation_history(scope, limit=1000)
                if hasattr(self.store, "observation_history")
                else []
            )
            diag_obs = (
                self.store.diagnostic_observations(scope)
                if hasattr(self.store, "diagnostic_observations")
                else {}
            )
            direct_set = direct_neighbors_7d(recent_obs, diag_obs, now=now)
            relay_res = resolve_relay(event.get("relay_node"), list(nodes.values()), direct_set)

            rf = classify_rf_evidence(event)
            tr_str = transport(event)
            h_start = rf["hop_start"]
            h_limit = rf["hop_limit"]
            hops = rf["hops_traversed"]

            if rf["mqtt_assisted"]:
                arr_str = "MQTT only, not heard over radio"
            elif rf["direct_rf"]:
                arr_str = "RF direct"
            elif rf["relayed_rf"]:
                via_str = ""
                if relay_res.get("status") == "resolved" and relay_res.get("node"):
                    r_id = relay_res["node"]
                    r_name = (
                        (nodes.get(r_id) or {}).get("short_name")
                        or (nodes.get(r_id) or {}).get("name")
                        or r_id
                    )
                    via_str = f" (via {r_name})"
                arr_str = f"RF, {hops} hop{'s' if hops != 1 else ''}{via_str}"
            else:
                arr_str = "hops unknown"

            sig_parts = [arr_str]
            if not rf["mqtt_assisted"]:
                if finite(snr):
                    sig_parts.append(f"SNR {snr:+.1f}dB")
                if finite(rssi):
                    sig_parts.append(f"RSSI {int(rssi)}dBm")

            dist_str = "GPS pending"
            base_coords = _extract_lat_lon(base_node.get("position"))
            sender_pos = (
                sender_node.get("position") if isinstance(sender_node.get("position"), dict) else {}
            )
            sender_coords = _extract_lat_lon(sender_pos)
            pos_time = sender_pos.get("time") or sender_pos.get("timestamp")
            pos_age = (
                (now - float(pos_time)) if (finite(pos_time) and float(pos_time) > 0) else None
            )
            if base_coords and sender_coords:
                dist_str = _distance_and_bearing(
                    base_coords[0], base_coords[1], sender_coords[0], sender_coords[1]
                )

            # Check pacing & airtime holds
            local_metrics = base_node.get("metrics") or {}
            ch_util = local_metrics.get("channelUtilization")
            tx_util = local_metrics.get("airUtilTx")
            airtime_busy = (finite(ch_util) and ch_util >= CHANNEL_HOLD) or (
                finite(tx_util) and tx_util >= TX_HOLD
            )

            outcome = "replied"
            with self._responder_lock:
                last_sender = self._sender_cooldowns.get(sender, -1e9)
                if airtime_busy:
                    outcome = "held: airtime"
                elif (now - last_sender) < RESPONDER_SENDER_COOLDOWN:
                    outcome = "held: sender_cooldown"
                elif target == "^all" and (now - self._last_public_reply) < RESPONDER_PUBLIC_FLOOR:
                    outcome = "held: public_floor"
                else:
                    self._sender_cooldowns[sender] = now
                    if target == "^all":
                        self._last_public_reply = now

            # Record tester report (never stores message text)
            pos_record = (
                {"latitude": sender_coords[0], "longitude": sender_coords[1]}
                if sender_coords
                else {}
            )
            report_id = None
            if hasattr(self.store, "record_tester_report"):
                report_id = self.store.record_tester_report(
                    scope,
                    sender=sender,
                    observed=now,
                    channel=channel,
                    transport_str=tr_str,
                    hop_start=h_start,
                    hop_limit=h_limit,
                    snr=snr if finite(snr) else None,
                    rssi=rssi if finite(rssi) else None,
                    relay_evidence=relay_res,
                    position=pos_record,
                    position_age=pos_age,
                    outcome="submission unconfirmed" if outcome == "replied" else outcome,
                    ident=event.get("event_id"),
                )

            if outcome != "replied":
                return

            now_str = datetime.datetime.fromtimestamp(now).strftime("%H:%M:%S")
            raw_lower = text.lower()
            sender_name = sender_node.get("name") or sender
            if raw_lower.startswith("ping"):
                pong_text = f"PONG! {dist_str} | {' · '.join(sig_parts)} | {now_str}"
            else:
                pong_text = f"Copy {sender_name}! {dist_str} | {' · '.join(sig_parts)} | {now_str}"

            # Enforce < 200 UTF-8 bytes
            encoded = pong_text.encode("utf-8")
            if len(encoded) >= 200:
                pong_text = encoded[:199].decode("utf-8", errors="ignore").rstrip()

            reply_to = sender if target != "^all" else "^all"
            with self.session_lock:
                sent_ev = self.session.call(
                    "send",
                    text=pong_text,
                    to=reply_to,
                    channel=channel,
                    reply_id=packet_id or None,
                )
                if not self._remember_reply(sent_ev):
                    return
            if report_id:
                self.store.mark_tester_replied(scope, report_id)

            # Follow-up with one traceroute if arrived over RF and no traceroute in last 6 hours
            if (
                rcfg.get("responder_followup_enabled", True)
                and rf["rf_reception"]
                and not rf["mqtt_assisted"]
            ):
                hist = self.store.diagnostic_history(scope, now=now, limit=200)
                recent_trace = any(
                    r.get("destination") == sender
                    and (now - (r.get("requested") or 0)) < FOLLOWUP_COOLDOWN
                    for r in hist
                )
                with self._responder_lock:
                    last_fu = self._followup_cooldowns.get(sender, -1e9)
                    if not recent_trace and (now - last_fu) >= FOLLOWUP_COOLDOWN:
                        try:
                            if type(self.session).__name__ != "Session":
                                self.store.reserve_trace(scope, now=now)
                            self._followup_cooldowns[sender] = now
                            with self.session_lock:
                                self.session.call(
                                    "traceroute",
                                    to=sender,
                                    channel=channel,
                                    hops=3,
                                    label="Tester follow-up",
                                )
                        except Exception as tr_exc:
                            logger.warning(
                                "Responder follow-up trace deferred (%s)", type(tr_exc).__name__
                            )
        except Exception as exc:
            logger.warning("Responder handling error (%s)", type(exc).__name__)

    def _remember_reply(self, result: dict) -> bool:
        packet_id = result.get("packet_id") if isinstance(result, dict) else None
        if type(packet_id) is not int or not 0 < packet_id <= 0xFFFFFFFF:
            return False
        self._own_sent_packet_ids.add(packet_id)
        return True

    def _handle_traceroute_roundtrip_reply(self, event: dict):
        """B4: When a Tester follow-up traceroute settles as responded, send one DM (<200B, 1/6h, airtime-guarded)."""  # noqa: E501
        try:
            from meshdeck.diagnostics import classify_rf_evidence, finite
            from meshdeck.station_config import responder_config
            from meshdeck.sweeps import CHANNEL_HOLD, TX_HOLD

            cfg = responder_config()
            if not cfg["responder_enabled"] or not cfg["responder_roundtrip_dm_enabled"]:
                return
            if not classify_rf_evidence(event)["rf_reception"]:
                return
            sender = event.get("sender")
            req_id = event.get("request_id")
            now = float(event.get("observed_at") or time.time())
            snap = self.session.snapshot or {}
            local_id = snap.get("local_id")
            scope = snap.get("scope") or (f"radio:{local_id}" if local_id else "radio:local")
            if not isinstance(sender, str) or not sender.startswith("!") or sender == local_id:
                return

            hist = [
                r
                for r in self.store.diagnostic_history(scope, now=now, limit=200)
                if r.get("destination") == sender
            ]
            matched = None
            for r in hist:
                if r.get("label") != "Tester follow-up" or r.get("state") != "responded":
                    continue
                if r.get("transport") == "MQTT-assisted" or (r.get("rf_evidence") or {}).get(
                    "mqtt_assisted"
                ):
                    continue
                if req_id is not None and r.get("packet_id") == req_id:
                    matched = r
                    break
                if req_id is None and (now - float(r.get("requested") or 0)) <= 300.0:
                    matched = r
                    break
            if not matched:
                return

            fwd = matched.get("forward") or {}
            bck = matched.get("back") or {}
            hops_out = fwd.get("hops") if isinstance(fwd.get("hops"), int) else "?"
            hops_back = bck.get("hops") if isinstance(bck.get("hops"), int) else "?"
            fwd_snrs = [float(x) for x in (fwd.get("snr_db") or []) if finite(x)]
            bck_snrs = [float(x) for x in (bck.get("snr_db") or []) if finite(x)]
            w_out = f"{min(fwd_snrs):+.1f}dB" if fwd_snrs else "n/a"
            w_back = f"{min(bck_snrs):+.1f}dB" if bck_snrs else "n/a"

            nodes = {n.get("id"): n for n in snap.get("nodes", []) if isinstance(n, dict)}
            base_node = nodes.get(local_id, {})
            local_metrics = base_node.get("metrics") or {}
            ch_util = local_metrics.get("channelUtilization")
            tx_util = local_metrics.get("airUtilTx")
            airtime_busy = (finite(ch_util) and ch_util >= CHANNEL_HOLD) or (
                finite(tx_util) and tx_util >= TX_HOLD
            )

            # Check 6-hour per-sender cooldown in memory and in tester_reports
            recent_rt = False
            if hasattr(self.store, "tester_reports"):
                for rep in self.store.tester_reports(scope, limit=200):
                    if (
                        rep.get("sender") == sender
                        and (now - float(rep.get("observed") or 0)) < FOLLOWUP_COOLDOWN
                        and rep.get("roundtrip_outcome") == "roundtrip_replied"
                    ):
                        recent_rt = True
                        break

            with self._responder_lock:
                last_rt = self._roundtrip_reply_cooldowns.get(sender, -1e9)
                if airtime_busy:
                    rt_outcome = "held: airtime"
                elif recent_rt or (now - last_rt) < FOLLOWUP_COOLDOWN:
                    rt_outcome = "held: roundtrip_cooldown"
                else:
                    self._roundtrip_reply_cooldowns[sender] = now
                    rt_outcome = "roundtrip_replied"

            if rt_outcome != "roundtrip_replied":
                self.store.record_tester_roundtrip(
                    scope, sender=sender, observed=now, outcome=rt_outcome
                )
                return

            msg = (
                f"Round-trip trace: out {hops_out} hop(s) (weakest SNR {w_out}), "
                f"back {hops_back} hop(s) (weakest SNR {w_back})."
            )
            enc = msg.encode("utf-8")
            if len(enc) >= 200:
                msg = enc[:199].decode("utf-8", errors="ignore").rstrip()

            # B4 rule: send as direct message (to=sender), NEVER on public channel
            ch = int((matched.get("submission") or {}).get("channel", event.get("channel", 0)))
            self.store.record_tester_roundtrip(
                scope, sender=sender, observed=now, outcome="submission unconfirmed"
            )
            with self.session_lock:
                sent_ev = self.session.call("send", text=msg, to=sender, channel=ch)
                if self._remember_reply(sent_ev):
                    self.store.record_tester_roundtrip(
                        scope, sender=sender, observed=now, outcome=rt_outcome
                    )
        except Exception as exc:
            logger.warning("Responder round-trip reply error (%s)", type(exc).__name__)

    def _handle_site_search_rpc(self, args: dict) -> dict:
        from meshdeck.reach import frontier_list
        from meshdeck.terrain import height_values_map, resolve_antenna_heights, search_sites

        action = args.get("action", "status")
        if action == "status":
            with self._site_search_lock:
                return dict(self._site_search_state)
        if action == "cancel":
            self._site_search_cancel.set()
            with self._site_search_lock:
                if self._site_search_state.get("state") == "running":
                    self._site_search_state["state"] = "cancelled"
                return dict(self._site_search_state)
        if action != "start":
            raise MeshError("Unsupported site_search action.")

        bbox = tuple(float(x) for x in (args.get("bbox") or ()))
        if len(bbox) != 4:
            raise MeshError("Provide bbox as [south, west, north, east].")
        height_m = float(args.get("height_m", 10.0))
        step_m = float(args.get("step_m", 250.0))
        tdir = Path(args["terrain_dir"]) if args.get("terrain_dir") else None
        wait_done = bool(args.get("wait", False))

        with self._site_search_lock:
            if self._site_search_state.get("state") == "running":
                raise MeshError("A site search job is already running. Cancel or wait for it.")
            self._site_search_cancel.clear()
            self._site_search_state = {
                "state": "running",
                "bbox": list(bbox),
                "height_m": height_m,
                "step_m": step_m,
                "evaluated_points": 0,
                "total_points": 0,
                "result": None,
            }

        snap = self.session.snapshot or {}
        scope = snap.get("scope") or "radio:local"
        merged = self.store.sync_node_archive(snap)
        nodes = merged.get("nodes", [])
        hist = self.store.diagnostic_history(scope, limit=5000)
        obs = self.store.observation_history(scope, limit=5000)
        diag_obs = self.store.diagnostic_observations(scope)
        lrep = self.store.links_report(scope)
        front = frontier_list(nodes, hist, obs, diag_obs)
        heights = height_values_map(
            resolve_antenna_heights(
                nodes, [r for r in obs if r.get("kind") == "position"], terrain_dir=tdir
            )
        )
        link_ver = f"{len(lrep['links'])}:{lrep['links'][0]['last_seen'] if lrep['links'] else 0}"

        def _prog(done_pts: int, total_pts: int):
            with self._site_search_lock:
                self._site_search_state["evaluated_points"] = done_pts
                self._site_search_state["total_points"] = total_pts

        def _worker():
            try:
                res = search_sites(
                    bbox,
                    height_m,
                    nodes,
                    lrep["links"],
                    lrep["backbone"],
                    lrep["critical_nodes"],
                    front,
                    terrain_dir=tdir,
                    step_m=step_m,
                    heights=heights,
                    link_version=link_ver,
                    cancel_event=self._site_search_cancel,
                    progress_cb=_prog,
                )
                with self._site_search_lock:
                    self._site_search_state["state"] = res.get("state", "completed")
                    self._site_search_state["result"] = res
            except Exception as exc:
                with self._site_search_lock:
                    self._site_search_state["state"] = "failed"
                    self._site_search_state["error"] = str(exc)

        t = threading.Thread(target=_worker, daemon=True, name="daemon-site-search")
        t.start()
        if wait_done:
            t.join(timeout=60.0)
        with self._site_search_lock:
            return dict(self._site_search_state)

    def _handle_shell_survey(self, action: str, label: str, sender: str) -> dict:
        snap = self.session.snapshot or {}
        local_id = snap.get("local_id")
        scope = snap.get("scope") or (f"radio:{local_id}" if local_id else "radio:local")
        if action == "start":
            if (
                hasattr(self.store, "enroll_survey_node")
                and isinstance(sender, str)
                and sender.startswith("!")
            ):
                self.store.enroll_survey_node(
                    scope, sender, label=label or "Handheld survey", now=time.time()
                )
            return self.store.start_survey(scope, label=label or "Handheld survey", now=time.time())
        if action == "finish":
            return self.store.finish_survey(scope, now=time.time())
        raise MeshError("Unsupported survey action")

    def _handle_ai_dm(self, event: dict):
        try:
            sender = event.get("sender")
            target = event.get("target", "^all")
            channel = int(event.get("channel", 0))
            packet_id = event.get("packet_id")
            text = (event.get("text") or "").strip()

            snap = self.session.snapshot or {}
            local_id = snap.get("local_id")
            if sender == local_id or not text:
                return

            nodes = {n.get("id"): n for n in snap.get("nodes", []) if isinstance(n, dict)}
            sender_name = nodes.get(sender, {}).get("name") or sender

            env = os.environ.copy()
            env["PATH"] = (
                f"/home/ddropkick/.nvm/versions/node/v24.18.0/bin:/home/ddropkick/.local/bin:{env.get('PATH', '')}"  # noqa: E501
            )
            prompt = (
                f"[Incoming LoRa radio message from {sender_name} ({sender}) to DD Rook Radio (!cba00f77)]: {text}\n"  # noqa: E501
                "If someone asks who you are, use your judgment and tell them about yourself (you are Rook, a cybernetic corvid AI running the DD Rook Radio Meshtastic base station in Georgetown, KY) — do NOT give out your operator's personal name or handle to random people on the mesh. "  # noqa: E501
                "Reply concisely in plain text under 190 characters so your response fits in a single LoRa radio packet."  # noqa: E501
            )
            proc = subprocess.run(
                [
                    "/home/ddropkick/.nvm/versions/node/v24.18.0/bin/openclaw",
                    "agent",
                    "--agent",
                    "main",
                    "--message",
                    prompt,
                    "--json",
                ],
                capture_output=True,
                text=True,
                env=env,
                timeout=45,
            )
            reply_text = ""
            if proc.returncode == 0 and proc.stdout:
                try:
                    data = json.loads(proc.stdout)
                    reply_text = (
                        data.get("reply")
                        or data.get("text")
                        or data.get("message")
                        or (data.get("result") or {}).get("text")
                        or ""
                    )
                except Exception:
                    reply_text = proc.stdout.strip()
            if not reply_text or "needs a short break" in str(reply_text):
                reply_text = self._query_flux_local_ollama(sender_name, sender, text)
            if not reply_text:
                reply_text = (
                    f"Rook copy ({datetime.datetime.now().strftime('%H:%M:%S')}): msg received."
                )

            reply_to = sender if target != "^all" else "^all"
            with self.session_lock:
                self._ensure_connected()
                self.session.call(
                    "send",
                    text=str(reply_text).strip()[:220],
                    to=reply_to,
                    channel=channel,
                    reply_id=packet_id,
                )
        except Exception:
            pass

    def _query_flux_local_ollama(self, sender_name: str, sender: str, text: str) -> str:
        import urllib.request

        sys_prompt = (
            "You are Rook, a cybernetic corvid AI running the DD Rook Radio (!cba00f77) Meshtastic base station in Georgetown, KY. "  # noqa: E501
            "If asked who you are, introduce yourself as Rook without giving out your operator's personal name or ID. "  # noqa: E501
            "Reply concisely in plain text under 180 characters for a single LoRa radio packet."
        )
        endpoints = (
            ("http://10.0.0.139:11434/api/chat", "qwen3.5:9b"),
            ("http://100.68.0.0:11434/api/chat", "qwen3.5:9b"),
            ("http://10.0.0.139:11434/api/chat", "gemma4:26b"),
            ("http://100.68.0.0:11434/api/chat", "gemma4:26b"),
            ("http://100.85.171.52:11434/api/chat", "nemotron-3.5-bolt:e4b-q4_K_M"),
        )
        for url, model in endpoints:
            try:
                payload = {
                    "model": model,
                    "stream": False,
                    "think": False,
                    "options": {"num_ctx": 4096},
                    "messages": [
                        {"role": "system", "content": sys_prompt},
                        {"role": "user", "content": f"From {sender_name} ({sender}): {text}"},
                    ],
                }
                req = urllib.request.Request(
                    url,
                    data=json.dumps(payload).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                )
                with urllib.request.urlopen(req, timeout=25) as resp:
                    out = json.loads(resp.read().decode("utf-8"))
                    ans = (out.get("message") or {}).get("content", "").strip()
                    if ans:
                        return ans
            except Exception:
                continue
        return ""

    def _ensure_connected(self):
        with self.session_lock:
            if (
                self.session
                and self.session.connected
                and self.session.client
                and not self.session.client.closed
            ):
                return
            with contextlib.suppress(MeshError, OSError, ValueError, RuntimeError, KeyError):
                if self.session:
                    self.session.close()
            self.session = Session(self.spec, self.store, on_event=self._on_session_event)
            self.session.start()

    def _watchdog_loop(self):
        while self.running.is_set():
            time.sleep(10)
            if not self.running.is_set():
                break
            if not self.session.connected or not self.session.client or self.session.client.closed:
                with contextlib.suppress(MeshError, OSError, ValueError, RuntimeError, KeyError):
                    self._ensure_connected()
                    self._broadcast({"kind": "connection", "state": "connected"})

    def start(self):
        self.running.set()

        if self.socket_path.exists():
            try:
                test_sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                test_sock.connect(str(self.socket_path))
                test_sock.close()
                raise MeshError(f"Another daemon is already listening on {self.socket_path}")
            except (ConnectionRefusedError, FileNotFoundError):
                self.socket_path.unlink(missing_ok=True)

        self.server_sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.server_sock.bind(str(self.socket_path))
        self.server_sock.listen(10)
        self.socket_path.chmod(0o600)

        self.session.start()
        from meshdeck.fleet import Fleet

        self.fleet = Fleet(self)
        self.fleet.start()
        from meshdeck.native import start as start_native

        start_native(self)
        self.sweeps.start_thread()
        if self.spec.kind == "serial":
            from meshdeck.radio_chat import start_chat

            self.radio_chat = start_chat(self)

        accept_thread = threading.Thread(
            target=self._accept_loop, daemon=True, name="daemon-accept"
        )
        accept_thread.start()
        threading.Thread(target=self._refresh_loop, daemon=True, name="meshdeck-snapshot").start()

        watchdog_thread = threading.Thread(
            target=self._watchdog_loop, daemon=True, name="daemon-watchdog"
        )
        watchdog_thread.start()

    def _broadcast(self, event: dict):
        if self.shell_bridge.consume(event, (self.session.snapshot or {}).get("local_id")):
            return
        self.fanout.broadcast(event)

    def _accept_loop(self):
        while self.running.is_set() and self.server_sock:
            try:
                client_sock, _ = self.server_sock.accept()
            except OSError:
                break
            try:
                if self.fanout.add(
                    client_sock, {"event": {"kind": "snapshot", **self._ui_snapshot()}}
                ):
                    threading.Thread(
                        target=self._client_handler, args=(client_sock,), daemon=True
                    ).start()
            except Exception:
                self.fanout.remove(client_sock)

    def _client_handler(self, client_sock: socket.socket):
        buffer = b""
        while self.running.is_set():
            try:
                try:
                    chunk = client_sock.recv(4096)
                except TimeoutError:
                    continue
                if not chunk:
                    break
                buffer += chunk
                if len(buffer) > 65536:
                    break
                while b"\n" in buffer:
                    line, buffer = buffer.split(b"\n", 1)
                    if not line.strip():
                        continue
                    req = json.loads(line)
                    req_id, op, args = req.get("id"), req.get("operation"), req.get("args", {})
                    if not isinstance(args, dict):
                        raise ValueError("Invalid RPC arguments")
                    try:
                        if op == "observatory_snapshot":
                            from meshdeck.observatory import safe_snapshot

                            merged_snap = self.store.sync_node_archive(self.session.snapshot)
                            result = safe_snapshot(merged_snap, self.session.connected)
                            result["observatory_version"] = 1
                            result["monitoring_status"] = (
                                "unavailable" if self.monitor_error else "enabled"
                            )
                        elif op == "fleet":
                            result = self.fleet.command(**args)
                        elif op == "sweep":
                            result = self.sweeps.command(**args)
                        elif op == "shell_status":
                            result = self.shell_bridge.status()
                        elif op == "shell_test_script":
                            result = self.shell_bridge.test_script(
                                args.get("name"), args.get("args", [])
                            )
                        elif op == "site_search":
                            result = self._handle_site_search_rpc(args)
                        elif op == "queue_send":
                            scope = (self.session.snapshot or {}).get("scope") or "radio:local"
                            result = self.store.enqueue_when_heard(
                                scope,
                                args.get("to", ""),
                                args.get("text", ""),
                                channel=int(args.get("channel", 0)),
                                expires_hours=float(args.get("expires_hours", 24.0)),
                                rf_only=bool(args.get("rf_only", True)),
                            )
                        elif op == "ping":
                            result = "pong"
                        elif op == "health":
                            result = self._health()
                        elif op == "usb_contact":
                            raise MeshError("Use the dedicated contact manager.")
                        elif op == "snapshot":
                            with contextlib.suppress(
                                MeshError, OSError, ValueError, RuntimeError, KeyError
                            ):
                                if hasattr(self, "_ensure_connected"):
                                    self._ensure_connected()
                                self.session.call("snapshot")
                            result = self._ui_snapshot()
                        else:
                            if hasattr(self, "_ensure_connected"):
                                self._ensure_connected()
                            if (
                                op == "traceroute"
                                and self.sweeps.command("status")["state"] == "running"
                            ):
                                raise MeshError(
                                    "Pause the active sweep before a manual traceroute."
                                )
                            result = self.session.call(op, **args)
                        response = {"id": req_id, "result": result}
                    except Exception as exc:
                        response = {"id": req_id, "error": str(exc)}
                    self.fanout.send(client_sock, response)
            except (OSError, ValueError, TypeError, AttributeError):
                break
        self.fanout.remove(client_sock)

    def stop(self):
        self.running.clear()
        self.shell_stop.set()
        if self.radio_chat is not None:
            self.radio_chat.close()
        self.sweeps.stop_event.set()
        if self.fleet:
            self.fleet.close()
        self.sweeps.close()
        self.shell_bridge.close()
        self.fanout.close()
        if self.server_sock:
            try:
                self.server_sock.close()
            except OSError:
                pass
        self.socket_path.unlink(missing_ok=True)
        self.session.close()

    def _refresh_loop(self):
        while not self.shell_stop.wait(30):
            if self.session.connected:
                with contextlib.suppress(MeshError, OSError, ValueError, RuntimeError, KeyError):
                    self.session.call("snapshot")
                    self.fanout.broadcast({"kind": "snapshot", **self._ui_snapshot()})

            with contextlib.suppress(MeshError, OSError, ValueError, RuntimeError, KeyError):
                scope = (self.session.snapshot or {}).get("scope")
                if scope and self.sweeps.command("status").get("state") not in {
                    "running",
                    "paused",
                }:
                    from meshdeck.telemetry_collection import collect_once

                    collect_once(self.store, scope, self.socket_path, allow_transmit=True)

            with contextlib.suppress(MeshError, OSError, ValueError, RuntimeError, KeyError):
                snap = self.session.snapshot or {}
                scope = snap.get("scope")
                if scope:
                    local_id = snap.get("local_id")
                    local_n = next(
                        (
                            n
                            for n in (snap.get("nodes") or [])
                            if isinstance(n, dict) and (n.get("id") == local_id or n.get("local"))
                        ),
                        {},
                    )
                    m = local_n.get("metrics") or {}
                    self.store.record_local_utilization(
                        scope, m.get("channelUtilization"), m.get("airUtilTx")
                    )
                    self.store.reconcile_delivery_probes(scope)
                    self.store.expire_outbound_queue(scope)
                    from meshdeck.digest import evaluate_alerts

                    evaluate_alerts(self.store, scope, snap, notify=True)

            try:
                self.monitor.tick(
                    self.session.snapshot,
                    self.session.connected and not getattr(self.session.client, "native", False),
                )
                self.monitor_error = False
            except Exception:
                if not self.monitor_error:
                    self.fanout.broadcast(
                        {
                            "kind": "notice",
                            "text": "Passive monitoring evaluation unavailable; "
                            "radio operation continues.",
                        }
                    )
                self.monitor_error = True

    def _shell_snapshot(self):
        snap = dict(self.session.snapshot or {}, connected=bool(self.session.connected))
        with contextlib.suppress(MeshError, OSError, ValueError, RuntimeError, KeyError):
            scope = snap.get("scope")
            if scope:
                from meshdeck.advisor import next_actions
                from meshdeck.links import backbone, best_paths, critical_nodes
                from meshdeck.presentation import _coordinates
                from meshdeck.reach import confirmed_reach, frontier_list
                from meshdeck.station_config import base_coordinates

                now = time.time()
                nodes = list(snap.get("nodes") or [])
                node_map = {n.get("id"): n for n in nodes if isinstance(n, dict) and n.get("id")}
                local_id = snap.get("local_id") or scope.split(":", 1)[-1]
                local_n = node_map.get(local_id) or next(
                    (n for n in nodes if isinstance(n, dict) and n.get("local")), None
                )
                base_pos = _coordinates(local_n.get("position")) if local_n else None
                if not base_pos:
                    cc = base_coordinates()
                    if cc:
                        base_pos = {"latitude": cc[0], "longitude": cc[1]}
                hist = self.store.diagnostic_history(scope, now=now, limit=2000)
                obs = self.store.observation_history(scope, limit=2000)
                diag_obs = self.store.diagnostic_observations(scope)
                lks = self.store.link_rows(scope, since=now - 7 * 86400)
                dels = self.store.delivery_tests(scope, limit=500)

                conf = confirmed_reach(nodes, hist, dms=None, base_pos=base_pos, now=now, days=7.0)
                front = frontier_list(
                    nodes, hist, obs, diag_obs, base_pos=base_pos, now=now, days=7.0
                )
                bb = backbone(lks, now=now, window_days=7.0, min_occasions=3)
                crits = critical_nodes(lks, local_id, now=now, window_days=7.0)
                nxt = next_actions(nodes, hist, obs, diag_obs, lks, dels, scope=scope, now=now)

                bb_counts: dict[str, int] = {}
                for edge in bb:
                    for endp in (edge["node_a"], edge["node_b"]):
                        if endp != local_id:
                            bb_counts[endp] = bb_counts.get(endp, 0) + 1

                def _short(nid: str) -> str:
                    nd = node_map.get(nid) or {}
                    return str(nd.get("short_name") or nd.get("name") or nid[-4:])[:16]

                paths_dict = {}
                for nid in sorted(bb_counts, key=lambda k: (-bb_counts[k], k))[:40]:
                    bp = best_paths(hist, nid, now=now, window_days=7.0).get("best_path")
                    if bp and bp.get("nodes"):
                        paths_dict[nid] = {
                            "name": _short(nid),
                            "path": [_short(x) for x in bp["nodes"][:8]],
                            "hops": bp.get("hops") or max(0, len(bp["nodes"]) - 1),
                            "min_snr_db": bp.get("median_min_snr_db"),
                            "count": bp.get("count", 1),
                        }

                c_nodes = conf.get("confirmed_nodes") or conf.get("nodes") or []
                far = c_nodes[0] if c_nodes else {}
                snap["reach"] = {
                    "confirmed": {
                        "count": conf.get("node_count", len(c_nodes)),
                        "max_distance_km": conf.get("max_distance_km"),
                        "farthest_name": _short(far["id"]) if far.get("id") else None,
                        "farthest_id": far.get("id"),
                    },
                    "frontier": [
                        {
                            "id": f["id"],
                            "name": _short(f["id"]),
                            "distance_km": f.get("distance_km"),
                            "bearing": f.get("bearing"),
                            "hops": f.get("hops_traversed"),
                        }
                        for f in front[:10]
                    ],
                    "relays": [
                        {
                            "id": c["node"],
                            "name": _short(c["node"]),
                            "dependents": c["dependent_count"],
                            "backbone_links": bb_counts.get(c["node"], 0),
                        }
                        for c in crits[:10]
                    ],
                    "next": nxt.get("lines", [])[:6],
                    "paths": paths_dict,
                }
        return snap

    def _health(self):
        """Local counters only. Never open a radio or submit a command to it."""
        from meshdeck.station_config import responder_config

        session = self.session
        snap = session.snapshot or {}
        scope = snap.get("scope")
        now = time.time()

        def age(stamp):
            return max(0, round(now - stamp)) if stamp is not None else None

        with self.store.lock:
            count, last = self.store.db.execute(
                "SELECT count(*), max(observed) FROM network_observations WHERE scope=?",
                (scope,),
            ).fetchone()
            report = self.store.db.execute(
                "SELECT observed, outcome, roundtrip_outcome FROM tester_reports "
                "WHERE scope=? ORDER BY observed DESC LIMIT 1",
                (scope,),
            ).fetchone()

        return {
            "transport": self.spec.kind,
            "connected": bool(session.connected and session.client and not session.client.closed),
            "snapshot_age_seconds": age(snap.get("snapshot_at")),
            "observations": count,
            "last_observation_seconds_ago": age(last),
            "responder_worker": self._responder_worker_thread.is_alive(),
            "responder_queue": self._responder_queue.qsize(),
            "responder_dropped": self._responder_dropped,
            "last_test_seconds_ago": age(report[0]) if report else None,
            "last_test_outcome": report[1] if report else None,
            "last_roundtrip_outcome": report[2] if report else None,
            "radio_chat": self.radio_chat.health() if self.radio_chat else {"enabled": False},
            **responder_config(),
        }

    def _ui_snapshot(self):
        merged = self.store.sync_node_archive(self.session.snapshot)
        result = enrich_snapshot(merged, self.shell_bridge, self.session.connected)
        result["diagnostics_version"] = 1
        result["observatory_version"] = 1
        result["monitoring_status"] = "unavailable" if self.monitor_error else "enabled"
        return result
