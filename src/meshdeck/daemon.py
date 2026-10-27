"""Background radio daemon with Unix domain socket IPC."""

from __future__ import annotations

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
        self.session = Session(self.spec, self.store)
        self.clients: list[socket.socket] = []
        self.clients_lock = threading.Lock()
        self.running = threading.Event()
        self.server_sock: socket.socket | None = None

    def start(self):
        self.running.set()
        # Connect to radio
        self.session.start()
        # Wrap session event handler to broadcast to connected IPC clients
        original_event = self.session._event

        def broadcast_event(event):
            original_event(event)
            self._broadcast({"event": event})

        self.session._event = broadcast_event

        # Setup Unix domain socket
        if self.socket_path.exists():
            try:
                # Test if existing socket is active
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

        accept_thread = threading.Thread(target=self._accept_loop, daemon=True, name="daemon-accept")
        accept_thread.start()

    def _broadcast(self, msg: dict):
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
            except OSError:
                break

    def _client_handler(self, client_sock: socket.socket):
        buffer = ""
        while self.running.is_set():
            try:
                chunk = client_sock.recv(4096).decode("utf-8")
                if not chunk:
                    break
                buffer += chunk
                while "\n" in buffer:
                    line, buffer = buffer.split("\n", 1)
                    if not line.strip():
                        continue
                    req = json.loads(line)
                    req_id = req.get("id")
                    op = req.get("operation")
                    args = req.get("args", {})

                    if op == "ping":
                        resp = {"id": req_id, "result": "pong"}
                    elif op == "snapshot":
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
        with contextlib_suppress():
            client_sock.close()

    def stop(self):
        self.running.clear()
        if self.server_sock:
            try:
                self.server_sock.close()
            except OSError:
                pass
        self.socket_path.unlink(missing_ok=True)
        self.session.close()


def contextlib_suppress():
    import contextlib
    return contextlib.suppress(Exception)
