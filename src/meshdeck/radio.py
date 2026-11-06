"""Official Meshtastic SDK adapter. Instantiated only inside an isolated worker."""

from __future__ import annotations

import copy
import secrets
import time
import uuid

from meshtastic.protobuf import channel_pb2, mesh_pb2, portnums_pb2, telemetry_pb2
from pubsub import pub

from meshdeck.model import (
    BROADCAST,
    ConnectionSpec,
    MeshError,
    channel_index,
    coordinates,
    node_id,
    redact,
    validate_text,
)
from meshdeck.settings import as_dict, config_view, prepare_setting, settings_catalog


def packet_event(packet: dict) -> dict:
    """Only expose known application payloads; never forward admin payloads or raw bytes."""
    decoded = packet.get("decoded") or {}
    port = decoded.get("portnum", "UNKNOWN_APP")
    sender = node_id(packet.get("fromId") or packet.get("from", 0), broadcast=False)
    target = node_id(packet.get("toId") or packet.get("to", 0xFFFFFFFF))
    base = {
        "kind": "packet",
        "event_id": uuid.uuid4().hex,
        "observed_at": time.time(),
        "transport": packet.get("transportMechanism"),
        "via_mqtt": packet.get("viaMqtt"),
        "hop_start": packet.get("hopStart"),
        "hop_limit": packet.get("hopLimit"),
        "port": port,
        "sender": sender,
        "target": target,
        "channel": packet.get("channel", 0),
        "packet_id": packet.get("id", 0),
        "time": packet.get("rxTime") or time.time(),
        "snr": packet.get("rxSnr"),
        "rssi": packet.get("rxRssi"),
        "pki_encrypted": packet.get("pkiEncrypted") is True,
        "request_id": decoded.get("requestId"),
        "reply_id": decoded.get("replyId"),
    }
    if port in {"TEXT_MESSAGE_APP", "TEXT_MESSAGE_COMPRESSED_APP", 1}:
        text = decoded.get("text")
        if text is None and isinstance(decoded.get("payload"), bytes):
            text = decoded["payload"].decode("utf-8", errors="replace")
        if text is not None:
            base.update(kind="message", text=text, direction="in", status="received")
    elif port in {"ROUTING_APP", 5} and decoded.get("requestId"):
        base.update(kind="ack", error=decoded.get("routing", {}).get("errorReason", "NONE"))
    for key in ("position", "telemetry", "traceroute", "waypoint", "user", "neighborinfo"):
        if key in decoded:
            base["data"] = redact(decoded[key])
            base["kind"] = key
            break
    return base


