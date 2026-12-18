"""Bounded SDK lifetimes: a hung driver cannot freeze the UI or leave a late write queued."""

from __future__ import annotations

import contextlib
import json
import logging
import multiprocessing as mp
import os
import socket
import sqlite3
import threading
import time
import uuid
from collections import deque
from concurrent.futures import Future, TimeoutError

from meshdeck.diagnostics import DEFAULT_TIMEOUT, session_label, timeout_value
from meshdeck.model import ConnectionSpec, MeshError


def prepare_worker_runtime():
    """Start POSIX's process tracker before Textual replaces stderr with a proxy.

    Python's spawn tracker needs a real file descriptor. Textual's redirected
    stderr reports -1. Creating a public multiprocessing primitive starts the
    tracker while the application still owns the real terminal streams.
    """
    return mp.get_context("spawn").Event()


def worker_main(spec: ConnectionSpec, pipe):
    lock = threading.Lock()

    def send(message):
        try:
            with lock:
                pipe.send(message)
        except (BrokenPipeError, EOFError, OSError):
            pass

    def emit(event):
        send({"event": event})

    # SDK errors and debugging can contain channel keys and raw admin messages.
    # Nothing from that logging path is forwarded to our UI, terminal, or disk.
    logging.disable(logging.CRITICAL)
    radio = None
    with (
        open(os.devnull, "w") as null,
        contextlib.redirect_stdout(null),
        contextlib.redirect_stderr(null),
    ):
        try:
            if spec.kind == "demo":
                from meshdeck.demo import DemoRadio

                radio = DemoRadio(spec, emit)
            else:
                from meshdeck.radio import Radio

                radio = Radio(spec, emit)
            send({"id": 0, "result": radio.snapshot()})
            while True:
                request = pipe.recv()
                if isinstance(request, socket.socket):
                    from meshdeck.native import bridge

                    # History has drained when bridge exits. Notify the parent before
                    # BLE teardown, which can stall after the link disconnects.
                    try:
                        with request:
                            bridge(radio, request)
                    finally:
                        pipe.close()
                    break
                if request["operation"] == "close":
                    break
                try:
                    result = radio.call(request["operation"], request["args"])
                    send({"id": request["id"], "result": result})
                except MeshError as exc:
                    send({"id": request["id"], "error": str(exc)})
                except (Exception, SystemExit):
                    send(
                        {
                            "id": request["id"],
                            "error": "Radio command failed. Its outcome may be unknown; "
                            "reconnect to verify.",
                        }
                    )
        except MeshError as exc:
            send({"id": 0, "error": str(exc)})
        except (EOFError, BrokenPipeError):
            pass
        except (Exception, SystemExit):
            send(
                {
                    "id": 0,
                    "error": "Could not connect. Check the device path, permissions, "
                    "power, and whether another client has the radio open.",
                }
            )
        finally:
            if radio:
                with contextlib.suppress(Exception, SystemExit):
                    radio.close()
            pipe.close()


