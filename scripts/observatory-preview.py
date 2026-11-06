#!/usr/bin/env python3
"""Disposable loopback-only UI preview using synthetic records. No radio connection."""

import ipaddress
import tempfile
import time
from pathlib import Path

import uvicorn

from meshdeck.storage import Store
from meshdeck.web import create_app
from meshdeck.web_data import ObservatoryData


class LocalPreview:
    def allowed(self, request):
        return bool(request.client and ipaddress.ip_address(request.client.host).is_loopback)


def seed(root):
    now = time.time()
    store = Store(root)
    source, scope = "!00000001", "demo:observatory"
    names = [
        "North station",
        "Window relay",
        "Mobile station",
        "Porch relay",
        "Ridge listener",
        "East trail",
        "Workshop",
        "Creek station",
        "West junction",
        "South relay",
        "Cedar point",
        "Hilltop",
        "Park station",
        "Old road",
        "Valley relay",
        "Garden node",
    ]
    nodes = [
        dict(
            id=f"!{i + 1:08x}",
            name=name,
            local=i == 0,
            last_heard=now - (i * i * 89),
            position=dict(
                latitude=38.21 + ((i * 7) % 13 - 6) * 0.008,
                longitude=-84.56 + ((i * 11) % 17 - 8) * 0.009,
            ),
            metrics=dict(
                batteryLevel=101 if i % 4 == 0 else 90 - i * 3,
                voltage=4.15 - i * 0.02,
                channelUtilization=6.2,
                airUtilTx=0.7,
                uptimeSeconds=90000,
            ),
            snr=4 - i,
            rssi=-95 - i,
            hops=i % 4,
        )
        for i, name in enumerate(names)
    ]
    labels = ["Indoor/window baseline", "Solar M6 on porch post", "Solar M6 with upgraded antenna"]
    for index in range(90):
        node = nodes[1 + index % 15]
        at = now - ((90 - index) * 180)
        label = labels[index // 30]
        ident = f"preview-{index}"
        store.record(
            scope,
            dict(
                kind="trace_request",
                diagnostic_id=ident,
                packet_id=index + 1,
                sender=source,
                target=node["id"],
                time=at,
                timeout=60,
                label=label,
            ),
        )
        if index % 5 != 0:
            data = dict(snrTowards=[-8 + index % 12], snrBack=[-12 + index % 8])
            if index % 3 == 0:
                data = dict(route=[4, 5], routeBack=[4], snrTowards=[4, -12, 8], snrBack=[-4, 0])
            if index % 11 == 0:
                data = dict(route=[0xFFFFFFFF], snrTowards=[-128, 8])
            store.record(
                scope,
                dict(
                    kind="traceroute",
                    event_id=f"r-{index}",
                    request_id=index + 1,
                    sender=node["id"],
                    target=source,
                    time=at + 12 + index % 9,
                    observed_at=at + 12 + index % 9,
                    data=data,
                    simulated=True,
                    snr=-3,
                    rssi=-112,
                ),
            )
        else:
            store.record(
                scope,
                dict(
                    kind="ack",
                    event_id=f"a-{index}",
                    request_id=index + 1,
                    sender=source,
                    target=source,
                    time=at + 3,
                    observed_at=at + 3,
                    error="NONE",
                ),
            )
    for i, node in enumerate(nodes):
        store.record(
            scope,
            dict(
                kind="telemetry",
                event_id=f"t-{i}",
                sender=node["id"],
                observed_at=node["last_heard"],
                time=node["last_heard"],
                data={"time": node["last_heard"] - 1, "deviceMetrics": node["metrics"]},
                simulated=True,
            ),
        )
    store.close()
    return dict(
        scope=scope,
        local_id=source,
        connected=True,
        demo=True,
        nodes=nodes,
        mqtt_proxy="simulated",
        snapshot_at=now,
    )


def main():
    with tempfile.TemporaryDirectory(prefix="meshdeck-preview-") as tmp:
        root = Path(tmp)
        snapshot = seed(root)
        data = ObservatoryData(
            root / "history.sqlite3", root / "unused.sock", snapshot_reader=lambda p: snapshot
        )
        uvicorn.run(
            create_app(data, LocalPreview()),
            host="127.0.0.1",
            port=8876,
            proxy_headers=False,
            access_log=False,
        )


if __name__ == "__main__":
    main()
