"""Read models and analytics shared by terminal and optional web clients.

Pure calculations: no radio access, no database writes, no station constants.
"""

from __future__ import annotations

import math
from statistics import median

from meshdeck.diagnostics import SUCCESS, finite, transport
from meshdeck.presentation import _coordinates

DEVICE_METRICS = ("batteryLevel", "voltage", "channelUtilization", "airUtilTx", "uptimeSeconds")


def power_state(metrics):
    level = metrics.get("batteryLevel")
    return {
        "battery_percent": level if finite(level) and 0 <= level <= 100 else None,
        "external_power": True if level == 101 else None,
        "voltage": metrics.get("voltage") if finite(metrics.get("voltage")) else None,
        "reported_battery_level": level if finite(level) else None,
    }


def power_text(metrics):
    state = power_state(metrics)
    if state["external_power"]:
        return "External power (charge unknown)"
    value = state["battery_percent"]
    return f"{value:g}%" if value is not None else "Unknown"


def safe_snapshot(snapshot, connected=None):
    """Positive allowlist; config, keys, shell state and messages cannot cross this boundary."""
    nodes = []
    for node in snapshot.get("nodes", []):
        item = {
            k: node[k]
            for k in ("id", "name", "short_name", "hardware")
            if isinstance(node.get(k), str)
        }
        if "id" not in item:
            continue
        item.update({k: node.get(k) is True for k in ("local", "ignored", "favorite")})
        item.update(
            {k: node[k] for k in ("last_heard", "snr", "rssi", "hops") if finite(node.get(k))}
        )
        metrics = node.get("metrics") or {}
        item["metrics"] = {k: metrics[k] for k in DEVICE_METRICS if finite(metrics.get(k))}
        item["power"] = power_state(item["metrics"])
        coords = _coordinates(node.get("position"))
        item["position"] = dict(latitude=coords[0], longitude=coords[1]) if coords else {}
        if finite((node.get("position") or {}).get("time")):
            item["position"]["time"] = node["position"]["time"]
        nodes.append(item)
    return {
        "scope": snapshot.get("scope"),
        "local_id": snapshot.get("local_id"),
        "connected": bool(snapshot.get("connected") if connected is None else connected),
        "demo": snapshot.get("demo") is True,
        "nodes": nodes,
        "mqtt_proxy": snapshot.get("mqtt_proxy", "Unknown"),
        "snapshot_at": snapshot.get("snapshot_at"),
        "monitoring_status": snapshot.get("monitoring_status", "Unknown"),
    }


def distance_km(base, node):
    a, b = _coordinates(base), _coordinates(node)
    if a is None or b is None:
        return None
    x, y, u, v = map(math.radians, (*a, *b))
    h = math.sin((u - x) / 2) ** 2 + math.cos(x) * math.cos(u) * math.sin((v - y) / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(min(1, max(0, h))))


def node_rows(nodes, history, observations, window, now):
    base = next((n.get("position", {}) for n in nodes if n.get("local")), {})
    result = []
    for node in nodes:
        ident = node["id"]
        observation = observations.get(ident, {})
        h = [r for r in history if r["destination"] == ident]
        last = max(
            (
                x
                for x in [
                    node.get("last_heard"),
                    observation.get("observed_at"),
                ]
                if finite(x)
            ),
            default=0,
        )
        recent = 0 <= now - last <= window if last else False
        successes = [r for r in h if r["state"] in SUCCESS]
        start, limit = observation.get("hop_start"), observation.get("hop_limit")
        lora = transport(observation).startswith("LoRa reception")
        valid_hops = type(start) is int and type(limit) is int and 0 <= limit <= start <= 7
        observed_recent = finite(observation.get("observed_at")) and (
            0 <= now - observation["observed_at"] <= window
        )
        reception = (
            ("Direct indication" if start == limit else "Relayed indication")
            if (observed_recent and lora and valid_hops)
            else "Unknown"
        )
        if observed_recent and transport(observation) == "MQTT-assisted":
            reception = "MQTT-reported"
        result.append(
            dict(
                node,
                age=now - last if last else None,
                recent=recent,
                reception=reception,
                history=h,
                success=successes[0] if successes else None,
                state=h[0]["state"] if h else "Known",
                last_tested=h[0]["requested"] if h else None,
                distance=distance_km(base, node.get("position", {})),
            )
        )
    return result


def session_comparisons(history):
    """Explicit denominators; unfinished tests never count as completed failures."""
    groups = {}
    for row in history:
        groups.setdefault((row["label"], row["destination"]), []).append(row)
    result = []
    for (label, destination), rows in sorted(groups.items()):
        successful = [r for r in rows if r["state"] in SUCCESS]
        # State is already derived at the caller's review time.
        pending = sum(r["state"] in {"submitted", "acknowledged"} for r in rows)
        settled = len(rows) - pending

        def mid(values):
            values = [v for v in values if finite(v)]
            return median(values) if values else None

        def weakest(row):
            values = [v for v in (row.get("forward") or {}).get("snr_db", []) if finite(v)]
            return min(values) if values else None

        result.append(
            {
                "label": label,
                "destination": destination,
                "tests": len(rows),
                "responses": len(successful),
                "pending": pending,
                "settled": settled,
                "response_fraction": len(successful) / settled if settled else None,
                "median_seconds": mid(r["elapsed"] for r in successful),
                "median_min_forward_snr": mid(weakest(r) for r in successful),
                "median_forward_links": mid(
                    (r.get("forward") or {}).get("hops") for r in successful
                ),
                "median_return_links": mid((r.get("back") or {}).get("hops") for r in successful),
                "last_response": max((r["response_time"] for r in successful), default=None),
            }
        )
    return result


def overview(nodes, history):
    successes = [r for r in history if r["state"] in SUCCESS]
    return {
        "known": len(nodes),
        "recent": sum(n["recent"] for n in nodes),
        "direct": sum(n["reception"] == "Direct indication" for n in nodes),
        "relayed": sum(n["reception"] == "Relayed indication" for n in nodes),
        "mqtt": sum(n["reception"] == "MQTT-reported" for n in nodes),
        "responding_nodes": len({r["destination"] for r in successes}),
        "rf_verified": sum(r.get("rf_verified", False) for r in successes),
        "responses": len(successes),
        "tests": len(history),
        "pending": sum(r["state"] in {"submitted", "acknowledged"} for r in history),
        "unconfirmed": sum(r["state"] in {"timed-out", "unconfirmed"} for r in history),
        "complete_routes": sum(r["route_complete"] for r in successes),
    }
