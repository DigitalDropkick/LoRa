"""Directed radio link table, relay-byte resolution, and graph read models."""

from __future__ import annotations

import json
import time
from collections import Counter, deque
from statistics import median

from meshdeck.diagnostics import SUCCESS, classify_rf_evidence, decode_direction, finite, transport

RULE_VERSION = 1
DEFAULT_WINDOW_DAYS = 7

SCHEMA = """
CREATE TABLE IF NOT EXISTS tester_reports (
    scope TEXT NOT NULL,
    ident TEXT NOT NULL,
    sender TEXT NOT NULL,
    observed REAL NOT NULL,
    channel INTEGER NOT NULL,
    transport TEXT NOT NULL,
    hop_start INTEGER,
    hop_limit INTEGER,
    snr REAL,
    rssi REAL,
    relay_evidence TEXT NOT NULL,
    position TEXT NOT NULL,
    position_age REAL,
    outcome TEXT NOT NULL,
    PRIMARY KEY(scope, ident)
);
CREATE INDEX IF NOT EXISTS tester_reports_time ON tester_reports(scope, observed);

CREATE TABLE IF NOT EXISTS mesh_links (
    scope TEXT NOT NULL,
    event_id TEXT NOT NULL,
    from_node TEXT NOT NULL,
    to_node TEXT NOT NULL,
    source_kind TEXT NOT NULL,
    snr REAL,
    rssi REAL,
    observed REAL NOT NULL,
    PRIMARY KEY(scope, event_id, from_node, to_node, source_kind)
);
CREATE INDEX IF NOT EXISTS mesh_links_time ON mesh_links(scope, observed);
CREATE INDEX IF NOT EXISTS mesh_links_pair ON mesh_links(scope, from_node, to_node);
"""


def low_byte(node_id_str: str) -> int | None:
    if not isinstance(node_id_str, str) or not node_id_str.startswith("!") or len(node_id_str) != 9:
        return None
    try:
        val = int(node_id_str[1:], 16)
        return val & 0xFF if val > 0 else None
    except ValueError:
        return None


def direct_neighbors_7d(
    observations: list[dict], diag_observations: dict | None = None, now: float | None = None
) -> set[str]:
    """Nodes with a 0-hop LoRa reception in the last 7 days."""
    now = time.time() if now is None else now
    cutoff = now - 7 * 86400
    direct = set()
    for row in observations or []:
        obs_at = row.get("observed")
        if not finite(obs_at) or obs_at < cutoff:
            continue
        ev = row.get("evidence") or row
        rf = classify_rf_evidence(ev)
        node = row.get("node") or ev.get("sender")
        if rf["rf_class"] == "direct_rf" and isinstance(node, str) and node.startswith("!"):
            direct.add(node)
    for nid, ev in (diag_observations or {}).items():
        obs_at = ev.get("observed_at") or ev.get("time") or 0
        if finite(obs_at) and obs_at >= cutoff:
            rf = classify_rf_evidence(ev)
            if rf["rf_class"] == "direct_rf" and isinstance(nid, str) and nid.startswith("!"):
                direct.add(nid)
    return direct


def resolve_relay(
    byte: int | None, nodes: list[dict] | set[str], direct_neighbors: set[str] | list[str]
) -> dict:
    """Resolve a 1-byte relayNode/nextHop strictly against 7-day 0-hop direct neighbors."""
    raw = byte if (type(byte) is int and 0 < byte <= 0xFF) else None
    if raw is None:
        return {
            "status": "unknown",
            "node": None,
            "candidates": [],
            "raw_byte": None,
            "rule_version": RULE_VERSION,
        }
    direct_set = set(direct_neighbors or [])
    known_ids = set()
    for item in nodes or []:
        nid = item.get("id") if isinstance(item, dict) else item
        if isinstance(nid, str) and nid.startswith("!"):
            known_ids.add(nid)
    eligible = direct_set & known_ids if known_ids else direct_set
    matches = sorted(nid for nid in eligible if low_byte(nid) == raw)
    if len(matches) == 1:
        return {
            "status": "resolved",
            "node": matches[0],
            "candidates": matches,
            "raw_byte": raw,
            "rule_version": RULE_VERSION,
        }
    if len(matches) > 1:
        return {
            "status": "ambiguous",
            "node": None,
            "candidates": matches,
            "raw_byte": raw,
            "rule_version": RULE_VERSION,
        }
    return {
        "status": "unknown",
        "node": None,
        "candidates": [],
        "raw_byte": raw,
        "rule_version": RULE_VERSION,
    }


