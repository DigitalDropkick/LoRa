"""Contact rotation against an isolated simulated local radio and private ledger."""

import base64
import hashlib
import json
import os
import runpy
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from meshtastic.protobuf import admin_pb2, portnums_pb2

from meshdeck import radio_agent, radio_chat
from meshdeck.daemon import RadioDaemon
from meshdeck.model import ConnectionSpec, MeshError
from meshdeck.radio_contact import ContactError, ContactState, parse_contact, usb_contact
from meshdeck.shell_transport import AUDITED_FIRMWARE
from meshdeck.storage import Store

PEER = "!10000123"
LOCAL = "!10000456"
OLD = hashlib.sha256(b"a" * 32).hexdigest()
NEW = hashlib.sha256(b"b" * 32).hexdigest()
CFG = {"local": LOCAL, "peer": PEER, "sha256": OLD, "agent_uid": os.getuid(), "contact_admin": True}


def url(peer=PEER, key=b"b" * 32, ignore=False, ident=PEER):
    contact = admin_pb2.SharedContact(node_num=int(peer[1:], 16), should_ignore=ignore)
    contact.user.id = ident
    contact.user.short_name = "Lab"
    contact.user.public_key = key
    return "https://meshtastic.org/v/#" + base64.urlsafe_b64encode(
        contact.SerializeToString()
    ).decode().rstrip("=")


@pytest.mark.parametrize(
    "value",
    [
        url(LOCAL),
        url(ident=LOCAL),
        url(key=bytes(32)),
        url(key=b"k" * 31),
        url(ignore=True),
        url().replace("/v/", "/e/"),
        url() + "!",
        url().replace("org/", "org.invalid/"),
        "https://meshtastic.org/v/#AAAA",
        "",
        None,
    ],
)
def test_bad_contacts_never_accepted(value):
    with pytest.raises(ContactError):
        parse_contact(value, PEER)


def test_hardware_adapter(monkeypatch):
    monkeypatch.setattr(radio_chat, "config", lambda: CFG)
    number = int(LOCAL[1:], 16)
    target = int(PEER[1:], 16)
    local = SimpleNamespace(nodeNum=number, addContactURL=Mock(return_value=object()))
    radio = SimpleNamespace(
        spec=SimpleNamespace(kind="serial"),
        loaded_keys={target: OLD},
        iface=SimpleNamespace(
            metadata=SimpleNamespace(firmware_version=AUDITED_FIRMWARE),
            myInfo=SimpleNamespace(my_node_num=number),
            localNode=local,
            nodesByNum={target: {"user": {"publicKey": b"b" * 32}}},
        ),
    )
    assert usb_contact(radio, {}) == {"current": NEW, "loaded": OLD}
    args = {"url": url(), "verified": True, "expected": NEW}
    for bad in ({"expected": OLD}, {"verified": False}, {"url": url(LOCAL)}):
        with pytest.raises((ContactError, MeshError)):
            usb_contact(radio, args | bad)
    local.addContactURL.assert_not_called()
    assert usb_contact(radio, args) == {"submitted": True}
    clean = admin_pb2.SharedContact.FromString(
        base64.urlsafe_b64decode(local.addContactURL.call_args.args[0].split("#")[-1] + "===")
    )
    assert clean.node_num == target and clean.manually_verified and not clean.should_ignore
    assert clean.user.public_key == b"b" * 32
    radio.iface.myInfo.my_node_num = target
    with pytest.raises(MeshError):
        usb_contact(radio, args)
    local.addContactURL.assert_called_once()


@pytest.fixture
def chat(tmp_path, monkeypatch):
    monkeypatch.setattr(radio_chat, "config", lambda: CFG)
    store = Store(tmp_path / "store")

    def session(loaded):
        def call(op, **kwargs):
            assert op == "usb_contact"
            if kwargs:
                assert kwargs["expected"] == NEW and kwargs["verified"] is True
                return {"submitted": True}
            return {"current": NEW, "loaded": loaded}

        return SimpleNamespace(
            call=Mock(side_effect=call),
            close=Mock(),
            connected=True,
            snapshot={"local_id": LOCAL, "snapshot_at": time.time(), "nodes": []},
        )

    daemon = SimpleNamespace(
        session=session(OLD),
        store=store,
        session_lock=threading.RLock(),
        sweeps=SimpleNamespace(command=lambda op: {"state": "idle"}),
    )
    daemon._ensure_connected = Mock(side_effect=lambda: setattr(daemon, "session", session(NEW)))
    bridge = radio_chat.RadioChat(daemon, CFG)
    try:
        yield bridge
    finally:
        store.close()


