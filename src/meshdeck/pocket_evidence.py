"""Historical Pocket evidence. No collector, control socket or network access."""

import datetime as dt
import json
import zlib
from zoneinfo import ZoneInfo


def packet(raw):
    start, limit = raw.get("hop_start"), raw.get("hop_limit")
    relay = raw.get("relay_node")
    hops = None
    if type(start) is int and type(limit) is int and 0 <= limit <= start <= 7 and start > 0:
        hops = start - limit
    return dict(
        origin=raw.get("source", raw.get("addr")),
        receiver=raw.get("receiver_node"),
        packet=raw.get("packet_id"),
        relay=f"0x{relay:02X}" if type(relay) is int and 0 <= relay <= 255 else None,
        hops=hops,
        start=start,
        limit=limit,
        rssi=raw.get("rssi"),
        snr=raw.get("snr"),
        mqtt=raw.get("via_mqtt"),
        arrival=raw.get("arrival_phase"),
        classification=raw.get("class"),
    )


def describe(p):
    def val(k):
        return "unknown" if p[k] is None else str(p[k])

    return (
        f"Origin {val('origin')} · packet {val('packet')} · receiver {val('receiver')} · "
        f"relay byte {val('relay')} · hops used {val('hops')} "
        f"(start {val('start')}, left {val('limit')}) · "
        f"last link {val('rssi')} dBm / {val('snr')} dB SNR · MQTT {val('mqtt')} · "
        f"arrival {val('arrival')} · {val('classification')}"
    )


def enrich(db, rows):
    previous = {}
    for row in reversed(rows):
        if row["source"] not in ("USB receiving radio", "LoRa"):
            continue
        block, offset, cursor = db.execute(
            "SELECT b.data,r.offset,r.cursor FROM reading r JOIN block b ON b.id=r.block "
            "WHERE r.id=?",
            (row["id"],),
        ).fetchone()
        rec = json.loads(zlib.decompress(block).splitlines()[offset])
        if rec["record_id"] != row["installation"] + "/" + str(cursor):
            raise ValueError("Journal identity mismatch")
        measurement = rec.get("measurement", {})
        p = packet(measurement.get("retained_original", measurement))
        row["link"] = p
        if row["source"] == "LoRa":
            row["evidence"] = "Normalized observation · excluded from USB totals · " + describe(p)
            continue
        key = (row["installation"], row["receiver"], p["origin"])
        before = previous.get(key)
        row["evidence"] = describe(p)
        if (
            p["origin"]
            and row["receiver"]
            and p["mqtt"] is False
            and p["classification"] == "fresh"
        ):
            if before and any(
                before[k] is not None and p[k] is not None and before[k] != p[k]
                for k in ("relay", "hops")
            ):
                row["evidence"] += f" · Path evidence changed since packet {before['packet']}"
            previous[key] = p


def stamp(t):
    if not t:
        return "unknown"
    return dt.datetime.fromtimestamp(t / 1000, ZoneInfo("America/New_York")).strftime(
        "%Y-%m-%d %H:%M:%S ET"
    )


def experiments(db, installation, session):
    if not session or not installation:
        return []
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='context'").fetchone():
        return []
    output = []
    for (body,) in db.execute(
        "SELECT body FROM context WHERE installation=? AND kind='receipt' AND ident GLOB "
        "'isolation/v1/*'",
        (installation,),
    ):
        test = json.loads(json.loads(body)["row"])
        if test["session"] != session:
            continue
        marks = test["marks"]
        for i, m in enumerate(marks):
            line = stamp(m["at"]) + " · " + m["label"]
            if i + 1 < len(marks):
                count = db.execute(
                    """SELECT count(*) FROM reading WHERE installation=? AND session=?
                    AND source='Bluetooth LE' AND category='advertisement'
                    AND journal>=? AND journal<? AND rssi IS NOT NULL""",
                    (installation, session, m["at"], marks[i + 1]["at"]),
                ).fetchone()[0]
                line += f" · {count} BLE observations across all addresses"
            output.append(line)
    return output