def extract_traceroute_links(request_row: dict, response_event: dict) -> list[dict]:
    """Extract directed links from a responded non-MQTT traceroute. Never interpolates unknown hops."""  # noqa: E501
    if transport(response_event) == "MQTT-assisted" or response_event.get("via_mqtt") is True:
        return []
    data = response_event.get("data") or {}
    source = request_row.get("source")
    destination = request_row.get("destination")
    if not source or not destination:
        return []
    observed = response_event.get("observed_at") or request_row.get("requested") or time.time()
    ev_id = (
        response_event.get("event_id")
        or f"trace-{request_row.get('ident') or request_row.get('packet_id')}"
    )
    links = []
    fwd_dec = decode_direction(data, "route", "snrTowards", source, destination)
    bck_dec = decode_direction(data, "routeBack", "snrBack", destination, source)
    for dec in (fwd_dec, bck_dec):
        if any(
            w.startswith("SNR length") or w.startswith("invalid") for w in dec.get("warnings", [])
        ):
            return []
    for route_key, snr_key, a, b in (
        ("route", "snrTowards", source, destination),
        ("routeBack", "snrBack", destination, source),
    ):
        decoded = decode_direction(data, route_key, snr_key, a, b)
        if not decoded.get("reported"):
            continue
        if any(
            w.startswith("SNR length") or w.startswith("invalid")
            for w in decoded.get("warnings", [])
        ):
            continue
        path_nodes = decoded.get("nodes") or []
        snrs = decoded.get("snr_db") or []
        if len(snrs) != len(path_nodes) - 1:
            continue
        for idx, (u, v) in enumerate(zip(path_nodes, path_nodes[1:], strict=False)):
            if not (
                isinstance(u, str)
                and u.startswith("!")
                and isinstance(v, str)
                and v.startswith("!")
            ):
                continue
            if u == v:
                continue
            snr_val = snrs[idx]
            if not finite(snr_val):
                continue
            links.append(
                {
                    "event_id": f"{ev_id}:{route_key}:{idx}",
                    "from_node": u,
                    "to_node": v,
                    "source_kind": "traceroute",
                    "snr": snr_val,
                    "rssi": response_event.get("rssi")
                    if idx == len(path_nodes) - 2 and route_key == "routeBack"
                    else None,
                    "observed": observed,
                }
            )
    return links


