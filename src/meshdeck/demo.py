"""A deterministic simulated radio and rich demo store fixture; never opens a device or network connection."""  # noqa: E501

from __future__ import annotations

import json
import math
import secrets
import threading
import time
from types import SimpleNamespace

from meshtastic.protobuf import channel_pb2, localonly_pb2, mesh_pb2, portnums_pb2

from meshdeck.model import BROADCAST, ConnectionSpec, node_id
from meshdeck.radio import Radio

DEMO_BASE_TIME = 1794440000.0

DEMO_NODE_SPECS = [
    (0x12340001, "Frankenstein (demo)", "FRNK", 0.1000, 0.1000, 92, 0, 10, 8.5),
    (0x12340002, "Trail node (demo)", "TRL", 0.1100, 0.1100, 74, 1, 40, 5.5),
    (0x12340003, "Hill relay (demo)", "HILL", 0.0900, 0.0900, 100, 2, 80, 2.5),
] + [
    (
        0x12340000 + i,
        f"Mesh Node {i:02d} (demo)",
        f"M{i:02d}",
        round(0.1000 + 0.008 * math.cos(i * 0.5), 4),
        round(0.1000 + 0.008 * math.sin(i * 0.5), 4),
        50 + (i * 7) % 51,
        i % 5,
        (i * 300) if i <= 20 else ((i - 18) * 43200),
        round(9.0 - (i % 5) * 3.5 - (i % 3) * 1.2, 1),
    )
    for i in range(4, 41)
]


