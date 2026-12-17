"""Synthetic DMs, real Linux peer credentials, and a fake radio. No RF or network."""

import hashlib
import json
import os
import socket
import sqlite3
import sys
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from meshtastic.protobuf import mesh_pb2

from meshdeck import radio_agent, radio_chat
from meshdeck.daemon import RadioDaemon
from meshdeck.model import ConnectionSpec
from meshdeck.radio import Radio
from meshdeck.shell_transport import AUDITED_FIRMWARE, chat_proof
from meshdeck.storage import Store

LOCAL = "!10000077"
PEER = "!1000001c"
SOLAR = "!10000030"
PIN = hashlib.sha256(b"p" * 32).hexdigest()


def fixture():
    raw = mesh_pb2.MeshPacket(
        to=int(LOCAL[1:], 16),
        id=22,
        rx_time=int(time.time()),
        public_key=b"p" * 32,
        pki_encrypted=True,
        transport_mechanism=1,
    )
    setattr(raw, "from", int(PEER[1:], 16))
    raw.decoded.payload = "Hello 🌙".encode()
    raw.decoded.portnum = 1
    iface = SimpleNamespace(
        metadata=SimpleNamespace(firmware_version=AUDITED_FIRMWARE),
        localNode=SimpleNamespace(
            moduleConfig=SimpleNamespace(mqtt=SimpleNamespace(enabled=False)), channels=[]
        ),
    )
    spec = ConnectionSpec("serial", "synthetic")
    ev = {
        "sender": PEER,
        "target": LOCAL,
        "time": raw.rx_time,
        "packet_id": raw.id,
        "text": "Hello 🌙",
    }
    return raw, ev, spec, iface


@pytest.mark.parametrize(
    "change",
    [
        "pki",
        "mqtt",
        "transport",
        "port",
        "key",
        "firmware",
        "body",
        "dest",
        "sender",
        "time",
        "id",
        "bad_utf",
        "wrong_text",
        "policy",
    ],
)
def test_original_packet_or_nothing(change):
    raw, ev, spec, iface = fixture()
    assert chat_proof(raw, ev, spec, iface) == PIN
    if change == "pki":
        raw.pki_encrypted = False
    if change == "mqtt":
        raw.via_mqtt = True
    if change == "transport":
        raw.transport_mechanism = 0
    if change == "port":
        raw.decoded.portnum = 3
    if change == "key":
        raw.public_key = b""
    if change == "firmware":
        iface.metadata.firmware_version = "unknown"
    if change == "body":
        raw.decoded.payload = b"!sh anything"
    if change == "dest":
        raw.to = 0xFFFFFFFF
    if change == "sender":
        ev["sender"] = SOLAR
    if change == "time":
        ev["time"] += 1
    if change == "id":
        raw.id = 5
    if change == "bad_utf":
        raw.decoded.payload = b"abc\xff"
    if change == "wrong_text":
        ev["text"] = "other"
    if change == "policy":
        iface.localNode = None
    assert chat_proof(raw, ev, spec, iface) is None


@pytest.fixture
def bridge(tmp_path, monkeypatch):
    uid = os.getuid()
    config = {"local": LOCAL, "peer": PEER, "solar": SOLAR, "sha256": PIN, "agent_uid": uid}
    monkeypatch.setattr(radio_chat, "config", lambda: config)
    store = Store(tmp_path / "store")
    daemon = RadioDaemon(ConnectionSpec("serial", "synthetic"), store, tmp_path / "demo.sock")
    chat = radio_chat.RadioChat(daemon, config)
    daemon.radio_chat = chat
    session = daemon.session
    session.connected = True
    session.scope = f"radio:{LOCAL}"
    session.snapshot = {
        "scope": session.scope,
        "local_id": LOCAL,
        "connected": True,
        "snapshot_at": time.time(),
        "nodes": [],
    }
    session.client = SimpleNamespace(closed=False, close=Mock())

    def call(op, **kw):
        if op == "shell_identity":
            return {
                "reply_policy_safe": True,
                "sha256": PIN,
                "node": PEER,
                "candidate_key": "candidate",
            }
        assert op in ("traceroute", "shell_send")
        return {"packet_id": 77}

    session.call = Mock(side_effect=call)
    chat.start()
    try:
        yield chat
    finally:
        daemon.stop()
        store.close()


