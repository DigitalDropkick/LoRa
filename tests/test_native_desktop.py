import hashlib
import socket
import threading
from types import SimpleNamespace as Obj

import pytest
from meshtastic.protobuf import mesh_pb2 as pb

from meshdeck import desktop, native
from meshdeck.connection import WorkerClient
from meshdeck.model import MeshError


def mock_radio(solar):
    connected = threading.Event()
    connected.set()
    sent = []
    iface = Obj(
        isConnected=connected,
        myInfo=Obj(my_node_num=1),
        localNode=Obj(nodeNum=1, localConfig=Obj(security=Obj(public_key=b"a" * 32))),
        _sendToRadioImpl=sent.append,
    )
    return Obj(
        iface=iface, connected=True, spec=Obj(observer=solar, kind="ble" if solar else "serial")
    ), sent


def frame(msg):
    data = msg.SerializeToString()
    return b"\x94\xc3" + len(data).to_bytes(2, "big") + data


@pytest.mark.parametrize("solar", [False, True])
def test_exclusive_verified_transport(solar, monkeypatch):
    radio, sent = mock_radio(solar)
    pin = hashlib.sha256(b"a" * 32).hexdigest()
    ids = {"solar" if solar else "rook": "!00000001"}
    pins = {"solar" if solar else "local": pin}
    monkeypatch.setattr("meshdeck.live_ui.station_ids", lambda: ids)
    monkeypatch.setattr("meshdeck.operator_radio.policy", lambda: pins)
    a, b = socket.socketpair()
    with a, b:
        b.settimeout(2)
        t = threading.Thread(target=native.bridge, args=(radio, a))
        t.start()
        assert b.recv(1) == b"Y"
        data = pb.FromRadio(config_complete_id=69420)
        radio.iface._handleFromRadio(data.SerializeToString())
        assert b.recv(512) == frame(data)
        msg = pb.ToRadio(want_config_id=69420)
        b.sendall(b"\x94" * 4 + frame(msg) + frame(pb.ToRadio(disconnect=True)))
        t.join(2)
        assert not t.is_alive()
        assert sent == [msg]
        radio.iface.localNode.localConfig.security.public_key = b"b" * 32
        assert not native.verified(radio, pins, ids)


def test_private_display_separate_channels(tmp_path, monkeypatch):
    with socket.socket(socket.AF_UNIX) as broker, socket.socket(socket.AF_UNIX) as gui:
        for server, attr in [(broker, "BROKER"), (gui, "DISPLAY")]:
            path = str(tmp_path / attr)
            monkeypatch.setattr(desktop, attr, path)
            server.bind(path)
            server.listen()
        with (
            desktop.private_display("solar") as display,
            broker.accept()[0] as radio,
            gui.accept()[0] as screen,
        ):
            assert radio.recv(1) == b"S"
            data, fds, *_ = socket.recv_fds(screen, 1, 1)
            assert data == b"D"
            with socket.socket(fileno=fds[0]) as private:
                private.sendall(b"G")
                assert radio.recv(1) == b"G"
                screen.sendall(b"RFB")
                assert display.recv(3) == b"RFB"
            assert radio.recv(1) == b""


def test_block_rpc_during_lease():
    client = Obj(lock=threading.Lock(), native=True)
    with pytest.raises(MeshError, match="Desktop"):
        WorkerClient.call(client, "send")


def fake_worker(spec, pipe):
    with pipe:
        pipe.send({"id": 0, "result": {}})
        with pipe.recv() as channel:
            channel.sendall(b"Y")
            channel.recv(1)


def test_selected_worker_eof_returns_control(monkeypatch):
    from meshdeck.model import ConnectionSpec

    released = threading.Event()
    client = WorkerClient(ConnectionSpec("demo"), lambda event: released.set(), target=fake_worker)
    a, b = socket.socketpair()
    try:
        client.ready()
        session = Obj(
            client=client,
            connected=True,
            scope="radio:!00000001",
            snapshot={"local_id": "!00000001"},
        )
        other = Obj(client=Obj(native=False))
        daemon = Obj(
            fleet=Obj(
                lock=threading.Lock(),
                solar=Obj(session_provider=lambda: other),
                ids={"rook": "!00000001"},
            ),
            sweeps=Obj(session_provider=lambda: session),
            store=Obj(station_heartbeat=lambda *args: None),
        )
        monkeypatch.setattr("meshdeck.sweeps.load_sweep", lambda *_: {"state": "running"})
        native.handoff(daemon, a, "rook")
        assert not client.native
        monkeypatch.setattr("meshdeck.sweeps.load_sweep", lambda *_: {"state": "idle"})
        native.handoff(daemon, a, "rook")
        a.close()
        b.settimeout(3)
        assert b.recv(1) == b"Y"
        assert client.native and not other.client.native
        b.close()
        assert released.wait(3)
    finally:
        a.close()
        b.close()
        client.close()


def native_packet(sender, target, ident, port, body, **kwargs):
    return pb.MeshPacket(
        **{"from": sender},
        to=target,
        id=ident,
        channel=0,
        rx_snr=4.5,
        decoded=pb.Data(portnum=port, payload=body, **kwargs),
    )