def seed_demo_store(store, scope: str = "demo:frankenstein", *, now: float | None = None) -> dict:
    """Populate a demo Store with 2 conversations (sent/ack/failed/received), responded & timed-out traces, paused sweep, and do-next evidence."""  # noqa: E501
    now = float(now) if now is not None else time.time()
    with store.lock, store.db:
        # 1. Two conversations: Channel 0 (# LongFast) and DM with !12340002 (@ Trail node)
        msgs = [
            (
                scope,
                90001,
                "!12340002",
                BROADCAST,
                0,
                "Anyone copy on LongFast from the north ridge?",
                "in",
                "received",
                now - 1800,
                None,
                0,
                5.5,
                -78.0,
            ),
            (
                scope,
                90002,
                "!12340001",
                BROADCAST,
                0,
                "Copy Trail node! Reading you +5.5 dB at base.",
                "out",
                "acknowledged",
                now - 1740,
                90001,
                0,
                None,
                None,
            ),
            (
                scope,
                90003,
                "!12340003",
                BROADCAST,
                0,
                "Hill relay online on solar battery.",
                "in",
                "received",
                now - 900,
                None,
                0,
                2.5,
                -88.0,
            ),
            (
                scope,
                90004,
                "!12340001",
                BROADCAST,
                0,
                "Afternoon mesh check — status green.",
                "out",
                "queued",
                now - 45,
                None,
                0,
                None,
                None,
            ),
            (
                scope,
                90005,
                "!12340002",
                "!12340001",
                0,
                "Direct check from trail marker 4.",
                "in",
                "received",
                now - 1200,
                None,
                1,
                6.0,
                -74.0,
            ),
            (
                scope,
                90006,
                "!12340001",
                "!12340002",
                0,
                "Confirmed direct DM delivery.",
                "out",
                "acknowledged",
                now - 1150,
                90005,
                1,
                None,
                None,
            ),
            (
                scope,
                90007,
                "!12340001",
                "!12340002",
                0,
                "Testing low-power hop to valley.",
                "out",
                "failed: MAX_RETRANSMIT",
                now - 600,
                None,
                1,
                None,
                None,
            ),
        ]
        for sc, pid, snd, tgt, ch, txt, dirc, st, ts, rep_id, pki, snr, rssi in msgs:
            store.db.execute(
                "INSERT OR REPLACE INTO messages VALUES (?,?,?,?,?,?,?,?,?,?)",
                (sc, pid, snd, tgt, ch, txt, dirc, st, ts, rep_id),
            )
            store.db.execute(
                "INSERT OR REPLACE INTO message_metadata VALUES (?,?,?,?,?,?)",
                (sc, pid, snd, pki, snr, rssi),
            )

        # 2. Responded route test (!12340002) and timed-out route test (!12340004)
        req1_sub = {
            "kind": "trace_request",
            "diagnostic_id": "demo-trace-responded",
            "packet_id": 80001,
            "sender": "!12340001",
            "target": "!12340002",
            "time": now - 500,
            "timeout": 60.0,
            "label": "Demo Ridge Check",
        }
        store.db.execute(
            "INSERT OR REPLACE INTO diagnostic_requests VALUES (?,?,?,?,?,?,?,?,?)",
            (
                scope,
                "demo-trace-responded",
                80001,
                "!12340002",
                "!12340001",
                now - 500,
                now - 440,
                "Demo Ridge Check",
                json.dumps(req1_sub),
            ),
        )
        ev1 = {
            "kind": "traceroute",
            "event_id": "demo-tr-ev-1",
            "packet_id": 80002,
            "request_id": 80001,
            "sender": "!12340002",
            "target": "!12340001",
            "time": now - 494,
            "observed_at": now - 494,
            "transport": "TRANSPORT_LORA",
            "via_mqtt": False,
            "hop_start": 3,
            "hop_limit": 2,
            "snr": 5.5,
            "rssi": -76,
            "data": {
                "route": [0x12340003],
                "snrTowards": [24, 18],
                "routeBack": [0x12340003],
                "snrBack": [20, 22],
            },
        }
        store.db.execute(
            "INSERT OR REPLACE INTO diagnostic_events VALUES (?,?,?,?,?)",
            (scope, "demo-tr-ev-1", 80001, now - 494, json.dumps(ev1)),
        )

        req2_sub = {
            "kind": "trace_request",
            "diagnostic_id": "demo-trace-timeout",
            "packet_id": 80003,
            "sender": "!12340001",
            "target": "!12340004",
            "time": now - 400,
            "timeout": 60.0,
            "label": "Demo Ridge Check",
        }
        store.db.execute(
            "INSERT OR REPLACE INTO diagnostic_requests VALUES (?,?,?,?,?,?,?,?,?)",
            (
                scope,
                "demo-trace-timeout",
                80003,
                "!12340004",
                "!12340001",
                now - 400,
                now - 340,
                "Demo Ridge Check",
                json.dumps(req2_sub),
            ),
        )

        # 3. Paused sweep (12 completed, 28 remaining)
        sweep_targets = [
            {
                "node": f"!{0x12340000 + i:08x}",
                "name": f"Mesh Node {i:02d} (demo)",
                "state": "done" if i <= 13 else "queued",
                "result": "responded" if i <= 5 else ("timed-out" if i <= 13 else None),
            }
            for i in range(2, 42)
        ]
        sweep_job = {
            "ident": "demo-paused-sweep",
            "scope": scope,
            "state": "paused",
            "created": now - 3600,
            "updated": now - 300,
            "options": {
                "label": "Demo Closest-Out Sweep",
                "interval": 60,
                "hops": 3,
                "channel": 0,
                "trace_timeout": 60,
                "limit": 250,
            },
            "targets": sweep_targets,
            "next_at": 0,
            "phase": "User pause; 12 of 40 completed.",
        }
        store.db.execute(
            "INSERT OR REPLACE INTO diagnostic_sweeps VALUES (?,?,?,?,?,?)",
            ("demo-paused-sweep", scope, "paused", now - 3600, now - 300, json.dumps(sweep_job)),
        )

        # 4. Backbone links and frontier observations so next_actions() has Do-Next lines
        for idx in range(4):
            store.db.execute(
                "INSERT OR REPLACE INTO mesh_links VALUES (?,?,?,?,?,?,?,?)",
                (
                    scope,
                    f"demo-lk-a-{idx}",
                    "!12340001",
                    "!12340003",
                    "traceroute",
                    -9.0,
                    -95.0,
                    now - 200 * (idx + 1),
                ),
            )
            store.db.execute(
                "INSERT OR REPLACE INTO mesh_links VALUES (?,?,?,?,?,?,?,?)",
                (
                    scope,
                    f"demo-lk-b-{idx}",
                    "!12340003",
                    "!12340002",
                    "traceroute",
                    4.5,
                    -80.0,
                    now - 200 * (idx + 1),
                ),
            )
        for i in (4, 5, 6):
            nid = f"!{0x12340000 + i:08x}"
            ev_f = {
                "transport": "TRANSPORT_LORA",
                "via_mqtt": False,
                "hop_start": 3,
                "hop_limit": 3 - (i % 2),
                "observed_at": now - 300 * i,
                "snr": 3.0,
            }
            store.db.execute(
                "INSERT OR REPLACE INTO diagnostic_observations VALUES (?,?,?,?)",
                (scope, nid, now - 300 * i, json.dumps(ev_f)),
            )
    return {"scope": scope, "seeded": True}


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
        now_ts = int(time.time())
        nodes = {}
        for number, name, short, lat, lon, battery, hops, age_s, snr in DEMO_NODE_SPECS:
            nodes[number] = {
                "num": number,
                "user": {
                    "id": node_id(number),
                    "longName": name,
                    "shortName": short,
                    "hwModel": "SIMULATED",
                },
                "lastHeard": now_ts - age_s,
                "hopsAway": hops,
                "snr": snr,
                "position": {"latitude": lat, "longitude": lon},
                "deviceMetrics": {
                    "batteryLevel": battery,
                    "voltage": round(3.85 + (battery % 35) * 0.01, 2),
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
                "position": {"latitudeI": 1100000, "longitudeI": 1100000},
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
