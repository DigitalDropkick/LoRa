"""Background radio daemon with Unix domain socket IPC, auto-reconnect, and LoRa -> Rook bridge."""

from __future__ import annotations

import contextlib
import datetime
import json
import math
import os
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


def default_socket_path() -> Path:
    state = user_state_path("meshdeck", appauthor=False)
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    return state / "meshdeck.sock"


def _extract_lat_lon(pos: dict | str | None) -> tuple[float, float] | None:
    if not pos:
        return None
    if isinstance(pos, dict):
        lat = pos.get("latitude") or (pos.get("latitudeI", 0) / 1e7 if pos.get("latitudeI") else None)
        lon = pos.get("longitude") or (pos.get("longitudeI", 0) / 1e7 if pos.get("longitudeI") else None)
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
        self._last_opp_probe = 0.0
        self._last_nodeinfo_req = 0.0
        self._nodeinfo_cooldowns: dict[str, float] = {}
        self._opp_probe_lock = threading.Lock()
        self.shell_bridge = create_bridge(
            self._send_shell_reply, on_event=self.fanout.broadcast,
            snapshot_provider=self._shell_snapshot,
        )

    def _send_shell_reply(self, text, to, key, reply_id):
        return self.session.call("shell_send", text=text, to=to, key=key, reply_id=reply_id)

    def _on_session_event(self, event: dict):
        if self.shell_bridge.consume(event, (self.session.snapshot or {}).get('local_id')):
            return
        if event.get("kind") == "connection":
            state = event.get("state")
            if self.session.snapshot:
                self.session.snapshot["connected"] = (state == "connected")
        elif event.get("kind") == "message" and event.get("direction") == "in":
            text = (event.get("text") or "").strip()
            target = event.get("target", "^all")
            local_id = (self.session.snapshot or {}).get("local_id")
            clean = text.lower().strip(" .?!,;")
            if (
                clean.startswith("ping")
                or clean in {
                    "test", "testing", "test 1 2", "test 123", "check",
                    "radio check", "copy", "copy check", "mic check",
                    "signal check", "anyone on", "anyone copy",
                    "can anyone hear me", "anyone hear me",
                }
                or clean.startswith(("test ", "testing ", "radio check", "copy check", "signal check"))
            ):
                threading.Thread(
                    target=self._handle_ping,
                    args=(event,),
                    daemon=True,
                    name="daemon-ping-reply",
                ).start()
            elif (
                target in {local_id, "!b4cb0e30"}
                or "rook" in clean.split()
                or clean.startswith(("@rook", "rook,", "rook:", "rook ", "room,", "room ", "dd rook", "@solar", "solar:", "solar "))
                or any(
                    phrase in clean
                    for phrase in (
                        "who are you", "who is this", "who is rook", "whos rook",
                        "who's rook", "what is rook", "who is dd rook",
                    )
                )
            ):
                threading.Thread(
                    target=self._handle_ai_dm,
                    args=(event,),
                    daemon=True,
                    name="daemon-ai-reply",
                ).start()
        self._maybe_opportunistic_probe(event)
        self._broadcast(event)

    def _maybe_opportunistic_probe(self, event: dict):
        try:
            if event.get("direction") == "out" or event.get("transport") != "TRANSPORT_LORA":
                return
            sender = event.get("sender")
            if not isinstance(sender, str) or not sender.startswith("!"):
                return
            snap = self.session.snapshot or {}
            local_id = snap.get("local_id")
            if sender in {local_id, "!b4cb0e30", "!bd63d91c"}:
                return
            if not isinstance(event.get("hop_start"), int):
                return
            now = time.time()
            with self._opp_probe_lock:
                if now - self._last_opp_probe < 180.0:
                    return
                if self.sweeps.command("status").get("state") in {"running", "paused"}:
                    return
                scope = snap.get("scope")
                if not scope:
                    return
                hist = self.store.diagnostic_history(scope, destination=sender, limit=5)
                if hist and (now - hist[0].get("requested", 0)) < 6 * 3600:
                    return
                self._last_opp_probe = now

            def _fire():
                time.sleep(4.0)
                with contextlib.suppress(Exception):
                    if self.sweeps.command("status").get("state") in {"running", "paused"}:
                        return
                    from meshdeck.telemetry_collection import collection_hold
                    if collection_hold(self.store, scope, self.session.snapshot or {}, time.time()):
                        return
                    self.session.call(
                        "traceroute",
                        to=sender,
                        channel=0,
                        hops=7,
                        trace_timeout=120.0,
                        label="Opportunistic Awake Probe",
                    )

            threading.Thread(target=_fire, daemon=True, name="opp-awake-probe").start()
        except Exception:
            pass
        try:
            sender = event.get("sender")
            snap = self.session.snapshot or {}
            nodes_by_id = {n.get("id"): n for n in snap.get("nodes", []) if isinstance(n, dict)}
            node_rec = nodes_by_id.get(sender) or {}
            if (
                isinstance(sender, str)
                and sender.startswith("!")
                and (not node_rec.get("name") or node_rec.get("name") == sender)
                and event.get("transport") == "TRANSPORT_LORA"
            ):
                now = time.time()
                with self._opp_probe_lock:
                    if (
                        now - self._last_nodeinfo_req >= 300.0
                        and now - self._nodeinfo_cooldowns.get(sender, 0.0) >= 12 * 3600
                        and self.sweeps.command("status").get("state") not in {"running", "paused"}
                    ):
                        self._last_nodeinfo_req = now
                        self._nodeinfo_cooldowns[sender] = now
                        threading.Thread(
                            target=lambda: (
                                time.sleep(6.0),
                                self.session.call("request_nodeinfo", to=sender, hops=7),
                            ),
                            daemon=True,
                            name="nodeinfo-resolver",
                        ).start()
        except Exception:
            pass

    def _handle_ping(self, event: dict):
        try:
            sender = event.get("sender")
            target = event.get("target", "^all")
            channel = int(event.get("channel", 0))
            packet_id = event.get("packet_id")
            snr = event.get("snr")
            rssi = event.get("rssi")

            with self.session_lock:
                self._ensure_connected()
                with contextlib.suppress(Exception):
                    self.session.call("snapshot")
                snap = self.session.snapshot or {}

            local_id = snap.get("local_id")
            if sender == local_id:
                return

            nodes = {n.get("id"): n for n in snap.get("nodes", []) if isinstance(n, dict)}
            base_node = nodes.get(local_id, {})
            sender_node = nodes.get(sender, {})

            h_start = event.get("hop_start")
            h_limit = event.get("hop_limit")
            if isinstance(h_start, int) and isinstance(h_limit, int) and 0 <= h_limit <= h_start <= 7:
                hops = h_start - h_limit
            else:
                hops = sender_node.get("hops")
            if snr is None:
                snr = sender_node.get("snr")

            if hops in (0, None):
                hop_str = "Direct (0 hops)"
            elif hops == 1 and isinstance(rssi, (int, float)) and rssi >= -55:
                hop_str = "1 hop (via Solar M6)"
            else:
                hop_str = f"{hops} hop{'s' if hops != 1 else ''}"
            sig_parts = [hop_str]
            if snr is not None:
                sig_parts.append(f"SNR {snr:+.1f}dB" if isinstance(snr, (int, float)) else f"SNR {snr}dB")
            if rssi is not None:
                sig_parts.append(f"RSSI {rssi}dBm")

            dist_str = "GPS pending"
            base_coords = _extract_lat_lon(base_node.get("position"))
            sender_coords = _extract_lat_lon(sender_node.get("position"))
            if base_coords and sender_coords:
                dist_str = _distance_and_bearing(base_coords[0], base_coords[1], sender_coords[0], sender_coords[1])

            now_str = datetime.datetime.now().strftime("%H:%M:%S")
            raw_text = (event.get("text") or "").strip().lower()
            sender_name = sender_node.get("name") or sender
            if raw_text.startswith("ping"):
                pong_text = f"PONG! {dist_str} | {' · '.join(sig_parts)} | {now_str}"
            else:
                pong_text = f"Copy {sender_name}! Heard at DD Rook Radio (Georgetown) · {dist_str} | {' · '.join(sig_parts)} | {now_str} 📡"

            reply_to = sender if target != "^all" else "^all"
            with self.session_lock:
                self.session.call(
                    "send",
                    text=pong_text[:220],
                    to=reply_to,
                    channel=channel,
                    reply_id=packet_id,
                )
        except Exception:
            pass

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
            env["PATH"] = f"/home/ddropkick/.nvm/versions/node/v24.18.0/bin:/home/ddropkick/.local/bin:{env.get('PATH', '')}"
            prompt = (
                f"[Incoming LoRa radio message from {sender_name} ({sender}) to DD Rook Radio (!cba00f77)]: {text}\n"
                "If someone asks who you are, use your judgment and tell them about yourself (you are Rook, a cybernetic corvid AI running the DD Rook Radio Meshtastic base station in Georgetown, KY) — do NOT give out your operator's personal name or handle to random people on the mesh. "
                "Reply concisely in plain text under 190 characters so your response fits in a single LoRa radio packet."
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
                reply_text = f"Rook copy ({datetime.datetime.now().strftime('%H:%M:%S')}): msg received."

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
            "You are Rook, a cybernetic corvid AI running the DD Rook Radio (!cba00f77) Meshtastic base station in Georgetown, KY. "
            "If asked who you are, introduce yourself as Rook without giving out your operator's personal name or ID. "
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
            if self.session and self.session.connected and self.session.client and not self.session.client.closed:
                return
            with contextlib.suppress(Exception):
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
                with contextlib.suppress(Exception):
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
        self.sweeps.start_thread()

        accept_thread = threading.Thread(target=self._accept_loop, daemon=True, name="daemon-accept")
        accept_thread.start()
        threading.Thread(target=self._refresh_loop, daemon=True, name="meshdeck-snapshot").start()

        watchdog_thread = threading.Thread(target=self._watchdog_loop, daemon=True, name="daemon-watchdog")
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
                        elif op == "sweep":
                            result = self.sweeps.command(**args)
                        elif op == "shell_status":
                            result = self.shell_bridge.status()
                        elif op == "shell_test_script":
                            result = self.shell_bridge.test_script(
                                args.get("name"), args.get("args", [])
                            )
                        elif op == "ping":
                            result = "pong"
                        elif op == "snapshot":
                            with contextlib.suppress(Exception):
                                if hasattr(self, "_ensure_connected"):
                                    self._ensure_connected()
                                self.session.call("snapshot")
                            result = self._ui_snapshot()
                        else:
                            if hasattr(self, "_ensure_connected"):
                                self._ensure_connected()
                            if (op == "traceroute"
                                    and self.sweeps.command("status")["state"] == "running"):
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
                with contextlib.suppress(Exception):
                    self.session.call("snapshot")
                    self.fanout.broadcast({"kind": "snapshot", **self._ui_snapshot()})

            with contextlib.suppress(Exception):
                scope = (self.session.snapshot or {}).get("scope")
                if scope and self.sweeps.command("status").get("state") not in {"running", "paused"}:
                    from meshdeck.telemetry_collection import collect_once
                    collect_once(self.store, scope, self.socket_path, allow_transmit=True)

            try:
                self.monitor.tick(self.session.snapshot, self.session.connected)
                self.monitor_error = False
            except Exception:
                if not self.monitor_error:
                    self.fanout.broadcast({
                        "kind": "notice",
                        "text": "Passive monitoring evaluation unavailable; "
                        "radio operation continues.",
                    })
                self.monitor_error = True

    def _shell_snapshot(self):
        return dict(self.session.snapshot or {}, connected=bool(self.session.connected))

    def _ui_snapshot(self):
        merged = self.store.sync_node_archive(self.session.snapshot)
        result = enrich_snapshot(merged, self.shell_bridge, self.session.connected)
        result["diagnostics_version"] = 1
        result["observatory_version"] = 1
        result["monitoring_status"] = "unavailable" if self.monitor_error else "enabled"
        return result
