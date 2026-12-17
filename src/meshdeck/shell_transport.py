"""Firmware-version-specific PKI adapter. Never authorize from the mutable NodeDB."""

from __future__ import annotations

import base64
import hashlib

from meshtastic.protobuf import mesh_pb2, portnums_pb2

from meshdeck.model import MeshError

AUDITED_FIRMWARE = "2.7.26.54e0d8d"


def reply_policy_safe(iface):
    """Existing MQTT may mirror ciphertext, but must never publish decoded shell output."""
    try:
        mqtt = iface.localNode.moduleConfig.mqtt
        uplink = any(channel.settings.uplink_enabled for channel in iface.localNode.channels)
        return not (mqtt.enabled and uplink) or (
            mqtt.encryption_enabled is True and mqtt.json_enabled is False
        )
    except (AttributeError, TypeError):
        return False


def reserved(event):
    text = event.get("text", "")
    return isinstance(text, str) and text.lstrip().lower().startswith("!sh")


def receive(packet, spec, iface):
    """Extract only a shell request from the original USB protobuf, before generic routing."""
    decoded = packet.get("decoded")
    decoded = decoded if isinstance(decoded, dict) else {}
    text = decoded.get("text", "")
    payload = decoded.get("payload", b"")
    raw = packet.get("raw")
    raw_payload = raw.decoded.payload if isinstance(raw, mesh_pb2.MeshPacket) else b""
    candidates = [text]
    for data in (payload, raw_payload):
        if isinstance(data, bytes):
            candidates.append(data.decode("utf-8", errors="replace"))
    if not any(reserved({"text": t}) for t in candidates):
        return None
    # Even malformed or unauthenticated reserved input is consumed, never sent to AI.
    event = {"kind": "message", "direction": "in", "text": "!sh", "firmware_verified": False}
    if not isinstance(raw, mesh_pb2.MeshPacket):
        return event
    try:
        text = raw.decoded.payload.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        return event
    if not reserved({"text": text}) or raw.decoded.portnum != portnums_pb2.TEXT_MESSAGE_APP:
        return event
    event.update(
        text=text,
        port="TEXT_MESSAGE_APP",
        sender=f"!{getattr(raw, 'from'):08x}",
        target=f"!{raw.to:08x}",
        packet_id=raw.id,
        rx_time=raw.rx_time,
        snr=packet.get("rxSnr"),
        rssi=packet.get("rxRssi"),
        pki_encrypted=raw.pki_encrypted,
        public_key=base64.b64encode(raw.public_key).decode("ascii"),
        via_mqtt=raw.via_mqtt,
        transport_mechanism=raw.transport_mechanism,
        reply_policy_safe=reply_policy_safe(iface),
        firmware_verified=(
            spec.kind == "serial"
            and getattr(iface.metadata, "firmware_version", "") == AUDITED_FIRMWARE
        ),
    )
    return event


def chat_proof(raw, event, spec, iface):
    """Bind the exact text and both endpoints to the original serial packet."""
    if (
        not isinstance(raw, mesh_pb2.MeshPacket)
        or not raw.pki_encrypted
        or raw.via_mqtt
        or raw.transport_mechanism != 1
        or raw.decoded.portnum != portnums_pb2.TEXT_MESSAGE_APP
        or not raw.id
        or not raw.rx_time
        or len(raw.public_key) != 32
        or not any(raw.public_key)
        or spec.kind != "serial"
        or getattr(getattr(iface, "metadata", None), "firmware_version", "") != AUDITED_FIRMWARE
        or not reply_policy_safe(iface)
        or event.get("sender") != f"!{getattr(raw, 'from'):08x}"
        or event.get("target") != f"!{raw.to:08x}"
        or event.get("packet_id") != raw.id
        or event.get("time") != raw.rx_time
        or reserved(event)
    ):
        return None
    try:
        if raw.decoded.payload.decode("utf-8", errors="strict") != event.get("text"):
            return None
    except UnicodeDecodeError:
        return None
    return hashlib.sha256(raw.public_key).hexdigest()


def call(radio, operation, args):
    if operation not in {"shell_identity", "shell_send"}:
        raise MeshError("Unknown shell operation.")
    iface = radio.iface
    if radio.spec.kind != "serial" or iface.metadata.firmware_version != AUDITED_FIRMWARE:
        raise MeshError("Shell bridge needs the audited serial firmware version.")
    if operation == "shell_identity":
        from meshdeck.station_config import pinned_node_id

        node_str = args.get("node") or pinned_node_id()
        if not isinstance(node_str, str) or not node_str.startswith("!"):
            raise MeshError("pinned node not configured")
        number = int(node_str[1:], 16)
        user = (iface.nodesByNum.get(number) or {}).get("user", {})
        candidate = user.get("publicKey", "")
        key = base64.b64decode(candidate, validate=True)
        if len(key) != 32 or not any(key):
            raise MeshError("No valid public key candidate in NodeDB.")
        return {
            "node": f"!{number:08x}",
            "candidate_key": candidate,
            "sha256": hashlib.sha256(key).hexdigest(),
            "enrolled": False,
            "reply_policy_safe": reply_policy_safe(iface),
        }
    if not reply_policy_safe(iface):
        raise MeshError("Shell replies blocked: MQTT could publish decoded output.")
    try:
        key = base64.b64decode(args["key"], validate=True)
        dest = int(args["to"][1:], 16)
        payload = args["text"].encode("utf-8")
        if len(key) != 32 or not any(key) or dest in (0, 0xFFFFFFFF) or len(payload) > 180:
            raise ValueError
        data = mesh_pb2.Data(
            portnum=portnums_pb2.TEXT_MESSAGE_APP,
            payload=payload,
            reply_id=args["reply_id"],
            bitfield=0,
        )
        if data.ByteSize() + 16 + 12 > 255:
            raise ValueError
    except (KeyError, TypeError, ValueError) as exc:
        raise MeshError("Invalid PKI shell reply.") from exc
    packet = iface.sendData(
        payload,
        destinationId=dest,
        portNum=portnums_pb2.TEXT_MESSAGE_APP,
        pkiEncrypted=True,
        publicKey=key,
        wantAck=False,
        wantResponse=False,
        replyId=args["reply_id"],
        channelIndex=0,
        priority=mesh_pb2.MeshPacket.Priority.BACKGROUND,
    )
    # Do not emit command output into the general message history/UI.
    return {"packet_id": packet.id, "status": "submitted; RF delivery unconfirmed"}