def test_pause_check_rotate_restart_no_replay(chat):
    s = chat.daemon.session
    assert chat.health()["paused"]
    assert not chat.dispatch({"op": "contact"})["matches"]
    preview = chat.dispatch({"op": "check-contact", "url": url()})
    assert not preview["matches_radio"] and not preview["matches_pin"]
    assert preview["sha256"] == NEW
    for op in ["resume", "send", "trace", "add-contact"]:
        with pytest.raises(ContactError):
            chat.dispatch({"op": op, "url": url()})
    assert all(not c.kwargs for c in s.call.call_args_list)
    result = chat.dispatch({"op": "add-contact", "url": url(), "verified": True})
    assert result["radio_updated"] and result["paused"]
    assert sum(bool(c.kwargs) for c in s.call.call_args_list) == 1
    s.close.assert_called_once()
    chat.daemon._ensure_connected.assert_called_once()
    restarted = radio_chat.RadioChat(chat.daemon, CFG)
    assert restarted.contact.pin == NEW and restarted.contact.paused
    assert restarted.dispatch({"op": "resume"}) == {"paused": False, "matches": True}
    with pytest.raises(ContactError, match="Pause"):
        restarted.dispatch({"op": "add-contact", "url": url(), "verified": True})
    assert not ContactState(chat.daemon.store.root, CFG).paused
    msg = {
        "sender": PEER,
        "target": LOCAL,
        "time": int(time.time()),
        "text": "hello",
        "packet_id": 51,
    }
    restarted.offer(msg | {"chat_proof": OLD}, LOCAL)
    assert restarted.inbox.empty()
    restarted.offer(msg | {"chat_proof": NEW}, LOCAL)
    assert restarted.inbox.qsize() == 1
    restarted.dispatch({"op": "pause"})
    assert restarted.inbox.empty()
    assert restarted.dispatch({"op": "pull"}) == {}
    assert not restarted.dispatch({"op": "add-contact", "verified": True, "url": url()})[
        "radio_updated"
    ]
    assert url() not in restarted.contact.path.read_text()
    assert restarted.contact.path.stat().st_mode & 0o077 == 0


def test_wrong_readback_holds_old_pin_and_never_retries(chat):
    chat.daemon._ensure_connected = Mock()
    req = {"op": "add-contact", "url": url(), "verified": True}
    with pytest.raises(ContactError, match="Readback"):
        chat.dispatch(req)
    with pytest.raises(ValueError, match="Cooldown"):
        chat.dispatch(req)
    state = ContactState(chat.daemon.store.root, CFG)
    assert state.pin == OLD and state.paused
    chat.daemon.session.close.assert_called_once()


def test_disabled_invalid_state_sweep_and_busy_holds(chat):
    chat.pending = ("ticket", 2, time.time() + 10)
    with pytest.raises(ContactError, match="running"):
        chat.dispatch({"op": "pause"})
    chat.daemon.sweeps.command = lambda op: {"state": "running"}
    with pytest.raises(ValueError, match="Sweep"):
        chat.dispatch({"op": "add-contact", "url": url(), "verified": True})
    chat.daemon.session.close.assert_not_called()
    chat.contact.path.write_text(json.dumps({"pin": NEW}))
    with pytest.raises(ContactError):
        ContactState(chat.daemon.store.root, CFG)
    disabled = radio_chat.RadioChat(chat.daemon, CFG | {"contact_admin": False})
    with pytest.raises(ContactError, match="disabled"):
        disabled.dispatch({"op": "pause"})


def test_rotation_forgets_prior_conversation(tmp_path):
    c = radio_agent.Conversation(tmp_path)
    c.epoch = "old"
    c.turns.append({"answer": "old conversation"})
    c.remaining = "old answer"
    c.last = time.monotonic()
    assert c.respond({"message": "more", "epoch": "new"}) == "No more text pending."
    assert not c.turns


def test_contact_roundtrip_serial_sdk(tmp_path, monkeypatch):
    """Exercise a real SDK contact write and fresh NodeDB dump using only PTYs."""
    setup = tmp_path / "station.toml"
    setup.write_text(f'''[station]
local_node_id="{LOCAL}"
[radio_chat]
enabled=true
contact_admin=true
agent_uid={os.getuid() + 1}
peer="{PEER}"
solar="!10000030"
sha256="{OLD}"
''')
    setup.chmod(0o600)
    monkeypatch.setenv("MESHDECK_STATION_CONFIG", str(setup))
    fixture = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/test-terminal.py"))
    port = fixture["SerialFixture"]()
    host = int(LOCAL[1:], 16)
    device = int(PEER[1:], 16)

    def handshake(key):
        cfg = port.read("want_config_id")
        port.send(my_info={"my_node_num": host})
        port.send(metadata={"firmware_version": AUDITED_FIRMWARE})
        port.send(config={"lora": {"region": 1, "hop_limit": 3}})
        for num in (host, device):
            user = {"id": f"!{num:08x}", "long_name": "Lab"}
            if num == device:
                user["public_key"] = key
            port.send(node_info={"num": num, "user": user})
        port.send(channel={"index": 0, "role": 1, "settings": {"name": "Lab"}})
        port.send(config_complete_id=cfg)

    def emulate():
        handshake(b"a" * 32)
        for _ in range(2):
            frame = port.read("packet")
            assert frame.to == host and frame.decoded.portnum == portnums_pb2.ADMIN_APP
            msg = admin_pb2.AdminMessage.FromString(frame.decoded.payload)
            if msg.HasField("add_contact"):
                assert msg.add_contact.node_num == device and msg.add_contact.manually_verified
                handshake(msg.add_contact.user.public_key)
                return
            assert msg.HasField("get_config_request")
        pytest.fail("No local contact operation")

    store = Store(tmp_path / "store")
    daemon = RadioDaemon(
        ConnectionSpec("serial", os.ttyname(port.slave), timeout=12),
        store,
        tmp_path / "station.sock",
    )
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            check = pool.submit(emulate)
            daemon.session.start()
            chat = radio_chat.RadioChat(daemon, radio_chat.config())
            assert chat.dispatch({"op": "contact"})["active_prefix"] == OLD[:12]
            result = chat.dispatch({"op": "add-contact", "url": url(), "verified": True})
            check.result(timeout=3)
            assert result["radio_updated"] and result["active_prefix"] == NEW[:12]
            assert chat.dispatch({"op": "resume"})["matches"]
    finally:
        daemon.stop()
        store.close()
        port.close()
