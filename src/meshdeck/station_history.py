"""Cross-receiver evidence for terminal, browser and owner questions. No radio IO."""

import argparse
import json
import re
import sqlite3
import statistics
import threading
import time
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path

from meshdeck.diagnostics import DiagnosticsStore, classify_rf_evidence, finite
from meshdeck.model import node_id

PAGE = 100
GROUPS = ("deviceMetrics", "environmentMetrics", "powerMetrics", "airQualityMetrics", "localStats")
IDENTITY = (
    "name",
    "short_name",
    "hardware",
    "role",
    "firmware",
    "last_heard",
    "favorite",
    "ignored",
    "local",
)
NODE = re.compile(r"![0-9a-fA-F]{8}")


def unpack(value):
    try:
        out = json.loads(value)
        return out if isinstance(out, dict) else {}
    except (TypeError, ValueError):
        return {}


def point(position, precise):
    if isinstance(position, dict):
        lat, lon = position.get("latitude"), position.get("longitude")
        if finite(lat) and finite(lon) and abs(lat) <= 90 and abs(lon) <= 180:
            return [lat, lon] if precise else [round(lat, 2), round(lon, 2)]


def packet(row, receiver, precise=False):
    ev = unpack(row["evidence"])
    ms = unpack(row["measurements"])
    rf = classify_rf_evidence(ev)
    p = dict(
        at=row["observed"],
        node=row["node"],
        kind=row["kind"],
        receiver=receiver,
        measured=row["measurement_time"],
        path=rf["rf_class"],
        hops=rf["hops_traversed"],
        rf=rf["rf_reception"],
        direct=rf["direct_rf"],
        position=point(ms.get("position"), precise),
    )
    for k in ["snr", "rssi", "packet_id", "channel", "hop_start", "hop_limit", "relay_node"]:
        val = ms.get(k, ev.get(k))
        if finite(val):
            p[k] = val
    target = ev.get("target")
    if target == "^all" or NODE.fullmatch(str(target)):
        p["target"] = target
    for group in GROUPS:
        if isinstance(ms.get(group), dict):
            p[group] = {k: v for k, v in ms[group].items() if finite(v)}
    if isinstance(ms.get("neighbors"), list):
        p["neighbors"] = [
            dict(node=n["node_id"], snr=n.get("snr") if finite(n.get("snr")) else None)
            for n in ms["neighbors"][:64]
            if isinstance(n, dict) and NODE.fullmatch(str(n.get("node_id")))
        ]
    return p


def radios(ids, db):
    names = {"radio:" + v: k for k, v in ids.items()}
    for (scope,) in db.execute("select distinct scope from network_observations order by scope"):
        if scope.startswith(("radio:", "station:", "import:", "demo:")):
            names.setdefault(scope, scope)
    return names


