"""Receiver-specific signal reports for an already authorized radio check."""

import json
import logging
import sqlite3

from meshdeck.diagnostics import classify_rf_evidence, finite

logger = logging.getLogger(__name__)

# Both observers stamp receipt on the same station clock. Do not compare the
# radios' independent packet clocks, wait for a retry, or trigger a probe.
PAIR_SECONDS = 10


def _solar_copy(store, scope, event, hops):
    stamp = event.get("observed_at")
    pid = event.get("packet_id")
    channel = event.get("channel")
    if (
        not finite(stamp)
        or type(pid) is not int
        or not 0 < pid < 2**32
        or type(channel) is not int
        or not 0 <= channel <= 7
        or not event.get("target")
        or not event.get("sender")
        or event.get("simulated")
        or event.get("via_mqtt")
    ):
        return None
    with store.lock:
        rows = store.db.execute(
            "SELECT evidence FROM network_observations "
            "WHERE scope=? AND node=? AND observed BETWEEN ? AND ? "
            "AND kind='packet' LIMIT 33",
            (scope, event["sender"], stamp - PAIR_SECONDS, stamp),
        ).fetchall()
    if len(rows) > 32:
        return None
    hits = []
    for (body,) in rows:
        other = json.loads(body)
        if (
            isinstance(other, dict)
            and type(other.get("packet_id")) is int
            and other["packet_id"] == pid
            and other.get("sender") == event["sender"]
        ):
            hits.append(other)
    if len(hits) != 1:
        return None
    other = hits[0]
    rf = classify_rf_evidence(other)
    if (
        other.get("target") != event["target"]
        or type(other.get("channel")) is not int
        or other["channel"] != channel
        or other.get("via_mqtt")
        or not rf["rf_reception"]
        or rf["hop_start"] != event["hop_start"]
        or rf["hops_traversed"] is None
        or rf["hops_traversed"] >= hops
        or not any(finite(other.get(k)) for k in ("snr", "rssi"))
    ):
        return None
    return other


def _leg(hops):
    if hops is None:
        return "last hop (hops unknown)"
    if hops == 0:
        return "RF direct"
    return f"last hop ({hops} hop{'s' if hops != 1 else ''})"


def signal_report(store, fleet, scope, event):
    """Prefer a matching upstream measurement. Never infer the relay from its byte."""
    rf = classify_rf_evidence(event)
    if rf["mqtt_assisted"]:
        return "MQTT only, not heard over radio"
    if not rf["rf_reception"]:
        return "Transport unknown, hops unknown"
    ids = getattr(fleet, "ids", {})
    primary = ids.get("rook")
    solar = ids.get("solar")
    paired = primary and scope == "radio:" + primary and solar and primary != solar
    label = "Rook" if paired else "Local"
    hops = rf["hops_traversed"]
    source = event
    if paired and rf["relayed_rf"] and getattr(fleet, "state", None) == "connected":
        try:
            source = _solar_copy(store, "radio:" + solar, event, hops) or event
        except (sqlite3.Error, ValueError, TypeError, OverflowError) as exc:
            logger.warning("Secondary signal lookup unavailable (%s)", type(exc).__name__)
    if source is not event:
        label = "Solar"
        hops = classify_rf_evidence(source)["hops_traversed"]
    parts = [f"{label} {_leg(hops)}"]
    snr, rssi = source.get("snr"), source.get("rssi")
    if finite(snr):
        level = f"{snr:+.2f}".removesuffix("0")
        parts.append(f"SNR {level}dB")
    if finite(rssi):
        parts.append(f"RSSI {rssi:g}dBm")
    if len(parts) == 1:
        parts.append("Levels unavailable")
    if source is not event:
        count = rf["hops_traversed"]
        parts.append(f"Rook {count} hop{'s' if count != 1 else ''}")
    if source is event and paired and rf["relayed_rf"]:
        parts.append("Solar unavailable")
    return " · ".join(parts)