def test_packet_through_private_worker_and_single_reply(bridge):
    raw, ev, spec, iface = fixture()
    daemon = bridge.daemon
    radio = SimpleNamespace(spec=spec, iface=iface, emit=daemon.session._event)
    packet = {
        "fromId": PEER,
        "toId": LOCAL,
        "decoded": {"text": ev["text"], "portnum": "TEXT_MESSAGE_APP"},
        "raw": raw,
        "id": raw.id,
        "rxTime": raw.rx_time,
        "pkiEncrypted": True,
    }
    Radio._receive(radio, packet, iface)
    assert bridge.inbox.qsize() == 1
    assert all("chat_proof" not in e for e in daemon.session.events)
    uid = os.getuid()
    job = radio_agent.request(uid, "pull")
    assert job["message"] == ev["text"] and "station" in job
    assert PEER not in json.dumps(job) and PIN not in json.dumps(job)
    assert radio_agent.request(uid, "pull") == {}
    with pytest.raises(ValueError):
        radio_agent.request(uid, "reply", ticket="fake", text="No")
    radio_agent.request(uid, "reply", ticket=job["ticket"], text="Hello")
    daemon.session.call.assert_called_with(
        "shell_send", text="Hello", key="candidate", to=PEER, reply_id=22
    )
    Radio._receive(radio, packet, iface)
    with pytest.raises(ValueError):
        radio_agent.request(uid, "pull")
    with pytest.raises(ValueError):
        radio_agent.request(uid, "reply", ticket=job["ticket"], text="again")
    assert bridge.submitted == 1
    with pytest.raises(sqlite3.IntegrityError):
        radio_chat.RadioChat(daemon, bridge.cfg).reserve(f"rx:{PIN}:22", 0)
    assert ev["text"].encode() not in (daemon.store.root / "radio-chat.sqlite3").read_bytes()


def test_no_channel_shell_stale_unverified_or_ping(bridge, monkeypatch):
    daemon = bridge.daemon
    monkeypatch.setattr(daemon, "_queue_response", Mock())
    _, ev, _, _ = fixture()
    ev.update(chat_proof=PIN, direction="in", kind="message")
    for override in (
        {"target": "^all"},
        {"sender": SOLAR},
        {"chat_proof": None},
        {"chat_proof": "1" * 64},
        {"text": "!sh echo test"},
        {"time": 0},
        {"text": "ping"},
    ):
        daemon._on_session_event(ev | override)
    assert bridge.inbox.empty()
    assert daemon._queue_response.call_count == 1
    assert daemon._queue_response.call_args.args[0] == "ping"
    for i in range(7):
        bridge.offer(ev | {"packet_id": i + 1}, LOCAL)
    assert bridge.inbox.qsize() == 4


def test_trace_and_outgoing_pin_fail_closed(bridge):
    _, ev, _, _ = fixture()
    bridge.offer(ev | {"chat_proof": PIN, "text": "!solar scan"}, LOCAL)
    assert bridge.dispatch({"op": "pull"}) == {}
    calls = bridge.daemon.session.call.call_args_list
    assert calls[0].args == ("traceroute",) and calls[0].kwargs["to"] == SOLAR
    assert calls[2].kwargs["to"] == PEER
    with pytest.raises(ValueError):
        bridge.dispatch({"op": "trace"})
    with pytest.raises(ValueError):
        bridge.send("duplicate", 0)
    bridge.daemon.session.call.side_effect = lambda *a, **kw: dict(
        node=PEER, sha256="0" * 64, reply_policy_safe=True
    )
    with pytest.raises(ValueError, match="pin"):
        bridge.send("mismatch", 0)
    with pytest.raises(ValueError):
        bridge.send("😊" * 50, 0)
    bridge.daemon.session.snapshot["nodes"] = [{"local": True, "metrics": {"airUtilTx": 6}}]
    with pytest.raises(ValueError, match="Airtime"):
        bridge.send("held", 0)
    assert bridge.submitted == 1


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux credentials only")
def test_peer_id_and_frames():
    a, b = socket.socketpair()
    with a, b:
        radio_agent.check_peer(a, os.getuid())
        with pytest.raises(PermissionError):
            radio_agent.check_peer(a, os.getuid() + 1)
        b.sendall(b"x" * 8200 + b"\n")
        with pytest.raises(ValueError):
            radio_agent.read_frame(a)


def test_agent_text_through_stdin_only_and_paging(tmp_path, monkeypatch):
    answer = "🌙" * 100
    run = Mock(return_value=SimpleNamespace(stdout=json.dumps(dict(ok=True, final=answer))))
    monkeypatch.setattr(radio_agent.subprocess, "run", run)
    conversation = radio_agent.Conversation(tmp_path)

    def chat(text):
        return conversation.respond({"message": text, "station": {}})

    result = chat("sample incoming text")
    assert result.endswith("[more]") and len(result.encode()) <= 180
    assert "sample incoming text" not in str(run.call_args.args)
    assert "sample incoming text" in run.call_args.kwargs["input"]
    assert "--deliver" not in run.call_args.args[0]
    assert '"workspaceOnly": true' in str(run.call_args.args)
    while conversation.remaining:
        assert len(chat("more").encode()) <= 180
    assert chat("!new") and not conversation.turns
    run.assert_called_once()


def test_switch_defaults_off(monkeypatch):
    monkeypatch.setattr(radio_chat, "load_station_config", lambda: {})
    assert radio_chat.config() is None
    monkeypatch.setattr(
        radio_chat, "load_station_config", lambda: {"radio_chat": {"enabled": True}}
    )
    with pytest.raises(ValueError):
        radio_chat.config()
