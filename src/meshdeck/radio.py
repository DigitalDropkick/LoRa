"""Official Meshtastic SDK adapter. Instantiated only inside an isolated worker."""

from __future__ import annotations

import copy
import queue
import secrets
import threading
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

MQTT_ENVELOPE_QUEUE_MAX = 256


def parse_mqtt_service_envelope(
    topic: str, payload: bytes, *, observed_at: float | None = None
) -> dict | None:
    """E1: Decode Meshtastic ServiceEnvelope header fields only; never decrypt or read message payloads."""  # noqa: E501
    if not payload or not isinstance(payload, (bytes, bytearray)):
        return None
    from meshtastic.protobuf import mqtt_pb2

    se = mqtt_pb2.ServiceEnvelope()
    try:
        if not se.ParseFromString(bytes(payload)):
            return None
    except (ValueError, TypeError, RuntimeError):
        return None
    if not se.HasField("packet"):
        return None
    pkt = se.packet
    raw_gw = (se.gateway_id or "").strip()
    if not raw_gw and isinstance(topic, str):
        for part in reversed(topic.split("/")):
            if part.startswith("!") and len(part) == 9:
                raw_gw = part
                break
    try:
        gw_id = node_id(raw_gw, broadcast=False) if raw_gw else None
    except (MeshError, ValueError, TypeError):
        gw_id = None
    sender_num = int(getattr(pkt, "from", 0) or 0)
    if not gw_id or sender_num <= 0:
        return None
    try:
        sender = node_id(sender_num, broadcast=False)
        target = node_id(int(getattr(pkt, "to", 0xFFFFFFFF) or 0xFFFFFFFF))
    except (MeshError, ValueError, TypeError):
        return None
    pkt_id = int(getattr(pkt, "id", 0) or 0)
    if pkt_id <= 0:
        return None

    populated = ["gateway_id", "sender", "packet_id"]
    channel_id = str(se.channel_id or "").strip()[:32]
    if channel_id:
        populated.append("channel_id")
    hop_start = int(getattr(pkt, "hop_start", 0) or 0)
    hop_limit = int(getattr(pkt, "hop_limit", 0) or 0)
    if hop_start > 0:
        populated.append("hop_start")
    if hop_limit > 0 or hop_start > 0:
        populated.append("hop_limit")
    rx_rssi_raw = int(getattr(pkt, "rx_rssi", 0) or 0)
    rx_snr_raw = float(getattr(pkt, "rx_snr", 0.0) or 0.0)
    rx_rssi = rx_rssi_raw if rx_rssi_raw != 0 else None
    rx_snr = rx_snr_raw if (rx_snr_raw != 0.0 or rx_rssi is not None) else None
    if rx_snr is not None:
        populated.append("rx_snr")
    if rx_rssi is not None:
        populated.append("rx_rssi")
    rx_time_raw = int(getattr(pkt, "rx_time", 0) or 0)
    rx_time = rx_time_raw if rx_time_raw > 0 else None
    if rx_time is not None:
        populated.append("rx_time")
    relay_raw = int(getattr(pkt, "relay_node", 0) or 0)
    relay_node = relay_raw if 0 < relay_raw <= 0xFF else None
    if relay_node is not None:
        populated.append("relay_node")
    via_mqtt = bool(getattr(pkt, "via_mqtt", False))
    if via_mqtt:
        populated.append("via_mqtt")

    map_report = None
    if pkt.HasField("decoded") and int(pkt.decoded.portnum) == int(
        portnums_pb2.PortNum.MAP_REPORT_APP
    ):
        try:
            mr = mqtt_pb2.MapReport()
            if mr.ParseFromString(bytes(pkt.decoded.payload)):
                populated.append("map_report")
                mr_dict = {
                    "role": int(mr.role),
                    "hw_model": int(mr.hw_model),
                    "firmware_version": str(mr.firmware_version or "")[:32],
                    "region": int(mr.region),
                    "modem_preset": int(mr.modem_preset),
                    "num_online_local_nodes": int(mr.num_online_local_nodes),
                    "source": "self-reported via MQTT",
                    "evidence_label": "gateway-reported, unverified",
                }
                if mr.latitude_i != 0 or mr.longitude_i != 0:
                    mr_dict["position"] = {
                        "latitude": round(float(mr.latitude_i) / 1e7, 7),
                        "longitude": round(float(mr.longitude_i) / 1e7, 7),
                        "altitude": int(mr.altitude) if mr.altitude else None,
                        "precision_bits": int(mr.position_precision)
                        if mr.position_precision
                        else None,
                        "source": "self-reported via MQTT",
                        "evidence_label": "gateway-reported, unverified",
                    }
                map_report = mr_dict
        except (ValueError, TypeError, RuntimeError):
            map_report = None

    now = time.time() if observed_at is None else float(observed_at)
    return {
        "kind": "mqtt_envelope",
        "event_id": uuid.uuid4().hex,
        "observed_at": now,
        "topic": str(topic or "")[:128],
        "gateway_id": gw_id,
        "channel_id": channel_id,
        "sender": sender,
        "target": target,
        "packet_id": pkt_id,
        "hop_start": hop_start if hop_start > 0 else None,
        "hop_limit": hop_limit if (hop_limit > 0 or hop_start > 0) else None,
        "rx_snr": rx_snr,
        "rx_rssi": rx_rssi,
        "rx_time": rx_time,
        "relay_node": relay_node,
        "via_mqtt": via_mqtt,
        "populated_fields": sorted(set(populated)),
        "map_report": map_report,
        "evidence_label": "gateway-reported, unverified",
    }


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
        "relay_node": (
            packet.get("relayNode")
            if type(packet.get("relayNode")) is int and 0 < packet.get("relayNode") <= 0xFF
            else None
        ),
        "next_hop": (
            packet.get("nextHop")
            if type(packet.get("nextHop")) is int and 0 < packet.get("nextHop") <= 0xFF
            else None
        ),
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
        self._mqtt_env_queue: queue.Queue = queue.Queue(maxsize=MQTT_ENVELOPE_QUEUE_MAX)
        self._mqtt_dropped_count = 0
        self._mqtt_worker_stop = threading.Event()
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
            from meshdeck.radio_status import public_identity

            # Keep the USB handshake distinct from later, mutable NodeInfo updates.
            self.loaded_keys = {
                num: public_identity(item.get("user") or {})["public_key_fingerprint"]
                for num, item in list((self.iface.nodesByNum or {}).items())
            }
            if not getattr(spec, "observer", False):
                self._start_mqtt_proxy()

    def _start_mqtt_proxy(self):
        if not hasattr(self, "_mqtt_env_queue"):
            self._mqtt_env_queue = queue.Queue(maxsize=MQTT_ENVELOPE_QUEUE_MAX)
        if not hasattr(self, "_mqtt_dropped_count"):
            self._mqtt_dropped_count = 0
        if not hasattr(self, "_mqtt_worker_stop"):
            self._mqtt_worker_stop = threading.Event()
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
                    self._mqtt_env_queue.put_nowait(
                        (
                            str(getattr(msg, "topic", "") or ""),
                            bytes(getattr(msg, "payload", b"") or b""),
                            time.time(),
                        )
                    )
                except queue.Full:
                    self._mqtt_dropped_count += 1
                except (OSError, ValueError, RuntimeError, TypeError, AttributeError):
                    pass
                try:
                    to_radio = mesh_pb2.ToRadio()
                    to_radio.mqttClientProxyMessage.topic = msg.topic
                    to_radio.mqttClientProxyMessage.data = msg.payload
                    to_radio.mqttClientProxyMessage.retained = bool(msg.retain)
                    self.iface._sendToRadio(to_radio)
                except (OSError, ValueError, RuntimeError, TypeError, AttributeError):
                    pass

            client.on_connect = on_connect
            client.on_message = on_message
            threading.Thread(
                target=self._mqtt_envelope_worker, daemon=True, name="mqtt-envelope-worker"
            ).start()
            client.connect_async("127.0.0.1", 1883, 60)
            client.loop_start()
            self.mqtt_client = client
        except (OSError, ValueError, RuntimeError, ImportError, MeshError):
            self.mqtt_client = None

    def _mqtt_envelope_worker(self):
        while not self._mqtt_worker_stop.is_set():
            try:
                topic, payload, obs_t = self._mqtt_env_queue.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                ev = parse_mqtt_service_envelope(topic, payload, observed_at=obs_t)
                if ev is not None:
                    ev["dropped_count"] = self._mqtt_dropped_count
                    self.emit(ev)
            except (OSError, ValueError, RuntimeError, TypeError, AttributeError):
                pass
            finally:
                self._mqtt_env_queue.task_done()

    def _mqtt_from_radio(self, proxymessage, interface=None):
        if self.iface is not None and interface is not None and interface is not self.iface:
            return
        if not self.mqtt_client:
            return
        try:
            topic = getattr(proxymessage, "topic", "")
            if not topic:
                return
            payload = getattr(proxymessage, "data", b"") or getattr(
                proxymessage, "text", ""
            ).encode("utf-8")
            retained = bool(getattr(proxymessage, "retained", False))
            self.mqtt_client.publish(topic, payload=payload, retain=retained)
        except (OSError, ValueError, RuntimeError, TypeError, AttributeError):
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
                if event.get("kind") == "message":
                    from meshdeck.shell_transport import chat_proof

                    proof = chat_proof(packet.get("raw"), event, self.spec, self.iface)
                    if proof:
                        event["chat_proof"] = proof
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
        if getattr(self.spec, "observer", False):
            self.spec.verify(iface)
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
        if getattr(self.spec, "observer", False):
            if operation not in {"snapshot", "traceroute"}:
                raise MeshError("Observer operation refused.")
            self.spec.verify(self.iface)
        if operation == "usb_contact":
            from meshdeck.radio_contact import usb_contact

            return usb_contact(self, args)
        if operation == "solar_hops":
            from meshdeck.operator_radio import solar_hops

            return solar_hops(self, **args)
        if operation == "sync_local_clock":
            from meshdeck.operator_radio import sync_local_clock

            return sync_local_clock(self, **args)
        if operation in {"shell_send", "shell_identity"}:
            from meshdeck.shell_transport import call

            return call(self, operation, args)
        if operation == "snapshot":
            return self.snapshot()
        if operation == "remote_node_info":
            dest = node_id(args["to"], broadcast=False)
            num = int(dest[1:], 16)
            raw_entry = dict((self.iface.nodesByNum or {}).get(num, {}))
            raw_entry.pop("raw", None)
            user = dict(raw_entry.get("user") or {})
            user.pop("raw", None)
            user.pop("publicKey", None)
            raw_entry["user"] = user
            pos = dict(raw_entry.get("position") or {})
            pos.pop("raw", None)
            raw_entry["position"] = pos
            metrics = dict(raw_entry.get("deviceMetrics") or {})
            metrics.pop("raw", None)
            raw_entry["deviceMetrics"] = metrics
            out = {"node_db": raw_entry}
            if args.get("fetch_config"):
                rnode = self.iface.getNode(
                    dest, requestChannels=False, timeout=int(args.get("timeout", 20))
                )
                out["localConfig"] = config_view(rnode)
            return out
        if operation in {
            "remote_admin_test",
            "remote_ensure_role",
            "remote_set_hops",
        } and not args.get("experimental_remote_admin"):
            raise MeshError("Remote administration requires --experimental-remote-admin.")
        if operation == "remote_admin_test":
            import base64

            from meshtastic.protobuf import admin_pb2, config_pb2

            dest = node_id(args["to"], broadcast=False)
            num = int(dest[1:], 16)
            pub_b64 = args.get("public_key") or ""
            pub_bytes = base64.b64decode(pub_b64)
            # Ensure local radio on-chip NodeDB has the true public key for dest
            self.iface.localNode.ensureSessionKey()
            p_rm = admin_pb2.AdminMessage()
            p_rm.remove_by_nodenum = num
            self.iface.localNode._sendAdmin(p_rm)
            time.sleep(0.4)
            p_add = admin_pb2.AdminMessage()
            p_add.add_contact.node_num = num
            p_add.add_contact.user.id = dest
            p_add.add_contact.user.long_name = str(args.get("name") or dest)
            p_add.add_contact.user.short_name = str(args.get("short_name") or dest[-4:])
            p_add.add_contact.user.hw_model = mesh_pb2.HardwareModel.THINKNODE_M6
            p_add.add_contact.user.public_key = pub_bytes
            self.iface.localNode._sendAdmin(p_add)
            time.sleep(0.6)
            raw_user = ((self.iface.nodesByNum or {}).get(num) or {}).get("user") or {}
            rnode = self.iface.getNode(dest, requestChannels=False, timeout=8)
            admin_events = []

            def _on_any(packet, interface=None):
                dec = packet.get("decoded") or {}
                if packet.get("fromId") == dest or packet.get("from") == num:
                    admin_events.append(
                        {
                            "port": dec.get("portnum"),
                            "routing": dec.get("routing"),
                            "admin": str(dec.get("admin", ""))[:400],
                        }
                    )
                    if dec.get("portnum") == "ADMIN_APP":
                        try:
                            rnode.onResponseRequestSettings(packet)
                        except Exception as ex:
                            admin_events.append({"err": str(ex)})

            pub.subscribe(_on_any, "meshtastic.receive")
            try:
                p_req = admin_pb2.AdminMessage()
                p_req.get_config_request = admin_pb2.AdminMessage.ConfigType.DEVICE_CONFIG
                pkt = self.iface.sendData(
                    p_req,
                    destinationId=dest,
                    portNum=portnums_pb2.PortNum.ADMIN_APP,
                    wantAck=True,
                    wantResponse=True,
                    channelIndex=0,
                    pkiEncrypted=True,
                    publicKey=pub_bytes,
                )
                deadline = time.monotonic() + 6.0
                while time.monotonic() < deadline and not rnode.localConfig.HasField("device"):
                    time.sleep(0.1)
            finally:
                pub.unsubscribe(_on_any, "meshtastic.receive")
            has_dev = rnode.localConfig.HasField("device")
            if has_dev and args.get("reboot_remote"):
                pk = (self.iface._getOrCreateByNum(num) or {}).get("adminSessionPassKey", b"")
                m = admin_pb2.AdminMessage()
                m.reboot_seconds = 2
                if pk:
                    m.session_passkey = pk
                self.iface.sendData(
                    m,
                    destinationId=dest,
                    portNum=portnums_pb2.PortNum.ADMIN_APP,
                    wantAck=True,
                    wantResponse=False,
                    channelIndex=0,
                    pkiEncrypted=True,
                    publicKey=pub_bytes,
                )
            if has_dev and args.get("shutdown_remote"):
                pk = (self.iface._getOrCreateByNum(num) or {}).get("adminSessionPassKey", b"")
                m = admin_pb2.AdminMessage()
                m.shutdown_seconds = 2
                if pk:
                    m.session_passkey = pk
                self.iface.sendData(
                    m,
                    destinationId=dest,
                    portNum=portnums_pb2.PortNum.ADMIN_APP,
                    wantAck=True,
                    wantResponse=False,
                    channelIndex=0,
                    pkiEncrypted=True,
                    publicKey=pub_bytes,
                )
            if has_dev and args.get("set_role"):
                target_role = config_pb2.Config.DeviceConfig.Role.Value(args["set_role"])
                pk = (self.iface._getOrCreateByNum(num) or {}).get("adminSessionPassKey", b"")
                rnode.localConfig.device.role = target_role
                for fn in (
                    lambda m: setattr(m, "begin_edit_settings", True),
                    lambda m: m.set_config.device.CopyFrom(rnode.localConfig.device),
                    lambda m: setattr(m, "commit_edit_settings", True),
                ):
                    m = admin_pb2.AdminMessage()
                    fn(m)
                    if pk:
                        m.session_passkey = pk
                    self.iface.sendData(
                        m,
                        destinationId=dest,
                        portNum=portnums_pb2.PortNum.ADMIN_APP,
                        wantAck=True,
                        wantResponse=False,
                        channelIndex=0,
                        pkiEncrypted=True,
                        publicKey=pub_bytes,
                    )
                    time.sleep(0.8)
            return {
                "sent_packet_id": pkt.id,
                "has_device_config": has_dev,
                "device_config": as_dict(rnode.localConfig.device) if has_dev else {},
                "admin_events": admin_events,
                "node_db_role": raw_user.get("role"),
            }
        if operation == "remote_ensure_role":
            from meshtastic.protobuf import admin_pb2, config_pb2

            dest = node_id(args["to"], broadcast=False)
            target_role_name = args.get("role", "ROUTER_LATE")
            target_role = config_pb2.Config.DeviceConfig.Role.Value(target_role_name)
            num = int(dest[1:], 16)
            rnode = self.iface.getNode(dest, requestChannels=False, timeout=8)
            admin_events = []

            def _on_adm(p):
                admin_events.append(
                    {
                        "port": (p.get("decoded") or {}).get("portnum"),
                        "routing": (p.get("decoded") or {}).get("routing"),
                        "has_admin": "admin" in (p.get("decoded") or {}),
                    }
                )
                try:
                    rnode.onResponseRequestSettings(p)
                except Exception as ex:
                    admin_events.append({"err": str(ex)})

            import base64

            raw_user = ((self.iface.nodesByNum or {}).get(num) or {}).get("user") or {}
            pub_b64 = args.get("public_key") or raw_user.get("publicKey")
            pub_bytes = base64.b64decode(pub_b64)
            p_req = admin_pb2.AdminMessage()
            p_req.get_config_request = admin_pb2.AdminMessage.ConfigType.DEVICE_CONFIG
            self.iface.sendData(
                p_req,
                destinationId=dest,
                portNum=portnums_pb2.PortNum.ADMIN_APP,
                wantAck=True,
                wantResponse=True,
                onResponse=_on_adm,
                channelIndex=0,
                pkiEncrypted=True,
                publicKey=pub_bytes,
            )
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline and not rnode.localConfig.HasField("device"):
                time.sleep(0.2)
            has_dev = rnode.localConfig.HasField("device")
            before_cfg_role = (
                config_pb2.Config.DeviceConfig.Role.Name(rnode.localConfig.device.role)
                if has_dev
                else None
            )
            changed = False
            if has_dev and rnode.localConfig.device.role != target_role:
                rnode.localConfig.device.role = target_role
                p_set = admin_pb2.AdminMessage()
                p_set.set_config.device.CopyFrom(rnode.localConfig.device)
                passkey = (self.iface._getOrCreateByNum(num) or {}).get("adminSessionPassKey")
                if passkey:
                    p_set.session_passkey = passkey
                self.iface.sendData(
                    p_set,
                    destinationId=dest,
                    portNum=portnums_pb2.PortNum.ADMIN_APP,
                    wantAck=True,
                    wantResponse=False,
                    channelIndex=0,
                    pkiEncrypted=True,
                    publicKey=pub_bytes,
                )
                changed = True
                time.sleep(4.0)
            # Also request fresh NodeInfo from the remote node so nodesByNum updates immediately
            u_msg = mesh_pb2.User()
            own_user = ((self.iface.nodesByNum or {}).get(self.iface.myInfo.my_node_num) or {}).get(
                "user", {}
            )
            u_msg.id = own_user.get("id", node_id(self.iface.myInfo.my_node_num, broadcast=False))
            u_msg.long_name = own_user.get("longName", "DD Rook Radio")
            u_msg.short_name = own_user.get("shortName", "ROOK")
            self.iface.sendData(
                u_msg,
                destinationId=dest,
                portNum=portnums_pb2.NODEINFO_APP,
                wantResponse=True,
                wantAck=True,
            )
            time.sleep(4.0)
            after_user = dict(((self.iface.nodesByNum or {}).get(num) or {}).get("user") or {})
            after_user.pop("raw", None)
            after_user.pop("publicKey", None)
            return {
                "has_device_config": has_dev,
                "before_config_role": before_cfg_role,
                "changed": changed,
                "after_config_role": (
                    config_pb2.Config.DeviceConfig.Role.Name(rnode.localConfig.device.role)
                    if rnode.localConfig.HasField("device")
                    else None
                ),
                "node_db_user": after_user,
                "device_config": as_dict(rnode.localConfig.device)
                if rnode.localConfig.HasField("device")
                else {},
                "admin_events": admin_events,
            }
        if operation == "enable_neighbor_info":
            from meshtastic.protobuf import admin_pb2

            interval = int(args.get("interval", 14400))
            tx_lora = bool(args.get("transmit_over_lora", True))
            # 1. Enable on local node if requested
            local_ok = False
            if args.get("local", True):
                try:
                    nb_cfg = self.iface.localNode.moduleConfig.neighbor_info
                    nb_cfg.enabled = True
                    nb_cfg.update_interval = interval
                    nb_cfg.transmit_over_lora = tx_lora
                    self.iface.localNode.writeConfig("neighbor_info")
                    local_ok = True
                except Exception as ex:
                    local_ok = str(ex)
            # 2. Enable on remote node via PKI Admin if requested
            remote_dest = args.get("remote")
            remote_ok = None
            if remote_dest:
                if not args.get("experimental_remote_admin"):
                    raise MeshError("Remote administration requires --experimental-remote-admin.")
                import base64

                dest = node_id(remote_dest, broadcast=False)
                num = int(dest[1:], 16)
                rnode = self.iface.getNode(dest, requestChannels=False, timeout=8)
                raw_user = ((self.iface.nodesByNum or {}).get(num) or {}).get("user") or {}
                pub_b64 = args.get("public_key") or raw_user.get("publicKey")
                pub_bytes = base64.b64decode(pub_b64)
                p_req = admin_pb2.AdminMessage()
                p_req.get_module_config_request = (
                    admin_pb2.AdminMessage.ModuleConfigType.NEIGHBORINFO_CONFIG
                )
                self.iface.sendData(
                    p_req,
                    destinationId=dest,
                    portNum=portnums_pb2.PortNum.ADMIN_APP,
                    wantAck=True,
                    wantResponse=True,
                    channelIndex=0,
                    pkiEncrypted=True,
                    publicKey=pub_bytes,
                )
                time.sleep(4.0)
                pk = (self.iface._getOrCreateByNum(num) or {}).get("adminSessionPassKey", b"")
                for fn in (
                    lambda m: setattr(m, "begin_edit_settings", True),
                    lambda m: (
                        setattr(m.set_module_config.neighbor_info, "enabled", True),
                        setattr(m.set_module_config.neighbor_info, "update_interval", interval),
                        setattr(m.set_module_config.neighbor_info, "transmit_over_lora", tx_lora),
                    ),
                    lambda m: setattr(m, "commit_edit_settings", True),
                ):
                    m = admin_pb2.AdminMessage()
                    fn(m)
                    if pk:
                        m.session_passkey = pk
                    self.iface.sendData(
                        m,
                        destinationId=dest,
                        portNum=portnums_pb2.PortNum.ADMIN_APP,
                        wantAck=True,
                        wantResponse=False,
                        channelIndex=0,
                        pkiEncrypted=True,
                        publicKey=pub_bytes,
                    )
                    time.sleep(0.8)
                remote_ok = True
            return {"local": local_ok, "remote": remote_ok, "interval": interval}
        if operation == "request_nodeinfo":
            dest = node_id(args["to"], broadcast=False)
            u_msg = mesh_pb2.User()
            own_user = ((self.iface.nodesByNum or {}).get(self.iface.myInfo.my_node_num) or {}).get(
                "user", {}
            )
            u_msg.id = own_user.get("id", node_id(self.iface.myInfo.my_node_num, broadcast=False))
            u_msg.long_name = own_user.get("longName", "DD Rook Radio")
            u_msg.short_name = own_user.get("shortName", "ROOK")
            pkt = self.iface.sendData(
                u_msg,
                destinationId=dest,
                portNum=portnums_pb2.PortNum.NODEINFO_APP,
                wantResponse=True,
                wantAck=False,
                hopLimit=int(args.get("hops", 7)),
            )
            return {"packet_id": pkt.id, "to": dest}
        if operation == "remote_set_hops":
            import base64

            from meshtastic.protobuf import admin_pb2

            dest = node_id(args["to"], broadcast=False)
            hops = int(args.get("hops", 7))
            num = int(dest[1:], 16)
            rnode = self.iface.getNode(dest, requestChannels=False, timeout=8)
            raw_user = ((self.iface.nodesByNum or {}).get(num) or {}).get("user") or {}
            pub_b64 = args.get("public_key") or raw_user.get("publicKey")
            pub_bytes = base64.b64decode(pub_b64)

            def _on_any(packet, interface=None):
                if packet.get("from") == num and "admin" in (packet.get("decoded") or {}):
                    try:
                        rnode.onResponseRequestSettings(packet)
                    except Exception:
                        pass

            pub.subscribe(_on_any, "meshtastic.receive")
            try:
                p_req = admin_pb2.AdminMessage()
                p_req.get_config_request = admin_pb2.AdminMessage.ConfigType.LORA_CONFIG
                self.iface.sendData(
                    p_req,
                    destinationId=dest,
                    portNum=portnums_pb2.PortNum.ADMIN_APP,
                    wantAck=True,
                    wantResponse=True,
                    channelIndex=0,
                    pkiEncrypted=True,
                    publicKey=pub_bytes,
                )
                deadline = time.monotonic() + 6.0
                while time.monotonic() < deadline and not rnode.localConfig.HasField("lora"):
                    time.sleep(0.1)
            finally:
                pub.unsubscribe(_on_any, "meshtastic.receive")
            pk = (self.iface._getOrCreateByNum(num) or {}).get("adminSessionPassKey", b"")
            if rnode.localConfig.HasField("lora"):
                rnode.localConfig.lora.hop_limit = hops
                for fn in (
                    lambda m: setattr(m, "begin_edit_settings", True),
                    lambda m: m.set_config.lora.CopyFrom(rnode.localConfig.lora),
                    lambda m: setattr(m, "commit_edit_settings", True),
                ):
                    m = admin_pb2.AdminMessage()
                    fn(m)
                    if pk:
                        m.session_passkey = pk
                    self.iface.sendData(
                        m,
                        destinationId=dest,
                        portNum=portnums_pb2.PortNum.ADMIN_APP,
                        wantAck=True,
                        wantResponse=False,
                        channelIndex=0,
                        pkiEncrypted=True,
                        publicKey=pub_bytes,
                    )
                    time.sleep(0.8)
                return {"updated": True, "hops": hops}
            return {"updated": False}
        if operation == "remote_favorite":
            dest = node_id(args["node"], broadcast=False)
            target_fav = node_id(args["target"], broadcast=False)
            rnode = self.iface.getNode(dest, requestChannels=False, timeout=15)
            if args.get("enabled", True):
                rnode.setFavorite(target_fav)
            else:
                rnode.removeFavorite(target_fav)
            return {"status": "submitted"}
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
                self.emit(
                    {
                        "kind": "trace_request",
                        "channel": channel,
                        "event_id": uuid.uuid4().hex,
                        "diagnostic_id": args.get("diagnostic_id", uuid.uuid4().hex),
                        "packet_id": packet.id,
                        "target": dest,
                        "sender": node_id(self.iface.myInfo.my_node_num, broadcast=False),
                        "time": requested_at,
                        "timeout": args.get("trace_timeout", 60),
                        "label": args.get("label", ""),
                    }
                )
            return {
                "packet_id": packet.id,
                "status": "requested",
                "to": dest,
                **(
                    {"diagnostic_id": args.get("diagnostic_id")}
                    if operation == "traceroute"
                    else {}
                ),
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
            except (OSError, ValueError, RuntimeError, TypeError, AttributeError):
                pass
            self.mqtt_client = None
        for callback, topic in self.subscriptions:
            pub.unsubscribe(callback, topic)
        if self.iface:
            self.iface.close()
