"""Read models and analytics shared by terminal and optional web clients.

Pure calculations: no radio access, no database writes, no station constants.
"""

from __future__ import annotations

import math
import time
from statistics import median

from meshdeck.diagnostics import SUCCESS, classify_rf_evidence, finite, transport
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
    result.sort(
        key=lambda n: (
            0 if n.get("local") else 1,
            1 if str(n.get("name") or n["id"]).startswith("!") else 0,
            str(n.get("name") or n["id"]).lower(),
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


def recently_heard_count(
    nodes: list[dict],
    observations: dict | None = None,
    window: float = 3600,
    now: float | None = None,
) -> int:
    """Defect #2: Single canonical 'heard recently' count across terminal and web."""
    now = time.time() if now is None else float(now)  # noqa: E501
    observations = observations or {}
    count = 0
    for node in nodes or []:
        if not isinstance(node, dict) or not node.get("id"):
            continue
        if "recent" in node and isinstance(node["recent"], bool):
            if node["recent"]:
                count += 1
            continue
        obs = observations.get(node["id"]) or {}
        last = max(
            (float(x) for x in (node.get("last_heard"), obs.get("observed_at")) if finite(x)),
            default=0.0,
        )
        if last > 0 and 0 <= now - last <= float(window):
            count += 1
    return count


def overview(nodes, history):
    successes = [r for r in history if r["state"] in SUCCESS]
    return {
        "known": len(nodes),
        "recent": recently_heard_count(nodes),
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


def snr_rssi_history(observations, node=None, limit=500):
    """Timestamp-validated SNR/RSSI series. Never mixes skewed device clocks with host observed_at."""  # noqa: E501
    series = []
    for row in observations:
        if node is not None and row.get("node") != node:
            continue
        ev = row.get("evidence") or {}
        if ev.get("kind") == "ack" and ev.get("sender") == ev.get("target"):
            continue
        meas = row.get("measurements") or {}
        snr = meas.get("snr") if finite(meas.get("snr")) else ev.get("snr")
        rssi = meas.get("rssi") if finite(meas.get("rssi")) else ev.get("rssi")
        if not finite(snr) and not finite(rssi):
            continue
        obs_at = row.get("observed")
        ing_at = row.get("ingested")
        src_at = (
            row.get("measurement_time") if finite(row.get("measurement_time")) else ev.get("time")
        )
        skew = (obs_at - src_at) if (finite(obs_at) and finite(src_at) and src_at > 0) else None
        clock_uncertain = bool(
            src_at is not None
            and (
                not finite(src_at)
                or src_at <= 0
                or (skew is not None and (skew < -60 or skew > 300))
            )
        )
        rf_ev = classify_rf_evidence(ev)
        series.append(
            {
                "node": row.get("node"),
                "kind": row.get("kind"),
                "observed_at": obs_at,
                "ingested_at": ing_at,
                "source_time": src_at if (finite(src_at) and src_at > 0) else None,
                "effective_time": obs_at,
                "clock_skew_seconds": round(skew, 2) if finite(skew) else None,
                "clock_uncertain": clock_uncertain,
                "snr_db": snr if finite(snr) else None,
                "rssi_dbm": rssi if finite(rssi) else None,
                "rf_class": rf_ev["rf_class"],
                "hops_traversed": rf_ev["hops_traversed"],
                "hop_start": rf_ev["hop_start"],
                "hop_limit": rf_ev["hop_limit"],
                "transport": transport(ev),
            }
        )
        if len(series) >= limit:
            break
    series.sort(key=lambda x: x["observed_at"] or 0)
    return series


def per_radio_statistics(scope, nodes, observations, diag_observations):
    """Per-radio reception statistics strictly separating Direct RF, Relayed RF, Unknown-Hop LoRa, and MQTT."""  # noqa: E501
    local_id = scope.split(":", 1)[1] if isinstance(scope, str) and ":" in scope else scope
    radios = {}

    def bucket(rid, label):
        if rid not in radios:
            radios[rid] = {
                "radio_id": rid,
                "label": label,
                "total_observations": 0,
                "direct_rf_observations": 0,
                "relayed_rf_observations": 0,
                "lora_hop_unknown_observations": 0,
                "mqtt_assisted_observations": 0,
                "unknown_transport_observations": 0,
                "_direct_nodes": set(),
                "_relayed_nodes": set(),
                "_lora_unknown_nodes": set(),
                "_mqtt_nodes": set(),
                "_snrs": [],
                "_rssis": [],
            }
        return radios[rid]

    name_by_id = {
        n["id"]: n.get("name", n["id"]) for n in nodes if isinstance(n, dict) and n.get("id")
    }
    primary = bucket(local_id or "local", name_by_id.get(local_id, local_id or "Observer"))

    for row in observations:
        ev = row.get("evidence") or {}
        sender = row.get("node") or ev.get("sender")
        if not sender or sender == local_id:
            continue
        meas = row.get("measurements") or {}
        via_router = meas.get("reported_by") or ev.get("via_router")
        target_bucket = (
            bucket(via_router, name_by_id.get(via_router, via_router)) if via_router else primary
        )
        rf = classify_rf_evidence(ev)
        target_bucket["total_observations"] += 1
        cls = rf["rf_class"]
        if cls == "direct_rf":
            target_bucket["direct_rf_observations"] += 1
            target_bucket["_direct_nodes"].add(sender)
        elif cls == "relayed_rf":
            target_bucket["relayed_rf_observations"] += 1
            target_bucket["_relayed_nodes"].add(sender)
        elif cls == "lora_hop_unknown":
            target_bucket["lora_hop_unknown_observations"] += 1
            target_bucket["_lora_unknown_nodes"].add(sender)
        elif cls == "mqtt_assisted":
            target_bucket["mqtt_assisted_observations"] += 1
            target_bucket["_mqtt_nodes"].add(sender)
        else:
            target_bucket["unknown_transport_observations"] += 1
        snr = meas.get("snr") if finite(meas.get("snr")) else ev.get("snr")
        rssi = meas.get("rssi") if finite(meas.get("rssi")) else ev.get("rssi")
        if finite(snr) and cls != "mqtt_assisted":
            target_bucket["_snrs"].append(snr)
        if finite(rssi) and cls != "mqtt_assisted":
            target_bucket["_rssis"].append(rssi)

    for nid, ev in (diag_observations or {}).items():
        if nid == local_id:
            continue
        rf = classify_rf_evidence(ev)
        cls = rf["rf_class"]
        if cls == "direct_rf":
            primary["_direct_nodes"].add(nid)
        elif cls == "relayed_rf":
            primary["_relayed_nodes"].add(nid)
        elif cls == "lora_hop_unknown":
            primary["_lora_unknown_nodes"].add(nid)
        elif cls == "mqtt_assisted":
            primary["_mqtt_nodes"].add(nid)

    out = []
    for _rid, b in radios.items():
        snrs = b.pop("_snrs")
        rssis = b.pop("_rssis")
        d_nodes = sorted(b.pop("_direct_nodes"))
        r_nodes = sorted(b.pop("_relayed_nodes"))
        u_nodes = sorted(b.pop("_lora_unknown_nodes"))
        m_nodes = sorted(b.pop("_mqtt_nodes"))
        b.update(
            unique_direct_rf_nodes=len(d_nodes),
            unique_relayed_rf_nodes=len(r_nodes),
            unique_lora_unknown_hop_nodes=len(u_nodes),
            unique_mqtt_nodes=len(m_nodes),
            unique_rf_nodes=len(set(d_nodes) | set(r_nodes)),
            median_rf_snr_db=round(median(snrs), 2) if snrs else None,
            min_rf_snr_db=round(min(snrs), 2) if snrs else None,
            max_rf_snr_db=round(max(snrs), 2) if snrs else None,
            median_rf_rssi_dbm=round(median(rssis), 1) if rssis else None,
        )
        out.append(b)
    return out


def connection_topology_analysis(nodes, history, diag_observations):
    """Categorize nodes and traceroutes into Direct 0-hop, 1-hop Relayed, Multi-hop Relayed, MQTT-only, and Unconfirmed."""  # noqa: E501
    direct_nodes = []
    one_hop_nodes = []
    multihop_nodes = []
    mqtt_only_nodes = []
    unconfirmed_nodes = []
    hop_distribution = {}

    for n in nodes:
        if n.get("local"):
            continue
        nid = n["id"]
        ob = (diag_observations or {}).get(nid) or {}
        rf = classify_rf_evidence(ob)
        cls = rf["rf_class"]
        hops = rf["hops_traversed"]
        entry = {
            "id": nid,
            "name": n.get("name", nid),
            "distance_km": round(n["distance"], 2) if finite(n.get("distance")) else None,
            "snr_db": ob.get("snr") if finite(ob.get("snr")) else n.get("snr"),
            "rssi_dbm": ob.get("rssi") if finite(ob.get("rssi")) else n.get("rssi"),
            "hops": hops,
            "rf_class": cls,
        }
        if cls == "direct_rf":
            direct_nodes.append(entry)
            hop_distribution[0] = hop_distribution.get(0, 0) + 1
        elif cls == "relayed_rf":
            hop_distribution[hops] = hop_distribution.get(hops, 0) + 1
            if hops == 1:
                one_hop_nodes.append(entry)
            else:
                multihop_nodes.append(entry)
        elif cls == "mqtt_assisted":
            mqtt_only_nodes.append(entry)
        else:
            unconfirmed_nodes.append(entry)

    verified_chains = []
    for r in history:
        if r.get("state") not in SUCCESS:
            continue
        fwd = r.get("forward") or {}
        bck = r.get("back") or {}
        rf = r.get("rf_evidence") or classify_rf_evidence({}, fwd, bck)
        if rf.get("mqtt_assisted"):
            continue
        verified_chains.append(
            {
                "ident": r.get("ident"),
                "label": r.get("label"),
                "destination": r.get("destination"),
                "requested": r.get("requested"),
                "elapsed_s": round(r["elapsed"], 2) if finite(r.get("elapsed")) else None,
                "forward_nodes": fwd.get("nodes", []),
                "forward_snr_db": fwd.get("snr_db", []),
                "forward_hops": fwd.get("hops"),
                "forward_intermediates": fwd.get("intermediates"),
                "return_nodes": bck.get("nodes", []),
                "return_snr_db": bck.get("snr_db", []),
                "return_hops": bck.get("hops"),
                "return_intermediates": bck.get("intermediates"),
                "rf_class": rf.get("rf_class"),
                "route_complete": bool(r.get("route_complete")),
            }
        )

    return {
        "direct_0hop_count": len(direct_nodes),
        "single_hop_relayed_count": len(one_hop_nodes),
        "multihop_relayed_count": len(multihop_nodes),
        "mqtt_only_count": len(mqtt_only_nodes),
        "unconfirmed_or_incomplete_count": len(unconfirmed_nodes),
        "hop_distribution": {str(k): v for k, v in sorted(hop_distribution.items())},
        "direct_0hop_nodes": direct_nodes,
        "single_hop_relayed_nodes": one_hop_nodes,
        "multihop_relayed_nodes": multihop_nodes,
        "mqtt_only_nodes": mqtt_only_nodes,
        "traceroute_chains": verified_chains[:50],
    }


def antenna_configuration_comparisons(history, observations=None):
    """Aggregate session-level antenna comparisons and paired common-target A/B metrics."""
    by_label = {}
    for row in history:
        lbl = row.get("label") or "Unlabeled"
        by_label.setdefault(lbl, []).append(row)

    obs_list = observations or []
    sessions_out = []
    dest_snr_by_label = {}

    for lbl, rows in by_label.items():
        started = min((r["requested"] for r in rows if finite(r.get("requested"))), default=None)
        ended = max(
            (
                max(
                    x
                    for x in (r.get("response_time"), r.get("deadline"), r.get("requested"))
                    if finite(x)
                )
                for r in rows
            ),
            default=None,
        )
        pending = [r for r in rows if r.get("state") in {"submitted", "acknowledged"}]
        settled = [r for r in rows if r.get("state") not in {"submitted", "acknowledged"}]
        successes = [r for r in settled if r.get("state") in SUCCESS]
        rf_successes = [
            r
            for r in successes
            if not (r.get("rf_evidence") or {}).get("mqtt_assisted")
            and r.get("transport") != "MQTT-assisted"
        ]
        direct_resp = [
            r for r in rf_successes if (r.get("forward") or {}).get("intermediates") == 0
        ]
        multihop_resp = [
            r
            for r in rf_successes
            if isinstance((r.get("forward") or {}).get("intermediates"), int)
            and (r.get("forward") or {}).get("intermediates") >= 1
        ]
        fwd_snrs = [
            v
            for r in rf_successes
            for v in ((r.get("forward") or {}).get("snr_db") or [])
            if finite(v)
        ]
        bck_snrs = [
            v
            for r in rf_successes
            for v in ((r.get("back") or {}).get("snr_db") or [])
            if finite(v)
        ]
        rtts = [r["elapsed"] for r in rf_successes if finite(r.get("elapsed"))]

        dest_map = {}
        for r in rf_successes:
            vals = [v for v in ((r.get("forward") or {}).get("snr_db") or []) if finite(v)]
            if vals:
                dest_map.setdefault(r["destination"], []).append(min(vals))
        dest_snr_by_label[lbl] = {d: median(v) for d, v in dest_map.items()}

        passive_direct = set()
        passive_relayed = set()
        if started is not None and ended is not None:
            for ob in obs_list:
                t = ob.get("observed")
                if not finite(t) or not (started - 60 <= t <= ended + 60):
                    continue
                rf = classify_rf_evidence(ob.get("evidence") or {})
                if rf["rf_class"] == "direct_rf":
                    passive_direct.add(ob.get("node"))
                elif rf["rf_class"] == "relayed_rf":
                    passive_relayed.add(ob.get("node"))

        sessions_out.append(
            {
                "label": lbl,
                "started_at": started,
                "ended_at": ended,
                "tests": len(rows),
                "settled": len(settled),
                "pending": len(pending),
                "responses": len(rf_successes),
                "unique_destinations": len({r["destination"] for r in rows}),
                "unique_responders": len({r["destination"] for r in rf_successes}),
                "direct_responders": len({r["destination"] for r in direct_resp}),
                "multihop_responders": len({r["destination"] for r in multihop_resp}),
                "response_fraction": round(len(rf_successes) / len(settled), 4)
                if settled
                else None,
                "median_rtt_seconds": round(median(rtts), 2) if rtts else None,
                "median_forward_snr_db": round(median(fwd_snrs), 2) if fwd_snrs else None,
                "median_return_snr_db": round(median(bck_snrs), 2) if bck_snrs else None,
                "passive_direct_rf_nodes_in_window": len(passive_direct),
                "passive_relayed_rf_nodes_in_window": len(passive_relayed),
            }
        )

    sessions_out.sort(key=lambda s: s["started_at"] or 0)

    if sessions_out:
        base_lbl = sessions_out[0]["label"]
        base_snrs = dest_snr_by_label.get(base_lbl, {})
        for s in sessions_out:
            cur_snrs = dest_snr_by_label.get(s["label"], {})
            common = sorted(set(base_snrs) & set(cur_snrs))
            deltas = [cur_snrs[d] - base_snrs[d] for d in common]
            s["common_targets_vs_baseline"] = len(common)
            s["median_snr_delta_vs_baseline_db"] = round(median(deltas), 2) if deltas else None

    return sessions_out