def link_summary(
    rows: list[dict], *, now: float | None = None, window_days: float = DEFAULT_WINDOW_DAYS
) -> list[dict]:
    """Summarize directed and undirected node pairs within the time window."""
    now = time.time() if now is None else now
    cutoff = now - window_days * 86400
    pairs = {}
    for r in rows or []:
        obs = r.get("observed")
        if not finite(obs) or obs < cutoff:
            continue
        u, v = r.get("from_node"), r.get("to_node")
        if not u or not v or u == v:
            continue
        pair_key = tuple(sorted((u, v)))
        entry = pairs.setdefault(
            pair_key,
            {
                "node_a": pair_key[0],
                "node_b": pair_key[1],
                "directions": {},
                "sources": set(),
                "events": set(),
                "last_seen": 0.0,
            },
        )
        d_key = f"{u}->{v}"
        d_info = entry["directions"].setdefault(
            d_key,
            {
                "from_node": u,
                "to_node": v,
                "count": 0,
                "snrs": [],
                "last_seen": 0.0,
                "sources": set(),
            },
        )
        d_info["count"] += 1
        if finite(r.get("snr")):
            d_info["snrs"].append(float(r["snr"]))
        d_info["last_seen"] = max(d_info["last_seen"], float(obs))
        if r.get("source_kind"):
            d_info["sources"].add(r["source_kind"])
            entry["sources"].add(r["source_kind"])
        entry["events"].add(r.get("event_id") or f"{u}:{v}:{obs}")
        entry["last_seen"] = max(entry["last_seen"], float(obs))

    result = []
    for (na, nb), info in sorted(pairs.items()):
        ab = info["directions"].get(f"{na}->{nb}")
        ba = info["directions"].get(f"{nb}->{na}")
        all_snrs = (ab["snrs"] if ab else []) + (ba["snrs"] if ba else [])

        def _fmt_dir(d):
            if not d:
                return None
            return {
                "from_node": d["from_node"],
                "to_node": d["to_node"],
                "count": d["count"],
                "median_snr_db": round(median(d["snrs"]), 2) if d["snrs"] else None,
                "last_seen": d["last_seen"],
                "sources": sorted(d["sources"]),
            }

        result.append(
            {
                "node_a": na,
                "node_b": nb,
                "directionality": "two-way" if (ab and ba) else "one-way",
                "total_observations": (ab["count"] if ab else 0) + (ba["count"] if ba else 0),
                "occasion_count": len(info["events"]),
                "median_snr_db": round(median(all_snrs), 2) if all_snrs else None,
                "last_seen": info["last_seen"],
                "sources": sorted(info["sources"]),
                "a_to_b": _fmt_dir(ab),
                "b_to_a": _fmt_dir(ba),
            }
        )
    result.sort(key=lambda x: (-x["occasion_count"], -x["last_seen"], x["node_a"], x["node_b"]))
    return result


def backbone(
    rows: list[dict],
    *,
    now: float | None = None,
    window_days: float = DEFAULT_WINDOW_DAYS,
    min_occasions: int = 3,
) -> list[dict]:
    """Links seen on at least min_occasions separate occasions in the window."""
    return [
        item
        for item in link_summary(rows, now=now, window_days=window_days)
        if item["occasion_count"] >= min_occasions
    ]


def best_paths(
    history: list[dict],
    destination: str,
    *,
    now: float | None = None,
    window_days: float = DEFAULT_WINDOW_DAYS,
) -> dict:
    """Most frequent complete responded non-MQTT forward path to destination, plus alternates."""
    now = time.time() if now is None else now
    cutoff = now - window_days * 86400
    counts = Counter()
    snrs_by_path = {}
    last_by_path = {}
    for r in history or []:
        if r.get("destination") != destination or r.get("state") not in SUCCESS:
            continue
        if r.get("transport") == "MQTT-assisted" or (r.get("rf_evidence") or {}).get(
            "mqtt_assisted"
        ):
            continue
        req_t = r.get("requested") or 0
        if req_t < cutoff:
            continue
        fwd = r.get("forward") or {}
        if not fwd.get("complete") or not fwd.get("nodes"):
            continue
        path_tuple = tuple(fwd["nodes"])
        counts[path_tuple] += 1
        vals = [v for v in (fwd.get("snr_db") or []) if finite(v)]
        if vals:
            snrs_by_path.setdefault(path_tuple, []).append(min(vals))
        last_by_path[path_tuple] = max(
            last_by_path.get(path_tuple, 0.0), float(r.get("response_time") or req_t)
        )

    ranked = [
        {
            "path": list(p),
            "hops": len(p) - 1,
            "count": cnt,
            "median_min_snr_db": round(median(snrs_by_path[p]), 2) if snrs_by_path.get(p) else None,
            "last_used": last_by_path.get(p),
        }
        for p, cnt in counts.most_common()
    ]
    return {
        "destination": destination,
        "most_frequent": ranked[0] if ranked else None,
        "alternates": ranked[1:],
        "total_complete_responses": sum(counts.values()),
    }


