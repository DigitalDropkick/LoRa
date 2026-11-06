#!/home/ddropkick/.local/share/pipx/venvs/ddk-meshdeck/bin/python
"""Traceroute sweep across all discovered MeshDeck nodes (closest -> outward).

Connects to the running MeshDeck daemon socket so all trace requests, ACKs, and
route responses are stored directly in the local Diagnostics / Trace UI database
and broadcast live to any open MeshDeck cockpit window.
"""

from __future__ import annotations

import argparse
import math
import sys
import time
from datetime import datetime
from pathlib import Path

from meshdeck.connection import Session
from meshdeck.daemon import default_socket_path
from meshdeck.diagnostics import COOLDOWN, DEFAULT_TIMEOUT
from meshdeck.diagnostics_ui import distance_km
from meshdeck.model import ConnectionSpec, MeshError, display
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
        valid_hops = int(hops) if isinstance(hops, (int, float)) and math.isfinite(hops) and hops >= 0 else None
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
        # 1) Nodes with known GPS distance sorted closest -> farthest (ties broken by hops, SNR, recency)
        # 2) Nodes without GPS sorted by lowest hops (0 -> 1 -> 2...), then strongest SNR, then recency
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


def wait_for_cooldown_or_send(
    session: Session,
    to_id: str,
    *,
    channel: int,
    hops: int,
    trace_timeout: float,
    label: str,
) -> dict:
    """Send traceroute via daemon, waiting out any active radio cooldown if needed."""
    while True:
        try:
            return session.call(
                "traceroute",
                to=to_id,
                channel=channel,
                hops=hops,
                trace_timeout=trace_timeout,
                label=label,
            )
        except MeshError as exc:
            msg = str(exc)
            if "cooldown" in msg.lower():
                time.sleep(2.0)
                continue
            raise


def run_sweep(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Traceroute all discovered MeshDeck nodes from closest to farthest, storing results in the Trace UI."
    )
    parser.add_argument(
        "--socket",
        type=Path,
        default=default_socket_path(),
        help="Path to running MeshDeck daemon socket",
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=None,
        help="MeshDeck data directory (defaults to standard user data dir)",
    )
    parser.add_argument(
        "--interval",
        type=float,
        default=35.0,
        help=f"Seconds between traceroute sends (minimum {COOLDOWN + 1}s; default: 35s)",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=float(DEFAULT_TIMEOUT),
        help="Traceroute response deadline in seconds recorded in the UI (default: 60s)",
    )
    parser.add_argument(
        "--hops",
        type=int,
        default=7,
        help="Hop limit for traceroute packets (0-7, default: 7)",
    )
    parser.add_argument(
        "--channel",
        type=int,
        default=0,
        help="Channel index (default: 0)",
    )
    parser.add_argument(
        "--label",
        default="Sweep (closest-out)",
        help="Diagnostic session label stored in the Trace UI",
    )
    parser.add_argument(
        "--max-age-minutes",
        type=float,
        default=None,
        help="Only trace nodes heard within this many minutes (default: all discovered nodes)",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Maximum number of nodes to trace in this run",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="List ordered nodes without transmitting",
    )
    args = parser.parse_args(argv)

    interval = max(float(COOLDOWN) + 1.0, float(args.interval))
    store = Store(args.data_dir)
    spec = ConnectionSpec("socket", str(args.socket))

    with Session(spec, store) as session:
        snap = session.call("snapshot")
        scope = session.scope or snap.get("scope") or f"radio:{snap.get('local_id', '!cba00f77')}"
        observations = store.diagnostic_observations(scope)
        ordered = sort_nodes_closest_out(snap.get("nodes", []), observations)

        if args.max_age_minutes is not None:
            now = time.time()
            cutoff = now - (args.max_age_minutes * 60.0)
            ordered = [n for n in ordered if n["_last_heard"] >= cutoff]

        if args.limit is not None and args.limit >= 0:
            ordered = ordered[: args.limit]

        total = len(ordered)
        if total == 0:
            print("No matching remote nodes found to traceroute.", flush=True)
            return 0

        print(
            f"MeshDeck Trace Sweep · scope={scope} · nodes={total} · "
            f"interval={interval:g}s · hops={args.hops} · label={args.label!r}",
            flush=True,
        )
        if args.dry_run:
            for idx, item in enumerate(ordered, 1):
                print(format_target_line(idx, total, item), flush=True)
            return 0

        store.save_diagnostic_session(scope, args.label)

        for idx, item in enumerate(ordered, 1):
            to_id = item["id"]
            now_str = datetime.now().strftime("%H:%M:%S")
            print(f"{now_str} Sending -> {format_target_line(idx, total, item)}", flush=True)
            send_started = time.monotonic()
            try:
                result = wait_for_cooldown_or_send(
                    session,
                    to_id,
                    channel=args.channel,
                    hops=args.hops,
                    trace_timeout=args.timeout,
                    label=args.label,
                )
                pkt_id = result.get("packet_id")
                print(
                    f"         Submitted packet_id={pkt_id} (stored in Trace UI under session {args.label!r})",
                    flush=True,
                )
            except Exception as exc:
                print(f"         ERROR tracing {to_id}: {exc}", flush=True)

            if idx < total:
                # Poll briefly while waiting for the next send slot so we can report early responses
                target_next = send_started + interval
                reported_state = None
                while time.monotonic() < target_next:
                    time.sleep(1.0)
                    history = store.diagnostic_history(scope, limit=25)
                    match = next(
                        (
                            r
                            for r in history
                            if r["destination"] == to_id
                            and r.get("label") == args.label
                        ),
                        None,
                    )
                    if match and match["state"] in {"responded", "late-response", "failed"}:
                        if reported_state != match["state"]:
                            reported_state = match["state"]
                            elapsed = match.get("elapsed")
                            el_str = f" in {elapsed:.1f}s" if isinstance(elapsed, (int, float)) else ""
                            print(f"         ↳ Result for {to_id}: {match['state']}{el_str}", flush=True)

        print("Sweep complete. Late responses will continue updating in the Trace UI.", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(run_sweep())
