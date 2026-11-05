"""Background radio daemon with Unix domain socket IPC."""

from __future__ import annotations

import contextlib
import json
import socket
import threading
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


class RadioDaemon:
    def __init__(self, spec: ConnectionSpec, store: Store, socket_path: Path | None = None):
        self.spec = spec
        self.store = store
        self.socket_path = socket_path or default_socket_path()
        # Pass broadcast callback so Session attaches it to WorkerClient at start
        self.session = Session(self.spec, self.store, on_event=self._broadcast)
        self.clients: list[socket.socket] = []
        self.clients_lock = threading.Lock()
        self.running = threading.Event()
        self.server_sock: socket.socket | None = None
        from meshdeck.shell_bridge import create_bridge

        self.fanout = SocketFanout()
        self.shell_stop = threading.Event()
        self.shell_bridge = create_bridge(
            self._send_shell_reply,
            on_event=self.fanout.broadcast,
            snapshot_provider=self._shell_snapshot,
        )

    def start(self):
        self.running.set()

        # Setup Unix domain socket before starting radio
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

        # Start radio session
        self.session.start()

        accept_thread = threading.Thread(
            target=self._accept_loop, daemon=True, name="daemon-accept"
        )
        accept_thread.start()
        threading.Thread(target=self._refresh_loop, daemon=True, name="meshdeck-snapshot").start()

    def _send_shell_reply(self, text, to, key, reply_id):
        return self.session.call("shell_send", text=text, to=to, key=key, reply_id=reply_id)

    def _shell_snapshot(self):
        return dict(self.session.snapshot or {}, connected=bool(self.session.connected))

    def _ui_snapshot(self):
        return enrich_snapshot(self.session.snapshot, self.shell_bridge, self.session.connected)

    def _refresh_loop(self):
        while not self.shell_stop.wait(30):
            if self.session.connected:
                with contextlib.suppress(Exception):
                    self.session.call("snapshot")
                    self.fanout.broadcast({"kind": "snapshot", **self._ui_snapshot()})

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
                        if op == "shell_status":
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
        self.shell_bridge.close()
        self.fanout.close()
        if self.server_sock:
            try:
                self.server_sock.close()
            except OSError:
                pass
        self.socket_path.unlink(missing_ok=True)
        self.session.close()