def critical_nodes(
    rows: list[dict],
    station_id: str,
    *,
    now: float | None = None,
    window_days: float = DEFAULT_WINDOW_DAYS,
    min_occasions: int = 3,
) -> list[dict]:
    """Nodes whose removal disconnects other nodes from station_id in the backbone graph."""
    bb = backbone(rows, now=now, window_days=window_days, min_occasions=min_occasions)
    adj = {}
    for edge in bb:
        a, b = edge["node_a"], edge["node_b"]
        adj.setdefault(a, set()).add(b)
        adj.setdefault(b, set()).add(a)
    if station_id not in adj:
        return []

    def reachable_without(excluded: str | None) -> set[str]:
        if excluded == station_id:
            return set()
        seen = {station_id}
        q = deque([station_id])
        while q:
            cur = q.popleft()
            for nb in adj.get(cur, ()):
                if nb != excluded and nb not in seen:
                    seen.add(nb)
                    q.append(nb)
        return seen

    baseline = reachable_without(None)
    out = []
    for candidate in sorted(baseline - {station_id}):
        rem = reachable_without(candidate)
        disconnected = sorted(baseline - rem - {candidate})
        if disconnected:
            out.append(
                {
                    "node": candidate,
                    "dependent_nodes": disconnected,
                    "dependent_count": len(disconnected),
                }
            )
    out.sort(key=lambda x: (-x["dependent_count"], x["node"]))
    return out


def inbound_relays(
    observations: list[dict], *, now: float | None = None, window_days: float = DEFAULT_WINDOW_DAYS
) -> list[dict]:
    """Share of received packets per resolved first-hop relay."""
    now = time.time() if now is None else now
    cutoff = now - window_days * 86400
    counts = Counter()
    total_relayed_packets = 0
    for row in observations or []:
        obs_at = row.get("observed")
        if not finite(obs_at) or obs_at < cutoff:
            continue
        ev = row.get("evidence") or {}
        rf = classify_rf_evidence(ev)
        if not rf["rf_reception"] or rf["mqtt_assisted"]:
            continue
        res = ev.get("relay_resolution") or {}
        if res.get("status") == "resolved" and res.get("node"):
            counts[res["node"]] += 1
            total_relayed_packets += 1
    return [
        {
            "relay_node": nid,
            "packet_count": cnt,
            "share": round(cnt / total_relayed_packets, 4) if total_relayed_packets else 0.0,
        }
        for nid, cnt in counts.most_common()
    ]


