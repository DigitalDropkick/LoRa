import base64
import hashlib
import socket
import sqlite3
import time
from types import SimpleNamespace

from meshdeck.connection import Session
from meshdeck.daemon import RadioDaemon
from meshdeck.daemon_support import SocketFanout, enrich_snapshot
from meshdeck.model import ConnectionSpec
from meshdeck.presentation import distance_bearing, heard_age
from meshdeck.radio import packet_event
from meshdeck.radio_status import public_identity
from meshdeck.shell_bridge import DEFAULTS, save_config
from meshdeck.storage import Store


def test_daemon_socket_shell_rpc_and_sanitized_event(tmp_path, monkeypatch):
    events = []
    status = {"enabled": False, "execution_enabled": False, "scripts": [], "queue_size": 0}

    def factory(send, **kwargs):
        events.append(kwargs["on_event"])
        return SimpleNamespace(
            consume=lambda event, local: str(event.get("text", "")).startswith("!sh"),
            status=lambda: status,
            test_script=lambda name, args: {
                "output": name,
                "exit_code": 0,
                "byte_length": len(name),
                "chunks": [name],
            },
            close=lambda: None,
        )

    monkeypatch.setattr("meshdeck.shell_bridge.create_bridge", factory)
    store = Store(tmp_path / "daemon")
    daemon = RadioDaemon(ConnectionSpec("demo"), store, tmp_path / "mesh.sock")
    daemon.start()
    client_store = Store(tmp_path / "cockpit")
    try:
        with Session(
            ConnectionSpec("socket", str(tmp_path / "mesh.sock")), client_store
        ) as session:
            assert session.call("shell_status")["enabled"] is False
            assert session.call("shell_test_script", name="vitals")["chunks"] == ["vitals"]
            # Radio-disconnected still permits local bridge control through the live socket.
            session.connected = False
            assert session.call("shell_status")["queue_size"] == 0
            events[0]({"kind": "shell_event", "category": "cmd", "outcome": "done"})
            deadline = time.monotonic() + 2
            received = []
            while time.monotonic() < deadline and not received:
                received = [e for e in session.drain() if e["kind"] == "shell_event"]
                time.sleep(0.01)
            assert received == [{"kind": "shell_event", "category": "cmd", "outcome": "done"}]
            assert client_store.history(session.scope) == []
    finally:
        daemon.stop()
        client_store.close()
        store.close()


def test_pin_badge_requires_node_and_full_key_match(tmp_path):
    key = bytes(range(32))
    path = tmp_path / "shell-bridge.json"
    st_toml = tmp_path / "station.toml"
    st_toml.write_text('[station]\nlocal_node_id = "!10000077"\npinned_node_id = "!1000001c"\n')
    st_toml.chmod(0o600)
    save_config(path, dict(DEFAULTS, public_key=base64.b64encode(key).decode()))
    bridge = SimpleNamespace(path=path, status=lambda: {"fingerprint_prefix": "unused"})
    matching = {"id": "!1000001c", **public_identity({"publicKey": base64.b64encode(key).decode()})}
    nodes = [
        matching,
        dict(matching, id="!12345678"),
        dict(matching, public_key_fingerprint=hashlib.sha256(b"changed").hexdigest()),
    ]
    result = enrich_snapshot({"nodes": nodes}, bridge, True)
    assert [n["shell_pinned"] for n in result["nodes"]] == [True, False, False]
    assert public_identity({"privateKey": "NEVER EXPOSE", "publicKey": "bad"}) == {
        "has_public_key": False,
        "public_key_fingerprint": None,
    }


def test_history_additive_metadata_migration_and_packet_tags(tmp_path):
    root = tmp_path / "store"
    root.mkdir()
    with sqlite3.connect(root / "history.sqlite3") as db:
        db.execute("""CREATE TABLE messages (
          scope TEXT, packet_id INTEGER, sender TEXT, target TEXT, channel INTEGER,
          text TEXT, direction TEXT, status TEXT, time REAL, reply_id INTEGER,
          PRIMARY KEY(scope,packet_id,sender))""")
        db.execute(
            "INSERT INTO messages VALUES ('scope',1,'!1','!2',0,'old','in','received',1,NULL)"
        )
    store = Store(root)
    try:
        assert store.history("scope")[0]["text"] == "old"
        packet = packet_event(
            {
                "from": 1,
                "to": 2,
                "id": 2,
                "pkiEncrypted": True,
                "rxSnr": 7,
                "rxRssi": -80,
                "decoded": {"portnum": "TEXT_MESSAGE_APP", "text": "hello"},
            }
        )
        store.record("scope", packet)
        row = store.history("scope")[-1]
        assert (row["pki_encrypted"], row["snr"], row["rssi"]) == (1, 7, -80)
    finally:
        store.close()
    # Rolling back to the original ten-column writer does not lose history or break inserts.
    with sqlite3.connect(root / "history.sqlite3") as db:
        db.execute(
            "INSERT INTO messages VALUES ('scope',3,'!1','!2',0,'rollback','in','received',3,NULL)"
        )


def test_stalled_cockpit_fanout_is_bounded_and_nonblocking():
    fanout = SocketFanout()
    writer, reader = socket.socketpair()
    writer.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 1024)
    try:
        assert fanout.add(writer, {"event": {"kind": "notice"}})
        started = time.monotonic()
        for _ in range(100):
            fanout.broadcast({"kind": "notice", "message": "x" * 4096})
        assert time.monotonic() - started < 1
        assert writer not in fanout.clients
    finally:
        fanout.close()
        reader.close()


def test_defensive_location_and_age_helpers():
    assert distance_bearing(
        {"latitude": 0, "longitude": 0}, {"latitude": 0, "longitude": 1}
    ).endswith(" E")
    assert distance_bearing({}, {}) == "—"
    assert heard_age(100, now=115) == "15s ago"
    assert heard_age(100, now=340) == "4m ago"


def test_reserved_request_sees_fresh_signal_without_persisting_command(tmp_path):
    store = Store(tmp_path)
    snapshots = []
    session = Session(
        ConnectionSpec("demo"),
        store,
        lambda event: snapshots.append(dict(session.snapshot["nodes"][0])),
    )
    session.snapshot = {"nodes": [{"id": "!1000001c", "last_heard": 1}]}
    session._event(
        {
            "kind": "message",
            "direction": "in",
            "text": "!sh .mesh",
            "sender": "!1000001c",
            "rx_time": 100,
            "snr": 3.5,
            "rssi": -90,
        }
    )
    assert snapshots == [{"id": "!1000001c", "last_heard": 100, "snr": 3.5, "rssi": -90}]
    assert store.history("anything") == []
    store.close()
