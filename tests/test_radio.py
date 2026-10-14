import json
from unittest.mock import Mock

import pytest
from meshtastic.protobuf import portnums_pb2

from meshdeck.demo import DemoRadio
from meshdeck.model import ConnectionSpec, MeshError
from meshdeck.radio import packet_event
from meshdeck.settings import prepare_setting


@pytest.fixture
def radio():
    radio = DemoRadio(ConnectionSpec("demo"), Mock())
    yield radio
    radio.close()


def test_send_uses_selected_destination_channel_and_reply(radio):
    radio.iface.sendText = Mock(return_value=type("Packet", (), {"id": 123})())
    result = radio.call("send", {"text": "hello", "to": "!12340002", "channel": 1, "reply_id": 90})
    radio.iface.sendText.assert_called_once_with(
        "hello", destinationId="!12340002", channelIndex=1, wantAck=True, replyId=90
    )
    assert result["packet_id"] == 123


def test_disabled_channel_and_invalid_message_never_send(radio):
    radio.iface.sendText = Mock()
    for args in (
        {"text": "hello", "channel": 7},
        {"text": "é" * 117},
        {"text": "hello", "to": "Bob"},
    ):
        with pytest.raises(MeshError):
            radio.call("send", args)
    radio.iface.sendText.assert_not_called()


def test_config_preview_preserves_config_and_rejects_invalid_values(radio):
    node = radio.iface.localNode
    old = node.localConfig.SerializeToString()
    preview = radio.call("config_preview", {"path": "lora.hop_limit", "value": "4"})
    assert preview == {"path": "lora.hop_limit", "before": 3, "after": 4}
    assert node.localConfig.SerializeToString() == old
    for path, value in [
        ("lora.region", "INVALID"),
        ("lora.use_preset", "maybe"),
        ("lora.hop_limit", "-1"),
        ("security.private_key", "secret"),
        ("lora.no_such_field", "4"),
        ("lora.tx_power", "nan"),
    ]:
        with pytest.raises(MeshError):
            prepare_setting(node, path, value)
    assert node.localConfig.SerializeToString() == old


def test_config_write_preserves_siblings_and_does_not_fake_readback(radio):
    node = radio.iface.localNode
    node.localConfig.lora.tx_power = 12
    written = []
    node.writeConfig = lambda group: written.append(
        (group, node.localConfig.lora.hop_limit, node.localConfig.lora.tx_power)
    )
    radio.call("config_set", {"path": "lora.hop_limit", "value": "4"})
    assert written == [("lora", 4, 12)]
    assert node.localConfig.lora.hop_limit == 3


def test_unreceived_config_group_and_excess_hops_cannot_be_written(radio):
    with pytest.raises(MeshError, match="did not provide"):
        radio.call("config_set", {"path": "telemetry.device_update_interval", "value": "60"})
    with pytest.raises(MeshError, match="Hop limit"):
        radio.call("config_set", {"path": "lora.hop_limit", "value": "8"})


def test_raw_admin_and_keys_never_leave_adapter(radio):
    event = packet_event(
        {
            "from": 1,
            "to": 2,
            "decoded": {
                "portnum": "ADMIN_APP",
                "payload": b"PRIVATE KEY",
                "admin": {"privateKey": "SECRET"},
            },
        }
    )
    assert "SECRET" not in json.dumps(event)
    assert "PRIVATE" not in json.dumps(event)
    serialized = json.dumps(radio.snapshot())
    assert "ZGRkZGRk" not in serialized
    assert "custom key" in serialized


def test_receipt_and_text_packet_normalization():
    ack = packet_event(
        {"from": 1, "to": 2, "decoded": {"portnum": "ROUTING_APP", "requestId": 100, "routing": {}}}
    )
    assert ack["kind"] == "ack" and ack["error"] == "NONE"
    text = packet_event(
        {
            "from": 1,
            "to": 0xFFFFFFFF,
            "channel": 1,
            "decoded": {"portnum": "TEXT_MESSAGE_APP", "payload": "héllo".encode()},
        }
    )
    assert text["text"] == "héllo" and text["target"] == "^all"


def test_requests_use_nonblocking_sdk_path_and_matching_port(radio):
    radio.iface.sendData = Mock(return_value=type("Packet", (), {"id": 14})())
    for command, port in [
        ("telemetry", portnums_pb2.TELEMETRY_APP),
        ("traceroute", portnums_pb2.TRACEROUTE_APP),
        ("position_request", portnums_pb2.POSITION_APP),
    ]:
        result = radio.call(command, {"to": "!12340002", "channel": 1})
        assert result["packet_id"] == 14
        assert radio.iface.sendData.call_args.kwargs["portNum"] == port
        assert radio.iface.sendData.call_args.kwargs["channelIndex"] == 1
        assert radio.iface.sendData.call_args.kwargs["wantResponse"] is True
