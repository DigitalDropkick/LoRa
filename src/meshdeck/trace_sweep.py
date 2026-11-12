#!/usr/bin/env python3
"""Traceroute sweep across all discovered MeshDeck nodes (closest -> outward).

Connects to the running MeshDeck daemon socket so all trace requests, ACKs, and
route responses are stored directly in the local Diagnostics / Trace UI database
and broadcast live to any open MeshDeck cockpit window.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

from meshdeck.connection import Session
from meshdeck.daemon import default_socket_path
from meshdeck.model import ConnectionSpec, display
from meshdeck.observatory import distance_km
from meshdeck.storage import Store


def sort_nodes_closest_out(nodes: list[dict], observations: dict | None = None) -> list[dict]:
    """Order remote nodes starting with closest physical distance, then lowest hops."""
    observations = observations or {}
    base = next((n.get("position", {}) for n in nodes if n.get("local")), {})
    enriched = []
    for node in nodes:
        if not isinstance(node, dict) or node.get("local") or not node.get("id"):
            continue
        ident = node["id"]
        obs = observations.get(ident, {})
        dist_km = distance_km(base, node.get("position", {}))
        hops = node.get("hops")
        valid_hops = (
            int(hops)
            if isinstance(hops, (int, float)) and math.isfinite(hops) and hops >= 0
            else None
        )
        snr = node.get("snr")
        valid_snr = float(snr) if isinstance(snr, (int, float)) and math.isfinite(snr) else None
        last_heard = max(
            (
                float(x)
                for x in (node.get("last_heard"), obs.get("observed_at"))
                if isinstance(x, (int, float)) and math.isfinite(x)
            ),
            default=0.0,
        )
        enriched.append(
            {
                **node,
                "_dist_km": dist_km,
                "_dist_mi": (dist_km * 0.621371) if dist_km is not None else None,
                "_hops": valid_hops,
                "_snr": valid_snr,
                "_last_heard": last_heard,
            }
        )

    def sort_key(item: dict) -> tuple:
        has_dist = item["_dist_km"] is not None
        dist_val = item["_dist_km"] if has_dist else math.inf
        hops_val = item["_hops"] if item["_hops"] is not None else 99
        snr_val = -(item["_snr"] if item["_snr"] is not None else -999.0)
        heard_val = -item["_last_heard"]
        # Known GPS: distance, hops, SNR, recency. Unknown GPS: hops, SNR, recency.
        return (0 if has_dist else 1, round(dist_val, 4), hops_val, snr_val, heard_val, item["id"])

    enriched.sort(key=sort_key)
    return enriched


def format_target_line(idx: int, total: int, item: dict) -> str:
    name = display(item.get("name") or item["id"])
    dist = (
        f"{item['_dist_km']:.2f} km ({item['_dist_mi']:.2f} mi)"
        if item["_dist_km"] is not None
        else "no-GPS"
    )
    hops = f"{item['_hops']} hop(s)" if item["_hops"] is not None else "? hops"
    snr = f"SNR {item['_snr']:+.1f} dB" if item["_snr"] is not None else "SNR ?"
    return f"[{idx}/{total}] {name} ({item['id']}) · {dist} · {hops} · {snr}"


def run_sweep(argv=None):
    parser = argparse.ArgumentParser(description="Explicit daemon-owned closest-out sweep")
    parser.add_argument("--socket", type=Path, default=default_socket_path())
    parser.add_argument("--data-dir", type=Path)
    parser.add_argument(
        "--action",
        choices=("start", "preview", "status", "pause", "resume", "cancel"),
        default="start",
    )
    parser.add_argument("--interval", type=float, default=60)
    parser.add_argument("--timeout", type=float, default=60)
    parser.add_argument("--hops", type=int, default=None)
    parser.add_argument("--escalate", action="store_true")
    parser.add_argument("--channel", type=int, default=0)
    parser.add_argument("--label", default="Sweep (closest-out)")
    parser.add_argument("--max-age-minutes", type=float)
    parser.add_argument("--limit", type=int, default=250)
    parser.add_argument("--frontier", type=int, default=None)
    parser.add_argument("--target", action="append")
    parser.add_argument(
        "--include-mqtt-only",
        action="store_true",
        help="Include nodes without LoRa reception evidence in the last 30 days",
    )
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    store = Store(args.data_dir)
    try:
        with Session(ConnectionSpec("socket", str(args.socket)), store) as session:
            if not session.snapshot.get("observatory_version"):
                raise RuntimeError("Upgrade the daemon before managing sweeps.")
            result = session.call(
                "sweep",
                action="preview" if args.dry_run else args.action,
                interval=args.interval,
                trace_timeout=args.timeout,
                hops=args.hops,
                channel=args.channel,
                label=args.label,
                max_age_minutes=args.max_age_minutes,
                limit=args.limit,
                frontier=args.frontier,
                escalate=args.escalate,
                targets=args.target,
                include_mqtt_only=args.include_mqtt_only,
            )
            print(json.dumps(result, indent=2, ensure_ascii=False))
    finally:
        store.close()
    return 0


if __name__ == "__main__":
    sys.exit(run_sweep())
