import fcntl
import json
import sqlite3
from pathlib import Path

import pytest

from meshdeck import solar_watch as watch

NODE = "!00000002"
CONFIG = {
    "station": {"local_node_id": "!00000001"},
    "radio_chat": {"solar": NODE},
    "solar_collector": {"enabled": True, "kind": "ble", "target": "AA:BB:00:00:00:02"},
}
DEVICE = "/org/bluez/hci0/dev_AA_BB_00_00_00_02"


@pytest.fixture
def rig(tmp_path, monkeypatch):
    monkeypatch.setattr(watch, "STATE", tmp_path / "status.json")
    monkeypatch.setattr(watch, "ROOT", tmp_path)
    monkeypatch.setattr(watch, "load_station_config", lambda: CONFIG)
    monkeypatch.setattr(watch, "service", lambda: "1234")
    clock = [100000]
    monkeypatch.setattr(watch.time, "time", lambda: clock[0])
    commands = []

    def run(*args, **kw):
        if args[:3] == ("busctl", "--system", "get-property"):
            assert args[4] == DEVICE
            return "b true"
        if args == (watch.OPS, "status"):
            return json.dumps(dict(radio_chat=dict(busy=False, queued=0), responder_queue=0))
        commands.append(args)
        return ""

    monkeypatch.setattr(watch, "run", run)
    db = sqlite3.connect(":memory:")
    db.executescript("""
      CREATE TABLE network_observations(scope,node,kind,ingested,measurements);
      CREATE TABLE diagnostic_sweeps(state);
      CREATE TABLE outbound_queue(state);
      CREATE TABLE diagnostic_requests(deadline);
    """)

    def add(t, scope="radio:" + NODE, metrics=True):
        m = {"deviceMetrics": {"uptimeSeconds": t}} if metrics else {}
        db.execute(
            "insert into network_observations values(?,?,'telemetry',?,?)",
            (scope, NODE, t, json.dumps(m)),
        )

    add(99000)
    yield db, clock, commands, add
    db.close()


def test_frozen_heartbeat_reconnect_and_new_sample(rig):
    db, clock, calls, add = rig
    add(clock[0], "radio:!00000001")
    add(clock[0], metrics=False)
    s = {}
    watch.tick(db, s)
    assert s["result"] == "confirming"
    clock[0] += 60
    watch.tick(db, s)
    assert calls == [
        ("busctl", "--system", "call", "org.bluez", DEVICE, "org.bluez.Device1", "Disconnect")
    ]
    clock[0] += 120
    add(clock[0] - 1)
    watch.tick(db, s)
    assert s["result"] == "healthy" and "attempts" not in s and len(calls) == 1


def test_bounded_restart_and_cooldown(rig):
    db, clock, calls, add = rig
    s = {}
    for _ in range(24):
        watch.tick(db, s)
        clock[0] += 60
        s = json.loads(watch.STATE.read_text())
    assert [cmd[-1] for cmd in calls] == ["Disconnect", "--apply", "Disconnect"]
    assert calls[1] == (watch.OPS, "restart", "--apply")
    assert s["result"] == "manual check required"
    add(clock[0] - 1)
    watch.tick(db, s)
    for _ in range(15):
        clock[0] += 60
        watch.tick(db, s)
    assert s["result"] == "restart limited"
    assert len(calls) == 4


def test_disconnected_waits_for_existing_collector(rig, monkeypatch):
    db, clock, calls, add = rig
    monkeypatch.setattr(watch, "connected", lambda _: False)
    s = {}
    for _ in range(5):
        watch.tick(db, s)
        clock[0] += 60
    assert not calls
    watch.tick(db, s)
    assert calls == [(watch.OPS, "restart", "--apply")]


@pytest.mark.parametrize(
    "statement",
    [
        "INSERT INTO diagnostic_sweeps VALUES ('running')",
        "INSERT INTO diagnostic_requests VALUES (4102444800)",
        "INSERT INTO outbound_queue VALUES ('queued')",
    ],
)
def test_active_work_holds(rig, statement):
    db, clock, calls, _ = rig
    db.execute(statement)
    with pytest.raises(watch.Hold, match="pending"):
        watch.tick(db, {"since": 99000})
    assert not calls


def test_lease_and_race(rig, monkeypatch):
    db, clock, calls, _ = rig
    with monkeypatch.context() as m:
        m.setattr(Path, "read_text", lambda p: "0 0 0 0 0001 03 1 /run/meshdeck-native/broker")
        with pytest.raises(watch.Hold, match="Desktop"):
            watch.tick(db, {"since": 99000})
    samples = iter([99000, 99999])
    monkeypatch.setattr(watch, "sample", lambda *_: next(samples))
    with pytest.raises(watch.Hold, match="changed"):
        watch.tick(db, {"since": 99000})
    assert not calls


def test_maintenance(rig, monkeypatch):
    monkeypatch.setattr(watch.os, "umask", lambda _: None)
    with (watch.ROOT / "solar-maintenance.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        watch.main()
    assert not watch.STATE.exists()


def test_fail_closed():
    for patch in ({"enabled": False}, {"kind": "serial"}, {"target": "AA:BB:00:00:00:03"}):
        with pytest.raises(watch.Hold):
            watch.endpoint(CONFIG | {"solar_collector": CONFIG["solar_collector"] | patch})
    for bad in (None, 0, 1001):
        with pytest.raises(watch.Hold):
            watch.decide({}, 1000, bad, True)
