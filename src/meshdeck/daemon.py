"""Background radio daemon with Unix domain socket IPC."""

from __future__ import annotations

import contextlib
import json
import logging
import os
import socket
import threading
import time
from pathlib import Path
from platformdirs import user_state_path

from meshdeck.connection import Session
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

        self.shell_bridge = create_bridge(self._send_shell_reply)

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

    def _send_shell_reply(self, text, to, key, reply_id):
        return self.session.call("shell_send", text=text, to=to, key=key, reply_id=reply_id)

    def _broadcast(self, event: dict):
        if self.shell_bridge.consume(event, (self.session.snapshot or {}).get("local_id")):
            return
        msg = {"event": event}
        data = (json.dumps(msg, ensure_ascii=False) + "\n").encode("utf-8")
        with self.clients_lock:
            dead = []
            for client in self.clients:
                try:
                    client.sendall(data)
                except (BrokenPipeError, OSError):
                    dead.append(client)
            for d in dead:
                if d in self.clients:
                    self.clients.remove(d)

    def _accept_loop(self):
        while self.running.is_set() and self.server_sock:
            try:
                client_sock, _ = self.server_sock.accept()
            except OSError:
                break

            # Handle each client connection safely without breaking the accept loop
            try:
                with self.clients_lock:
                    self.clients.append(client_sock)
                # Send current snapshot immediately
                snap = self.session.snapshot
                init_msg = {"event": {"kind": "snapshot", **snap}}
                data = (json.dumps(init_msg, ensure_ascii=False) + "\n").encode("utf-8")
                client_sock.sendall(data)

                # Spawn handler for client requests
                t = threading.Thread(target=self._client_handler, args=(client_sock,), daemon=True)
                t.start()
            except (BrokenPipeError, OSError):
                with self.clients_lock:
                    if client_sock in self.clients:
                        self.clients.remove(client_sock)
                with contextlib.suppress(Exception):
                    client_sock.close()

    def _client_handler(self, client_sock: socket.socket):
        buffer = b""
        while self.running.is_set():
            try:
                chunk = client_sock.recv(4096)
                if not chunk:
                    break
                buffer += chunk
                while b"\n" in buffer:
                    line_bytes, buffer = buffer.split(b"\n", 1)
                    if not line_bytes.strip():
                        continue
                    line = line_bytes.decode("utf-8", errors="replace")
                    req = json.loads(line)
                    req_id = req.get("id")
                    op = req.get("operation")
                    args = req.get("args", {})

                    if op == "shell_status":
                        resp = {"id": req_id, "result": self.shell_bridge.status()}
                    elif op == "ping":
                        resp = {"id": req_id, "result": "pong"}
                    elif op == "snapshot":
                        # Request fresh snapshot from radio
                        try:
                            fresh_snap = self.session.call("snapshot")
                            resp = {"id": req_id, "result": fresh_snap}
                        except Exception:
                            resp = {"id": req_id, "result": self.session.snapshot}
                    else:
                        try:
                            res = self.session.call(op, **args)
                            resp = {"id": req_id, "result": res}
                        except Exception as exc:
                            resp = {"id": req_id, "error": str(exc)}

                    resp_data = (json.dumps(resp, ensure_ascii=False) + "\n").encode("utf-8")
                    client_sock.sendall(resp_data)
            except Exception:
                break

        with self.clients_lock:
            if client_sock in self.clients:
                self.clients.remove(client_sock)
        with contextlib.suppress(Exception):
            client_sock.close()

    def stop(self):
        self.running.clear()
        self.shell_bridge.close()
        if self.server_sock:
            try:
                self.server_sock.close()
            except OSError:
                pass
        self.socket_path.unlink(missing_ok=True)
        self.session.close()
