"""Nonsecret radio metadata for the cockpit and allowlisted telemetry collector."""

import base64
import hashlib
import math
import time

from meshdeck.model import node_id


def public_identity(user):
    try:
        key = user.get("publicKey", "")
        key = key if isinstance(key, bytes) else base64.b64decode(key, validate=True)
        if len(key) == 32 and any(key):
            return {
                "has_public_key": True,
                "public_key_fingerprint": hashlib.sha256(key).hexdigest(),
            }
    except (ValueError, TypeError):
        pass
    return {"has_public_key": False, "public_key_fingerprint": None}


def remember_signal(radio, packet):
    try:
        ident = node_id(packet.get("fromId") or packet.get("from"), broadcast=False)
        signal = {}
        for source, target in (("rxSnr", "snr"), ("rxRssi", "rssi")):
            value = packet.get(source)
            if type(value) in (int, float) and math.isfinite(value):
                signal[target] = value
        # No signal fields means no evidence this is a recent physical reception.
        if not signal:
            return
        stamp = packet.get("rxTime")
        signal["last_heard"] = stamp if type(stamp) is int and stamp > 0 else time.time()
        if not hasattr(radio, "signal_cache"):
            radio.signal_cache = {}
        radio.signal_cache.pop(ident, None)
        radio.signal_cache[ident] = signal
        if len(radio.signal_cache) > 256:
            radio.signal_cache.pop(next(iter(radio.signal_cache)))
    except (ValueError, TypeError, KeyError):
        pass


def mqtt_proxy_state(radio):
    client = getattr(radio, "mqtt_client", None)
    if client is not None:
        try:
            return "connected" if client.is_connected() else "disconnected"
        except (AttributeError, TypeError):
            return "unknown"
    try:
        mqtt = radio.iface.localNode.moduleConfig.mqtt
        return "disconnected" if mqtt.enabled and mqtt.proxy_to_client_enabled else "disabled"
    except AttributeError:
        return "unknown"
