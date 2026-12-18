"""Exclusive local Desktop lease. No radio bytes enter web handlers or JSON RPC."""

import hashlib
import os
import socket
import struct
import threading
import time
from pathlib import Path

from meshdeck.model import MeshError, node_id

BROKER = "/run/meshdeck-native/broker"
DISPLAY = "/run/meshdeck-native-display.sock"
NAMES = {b"R": "rook", b"S": "solar"}


def verified(radio, pins, ids):
    iface = radio.iface
    solar = getattr(radio.spec, "observer", False)
    key = iface.localNode.localConfig.security.public_key
    return (
        radio.connected
        and iface.isConnected.is_set()
        and radio.spec.kind == ("ble" if solar else "serial")
        and iface.myInfo.my_node_num == iface.localNode.nodeNum
        and node_id(iface.myInfo.my_node_num, broadcast=False) == ids["solar" if solar else "rook"]
        and len(key) == 32
        and any(key)
        and hashlib.sha256(key).hexdigest() == pins["solar" if solar else "local"]
    )


def bridge(radio, link):
    """Runs in the selected SDK child only. Always retire that child after use."""
    from meshdeck.live_ui import station_ids
    from meshdeck.native_history import NativeHistory
    from meshdeck.operator_radio import policy

    pins, ids = policy(), station_ids()
    if not verified(radio, pins, ids):
        return
    history = NativeHistory(radio)
    try:
        _relay(radio, link, pins, ids, history)
    finally:
        history.close()


def _relay(radio, link, pins, ids, history):
    from meshtastic.protobuf import mesh_pb2

    iface = radio.iface
    send = iface._sendToRadioImpl
    link.settimeout(4)

    def forward(data):
        try:
            if not 0 < len(data) <= 512:
                raise ValueError
            history.capture(data)
            link.sendall(b"\x94\xc3" + len(data).to_bytes(2, "big") + bytes(data))
        except (OSError, ValueError):
            link.close()

    # Keep the verified physical connection. No SDK packet interpretation,
    # automated replies or background sends during the exclusive session.
    iface._sendToRadioImpl = lambda *a, **kw: None
    iface._handleFromRadio = forward
    link.sendall(b"Y")
    end = time.monotonic() + 1800
    with link.makefile("rb", buffering=0) as stream:
        import select

        def read_exact(n):
            data = bytearray()
            while len(data) < n:
                part = stream.read(n - len(data))
                if not part:
                    raise EOFError
                data.extend(part)
            return bytes(data)

        while time.monotonic() < end and verified(radio, pins, ids):
            if not select.select([link], [], [], 1)[0]:
                continue
            header = read_exact(2)
            # Meshtastic Desktop prefixes its first request with four wake bytes.
            if header == b"\x94\x94" and read_exact(2) == header:
                header = read_exact(2)
            if header != b"\x94\xc3":
                return
            length = int.from_bytes(read_exact(2), "big")
            if not 0 < length <= 512:
                return
            frame = mesh_pb2.ToRadio.FromString(read_exact(length))
            if frame.disconnect or not verified(radio, pins, ids):
                return
            send(frame)
            history.capture(frame, outgoing=True)


def handoff(daemon, link, name):
    from meshdeck.fleet import matches
    from meshdeck.sweeps import load_sweep

    with daemon.fleet.lock:
        for owner in (daemon.sweeps, daemon.fleet.solar):
            if owner and getattr(
                getattr(owner.session_provider(), "client", None), "native", False
            ):
                return
        controller = daemon.sweeps if name == "rook" else daemon.fleet.solar
        session = controller.session_provider() if controller else None
        if not matches(session, daemon.fleet.ids.get(name)):
            return
        if load_sweep(daemon.store, session.scope)["state"] == "running":
            return
        client = session.client
        with client.lock:
            if client.closed or client.pending or client.native:
                return
            client.native = True
            try:
                with client.send_lock:
                    link.setblocking(True)
                    client.pipe.send(link)
            except Exception:
                client.native = False
                raise

        # Reap even a stalled driver. EOF should normally trigger the worker
        # watchdog immediately when the desktop closes.
        def reap():
            if not client.closed and client.native:
                session.connected = False
                client.close(force=True)

        timer = threading.Timer(1815, reap)
        timer.daemon = True
        timer.start()
        daemon.store.station_heartbeat(session.snapshot, session.connected, time.time())


def serve(daemon):
    with socket.socket(socket.AF_UNIX) as server:
        Path(BROKER).unlink(missing_ok=True)
        server.bind(BROKER)
        os.chmod(BROKER, 0o600)
        server.listen(1)
        while daemon.running.is_set():
            conn, _ = server.accept()
            with conn:
                try:
                    pid, uid, _ = struct.unpack(
                        "3i", conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
                    )
                    if (
                        uid != os.getuid()
                        or Path(f"/proc/{pid}/cgroup").read_text().strip()
                        != "0::/system.slice/meshdeck-web.service"
                    ):
                        continue
                    conn.settimeout(3)
                    name = NAMES.get(conn.recv(1))
                    conn.settimeout(180)
                    if name and conn.recv(1) == b"G":
                        handoff(daemon, conn, name)
                except (MeshError, OSError, ValueError, RuntimeError, KeyError, AttributeError):
                    continue


def start(daemon):
    if os.environ.get("MESHDECK_NATIVE") == "1":
        threading.Thread(target=serve, args=(daemon,), daemon=True, name="native-broker").start()