class LinkStore:
    """Mixin for Store providing additive mesh_links and tester_reports persistence."""

    def record_tester_report(
        self,
        scope: str,
        *,
        sender: str,
        observed: float,
        channel: int,
        transport_str: str,
        hop_start: int | None,
        hop_limit: int | None,
        snr: float | None,
        rssi: float | None,
        relay_evidence: dict,
        position: dict | None,
        position_age: float | None,
        outcome: str,
        ident: str | None = None,
    ) -> str:
        import uuid

        ident = ident or uuid.uuid4().hex
        with self.lock, self.db:
            self.db.execute(
                "INSERT OR IGNORE INTO tester_reports "
                "(scope,ident,sender,observed,channel,transport,hop_start,hop_limit,"
                "snr,rssi,relay_evidence,position,position_age,outcome) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    scope,
                    ident,
                    sender,
                    observed,
                    int(channel),
                    transport_str,
                    hop_start if type(hop_start) is int else None,
                    hop_limit if type(hop_limit) is int else None,
                    snr if finite(snr) else None,
                    rssi if finite(rssi) else None,
                    json.dumps(relay_evidence or {}),
                    json.dumps(position or {}),
                    position_age if finite(position_age) else None,
                    outcome,
                ),
            )
        return ident

    def record_tester_roundtrip(
        self,
        scope: str,
        *,
        sender: str,
        observed: float | None = None,
        outcome: str,
    ) -> None:
        if not isinstance(sender, str) or not sender.startswith("!"):
            return
        observed = time.time() if not finite(observed) else float(observed)
        with self.lock, self.db:
            cols = {r[1] for r in self.db.execute("PRAGMA table_info(tester_reports)").fetchall()}
            if "roundtrip_outcome" not in cols:
                self.db.execute("ALTER TABLE tester_reports ADD COLUMN roundtrip_outcome TEXT")
            row = self.db.execute(
                "SELECT ident FROM tester_reports WHERE scope=? AND sender=? ORDER BY observed DESC LIMIT 1",  # noqa: E501
                (scope, sender),
            ).fetchone()
            if row:
                self.db.execute(
                    "UPDATE tester_reports SET roundtrip_outcome=? WHERE scope=? AND ident=?",
                    (str(outcome), scope, row["ident"]),
                )
            else:
                ident = f"tester-rt-{sender}-{int(observed * 1000)}"
                self.db.execute(
                    "INSERT OR IGNORE INTO tester_reports "
                    "(scope,ident,sender,observed,channel,transport,hop_start,hop_limit,snr,rssi,relay_evidence,position,position_age,outcome,roundtrip_outcome) "  # noqa: E501
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        scope,
                        ident,
                        sender,
                        observed,
                        0,
                        "LoRa reception; full path Unknown",
                        None,
                        None,
                        None,
                        None,
                        "{}",
                        "{}",
                        None,
                        str(outcome),
                        str(outcome),
                    ),
                )

    def tester_reports(self, scope: str, limit: int = 200) -> list[dict]:
        with self.lock:
            rows = self.db.execute(
                "SELECT * FROM tester_reports WHERE scope=? ORDER BY observed DESC LIMIT ?",
                (scope, max(1, min(int(limit), 5000))),
            ).fetchall()
        return [
            {
                **dict(r),
                "relay_evidence": json.loads(r["relay_evidence"]),
                "position": json.loads(r["position"]),
            }
            for r in rows
        ]

    def record_link(
        self,
        scope: str,
        *,
        event_id: str,
        from_node: str,
        to_node: str,
        source_kind: str,
        snr: float | None = None,
        rssi: float | None = None,
        observed: float | None = None,
    ) -> None:
        if not (
            isinstance(from_node, str)
            and from_node.startswith("!")
            and isinstance(to_node, str)
            and to_node.startswith("!")
        ):
            return
        if from_node == to_node:
            return
        observed = time.time() if not finite(observed) else float(observed)
        with self.lock, self.db:
            self.db.execute(
                "INSERT OR IGNORE INTO mesh_links VALUES (?,?,?,?,?,?,?,?)",
                (
                    scope,
                    str(event_id),
                    from_node,
                    to_node,
                    source_kind,
                    float(snr) if finite(snr) else None,
                    float(rssi) if finite(rssi) else None,
                    observed,
                ),
            )

    def record_event_links(
        self, scope: str, event: dict, relay_resolution: dict | None = None
    ) -> None:
        if (
            event.get("direction") == "out"
            or transport(event) == "MQTT-assisted"
            or event.get("via_mqtt") is True
        ):
            return
        observed = event.get("observed_at") or time.time()
        ev_id = event.get("event_id") or f"ev-{int(observed * 1000)}"
        local_id = scope.split(":", 1)[1] if isinstance(scope, str) and ":" in scope else None
        kind = event.get("kind")

        # 1. NeighborInfo report links
        if kind == "neighborinfo":
            sender = event.get("sender")
            data = event.get("data") if isinstance(event.get("data"), dict) else {}
            raw_nbs = data.get("neighbors")
            if isinstance(sender, str) and sender.startswith("!") and isinstance(raw_nbs, list):
                for idx, nb in enumerate(raw_nbs[:64]):
                    if not isinstance(nb, dict):
                        continue
                    nid = nb.get("nodeId") or nb.get("node_id")
                    if isinstance(nid, int) and 0 < nid < 2**32:
                        nid = f"!{nid:08x}"
                    if isinstance(nid, str) and nid.startswith("!"):
                        self.record_link(
                            scope,
                            event_id=f"{ev_id}:nb:{idx}",
                            from_node=nid,
                            to_node=sender,
                            source_kind="neighborinfo",
                            snr=nb.get("snr"),
                            observed=observed,
                        )

        # 2. Traceroute response links
        if kind == "traceroute" and event.get("request_id"):
            with self.lock:
                req_row = self.db.execute(
                    "SELECT * FROM diagnostic_requests WHERE scope=? AND packet_id=? ORDER BY requested DESC LIMIT 1",  # noqa: E501
                    (scope, event["request_id"]),
                ).fetchone()
            if req_row:
                for lk in extract_traceroute_links(dict(req_row), event):
                    self.record_link(scope, **lk)

        # 3. Resolved first-hop relay link to this station
        rf = classify_rf_evidence(event)
        if local_id and rf["rf_reception"] and not rf["mqtt_assisted"]:
            if (
                rf["rf_class"] == "direct_rf"
                and event.get("sender")
                and event.get("sender") != local_id
            ):
                self.record_link(
                    scope,
                    event_id=f"{ev_id}:direct",
                    from_node=event["sender"],
                    to_node=local_id,
                    source_kind="direct",
                    snr=event.get("snr"),
                    rssi=event.get("rssi"),
                    observed=observed,
                )
            elif (
                relay_resolution
                and relay_resolution.get("status") == "resolved"
                and relay_resolution.get("node")
            ):
                self.record_link(
                    scope,
                    event_id=f"{ev_id}:relay",
                    from_node=relay_resolution["node"],
                    to_node=local_id,
                    source_kind="relay",
                    snr=event.get("snr"),
                    rssi=event.get("rssi"),
                    observed=observed,
                )

    def backfill_links(self, scope: str) -> int:
        """Idempotently backfill mesh_links from historical traceroutes and neighborinfo rows."""
        with self.lock:
            before = self.db.execute(
                "SELECT count(*) FROM mesh_links WHERE scope=?", (scope,)
            ).fetchone()[0]
            reqs = {
                r["packet_id"]: dict(r)
                for r in self.db.execute(
                    "SELECT * FROM diagnostic_requests WHERE scope=? AND packet_id IS NOT NULL",
                    (scope,),
                ).fetchall()
            }
            ev_rows = self.db.execute(
                "SELECT event FROM diagnostic_events WHERE scope=?", (scope,)
            ).fetchall()
            obs_rows = self.db.execute(
                "SELECT ident, node, kind, observed, measurements, evidence FROM network_observations WHERE scope=?",  # noqa: E501
                (scope,),
            ).fetchall()

        for (ev_json,) in ev_rows:
            ev = json.loads(ev_json)
            if ev.get("kind") == "traceroute" and ev.get("request_id") in reqs:
                for lk in extract_traceroute_links(reqs[ev["request_id"]], ev):
                    self.record_link(scope, **lk)

        local_id = scope.split(":", 1)[1] if isinstance(scope, str) and ":" in scope else None
        for r in obs_rows:
            meas = json.loads(r["measurements"])
            ev = json.loads(r["evidence"])
            if transport(ev) == "MQTT-assisted" or ev.get("via_mqtt") is True:
                continue
            if r["kind"] == "neighborinfo" and isinstance(meas.get("neighbors"), list):
                for idx, nb in enumerate(meas["neighbors"]):
                    nid = nb.get("node_id")
                    if isinstance(nid, str) and nid.startswith("!"):
                        self.record_link(
                            scope,
                            event_id=f"{r['ident']}:nb:{idx}",
                            from_node=nid,
                            to_node=r["node"],
                            source_kind="neighborinfo",
                            snr=nb.get("snr"),
                            observed=r["observed"],
                        )
            rf = classify_rf_evidence(ev)
            if local_id and rf["rf_class"] == "direct_rf" and r["node"] != local_id:
                self.record_link(
                    scope,
                    event_id=f"{r['ident']}:direct",
                    from_node=r["node"],
                    to_node=local_id,
                    source_kind="direct",
                    snr=meas.get("snr") if finite(meas.get("snr")) else ev.get("snr"),
                    rssi=meas.get("rssi") if finite(meas.get("rssi")) else ev.get("rssi"),
                    observed=r["observed"],
                )
            res = ev.get("relay_resolution") or {}
            if local_id and res.get("status") == "resolved" and res.get("node"):
                self.record_link(
                    scope,
                    event_id=f"{r['ident']}:relay",
                    from_node=res["node"],
                    to_node=local_id,
                    source_kind="relay",
                    snr=meas.get("snr") if finite(meas.get("snr")) else ev.get("snr"),
                    rssi=meas.get("rssi") if finite(meas.get("rssi")) else ev.get("rssi"),
                    observed=r["observed"],
                )

        with self.lock:
            after = self.db.execute(
                "SELECT count(*) FROM mesh_links WHERE scope=?", (scope,)
            ).fetchone()[0]
        return after - before

    def link_rows(
        self,
        scope: str,
        *,
        since: float = 0,
        limit: int = 20000,
        include_imported: bool = True,
    ) -> list[dict]:
        with self.lock:
            if not self.db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='mesh_links'"
            ).fetchone():
                return []
            if include_imported:
                rows = self.db.execute(
                    "SELECT * FROM mesh_links WHERE (scope=? OR scope LIKE 'station:%') AND observed>=? ORDER BY observed DESC LIMIT ?",  # noqa: E501
                    (scope, since, max(1, min(int(limit), 50000))),
                ).fetchall()
            else:
                rows = self.db.execute(
                    "SELECT * FROM mesh_links WHERE scope=? AND observed>=? ORDER BY observed DESC LIMIT ?",  # noqa: E501
                    (scope, since, max(1, min(int(limit), 50000))),
                ).fetchall()
        return [dict(r) for r in rows]

    def links_report(
        self, scope: str, *, now: float | None = None, window_days: float = DEFAULT_WINDOW_DAYS
    ) -> dict:
        now = time.time() if now is None else now
        since = now - window_days * 86400
        rows = self.link_rows(scope, since=since)
        obs = (
            self.observation_history(scope, limit=5000)
            if hasattr(self, "observation_history")
            else []
        )
        local_id = scope.split(":", 1)[1] if isinstance(scope, str) and ":" in scope else scope
        return {
            "scope": scope,
            "generated_at": now,
            "window_days": window_days,
            "links": link_summary(rows, now=now, window_days=window_days),
            "backbone": backbone(rows, now=now, window_days=window_days),
            "critical_nodes": critical_nodes(rows, local_id, now=now, window_days=window_days),
            "inbound_relays": inbound_relays(obs, now=now, window_days=window_days),
        }


