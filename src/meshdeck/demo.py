"""A deterministic simulated radio; never opens a device or network connection."""

from __future__ import annotations

import secrets
import threading
import time
from types import SimpleNamespace

from meshtastic.protobuf import channel_pb2, localonly_pb2, mesh_pb2, portnums_pb2

from meshdeck.model import ConnectionSpec, node_id
from meshdeck.radio import Radio


class DemoRadio(Radio):
    def __init__(self, spec: ConnectionSpec, emit):
        self.spec, self.emit = spec, emit
        self.connected = True
        self.timers = []
        self.counter = secrets.randbelow(0x7FFFFFFF)
        config = localonly_pb2.LocalConfig()
        config.lora.region = 1
        config.lora.hop_limit = 3
        config.lora.use_preset = True
        config.device.role = 0
        modules = localonly_pb2.LocalModuleConfig()
        channels = [channel_pb2.Channel(index=i) for i in range(8)]
        channels[0].role = channel_pb2.Channel.PRIMARY
        channels[0].settings.name = "LongFast"
        channels[0].settings.psk = b"\x01"
        channels[1].role = channel_pb2.Channel.SECONDARY
        channels[1].settings.name = "Field"
        channels[1].settings.psk = b"d" * 32
        local = SimpleNamespace(
            nodeNum=0x12340001, localConfig=config, moduleConfig=modules, channels=channels
        )
        local.getChannelByChannelIndex = lambda i: channels[i] if 0 <= i < 8 else None
        local.writeConfig = lambda group: None
        local.writeChannel = lambda index: None
        local.setOwner = lambda **kwargs: None
        local.setFavorite = local.removeFavorite = lambda node: None
        local.setIgnored = local.removeIgnored = lambda node: None
        local.setFixedPosition = lambda *args: None
        local.reboot = local.shutdown = lambda secs: None
        nodes = {}
        for number, name, short, lat, lon, battery, hops in [
            (0x12340001, "Frankenstein (demo)", "FRNK", 38.2098, -84.5588, 92, 0),
            (0x12340002, "Trail node (demo)", "TRL", 38.246, -84.52, 74, 1),
            (0x12340003, "Hill relay (demo)", "HILL", 38.181, -84.61, 100, 2),
        ]:
            nodes[number] = {
                "num": number,
                "user": {
                    "id": node_id(number),
                    "longName": name,
                    "shortName": short,
                    "hwModel": "SIMULATED",
                },
                "lastHeard": int(time.time()) - hops * 40,
                "hopsAway": hops,
                "snr": 8.5 - hops * 3,
                "position": {"latitude": lat, "longitude": lon},
                "deviceMetrics": {
                    "batteryLevel": battery,
                    "voltage": 4.08,
                    "channelUtilization": 4.2,
                    "airUtilTx": 0.6,
                },
            }
        self.iface = SimpleNamespace(
            myInfo=mesh_pb2.MyNodeInfo(my_node_num=local.nodeNum),
            metadata=None,
            localNode=local,
            nodesByNum=nodes,
            sendText=self._send_text,
            sendData=self._send_data,
        )

    def snapshot(self):
        result = super().snapshot()
        result.update(
            scope="demo:frankenstein",
            demo=True,
            metadata={"firmware_version": "SIMULATED — no radio connected"},
        )
        return result

    def later(self, event):
        timer = threading.Timer(0.15, lambda: self.emit(event))
        timer.daemon = True
        self.timers.append(timer)
        timer.start()

    def _packet(self):
        self.counter += 1
        return mesh_pb2.MeshPacket(id=self.counter)

    def _send_text(self, text, **kwargs):
        packet = self._packet()
        self.later(
            {
                "kind": "message",
                "packet_id": packet.id + 100000,
                "sender": "!12340002",
                "target": kwargs["destinationId"]
                if kwargs["destinationId"] == "^all"
                else "!12340001",
                "channel": kwargs["channelIndex"],
                "text": "Demo reply: message received.",
                "direction": "in",
                "status": "simulated",
                "time": time.time() + 0.1,
            }
        )
        return packet

    def _send_data(self, message, **kwargs):
        packet = self._packet()
        kind = {
            portnums_pb2.TELEMETRY_APP: "telemetry",
            portnums_pb2.TRACEROUTE_APP: "traceroute",
            portnums_pb2.POSITION_APP: "position",
        }.get(kwargs["portNum"])
        if kind:
            data = {
                "telemetry": {"deviceMetrics": {"batteryLevel": 74, "voltage": 3.98}},
                "traceroute": {
                    "route": [0x12340003],
                    "snrTowards": [24, 18],
                    "routeBack": [],
                    "snrBack": [20],
                },
                "position": {"latitudeI": 382460000, "longitudeI": -845200000},
            }[kind]
            self.later(
                {
                    "kind": kind,
                    "request_id": packet.id,
                    "sender": kwargs["destinationId"],
                    "target": "!12340001",
                    "time": time.time(),
                    "data": data,
                    "simulated": True,
                }
            )
        return packet

    def call(self, operation, args):
        if operation == "send":
            emit = self.emit

            def simulated(event):
                event["status"] = "simulated"
                emit(event)

            self.emit = simulated
            try:
                result = super().call(operation, args)
            finally:
                self.emit = emit
            result["status"] = "simulated"
            return result
        result = super().call(operation, args)
        if operation not in {
            "snapshot",
            "config_preview",
            "telemetry",
            "traceroute",
            "position_request",
        }:
            result["status"] = "simulated; no radio changed"
        return result

    def close(self):
        for timer in self.timers:
            timer.cancel()
        self.connected = False