class WorkerClient:
    native = False

    def __init__(self, spec: ConnectionSpec, on_event, *, target=worker_main):
        self.spec, self.on_event = spec, on_event
        self.lock, self.send_lock = threading.RLock(), threading.Lock()
        self.pending = {0: Future()}
        self.counter = 0
        self.closed = False
        context = mp.get_context("spawn")
        self.pipe, child = context.Pipe()
        self.process = context.Process(target=target, args=(spec, child), daemon=True)
        try:
            self.process.start()
        except (OSError, ValueError) as exc:
            self.pipe.close()
            child.close()
            raise MeshError("Could not start the radio worker process.") from exc
        child.close()
        self.reader = threading.Thread(target=self._read, name="meshdeck-radio", daemon=True)
        self.reader.start()

    def _read(self):
        try:
            while not self.closed:
                message = self.pipe.recv()
                if "event" in message:
                    self.on_event(message["event"])
                else:
                    with self.lock:
                        future = self.pending.get(message["id"])
                        if future and not future.done():
                            if "error" in message:
                                future.set_exception(MeshError(message["error"]))
                            else:
                                future.set_result(message["result"])
        except (EOFError, OSError, TypeError):
            if not self.closed:
                self.on_event({"kind": "connection", "state": "disconnected"})
        finally:
            with self.lock:
                for future in self.pending.values():
                    if not future.done():
                        future.set_exception(
                            MeshError("Radio worker stopped. Reconnect to continue.")
                        )

    def ready(self):
        # BLE discovery precedes the SDK's 60-second NodeDB handshake. Keep the
        # longer deadline confined to observer startup, never a subsequent send.
        timeout = self.spec.timeout
        if self.spec.kind == "ble" and getattr(self.spec, "observer", False):
            timeout = max(timeout, 90)
        return self._wait(0, timeout + 2)

    def _wait(self, ident, timeout):
        try:
            return self.pending[ident].result(timeout=timeout)
        except TimeoutError as exc:
            self.close(force=True)
            raise MeshError(
                "Radio operation timed out; connection closed. Outcome is unknown. "
                "Reconnect and check before retrying a write or send."
            ) from exc
        finally:
            with self.lock:
                self.pending.pop(ident, None)

    def call(self, operation: str, **args):
        with self.lock:
            if self.native:
                raise MeshError("Radio in use by Meshtastic Desktop.")
            if self.closed:
                raise MeshError("Connect to a radio first.")
            self.counter += 1
            ident = self.counter
            self.pending[ident] = Future()
        try:
            with self.send_lock:
                self.pipe.send({"id": ident, "operation": operation, "args": args})
        except (BrokenPipeError, EOFError, OSError) as exc:
            with self.lock:
                self.pending.pop(ident, None)
            raise MeshError("Radio disconnected. The command was not confirmed.") from exc
        return self._wait(ident, self.spec.timeout)

    def close(self, *, force=False):
        if self.closed:
            return
        self.closed = True
        if not force:
            with contextlib.suppress(BrokenPipeError, EOFError, OSError):
                with self.send_lock:
                    self.pipe.send({"id": -1, "operation": "close", "args": {}})
            self.process.join(timeout=1)
        if self.process.is_alive():
            self.process.terminate()
            self.process.join(timeout=1)
        if self.process.is_alive():
            self.process.kill()
            self.process.join(timeout=1)
        self.pipe.close()
        if threading.current_thread() is not self.reader:
            self.reader.join(timeout=1)


class SocketClient:
    def __init__(self, spec: ConnectionSpec, on_event):
        self.spec = spec
        self.on_event = on_event
        self.lock = threading.RLock()
        self.send_lock = threading.Lock()
        self.pending = {0: Future()}
        self.counter = 0
        self.closed = False
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            from meshdeck.daemon import default_socket_path

            target_path = self.spec.target.strip() or str(default_socket_path())
            self.sock.connect(target_path)
        except OSError as exc:
            self.sock.close()
            raise MeshError(
                f"Could not connect to MeshDeck daemon at {self.spec.target}. Is the service running?"  # noqa: E501
            ) from exc

        self.reader = threading.Thread(target=self._read, name="meshdeck-socket", daemon=True)
        self.reader.start()

    def _read(self):
        buffer = b""
        try:
            while not self.closed:
                chunk = self.sock.recv(4096)
                if not chunk:
                    raise EOFError
                buffer += chunk
                while b"\n" in buffer:
                    line_bytes, buffer = buffer.split(b"\n", 1)
                    if not line_bytes.strip():
                        continue
                    line = line_bytes.decode("utf-8", errors="replace")
                    message = json.loads(line)
                    if "event" in message:
                        self.on_event(message["event"])
                        if message["event"].get("kind") == "snapshot":
                            with self.lock:
                                future = self.pending.get(0)
                                if future and not future.done():
                                    future.set_result(message["event"])
                    else:
                        ident = message.get("id")
                        with self.lock:
                            future = self.pending.get(ident)
                            if future and not future.done():
                                if "error" in message:
                                    future.set_exception(MeshError(message["error"]))
                                else:
                                    future.set_result(message.get("result"))
        except (EOFError, OSError, ValueError):
            if not self.closed:
                self.close()
                self.on_event({"kind": "connection", "state": "disconnected"})
        finally:
            with self.lock:
                for future in self.pending.values():
                    if not future.done():
                        future.set_exception(MeshError("Daemon disconnected."))

    def ready(self):
        return self._wait(0, self.spec.timeout + 2)

    def _wait(self, ident, timeout):
        try:
            return self.pending[ident].result(timeout=timeout)
        except TimeoutError as exc:
            self.close(force=True)
            raise MeshError("Daemon operation timed out.") from exc
        finally:
            with self.lock:
                self.pending.pop(ident, None)

    def call(self, operation: str, **args):
        with self.lock:
            if self.closed:
                raise MeshError("Connect to the radio/daemon first.")
            self.counter += 1
            ident = self.counter
            self.pending[ident] = Future()
        try:
            data = (
                json.dumps({"id": ident, "operation": operation, "args": args}, ensure_ascii=False)
                + "\n"
            ).encode("utf-8")
            with self.send_lock:
                self.sock.sendall(data)
        except OSError as exc:
            with self.lock:
                self.pending.pop(ident, None)
            raise MeshError("Daemon connection lost.") from exc
        return self._wait(
            ident,
            max(40, self.spec.timeout) if operation == "shell_test_script" else self.spec.timeout,
        )

    def close(self, *, force=False):
        if self.closed:
            return
        self.closed = True
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.sock.close()