def compare(events):
    records = {}
    peers = defaultdict(set)
    stats = defaultdict(Counter)
    pairs = defaultdict(dict)
    for p in events:
        n, r = p["node"], p["receiver"]
        d = records.setdefault(
            n, dict(node=n, first=p["at"], last=p["at"], mqtt=False, receivers={})
        )
        d["first"] = min(d["first"], p["at"])
        d["last"] = max(d["last"], p["at"])
        d["mqtt"] |= p["path"] == "mqtt_assisted"
        stats[r]["observations"] += 1
        if not p["rf"]:
            continue
        peers[n].add(r)
        item = d["receivers"].setdefault(r, dict(count=0, direct=0, last=0))
        item["count"] += 1
        item["direct"] += int(p["direct"])
        if p["at"] >= item["last"]:
            item.update(last=p["at"], snr=p.get("snr"), rssi=p.get("rssi"), hops=p["hops"])
        stats[r]["rf"] += 1
        stats[r]["direct"] += int(p["direct"])
        if p.get("packet_id"):
            key = (n, p["packet_id"], p["kind"], p.get("channel"))
            match = pairs[key]
            if match and abs(next(iter(match.values()))["at"] - p["at"]) > 60:
                key = (*key, int(p["at"] // 60))
                match = pairs[key]
            match.setdefault(r, p)
    deltas = defaultdict(list)
    matched = 0
    for group in pairs.values():
        if len(group) < 2:
            continue
        matched += 1
        for row in group.values():
            row["matched"] = True
        r, s = group.get("rook"), group.get("solar")
        if r and s and r["direct"] and s["direct"]:
            for k in ("snr", "rssi"):
                if finite(s.get(k)) and finite(r.get(k)):
                    deltas[k].append(s[k] - r[k])
    for r, counts in stats.items():
        counts["nodes"] = sum(r in v for v in peers.values())
        counts["exclusive"] = sum(v == {r} for v in peers.values())
    return dict(
        stations=stats,
        records=list(records.values()),
        shared=sum(len(v) > 1 for v in peers.values()),
        unique=len(peers),
        matched=matched,
        differences={
            k: dict(samples=len(v), median=round(statistics.median(v), 2))
            for k, v in deltas.items()
            if v
        },
    )


class Evidence(DiagnosticsStore):
    def __init__(self, db, ids):
        self.db = db
        self.lock = threading.RLock()
        self.db.row_factory = sqlite3.Row
        self.names = radios(ids, db)
        self.tables = {
            r[0] for r in db.execute("select name from sqlite_master where type='table'")
        }

    def rows(self, table, columns, where="", args=()):
        if table not in self.tables:
            return []
        return [dict(r) for r in self.db.execute(f"SELECT {columns} FROM {table} {where}", args)]

    def read(self, node=None, hours=24, end=None, page=0, precise=False, kind=None):
        end = min(time.time() + 1, end or time.time() + 1)
        start = end - hours * 3600 if hours else 0
        filters = ["observed>=?", "observed<?"]
        args = [start, end]
        if node:
            node = node_id(node, broadcast=False)
            filters.append("node=?")
            args.append(node)
        if kind:
            filters.append("kind=?")
            args.append(kind)
        where = " AND ".join(filters)
        names = self.names
        events = []
        latest = {}
        kinds = Counter()
        neighbors = {}
        archive = {}
        for row in self.db.execute(
            "SELECT scope,node,record,updated FROM node_archive "
            "WHERE (? IS NULL OR node=?) ORDER BY updated",
            (node, node),
        ):
            if row["scope"] not in names:
                continue
            rec = unpack(row["record"])
            item = archive.setdefault(row["node"], {})
            item.update(
                {k: rec[k] for k in IDENTITY if type(rec.get(k)) in (str, float, int, bool)}
            )
            item.update(updated=row["updated"], id=row["node"])
            if pos := point(rec.get("position"), precise):
                item["position"] = pos
        # Bound the detailed event sample. Totals and pagination still cover the entire interval.
        totals = self.rows(
            "network_observations",
            "scope,kind,count(*) AS total,min(observed) AS first,max(observed) AS last",
            f"WHERE {where} GROUP BY scope,kind",
            args,
        )
        for t in totals:
            if t["scope"] in names:
                kinds[t["kind"]] += t["total"]
        count = sum(kinds.values())
        for row in self.db.execute(
            f"SELECT * FROM network_observations WHERE {where} "
            "ORDER BY observed DESC,rowid DESC LIMIT 25000",
            args,
        ):
            if row["scope"] not in names:
                continue
            p = packet(row, names[row["scope"]], precise)
            if p["node"] == row["scope"][6:]:
                p["rf"] = p["direct"] = False
            events.append(p)
            if node:
                for group in GROUPS + ("position",):
                    if p.get(group):
                        latest.setdefault(
                            group, dict(at=p["at"], receiver=p["receiver"], value=p[group])
                        )
                for nb in p.get("neighbors", []):
                    neighbors.setdefault(nb["node"], dict(**nb, at=p["at"], receiver=p["receiver"]))
        out = compare(events)

        if not node and not kind and not page:
            out["timeline"] = [
                [e["at"], e["node"], e["receiver"], e["path"], e["position"], e.get("snr")]
                for e in reversed(events)
            ]
            out["edges"] = self.rows(
                "mesh_links",
                "from_node,to_node,observed,source_kind",
                "WHERE observed>=? AND observed<? ORDER BY observed DESC LIMIT 2500",
                (start, end),
            )

        offset = page * PAGE
        if offset + PAGE <= 25000:
            batch = events[offset : offset + PAGE]
        else:
            batch = [
                packet(r, names[r["scope"]], precise)
                for r in self.db.execute(
                    f"SELECT * FROM network_observations WHERE {where} "
                    "ORDER BY observed DESC,rowid DESC LIMIT ? OFFSET ?",
                    (*args, PAGE, offset),
                )
                if r["scope"] in names
            ]
        out.update(
            start=start,
            end=end,
            count=count,
            kinds=kinds,
            sampled=len(events),
            archive=archive,
            totals=[dict(t, scope=names[t["scope"]]) for t in totals if t["scope"] in names],
            events=batch,
            page=page,
            more=offset + PAGE < count,
            latest=latest,
            neighbors=list(neighbors.values()),
        )
        out["heartbeat"] = [
            dict(last=r["last_seen"], receiver=names[r["scope"]], connected=bool(r["connected"]))
            for r in self.rows("monitor_stations", "scope,last_seen,connected")
            if r["scope"] in names
        ]
        if node:
            out.update(self.related(node, start, end, page))
        return out

    def related(self, node, start, end, page):
        out = {}
        for key, table, cols, field, stamp in [
            (
                "links",
                "mesh_links",
                "from_node,to_node,source_kind,snr,rssi,observed",
                "from_node=? OR to_node=?",
                "observed",
            ),
            (
                "alerts",
                "monitor_alerts",
                "rule,opened,resolved,severity,suppressed",
                "node=?",
                "opened",
            ),
            (
                "deliveries",
                "delivery_tests",
                "state,requested,rtt_seconds,hop_limit",
                "target=?",
                "requested",
            ),
            (
                "messages",
                "messages",
                "time,direction,status,channel",
                "sender=? OR target=?",
                "time",
            ),
            ("surveys", "field_tests", "tested,result", "destination=?", "tested"),
            (
                "requests",
                "telemetry_collection_requests",
                "requested,state,response_time",
                "node=?",
                "requested",
            ),
            (
                "testers",
                "tester_reports",
                "observed,snr,rssi,transport,outcome",
                "sender=?",
                "observed",
            ),
            ("traces", "diagnostic_requests", "ident,requested", "destination=?", "requested"),
        ]:
            if table not in self.tables:
                continue
            rows = self.rows(
                table,
                "scope," + cols,
                f"WHERE ({field}) AND {stamp}>=? AND {stamp}<? "
                f"ORDER BY {stamp} DESC,rowid DESC LIMIT ? OFFSET ?",
                [node] * field.count("?") + [start, end, PAGE, page * PAGE],
            )
            for r in rows:
                scope = r.pop("scope")
                r["receiver"] = self.names.get(scope, "other")
                if key == "traces":
                    trace = self.diagnostic_history(scope, ident=r.pop("ident"))[0]
                    for k in ("state", "elapsed", "rf_verified", "transport", "route_complete"):
                        r[k] = trace.get(k)
                    for k in ("forward", "back"):
                        r[k] = (trace.get(k) or {}).get("nodes", [])
                if key == "surveys":
                    r["result"] = unpack(r["result"]).get("outcome", "recorded")
            out[key] = rows
        out["notes"] = self.rows(
            "node_notes", "note,updated", "WHERE node_id=? ORDER BY updated DESC", (node,)
        )
        return out


def read(path, ids, **kwargs):
    with closing(
        sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=2)
    ) as db:
        db.execute("BEGIN")
        return Evidence(db, ids).read(**kwargs)


def shared_profile(node):
    path = Path.home() / ".local/share/meshdeck/workspace/views.sqlite3"
    if not path.is_file():
        return {}
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        row = db.execute("SELECT value FROM views WHERE name=?", ("profile:" + node,)).fetchone()
        return unpack(row[0]) if row else {}


def main():
    from meshdeck.live_ui import station_ids

    parser = argparse.ArgumentParser(
        description="Read retained station evidence without radio traffic"
    )
    parser.add_argument("path", type=Path)
    parser.add_argument("--node")
    parser.add_argument("--hours", type=int, default=0)
    parser.add_argument("--page", type=int, default=0)
    parser.add_argument("--precise", action="store_true")
    print(json.dumps(read(**dict(vars(parser.parse_args())), ids=station_ids()), allow_nan=False))


if __name__ == "__main__":
    main()
