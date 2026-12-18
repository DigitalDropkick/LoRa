"""Bounded owner reports. No arbitrary SQL, raw packets, positions or chat."""

import json
import time

from meshdeck.diagnostics import classify_rf_evidence
from meshdeck.fleet import job_view
from meshdeck.model import MeshError, node_id

SOURCES = {
    "coverage": ("network_observations", "observed", "node"),
    "observations": ("network_observations", "observed", "node"),
    "traces": ("diagnostic_requests", "requested", "destination"),
    "jobs": ("diagnostic_sweeps", "created", None),
}


def report(store, stations, action, hours, node, page, end):
    now = int(time.time()) + 1
    end = now if end is None else end
    if not (
        type(hours) is int
        and 1 <= hours <= 8760
        and type(page) is int
        and 0 <= page <= 100000
        and type(end) is int
        and 0 < end <= now
    ):
        raise MeshError("Invalid history window.")
    table, stamp, column = SOURCES[action]
    start = end - hours * 3600
    if node is not None:
        if not column:
            raise MeshError("Filter jobs by station.")
        node = node_id(node, broadcast=False)
    result = {"from": start, "until": end, "page": page, "stations": {}}
    seen = {}
    for name, local in stations.items():
        scope = "radio:" + local
        size = 4 if action == "jobs" else 100
        items = []
        out = {"rows": items}
        result["stations"][name] = out
        if action == "coverage":
            # Aggregate the whole interval, not just the first page of packets.
            records = coverage(store, scope, node, start, end)
            seen[name] = set(records)
            out.update(count=len(records), more=len(records) > (page + 1) * size)
            items.extend(list(records.values())[page * size : (page + 1) * size])
            continue
        sql = f"SELECT * FROM {table} WHERE scope=? AND {stamp}>=? AND {stamp}<?"
        params = [scope, start, end]
        if node:
            sql += f" AND {column}=?"
            params.append(node)
        sql += f" ORDER BY {stamp} DESC, rowid DESC LIMIT ? OFFSET ?"
        with store.lock:
            rows = store.db.execute(sql, (*params, size + 1, page * size)).fetchall()
        out["more"] = len(rows) > size
        for r in rows[:size]:
            if action == "jobs":
                items.append(job_view(json.loads(r["data"])))
            elif action == "traces":
                trace = store.diagnostic_history(scope, ident=r["ident"])[0]
                items.append(
                    {
                        k: trace[k]
                        for k in (
                            "ident",
                            "destination",
                            "requested",
                            "state",
                            "elapsed",
                            "forward",
                            "back",
                            "route_complete",
                            "rf_verified",
                            "transport",
                            "acknowledged",
                            "correlation_warning",
                        )
                        if k in trace
                    }
                )
            else:
                evidence = json.loads(r["evidence"])
                metrics = json.loads(r["measurements"])
                items.append(
                    dict(
                        node=r["node"],
                        observed=r["observed"],
                        kind=r["kind"],
                        **classify_rf_evidence(evidence),
                        **{
                            k: metrics[k]
                            for k in (
                                "snr",
                                "rssi",
                                "deviceMetrics",
                                "environmentMetrics",
                                "powerMetrics",
                            )
                            if k in metrics
                        },
                    )
                )
    if len(seen) == 2:
        a, b = seen["rook"], seen["solar"]
        result["counts"] = dict(
            both=len(a & b), rook_only=len(a - b), solar_only=len(b - a), unique=len(a | b)
        )
        for name, data in result["stations"].items():
            for item in data["rows"]:
                item["also_seen_by_peer"] = item["node"] in (b if name == "rook" else a)
    return result


def coverage(store, scope, node, start, end):
    records = {}
    # Release the station writer lock between batches. A rowid watermark excludes new arrivals.
    with store.lock:
        high = store.db.execute("SELECT max(rowid) FROM network_observations").fetchone()[0]
    cursor = (start, 0)
    while high:
        with store.lock:
            rows = store.db.execute(
                "SELECT rowid,node,observed,evidence FROM network_observations "
                "WHERE (observed,rowid)>(?,?) AND rowid<=? AND scope=? AND observed<? "
                "AND (? IS NULL OR node=?) ORDER BY observed,rowid LIMIT 500",
                (*cursor, high, scope, end, node, node),
            ).fetchall()
        if not rows:
            break
        cursor = (rows[-1][2], rows[-1][0])
        for _, nid, stamp, raw in rows:
            ev = json.loads(raw)
            rf = classify_rf_evidence(ev)
            if not rf["rf_reception"] or nid == scope[6:]:
                continue
            item = records.setdefault(
                nid, dict(node=nid, first=stamp, last=stamp, packets=0, direct=0)
            )
            item["packets"] += 1
            item["direct"] += int(rf["direct_rf"])
            item["first"] = min(item["first"], stamp)
            if stamp >= item["last"]:
                item.update(
                    last=stamp,
                    last_snr=ev.get("snr"),
                    last_rssi=ev.get("rssi"),
                    last_hops=rf["hops_traversed"],
                )
    with store.lock:
        names = store.db.execute(
            "SELECT node,record FROM node_archive WHERE scope=?", (scope,)
        ).fetchall()
    for nid, record in names:
        if nid in records:
            records[nid]["advertised_name"] = str(json.loads(record).get("name") or "")[:64]
    return dict(sorted(records.items()))