class Radio:
    def __init__(self, spec: ConnectionSpec, emit):
        self.emit = emit
        self.iface = None
        self.spec = spec
        self.connected = False
        self.mqtt_client = None
        self.subscriptions = [
            (self._receive, "meshtastic.receive"),
            (self._lost, "meshtastic.connection.lost"),
            (self._established, "meshtastic.connection.established"),
            (self._mqtt_from_radio, "meshtastic.mqttclientproxymessage"),
        ]
        for callback, topic in self.subscriptions:
            pub.subscribe(callback, topic)
        timeout = int(spec.timeout)
        if spec.kind == "serial":
            from meshtastic.serial_interface import SerialInterface

            self.iface = SerialInterface(devPath=spec.target, timeout=timeout)
        elif spec.kind == "tcp":
            from meshtastic.tcp_interface import TCPInterface

            self.iface = TCPInterface(spec.target, portNumber=spec.port, timeout=timeout)
        elif spec.kind == "ble":
            from meshtastic.ble_interface import BLEInterface

            self.iface = BLEInterface(spec.target, timeout=timeout)
        if self.iface is None or not self.iface.myInfo or not self.iface.isConnected.is_set():
            raise MeshError("Radio did not finish its configuration handshake.")
        self.connected = True
        if spec.kind == "serial":
            self._start_mqtt_proxy()

    def _start_mqtt_proxy(self):
        try:
            import paho.mqtt.client as mqtt

            local_id = node_id(self.iface.myInfo.my_node_num, broadcast=False)
            client_id = f"MeshDeckLinuxMqttProxy-{local_id}"
            try:
                client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id)
            except AttributeError:
                client = mqtt.Client(client_id=client_id)
            from meshdeck.mqtt_credentials import broker_credentials

            username, password = broker_credentials()
            client.username_pw_set(username, password)

            def on_connect(c, userdata, flags, rc, *args):
                c.subscribe("msh/#")

            def on_message(c, userdata, msg):
                if not self.iface or not self.connected:
                    return
                try:
                    to_radio = mesh_pb2.ToRadio()
                    to_radio.mqttClientProxyMessage.topic = msg.topic
                    to_radio.mqttClientProxyMessage.data = msg.payload
                    to_radio.mqttClientProxyMessage.retained = bool(msg.retain)
                    self.iface._sendToRadio(to_radio)
                except Exception:
                    pass

            client.on_connect = on_connect
            client.on_message = on_message
            client.connect_async("127.0.0.1", 1883, 60)
            client.loop_start()
            self.mqtt_client = client
        except Exception:
            self.mqtt_client = None

    def _mqtt_from_radio(self, proxymessage, interface=None):
        if self.iface is not None and interface is not None and interface is not self.iface:
            return
        if not self.mqtt_client:
            return
        try:
            topic = getattr(proxymessage, "topic", "")
            if not topic:
                return
            payload = getattr(proxymessage, "data", b"") or getattr(proxymessage, "text", "").encode("utf-8")
            retained = bool(getattr(proxymessage, "retained", False))
            self.mqtt_client.publish(topic, payload=payload, retain=retained)
        except Exception:
            pass

    def _receive(self, packet, interface):
        if self.iface is not None and interface is not self.iface:
            return
        try:
            from meshdeck.radio_status import remember_signal
            from meshdeck.shell_transport import receive

            remember_signal(self, packet)
            event = receive(packet, self.spec, self.iface)
            if event is None:
                event = packet_event(packet)
            self.emit(event)
        except (MeshError, ValueError, TypeError, KeyError):
            self.emit({"kind": "notice", "message": "Ignored a malformed radio packet."})

    def _lost(self, interface):
        if interface is self.iface:
            self.connected = False
            self.emit({"kind": "connection", "state": "disconnected"})

    def _established(self, interface):
        if interface is self.iface:
            self.connected = True
            self.emit({"kind": "connection", "state": "connected"})

    def snapshot(self):
        from meshdeck.radio_status import mqtt_proxy_state, public_identity

        iface = self.iface
        local_id = node_id(iface.myInfo.my_node_num, broadcast=False)
        nodes = []
        # SDK updates this mapping from another thread. Copy its values first.
        for raw in list((iface.nodesByNum or {}).values()):
            raw = copy.deepcopy(raw)
            user = raw.get("user") or {}
            try:
                ident = node_id(user.get("id") or raw.get("num"), broadcast=False)
            except MeshError:
                continue
            nodes.append(
                {
                    "id": ident,
                    "name": user.get("longName") or ident,
                    "short_name": user.get("shortName", ""),
                    "hardware": user.get("hwModel", ""),
                    "last_heard": raw.get("lastHeard"),
                    "snr": raw.get("snr"),
                    "hops": raw.get("hopsAway"),
                    "favorite": raw.get("isFavorite", False),
                    "ignored": raw.get("isIgnored", False),
                    "position": raw.get("position", {}),
                    "metrics": raw.get("deviceMetrics", {}),
                    "local": ident == local_id,
                    **public_identity(user),
                    **getattr(self, "signal_cache", {}).get(ident, {}),
                }
            )
        channels = []
        for ch in iface.localNode.channels or []:
            channels.append(
                {
                    "index": ch.index,
                    "name": ch.settings.name or f"Channel {ch.index}",
                    "role": channel_pb2.Channel.Role.Name(ch.role),
                    "encryption": (
                        "none"
                        if not ch.settings.psk
                        else "default/shared"
                        if len(ch.settings.psk) == 1
                        else "custom key"
                    ),
                    "uplink": ch.settings.uplink_enabled,
                    "downlink": ch.settings.downlink_enabled,
                }
            )
        return {
            "scope": f"radio:{local_id}",
            "local_id": local_id,
            "demo": False,
            "connected": self.connected,
            "mqtt_proxy": mqtt_proxy_state(self),
            "nodes": sorted(
                nodes, key=lambda n: (not n["local"], not n["favorite"], -(n["last_heard"] or 0))
            ),
            "channels": channels,
            "config": config_view(iface.localNode),
            "fields": settings_catalog(iface.localNode),
            "metadata": redact(as_dict(iface.metadata)) if iface.metadata else {},
        }

    def _channel(self, index: int, *, active=True):
        index = channel_index(index)
        ch = self.iface.localNode.getChannelByChannelIndex(index)
        if ch is None or (active and ch.role == channel_pb2.Channel.Role.DISABLED):
            raise MeshError("That channel is not enabled on this radio.")
        return ch

    def call(self, operation: str, args: dict):
        if not self.connected:
            raise MeshError("The radio disconnected. Reconnect before issuing another command.")
        if operation in {"shell_send", "shell_identity"}:
            from meshdeck.shell_transport import call

            return call(self, operation, args)
        if operation == "snapshot":
            return self.snapshot()
        if operation == "send":
            text = validate_text(args["text"])
            dest = node_id(args.get("to", BROADCAST))
            channel = self._channel(args.get("channel", 0)).index
            reply = args.get("reply_id")
            if reply is not None and not 0 < reply <= 0xFFFFFFFF:
                raise MeshError("Reply packet ID must be a positive 32-bit integer.")
            packet = self.iface.sendText(
                text, destinationId=dest, channelIndex=channel, wantAck=True, replyId=reply
            )
            event = {
                "kind": "message",
                "packet_id": packet.id,
                "text": text,
                "sender": node_id(self.iface.myInfo.my_node_num),
                "target": dest,
                "channel": channel,
                "time": time.time(),
                "direction": "out",
                "status": "queued",
                "reply_id": reply,
                "pki_encrypted": True if getattr(packet, "pki_encrypted", False) else None,
            }
            self.emit(event)
            return event
        if operation in {"telemetry", "traceroute", "position_request"}:
            dest = node_id(args["to"], broadcast=False)
            channel = self._channel(args.get("channel", 0)).index
            if operation == "telemetry":
                message = telemetry_pb2.Telemetry()
                metric = args.get("metric", "device_metrics")
                if metric not in {
                    "device_metrics",
                    "environment_metrics",
                    "power_metrics",
                    "air_quality_metrics",
                    "local_stats",
                }:
                    raise MeshError("Unsupported telemetry type.")
                getattr(message, metric).SetInParent()
                port = portnums_pb2.TELEMETRY_APP
            elif operation == "traceroute":
                message, port = mesh_pb2.RouteDiscovery(), portnums_pb2.TRACEROUTE_APP
            else:
                message, port = mesh_pb2.Position(), portnums_pb2.POSITION_APP
            hops = args.get("hops", 3)
            if not 0 <= hops <= 7:
                raise MeshError("Hop limit must be between 0 and 7.")
            requested_at = args.get("requested_at", time.time())
            # sendData avoids SDK helpers that block waiting and print private raw packets.
            packet = self.iface.sendData(
                message,
                destinationId=dest,
                portNum=port,
                wantResponse=True,
                wantAck=True,
                channelIndex=channel,
                hopLimit=hops,
            )
            if operation == "traceroute":
                self.emit({
                    "kind": "trace_request", "event_id": uuid.uuid4().hex,
                    "diagnostic_id": args.get("diagnostic_id", uuid.uuid4().hex),
                    "packet_id": packet.id, "target": dest,
                    "sender": node_id(self.iface.myInfo.my_node_num, broadcast=False),
                    "time": requested_at, "timeout": args.get("trace_timeout", 60),
                    "label": args.get("label", ""),
                })
            return {
                "packet_id": packet.id,
                "status": "requested",
                "to": dest,
                **({"diagnostic_id": args.get("diagnostic_id")}
                   if operation == "traceroute" else {}),
                "response_kind": "position" if operation == "position_request" else operation,
            }
        if operation == "config_preview":
            return prepare_setting(self.iface.localNode, args["path"], args["value"])[2]
        if operation == "config_set":
            original, candidate, preview = prepare_setting(
                self.iface.localNode, args["path"], args["value"]
            )
            saved = type(original)()
            saved.CopyFrom(original)
            try:
                original.CopyFrom(candidate)
                self.iface.localNode.writeConfig(args["path"].split(".")[0])
            finally:
                original.CopyFrom(saved)
            return {"status": "submitted; reconnect to verify", **preview}
        if operation == "owner":
            long_name, short_name = args["name"].strip(), args["short"].strip()
            if not long_name or len(long_name.encode()) > 39:
                raise MeshError("Long name must contain 1 to 39 UTF-8 bytes.")
            if not short_name or len(short_name.encode()) > 4:
                raise MeshError("Short name must contain 1 to 4 UTF-8 bytes.")
            own = (self.iface.nodesByNum or {}).get(self.iface.myInfo.my_node_num, {})
            licensed = own.get("user", {}).get("isLicensed", False)
            self.iface.localNode.setOwner(
                long_name=long_name, short_name=short_name, is_licensed=licensed
            )
            return {"status": "submitted; reconnect to verify"}
        if operation in {"favorite", "ignore"}:
            dest = node_id(args["to"], broadcast=False)
            method = {
                ("favorite", True): "setFavorite",
                ("favorite", False): "removeFavorite",
                ("ignore", True): "setIgnored",
                ("ignore", False): "removeIgnored",
            }[operation, bool(args.get("enabled", True))]
            getattr(self.iface.localNode, method)(dest)
            return {"status": "submitted; reconnect to verify"}
        if operation == "channel_rename":
            ch = self._channel(args["index"])
            name = args["name"].strip()
            if not name or len(name.encode()) > 11:
                raise MeshError("Channel names must contain 1 to 11 UTF-8 bytes.")
            saved = ch.settings.name
            try:
                ch.settings.name = name
                self.iface.localNode.writeChannel(ch.index)
            finally:
                ch.settings.name = saved
            return {"status": "submitted; reconnect to verify"}
        if operation in {"reboot", "shutdown"}:
            getattr(self.iface.localNode, operation)(secs=5)
            return {"status": f"{operation} requested in 5 seconds"}
        if operation == "position_set":
            lat, lon = coordinates(float(args["latitude"]), float(args["longitude"]))
            alt = int(args.get("altitude", 0))
            self.iface.localNode.setFixedPosition(float(lat), float(lon), alt)
            return {"status": "fixed position submitted; reconnect to verify"}
        if operation == "waypoint":
            lat, lon = coordinates(float(args["latitude"]), float(args["longitude"]))
            name, description = args["name"], args.get("description", "")
            if not name.strip() or len(name.encode()) > 29 or len(description.encode()) > 99:
                raise MeshError("Waypoint name: 1-29 UTF-8 bytes; description: at most 99 bytes.")
            channel = self._channel(args.get("channel", 0)).index
            waypoint = mesh_pb2.Waypoint(
                id=secrets.randbelow(0xFFFFFFFF) + 1,
                latitude_i=round(lat * 1e7),
                longitude_i=round(lon * 1e7),
                name=name,
                description=description,
            )
            packet = self.iface.sendData(
                waypoint,
                destinationId=BROADCAST,
                portNum=portnums_pb2.WAYPOINT_APP,
                wantAck=True,
                channelIndex=channel,
            )
            return {"status": "queued", "packet_id": packet.id}
        raise MeshError("Unsupported operation.")

    def close(self):
        if getattr(self, "mqtt_client", None):
            try:
                self.mqtt_client.loop_stop()
                self.mqtt_client.disconnect()
            except Exception:
                pass
            self.mqtt_client = None
        for callback, topic in self.subscriptions:
            pub.unsubscribe(callback, topic)
        if self.iface:
            self.iface.close()
