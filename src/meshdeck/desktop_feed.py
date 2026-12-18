"""Export an allowlisted station view for the isolated Meshtastic desktop."""

import os
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from meshtastic.protobuf import mesh_pb2 as pb

from meshdeck.diagnostics import finite
from meshdeck.station_history import NODE, point, unpack


def clean(value, size):
    return (
        "".join(c for c in str(value or "") if c.isprintable())
        .encode()[:size]
        .decode(errors="ignore")
    )


def frame(message):
    payload = message.SerializeToString()
    if not 0 < len(payload) <= 512:
        raise ValueError("Invalid desktop frame")
    return bytes.fromhex("94c3") + len(payload).to_bytes(2, "big") + payload


def build(db, name, local):
    scope = "radio:" + local
    nodes = {local: {}}
    for n, raw in db.execute(
        "SELECT node,record FROM node_archive WHERE scope=? ORDER BY updated DESC LIMIT 500",
        (scope,),
    ):
        if NODE.fullmatch(n) and 0 < int(n[1:], 16) < 0xFFFFFFFF:
            nodes[n] = unpack(raw)
    packets = {}
    for n, at, ms in db.execute(
        "SELECT node,observed,measurements FROM network_observations WHERE scope=? "
        "AND kind='telemetry' "
        "ORDER BY observed DESC LIMIT 5000",
        (scope,),
    ):
        if n in nodes and n not in packets:
            metrics = unpack(ms).get("deviceMetrics")
            if isinstance(metrics, dict):
                packets[n] = (at, metrics)
    out = [
        frame(
            pb.FromRadio(
                my_info=pb.MyNodeInfo(my_node_num=int(local[1:], 16), nodedb_count=len(nodes))
            )
        )
    ]
    for n, r in nodes.items():
        label = (name.title() + " · MeshDeck mirror") if n == local else r.get("name") or n
        item = pb.NodeInfo(num=int(n[1:], 16))
        item.user.id = n
        item.user.long_name = clean(label, 39)
        item.user.short_name = clean(r.get("short_name") or n[-4:], 4)
        if finite(r.get("last_heard")) and 0 < r["last_heard"] < 2**32:
            item.last_heard = int(r["last_heard"])
        if finite(r.get("snr")) and -100 < r["snr"] < 100:
            item.snr = r["snr"]
        if pos := point(r.get("position"), False):
            item.position.latitude_i = round(pos[0] * 1e7)
            item.position.longitude_i = round(pos[1] * 1e7)
        if n in packets:
            _, m = packets[n]
            for k, field, limit in (
                ("batteryLevel", "battery_level", 101),
                ("voltage", "voltage", 100),
                ("channelUtilization", "channel_utilization", 100),
                ("airUtilTx", "air_util_tx", 100),
            ):
                v = m.get(k)
                if finite(v) and 0 <= v <= limit:
                    setattr(item.device_metrics, field, int(v) if k == "batteryLevel" else v)
        out.append(frame(pb.FromRadio(node_info=item)))
    return b"".join(out)


def main():
    from meshdeck.live_ui import station_ids

    path = Path.home() / ".local/share/meshdeck/history.sqlite3"
    folder = Path("/var/lib/meshdeck-feed")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        for name, n in station_ids().items():
            payload = build(db, name, n)
            with tempfile.NamedTemporaryFile(dir=folder, delete=False) as f:
                f.write(payload)
                os.fchmod(f.fileno(), 0o640)
            os.replace(f.name, folder / name)


if __name__ == "__main__":
    main()
