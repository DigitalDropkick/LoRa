import base64
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from meshtastic.protobuf import mesh_pb2

from meshdeck.connection import Session
from meshdeck.model import ConnectionSpec, MeshError
from meshdeck.shell_transport import AUDITED_FIRMWARE, call, receive


def fixture():
    raw = mesh_pb2.MeshPacket(
        to=0xCBA00F77,
        id=123,
        pki_encrypted=True,
        public_key=b"k" * 32,
        rx_time=int(time.time()),
        transport_mechanism=1,
    )
    setattr(raw, "from", 0xBD63D91C)
    raw.decoded.payload = b"!sh uptime"
    raw.decoded.portnum = 1
    iface = SimpleNamespace(
        metadata=SimpleNamespace(firmware_version=AUDITED_FIRMWARE),
        sendData=Mock(return_value=SimpleNamespace(id=987)),
        localNode=SimpleNamespace(
            moduleConfig=SimpleNamespace(
                mqtt=SimpleNamespace(enabled=True, encryption_enabled=True, json_enabled=False)
            ),
            channels=[SimpleNamespace(settings=SimpleNamespace(uplink_enabled=True))],
        ),
    )
    spec = ConnectionSpec("serial", "/dev/does-not-open")
    return raw, iface, spec


def test_exact_packet_evidence_not_nodedb():
    raw, iface, spec = fixture()
    event = receive({"raw": raw}, spec, iface)
    assert event["public_key"] == base64.b64encode(b"k" * 32).decode()
    assert event["pki_encrypted"] is True
    assert event["firmware_verified"] is True
    assert event["reply_policy_safe"] is True
    assert event["transport_mechanism"] == 1
    assert event["sender"] == "!bd63d91c" and event["target"] == "!cba00f77"
    iface.metadata.firmware_version = "new-unaudited"
    assert receive({"raw": raw}, spec, iface)["firmware_verified"] is False


def test_malformed_reserved_input_cannot_fall_through():
    raw, iface, spec = fixture()
    assert receive({"decoded": {"text": "!sh\x00junk"}}, spec, iface)["text"] == "!sh"
    raw.decoded.payload = b"!sh \xff"
    assert receive({"raw": raw}, spec, iface)["firmware_verified"] is False
    assert receive({"decoded": {"text": "ping"}}, spec, iface) is None


def test_mqtt_plaintext_change_blocks_requests_and_replies():
    raw, iface, spec = fixture()
    radio = SimpleNamespace(iface=iface, spec=spec)
    for encryption, json_enabled in [(False, False), (True, True)]:
        iface.localNode.moduleConfig.mqtt.encryption_enabled = encryption
        iface.localNode.moduleConfig.mqtt.json_enabled = json_enabled
        assert receive({"raw": raw}, spec, iface)["reply_policy_safe"] is False
        with pytest.raises(MeshError, match="MQTT"):
            call(radio, "shell_send", {})
    iface.sendData.assert_not_called()


def test_replies_force_pki_and_bound_encoded_bytes():
    _, iface, spec = fixture()
    radio = SimpleNamespace(iface=iface, spec=spec)
    args = {
        "text": "é" * 90,
        "to": "!bd63d91c",
        "key": base64.b64encode(b"k" * 32).decode(),
        "reply_id": 123,
    }
    call(radio, "shell_send", args)
    kw = iface.sendData.call_args.kwargs
    assert kw["pkiEncrypted"] is True and kw["publicKey"] == b"k" * 32
    assert kw["destinationId"] == 0xBD63D91C and kw["wantAck"] is False
    assert kw["channelIndex"] == 0
    for bad in (
        {"to": "!ffffffff"},
        {"text": "é" * 91},
        {"key": "bad"},
        {"key": base64.b64encode(bytes(32)).decode()},
    ):
        with pytest.raises(MeshError):
            call(radio, "shell_send", args | bad)
    assert iface.sendData.call_count == 1


def test_shell_never_enters_chat_storage_but_other_messages_still_do():
    store, callback = Mock(), Mock()
    session = Session(ConnectionSpec("demo"), store, callback)
    session.scope = "test"
    event = {"kind": "message", "direction": "in", "text": "!sh secret"}
    session._event(event)
    callback.assert_called_once_with(event)
    store.record.assert_not_called()
    assert not session.events
    session._event({"kind": "message", "text": "ping"})
    session._event({"kind": "message", "text": "Rook hello"})
    assert store.record.call_count == 2


def test_daemon_reserves_shell_before_broadcast():
    from meshdeck.daemon import RadioDaemon

    daemon = RadioDaemon.__new__(RadioDaemon)
    daemon.session = SimpleNamespace(snapshot={"local_id": "!cba00f77"})
    daemon.shell_bridge = Mock()
    daemon.shell_bridge.consume.return_value = True
    daemon._broadcast({"text": "!sh malformed"})  # No clients_lock accessed.
    daemon.shell_bridge.consume.assert_called_once()