@pytest.mark.parametrize("solar", [False, True])
def test_native_history_end_to_end(tmp_path, solar, monkeypatch):
    from meshtastic.protobuf import portnums_pb2 as ports
    from meshtastic.protobuf import telemetry_pb2

    from meshdeck.connection import Session
    from meshdeck.fleet import SolarSession
    from meshdeck.storage import Store

    radio, sent = mock_radio(solar)
    pin = hashlib.sha256(b"a" * 32).hexdigest()
    monkeypatch.setattr(
        "meshdeck.live_ui.station_ids", lambda: {"solar" if solar else "rook": "!00000001"}
    )
    monkeypatch.setattr(
        "meshdeck.operator_radio.policy", lambda: {"solar" if solar else "local": pin}
    )
    calls = []
    store = Store(tmp_path)
    session = (SolarSession if solar else Session)(radio.spec, store, on_event=calls.append)
    session.scope = "radio:!00000001"
    session.client = object.__new__(WorkerClient)
    session.client.native = True
    session.client.closed = False
    radio.emit = session._event
    a, b = socket.socketpair()
    try:
        with a, b:
            b.settimeout(3)
            t = threading.Thread(target=native.bridge, args=(radio, a))
            t.start()
            assert b.recv(1) == b"Y"

            def inbound(packet):
                data = pb.FromRadio(packet=packet)
                radio.iface._handleFromRadio(data.SerializeToString())
                assert b.recv(1024) == frame(data)

            for _ in range(2):
                inbound(native_packet(2, 1, 33, ports.TEXT_MESSAGE_APP, b"test", reply_id=9))
                telemetry = telemetry_pb2.Telemetry(time=123)
                telemetry.device_metrics.battery_level = 75
                inbound(
                    native_packet(
                        2, 0xFFFFFFFF, 34, ports.TELEMETRY_APP, telemetry.SerializeToString()
                    )
                )
            inbound(native_packet(2, 0xFFFFFFFF, 35, ports.TEXT_MESSAGE_APP, b"channel"))
            inbound(native_packet(2, 1, 36, ports.TEXT_MESSAGE_APP, b" !sh secret"))
            inbound(native_packet(2, 3, 37, ports.TEXT_MESSAGE_APP, b"unrelated"))
            inbound(native_packet(2, 1, 38, ports.ADMIN_APP, b"secret"))
            inbound(native_packet(2, 1, 39, ports.TELEMETRY_APP, b"\xff"))
            inbound(pb.MeshPacket(encrypted=b"opaque"))
            outbound = pb.ToRadio(packet=native_packet(0, 2, 41, ports.TEXT_MESSAGE_APP, b"reply"))
            outbound.packet.want_ack = True
            b.sendall(frame(outbound))
            inbound(native_packet(1, 2, 41, ports.TEXT_MESSAGE_APP, b"echo"))
            inbound(
                native_packet(
                    2,
                    1,
                    42,
                    ports.ROUTING_APP,
                    pb.Routing(error_reason=0).SerializeToString(),
                    request_id=41,
                )
            )
            b.sendall(frame(pb.ToRadio(disconnect=True)))
            t.join(3)
            assert not t.is_alive()
        assert sent == [outbound]
        assert not calls and not session.events
        messages = store.history(session.scope)
        assert {m["text"] for m in messages} == {"test", "channel", "reply"}
        assert len(messages) == 3
        assert next(m for m in messages if m["text"] == "test")["reply_id"] == 9
        assert store.history(session.scope, channel=0)[0]["text"] == "channel"
        assert store.message_status(session.scope, 41) == "acknowledged"
        assert not store.history("radio:!00000002")
        rows = store.observation_history(session.scope)
        assert len(rows) == 4
        assert all("text" not in row["evidence"] for row in rows)
        metric = next(row for row in rows if row["kind"] == "telemetry")
        assert metric["measurements"]["deviceMetrics"]["batteryLevel"] == 75
        assert metric["measurement_time"] == 123
        assert metric["evidence"]["snr"] == 4.5
    finally:
        store.close()


def test_native_history_zero_ids_and_failed_storage(tmp_path, caplog):
    import sqlite3

    from meshdeck.connection import Session
    from meshdeck.native_history import normalize
    from meshdeck.storage import Store

    store = Store(tmp_path)
    try:
        session = Session(None, store)
        session.scope = "radio:!00000001"
        session.client = object.__new__(WorkerClient)
        session.client.closed = False
        msg = native_packet(0, 2, 0, 1, b"synthetic text")
        record = normalize(msg, 1, True)
        event = {"kind": "native_history", "record": record}
        session._event(event)
        assert not store.history(session.scope)
        session.client.native = True
        session._event(event)
        session._event(dict(event, record=normalize(msg, 1, True)))
        rows = store.history(session.scope)
        assert len(rows) == 2 and all(
            m["status"] == "unconfirmed" and m["packet_id"] < 0 for m in rows
        )

        def unavailable(*args):
            raise sqlite3.OperationalError("synthetic text")

        store.record = unavailable
        session._event(event)
        assert "OperationalError" in caplog.text and "synthetic text" not in caplog.text
        assert not session.events
    finally:
        store.close()


@pytest.mark.parametrize("lost", [False, True])
def test_native_eof_precedes_driver_teardown(monkeypatch, lost):
    import logging

    from meshdeck.connection import worker_main

    results = []
    peer, request = socket.socketpair()
    with peer, request:
        pipe = Obj(recv=lambda: request, send=lambda msg: None, close=lambda: results.append("eof"))
        radio = Obj(snapshot=lambda: {}, close=lambda: results.append("driver cleanup"))

        def handoff(device, link):
            results.append("history drained")
            if lost:
                raise EOFError

        monkeypatch.setattr("meshdeck.radio.Radio", lambda spec, emit: radio)
        monkeypatch.setattr(native, "bridge", handoff)
        monkeypatch.setattr(logging, "disable", lambda level: None)
        worker_main(Obj(kind="ble"), pipe)
        assert results[:3] == ["history drained", "eof", "driver cleanup"]