class Session:
    def __init__(self, spec: ConnectionSpec, store, on_event=None, *, mirror_events=True):
        # A local terminal sharing the daemon's DB must not replay its writes.
        self.mirror_events = mirror_events
        self.spec, self.store, self.on_event_cb = spec, store, on_event
        self.scope = None
        self.snapshot = {}
        self.events = deque(maxlen=2000)
        self.early = []
        self.event_lock = threading.RLock()
        self.connected = False
        self.client = None
        self.stopped = threading.Event()
        self.trace_lock = threading.Lock()

    def start(self):
        if self.stopped.is_set():
            raise MeshError("Connection was cancelled.")
        if self.spec.kind in {"socket", "daemon"}:
            self.client = SocketClient(self.spec, self._event)
        else:
            self.client = WorkerClient(self.spec, self._event)
        try:
            if self.stopped.is_set():
                raise MeshError("Connection was cancelled.")
            self.snapshot = self.client.ready()
            self.snapshot.setdefault("snapshot_at", time.time())
            if self.stopped.is_set():
                raise MeshError("Connection was cancelled.")
            with self.event_lock:
                self.scope = self.snapshot["scope"]
                self.connected = self.snapshot["connected"]
                if self.mirror_events:
                    for event in self.early:
                        self.store.record(self.scope, event)
                self.early.clear()
        except BaseException:
            self.close()
            raise
        return self.snapshot

    def _event(self, event):
        from meshdeck.shell_transport import reserved

        if event.get("kind") == "native_history":
            # Local worker only. Never enqueue for callbacks, shell, AI, or web clients.
            if (
                self.scope
                and self.mirror_events
                and isinstance(self.client, WorkerClient)
                and self.client.native
                and not self.client.closed
            ):
                record = event.get("record")
                if (
                    isinstance(record, dict)
                    and record.get("kind") in {"message", "telemetry", "ack"}
                    and not reserved(record)
                ):
                    try:
                        self.store.record(self.scope, record)
                    except (sqlite3.Error, ValueError, KeyError, TypeError) as exc:
                        logging.getLogger(__name__).warning(
                            "Desktop history write failed (%s)", type(exc).__name__
                        )
            return

        # Refresh received signal metadata before a reserved request reads its snapshot.
        # Authentication still uses only the original firmware packet evidence.
        if event.get("direction") == "in":
            with self.event_lock:
                for node in self.snapshot.get("nodes", []):
                    if node.get("id") == event.get("sender"):
                        stamp = event.get("rx_time") or event.get("time")
                        if type(stamp) in (int, float) and stamp > 0:
                            node["last_heard"] = stamp
                        for field in ("snr", "rssi"):
                            value = event.get(field)
                            if type(value) in (int, float):
                                node[field] = value
                        break
        if reserved(event):
            # Reserved input never enters persistent chat history or other consumers.
            if self.on_event_cb:
                with contextlib.suppress(OSError, ValueError, RuntimeError, TypeError, KeyError):
                    self.on_event_cb(event)
            return
        event = dict(event)
        if event.get("kind") in {
            "trace_submission",
            "trace_request",
            "traceroute",
            "ack",
            "packet",
            "message",
            "telemetry",
            "position",
            "user",
            "neighborinfo",
            "mqtt_envelope",
        }:
            event.setdefault("event_id", uuid.uuid4().hex)
            event.setdefault("observed_at", time.time())
            event.setdefault("ingested_at", time.time())
        with self.event_lock:
            if event["kind"] == "snapshot":
                self.snapshot = {k: v for k, v in event.items() if k != "kind"}
                self.connected = bool(event.get("connected"))
            if event["kind"] == "connection":
                self.connected = event["state"] == "connected"
            if self.mirror_events:
                if self.scope:
                    self.store.record(self.scope, event)
                else:
                    self.early.append(event)
            self.events.append(event)
            if self.on_event_cb:
                try:
                    self.on_event_cb(event)
                except (OSError, ValueError, RuntimeError, TypeError, KeyError):
                    pass

    def call(self, operation, **args):
        if operation == "traceroute":
            args["trace_timeout"] = timeout_value(args.get("trace_timeout", DEFAULT_TIMEOUT))
            args["label"] = session_label(args.get("label", ""))
            if self.spec.kind in {"socket", "daemon"}:
                if not self.snapshot.get("diagnostics_version"):
                    raise MeshError(
                        "Daemon diagnostics upgrade required before tracing from this UI."
                    )
            else:
                from meshdeck.model import node_id

                if not self.connected:
                    raise MeshError("Connect to a radio first.")
                args["to"] = node_id(args["to"], broadcast=False)
                with self.trace_lock:
                    self.store.reserve_trace(self.scope)
                    args["diagnostic_id"] = uuid.uuid4().hex
                    args["requested_at"] = time.time()
                    self._event(
                        {
                            "kind": "trace_submission",
                            "diagnostic_id": args["diagnostic_id"],
                            "sender": self.snapshot["local_id"],
                            "target": args["to"],
                            "time": args["requested_at"],
                            "timeout": args["trace_timeout"],
                            "label": args["label"],
                        }
                    )
        if not self.client or (
            not self.connected
            and not (
                self.spec.kind in {"socket", "daemon"}
                and operation
                in {"shell_status", "shell_test_script", "sweep", "observatory_snapshot"}
            )
        ):
            raise MeshError("Connect to a radio first.")
        try:
            result = self.client.call(operation, **args)
        except MeshError:
            if self.client.closed:
                self.connected = False
            raise
        if operation == "snapshot":
            self.snapshot = dict(result, snapshot_at=time.time())
        return result

    def drain(self):
        with self.event_lock:
            result = list(self.events)
            self.events.clear()
            return result

    def await_response(self, result: dict, seconds: float):
        if result.get("response_kind") == "traceroute":
            seconds = timeout_value(seconds)
            deadline = time.monotonic() + seconds
            while time.monotonic() < deadline:
                for row in self.store.diagnostic_history(self.scope):
                    if (
                        row["packet_id"] == result["packet_id"]
                        and row["destination"] == result["to"]
                        and (
                            not result.get("diagnostic_id")
                            or row["ident"] == result["diagnostic_id"]
                        )
                    ):
                        if row["state"] in {"responded", "late-response"}:
                            return next(
                                e
                                for e in row["events"]
                                if e["kind"] == "traceroute" and e["sender"] == result["to"]
                            )
                        if row["state"] == "failed":
                            raise MeshError(
                                "Radio rejected the request; inspect diagnostics evidence."
                            )
                        break  # Never fall back to an older request with a reused packet ID.
                if not self.connected:
                    raise MeshError("Disconnected; traceroute outcome is unconfirmed.")
                time.sleep(0.05)
            raise MeshError("No traceroute response before the deadline. Outcome is unconfirmed.")
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if not self.connected:
                raise MeshError("Radio disconnected while waiting for a response.")
            for event in self.drain():
                if (
                    event.get("request_id") == result["packet_id"]
                    and event["kind"] == result["response_kind"]
                ):
                    return event
                if (
                    event.get("request_id") == result["packet_id"]
                    and event["kind"] == "ack"
                    and event.get("error", "NONE") != "NONE"
                ):
                    raise MeshError("Radio rejected the request: " + event["error"])
            time.sleep(0.05)
        raise MeshError("No response before the deadline. Request outcome is unconfirmed.")

    def close(self):
        self.stopped.set()
        if self.client:
            self.client.close()
        self.connected = False

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, *args):
        self.close()
