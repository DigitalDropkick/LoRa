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
