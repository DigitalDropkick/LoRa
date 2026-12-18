"""Exercise real sessions, sweep controllers and SQLite with synthetic SDK workers."""

import hashlib
import threading
import time
from types import SimpleNamespace as NS

import pytest

import meshdeck.connection as connection
import meshdeck.fleet as fleet
from meshdeck.model import ConnectionSpec, MeshError
from meshdeck.storage import Store
from meshdeck.sweeps import SweepController

ROOK, SOLAR, NODE, OTHER = ("!00000001", "!00000002", "!00000003", "!00000004")


def test_solar_pin():
    key = bytes(range(32))
    spec = fleet.SolarSpec(
        "serial", "test", expected=SOLAR, fingerprint=hashlib.sha256(key).hexdigest()
    )
    iface = NS(
        isConnected=NS(is_set=lambda: True),
        myInfo=NS(my_node_num=2),
        localNode=NS(nodeNum=2, localConfig=NS(security=NS(public_key=key))),
    )
    spec.verify(iface)
    iface.localNode.localConfig.security.public_key = key[::-1]
    with pytest.raises(MeshError):
        spec.verify(iface)
    iface.localNode.localConfig.security.public_key = key
    iface.myInfo.my_node_num = 1
    with pytest.raises(MeshError):
        spec.verify(iface)


@pytest.fixture
def station(tmp_path, monkeypatch):
    store = Store(tmp_path)
    calls = []
    connected = threading.Event()
    config = dict(station=dict(local_node_id=ROOK), radio_chat=dict(solar=SOLAR))
    monkeypatch.setattr(fleet, "load_station_config", lambda: config)
    monkeypatch.setattr(fleet, "policy", lambda: dict(solar="a" * 64))
    monkeypatch.setattr(SweepController, "start_thread", lambda self: connected.set())

    class Worker:
        closed = False

        def __init__(self, spec, emit):
            self.local = SOLAR if spec.target == "secondary" else ROOK
            self.emit = emit

        def ready(self):
            return dict(
                local_id=self.local,
                scope="radio:" + self.local,
                connected=True,
                nodes=[
                    dict(id=self.local, local=True),
                    dict(id=NODE, name="Beacon"),
                    dict(id=OTHER, ignored=True),
                ],
            )

        def call(self, op, **args):
            assert op == "traceroute"
            calls.append((self.local, args["to"], args["hops"]))
            self.emit(
                dict(
                    kind="trace_request",
                    sender=self.local,
                    target=args["to"],
                    time=args["requested_at"],
                    diagnostic_id=args["diagnostic_id"],
                    packet_id=11,
                    timeout=120,
                    label=args["label"],
                )
            )
            self.emit(
                dict(
                    kind="traceroute",
                    sender=args["to"],
                    target=self.local,
                    observed_at=args["requested_at"] + 0.25,
                    transport=1,
                    request_id=11,
                    data=dict(snrTowards=[12], snrBack=[8]),
                )
            )
            return dict(diagnostic_id=args["diagnostic_id"])

        def close(self):
            self.closed = True

    monkeypatch.setattr(connection, "WorkerClient", Worker)
    spec = ConnectionSpec("serial", "primary")
    session = connection.Session(spec, store)
    session.start()
    d = NS(store=store, session=session, spec=spec, sweeps=SweepController(store, lambda: session))
    f = fleet.Fleet(d)
    yield f, config, connected, calls
    f.close()
    d.sweeps.close()
    session.close()
    store.db.close()


def enable(station):
    f, cfg, connected, calls = station
    cfg["solar_collector"] = dict(enabled=True, kind="tcp", target="secondary")
    f.start()
    assert connected.wait(2)
    return f, f.daemon.session, f.solar.session_provider(), calls


def test_offline_independent(station):
    f, cfg, _, calls = station
    f.start()
    status = f.command("start", "both")
    assert status["solar"]["unavailable"] == "unconfigured"
    assert status["rook"]["state"] == "running"
    assert not calls
    f.daemon.session.snapshot["local_id"] = OTHER
    assert "unavailable" in f.command("resume", "rook")["rook"]


def test_reject_same_endpoint(station):
    f, cfg, _, _ = station
    cfg["solar_collector"] = dict(enabled=True, kind="serial", target="primary")
    f.start()
    assert f.thread is None and f.state == "configuration unavailable"


