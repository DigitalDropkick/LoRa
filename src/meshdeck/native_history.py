"""Store selected Desktop radio traffic locally without running SDK responders."""

import hashlib
import queue
import secrets
import threading

from google.protobuf.json_format import MessageToDict
from google.protobuf.message import DecodeError
from meshtastic.protobuf import mesh_pb2, portnums_pb2, telemetry_pb2

from meshdeck.model import MeshError
from meshdeck.observations import observation_values
from meshdeck.radio import packet_event
from meshdeck.shell_transport import reserved


def normalize(packet, local, outgoing):
    """Accept only radio-decoded messages for this station and measurement frames."""
    if not packet.HasField("decoded"):
        return None
    data = packet.decoded
    sender = local if outgoing else getattr(packet, "from")
    if not packet.to or (not outgoing and packet.to not in (local, 0xFFFFFFFF)):
        return None
    decoded = {"portnum": data.portnum, "replyId": data.reply_id or None}
    if data.portnum == portnums_pb2.TEXT_MESSAGE_APP:
        if not data.payload or (not outgoing and sender == local):
            return None
        decoded["text"] = data.payload.decode("utf-8")
        if reserved(decoded):
            return None
    elif outgoing:
        return None
    elif data.portnum == portnums_pb2.TELEMETRY_APP:
        report = telemetry_pb2.Telemetry.FromString(data.payload)
        if not report.WhichOneof("variant"):
            return None
        metrics, measured = observation_values({"kind": "telemetry", "data": MessageToDict(report)})
        if not metrics:
            return None
        if measured:
            metrics["time"] = measured
        decoded["telemetry"] = metrics
    elif data.portnum == portnums_pb2.ROUTING_APP and data.request_id and packet.to == local:
        routing = mesh_pb2.Routing.FromString(data.payload)
        if not routing.HasField("error_reason"):
            return None
        decoded.update(
            requestId=data.request_id,
            routing={"errorReason": mesh_pb2.Routing.Error.Name(routing.error_reason)},
        )
    else:
        return None

    event = packet_event(
        {
            "from": sender,
            "to": packet.to,
            "channel": packet.channel,
            "id": packet.id,
            "rxTime": packet.rx_time if not outgoing else None,
            "rxSnr": packet.rx_snr if not outgoing else None,
            "rxRssi": (packet.rx_rssi or None) if not outgoing else None,
            "relayNode": packet.relay_node,
            "nextHop": packet.next_hop,
            "viaMqtt": packet.via_mqtt,
            "pkiEncrypted": packet.pki_encrypted,
            "hopStart": packet.hop_start,
            "hopLimit": packet.hop_limit,
            "transportMechanism": packet.transport_mechanism,
            "decoded": decoded,
        }
    )
    if packet.id:
        # Stable across replays, with distinct observations per receiving scope.
        key = f"desktop:{sender}:{packet.id}:{data.portnum}:{packet.to}"
        event["event_id"] = hashlib.sha256(key.encode()).hexdigest()
    elif event["kind"] == "message":
        # A local negative row key cannot collide with a radio's uint32 ACK ID.
        event["packet_id"] = -1 - secrets.randbits(62)
    if outgoing:
        event.update(
            direction="out", status="queued" if packet.id and packet.want_ack else "unconfirmed"
        )
    return event


class NativeHistory:
    """One bounded writer per lease. Never queue raw frames or configuration."""

    def __init__(self, radio):
        self.radio = radio
        self.local = radio.iface.myInfo.my_node_num
        self.pending = queue.Queue(maxsize=256)
        self.lock = threading.Lock()
        self.closed = False
        self.dropped = 0
        self.writer = threading.Thread(target=self._write, daemon=True, name="desktop-history")
        self.writer.start()

    def capture(self, frame, *, outgoing=False):
        try:
            if not outgoing:
                frame = mesh_pb2.FromRadio.FromString(bytes(frame))
            if not frame.HasField("packet"):
                return
            event = normalize(frame.packet, self.local, outgoing)
            if event:
                with self.lock:
                    if not self.closed:
                        self.pending.put_nowait(event)
        except queue.Full:
            self.dropped += 1
        except (DecodeError, MeshError, ValueError, TypeError, OverflowError):
            # Unsupported input must never disrupt the transport.
            return

    def _write(self):
        while True:
            try:
                event = self.pending.get(timeout=0.1)
            except queue.Empty:
                with self.lock:
                    if self.closed and self.pending.empty():
                        break
                continue
            self.radio.emit({"kind": "native_history", "record": event})
        if self.dropped:
            self.radio.emit(
                {"kind": "notice", "message": f"Desktop history missed {self.dropped} events."}
            )

    def close(self):
        with self.lock:
            self.closed = True
        self.writer.join(timeout=3)