def _arrival_class_rank(
    transport_str: str, hop_start: int | None, hop_limit: int | None
) -> tuple[int, str]:
    if transport_str == "MQTT-assisted":
        return (1, "MQTT only")
    if (
        isinstance(hop_start, int)
        and isinstance(hop_limit, int)
        and 0 <= hop_limit <= hop_start <= 7
    ):
        if hop_start == hop_limit:
            return (4, "RF direct")
        return (3, "RF relayed")
    if str(transport_str).startswith("LoRa"):
        return (2, "RF unknown hops")
    return (0, "Unknown")


def tester_summary(
    reports: list[dict],
    history: list[dict] | None = None,
    nodes: list[dict] | None = None,
    *,
    now: float | None = None,
    days: float = 7.0,
    privacy: str = "generalized",
    base_coords: tuple[float, float] | None = None,
) -> list[dict]:
    """B2: Summarize tester_reports per sender over the window with generalized positions by default."""  # noqa: E501
    import math

    from meshdeck.presentation import _coordinates
    from meshdeck.station_config import base_coordinates

    now = time.time() if now is None else float(now)
    cutoff = now - float(days) * 86400.0
    node_map = {n["id"]: n for n in (nodes or []) if isinstance(n, dict) and n.get("id")}
    if base_coords is None:
        local_n = next((n for n in (nodes or []) if isinstance(n, dict) and n.get("local")), None)
        base_coords = (
            _coordinates(local_n.get("position")) if local_n else None
        ) or base_coordinates()

    followup_responded_senders = set()
    for h in history or []:
        if (
            h.get("label") == "Tester follow-up"
            and h.get("state") in SUCCESS
            and h.get("transport") != "MQTT-assisted"
            and not (h.get("rf_evidence") or {}).get("mqtt_assisted")
            and h.get("destination")
        ):
            followup_responded_senders.add(h["destination"])

    by_sender: dict[str, list[dict]] = {}
    for r in reports or []:
        obs = r.get("observed")
        sender = r.get("sender")
        if not sender or not finite(obs) or obs < cutoff:
            continue
        by_sender.setdefault(sender, []).append(r)

    out = []
    for sender, rows in by_sender.items():
        rows.sort(key=lambda x: x.get("observed") or 0.0)
        last_seen = rows[-1]["observed"]
        best_rank = (-1, "Unknown")
        best_snr = None
        latest_pos = None
        for r in rows:
            rk = _arrival_class_rank(r.get("transport", ""), r.get("hop_start"), r.get("hop_limit"))
            if rk[0] > best_rank[0]:
                best_rank = rk
            if rk[1] != "MQTT only" and finite(r.get("snr")):
                s_val = float(r["snr"])
                best_snr = s_val if best_snr is None else max(best_snr, s_val)
            pos = r.get("position")
            if (
                isinstance(pos, dict)
                and finite(pos.get("latitude"))
                and finite(pos.get("longitude"))
            ):
                latest_pos = (float(pos["latitude"]), float(pos["longitude"]))

        n_rec = node_map.get(sender, {})
        if latest_pos is None:
            latest_pos = _coordinates(n_rec.get("position"))

        dist_km = None
        pos_out = None
        if latest_pos:
            if base_coords:
                lat1, lon1 = map(math.radians, base_coords)
                lat2, lon2 = map(math.radians, latest_pos)
                dlat, dlon = lat2 - lat1, lon2 - lon1
                a = (
                    math.sin(dlat / 2) ** 2
                    + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
                )
                dist_km = round(6371.0 * 2.0 * math.asin(math.sqrt(min(1.0, max(0.0, a)))), 2)
            if privacy == "precise":
                pos_out = {"latitude": latest_pos[0], "longitude": latest_pos[1]}
            elif privacy == "generalized":
                pos_out = {
                    "latitude": round(latest_pos[0], 2),
                    "longitude": round(latest_pos[1], 2),
                }

        out.append(
            {
                "sender": sender,
                "name": n_rec.get("name", sender),
                "test_count": len(rows),
                "last_seen": last_seen,
                "best_arrival_class": best_rank[1],
                "best_snr_db": round(best_snr, 2) if best_snr is not None else None,
                "distance_km": dist_km,
                "position": pos_out,
                "followup_responded": sender in followup_responded_senders,
            }
        )

    out.sort(key=lambda x: (-x["last_seen"], x["sender"]))
    return out


tester_summary.__test__ = False