def test_independent_scans_shared_history(station):
    f, rook, solar, calls = enable(station)
    for s in (rook, solar):
        s._event(dict(kind="packet", sender=NODE, transport=1, hop_start=3, hop_limit=2))
    assert f.command("preview", "both", 7)["solar"]["total"] == 1
    assert not calls
    f.command("start", "rook", 4)
    assert f.command("status", "solar")["solar"]["state"] == "idle"
    f.command("start", "solar", 7)
    f.command("pause", "rook")
    f.solar.step()
    f.command("resume", "rook")
    f.daemon.sweeps.step()
    assert calls == [(SOLAR, NODE, 7)]
    f.daemon.sweeps.clock = lambda: time.time() + 61
    f.daemon.sweeps.step()
    assert calls == [(SOLAR, NODE, 7), (ROOK, NODE, 4)]
    traces = f.command("traces")["stations"]
    for name, s in (("rook", rook), ("solar", solar)):
        trace = traces[name]["rows"][0]
        assert trace["state"] == "responded" and trace["elapsed"] == 0.25
        assert trace["forward"]["nodes"] == [s.snapshot["local_id"], NODE]
        assert trace["back"]["snr_db"] == [2.0]
    assert f.command("jobs")["stations"]["solar"]["rows"][0]["hops"] == 7
    assert f.command("cancel", "solar")["solar"]["state"] == "cancelled"
    assert f.command("status", "rook")["rook"]["state"] == "running"


def test_passive_comparison_and_privacy(station):
    f, rook, solar, calls = enable(station)
    for s in (rook, solar):
        s._event(
            dict(
                kind="telemetry",
                sender=NODE,
                transport=1,
                hop_start=3,
                hop_limit=3,
                data=dict(deviceMetrics=dict(batteryLevel=90)),
                snr=3,
                rssi=-81,
            )
        )
    solar._event(dict(kind="message", sender=OTHER, transport=1, text="private content"))
    rook._event(dict(kind="packet", sender=OTHER, transport=1, via_mqtt=True))
    rook._event(dict(kind="packet", sender=OTHER, transport=1, observed_at=time.time() - 90000))
    summary = f.command("coverage")
    assert summary["counts"] == dict(both=1, rook_only=0, solar_only=1, unique=2)
    assert summary["stations"]["solar"]["rows"][0]["advertised_name"] == "Beacon"
    assert f.command("coverage", hours=48)["counts"]["both"] == 2
    obs = f.command("observations", node=NODE)["stations"]["solar"]["rows"][0]
    assert obs["direct_rf"] and obs["deviceMetrics"]["batteryLevel"] == 90
    assert not f.store.db.execute("SELECT * FROM messages").fetchall()
    assert "private content" not in str(f.command("observations"))
    assert not calls
    for _ in range(102):
        solar._event(dict(kind="packet", sender=NODE, transport=1))
    first = f.command("observations", "solar", node=NODE)
    assert first["stations"]["solar"]["more"]
    page = f.command("observations", "solar", node=NODE, page=1, end=first["until"])
    assert len(page["stations"]["solar"]["rows"]) == 3
    assert f.command("coverage")["stations"]["solar"]["rows"][0]["packets"] == 103


def test_observer_ble_handshake_deadline_only():
    for spec, expected in [
        (fleet.SolarSpec("ble", "paired"), 92),
        (fleet.SolarSpec("ble", "paired", timeout=40), 92),
        (fleet.SolarSpec("ble", "paired", timeout=110), 112),
        (fleet.SolarSpec("serial", "usb"), 22),
        (ConnectionSpec("ble", "other"), 22),
    ]:
        client = object.__new__(connection.WorkerClient)
        client.spec = spec
        client._wait = lambda ident, timeout: (ident, timeout)
        client.closed = False
        client.lock = client.send_lock = threading.RLock()
        client.pipe = NS(send=lambda request: None)
        client.pending = {}
        client.counter = 0
        assert client.ready() == (0, expected)
        assert client.call("snapshot") == (1, spec.timeout)


def test_close_cancels_pending_handshake(station, monkeypatch):
    f, cfg, _, _ = station
    waiting = threading.Event()

    def blocked(session):
        waiting.set()
        assert session.stopped.wait(5)

    monkeypatch.setattr(fleet.SolarSession, "start", blocked)
    cfg["solar_collector"] = dict(enabled=True, kind="ble", target="paired")
    f.start()
    assert waiting.wait(2)
    f.close()
    assert not f.thread.is_alive() and f.starting is None and f.solar is None
