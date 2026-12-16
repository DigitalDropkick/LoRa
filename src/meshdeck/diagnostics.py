"""Conservative traceroute decoding and additive, local diagnostics history."""

from __future__ import annotations

import json
import math
import time
import uuid

from meshdeck.model import MeshError

COOLDOWN = 30
DEFAULT_TIMEOUT = 120
MAX_TIMEOUT = 300
SUCCESS = {"responded", "late-response"}
SCHEMA = """
CREATE TABLE IF NOT EXISTS diagnostic_requests (
 scope TEXT NOT NULL, ident TEXT NOT NULL, packet_id INTEGER,
 destination TEXT NOT NULL, source TEXT NOT NULL, requested REAL NOT NULL,
 deadline REAL NOT NULL, label TEXT NOT NULL, submission TEXT NOT NULL,
 PRIMARY KEY(scope, ident));
CREATE INDEX IF NOT EXISTS diagnostic_request_time ON diagnostic_requests(scope, requested);
CREATE TABLE IF NOT EXISTS diagnostic_events (
 scope TEXT NOT NULL, ident TEXT NOT NULL, request_id INTEGER,
 observed REAL NOT NULL, event TEXT NOT NULL, PRIMARY KEY(scope, ident));
CREATE INDEX IF NOT EXISTS diagnostic_event_request ON diagnostic_events(scope, request_id);
CREATE TABLE IF NOT EXISTS diagnostic_observations (
 scope TEXT NOT NULL, node TEXT NOT NULL, observed REAL NOT NULL, event TEXT NOT NULL,
 PRIMARY KEY(scope, node));
CREATE TABLE IF NOT EXISTS diagnostic_cooldowns (scope TEXT PRIMARY KEY, sent REAL NOT NULL);
CREATE TABLE IF NOT EXISTS diagnostic_sessions (
 scope TEXT NOT NULL, label TEXT NOT NULL, created REAL NOT NULL, PRIMARY KEY(scope, label));
"""


def finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def timeout_value(value):
    if not finite(value) or not 1 <= value <= MAX_TIMEOUT:
        raise MeshError(f"Traceroute timeout must be 1 to {MAX_TIMEOUT} seconds.")
    return float(value)


def session_label(value):
    if not isinstance(value, str) or len(value) > 80 or any(ord(c) < 32 for c in value):
        raise MeshError("Diagnostic labels must be at most 80 printable characters.")
    return value.strip()


def transport(event):
    if event.get("simulated"):
        return "Simulated"
    if event.get("via_mqtt") is True or event.get("transport") in (5, "TRANSPORT_MQTT"):
        return "MQTT-assisted"
    if event.get("transport") in (
        1,
        2,
        3,
        4,
        "TRANSPORT_LORA",
        "TRANSPORT_LORA_ALT1",
        "TRANSPORT_LORA_ALT2",
        "TRANSPORT_LORA_ALT3",
    ):
        return "LoRa reception; full path Unknown"
    return "Unknown"


def classify_rf_evidence(event, forward=None, back=None):
    """Conservative RF evidence classification. Never assumes direct RF or counts MQTT as RF."""
    if not isinstance(event, dict):
        return {
            "rf_class": "unknown",
            "rf_reception": False,
            "mqtt_assisted": False,
            "direct_rf": False,
            "relayed_rf": False,
            "hops_traversed": None,
            "hop_start": None,
            "hop_limit": None,
            "routing_complete": False,
        }
    tr = transport(event)
    hs, hl = event.get("hop_start"), event.get("hop_limit")
    valid_hops = type(hs) is int and type(hl) is int and 0 <= hl <= hs <= 7
    hops = (hs - hl) if valid_hops else None
    route_complete = bool(
        isinstance(forward, dict)
        and isinstance(back, dict)
        and forward.get("complete")
        and back.get("complete")
    )
    if tr == "Simulated":
        rf_class = "simulated"
    elif tr == "MQTT-assisted":
        rf_class = "mqtt_assisted"
    elif tr.startswith("LoRa reception"):
        if valid_hops:
            rf_class = "direct_rf" if hops == 0 else "relayed_rf"
        else:
            rf_class = "lora_hop_unknown"
    else:
        rf_class = "unknown"
    return {
        "rf_class": rf_class,
        "rf_reception": rf_class in {"direct_rf", "relayed_rf", "lora_hop_unknown"},
        "mqtt_assisted": rf_class == "mqtt_assisted",
        "direct_rf": rf_class == "direct_rf",
        "relayed_rf": rf_class == "relayed_rf",
        "hops_traversed": hops,
        "hop_start": hs if type(hs) is int else None,
        "hop_limit": hl if type(hl) is int else None,
        "routing_complete": route_complete,
    }


def safe_event(event):
    """Positive allowlist: never retain payload bytes, text, config or admin data."""
    keys = (
        "kind",
        "event_id",
        "packet_id",
        "channel",
        "request_id",
        "sender",
        "target",
        "time",
        "observed_at",
        "ingested_at",
        "snr",
        "rssi",
        "transport",
        "via_mqtt",
        "hop_start",
        "hop_limit",
        "relay_node",
        "next_hop",
        "error",
        "simulated",
        "diagnostic_id",
        "timeout",
        "label",
    )
    result = {
        k: event[k]
        for k in keys
        if k in event and (event[k] is None or type(event[k]) in (str, int, float, bool))
    }
    for byte_key in ("relay_node", "next_hop"):
        if byte_key in result:
            val = result[byte_key]
            result[byte_key] = val if (type(val) is int and 0 < val <= 0xFF) else None
    # Do not persist arbitrary error strings / malformed strings in route arrays.
    if "error" in result:
        from meshtastic.protobuf import mesh_pb2

        allowed = set(mesh_pb2.Routing.Error.keys())
        if result["error"] not in allowed:
            result["error"] = "UNKNOWN_ERROR"
    if event.get("kind") == "traceroute":
        data = event.get("data")
        result["data"] = {}
        if isinstance(data, dict):
            for k in ("route", "routeBack", "snrTowards", "snrBack"):
                if k in data:
                    v = data[k]
                    result["data"][k] = (
                        [x if type(x) is int else None for x in v[:64]]
                        if isinstance(v, list)
                        else None
                    )
    return result


def decode_direction(data, route_key, snr_key, source, destination):
    raw_route, raw_snr = data.get(route_key, []), data.get(snr_key, [])
    warnings = []
    if not isinstance(raw_route, list):
        raw_route = []
        warnings.append("invalid route array")
    if not isinstance(raw_snr, list):
        raw_snr = []
        warnings.append("invalid SNR array")
    nodes = [f"!{n:08x}" if type(n) is int and 0 < n < 0xFFFFFFFF else None for n in raw_route]
    # Protobuf omits empty arrays: empty route + absent SNR cannot prove directness.
    present = bool(raw_route or raw_snr) or route_key in data
    expected = len(nodes) + 1
    if len(raw_snr) != expected:
        warnings.append(f"SNR length {len(raw_snr)}; expected {expected}")
    values = []
    for i in range(expected):
        n = raw_snr[i] if i < len(raw_snr) else None
        valid = type(n) is int and -127 <= n <= 127
        aligned = len(raw_snr) == expected
        values.append(n / 4 if valid and aligned else None)
        if n is not None and n != -128 and not valid:
            warnings.append(f"invalid SNR at link {i + 1}")
    if any(n is None for n in nodes):
        warnings.append("unknown intermediate node")
    if not present:
        warnings.append("path not reported; directness unknown")
    if len(nodes) > 7:
        warnings.append("route exceeds normal seven-intermediate limit")
    return {
        "nodes": [source, *nodes, destination],
        "snr_db": values,
        "hops": expected if present else None,
        "intermediates": len(nodes) if present else None,
        "complete": present and not warnings and all(v is not None for v in values),
        "warnings": warnings,
        "reported": present,
    }


def summarize(request, events, now):
    r = dict(request)
    r["submission"] = json.loads(r["submission"])
    evidence = []
    for event in events:
        if event.get("request_id") != r["packet_id"] or not r["packet_id"]:
            continue
        # Require both endpoint identities; a local routing ACK is also valid evidence.
        if event.get("target") != r["source"]:
            continue
        if event.get("sender") not in {r["destination"], r["source"]}:
            continue
        if event.get("observed_at", 0) < r["requested"]:
            continue
        evidence.append(event)
    evidence.sort(key=lambda e: (e["observed_at"], e.get("event_id", "")))
    responses = [
        e for e in evidence if e["kind"] == "traceroute" and e.get("sender") == r["destination"]
    ]
    acks = [e for e in evidence if e["kind"] == "ack"]
    errors = [e for e in acks if e.get("error", "NONE") != "NONE"]
    r.update(
        events=evidence,
        ack_count=len(acks),
        acknowledged=any(e.get("error", "NONE") == "NONE" for e in acks),
        transport="Unknown",
        rf_verified=False,
        response_time=None,
        elapsed=None,
        forward=None,
        back=None,
        route_complete=False,
    )
    r["state"] = (
        "failed"
        if errors
        else "timed-out"
        if now >= r["deadline"]
        else "acknowledged"
        if acks
        else "submitted"
        if r["packet_id"]
        else "unconfirmed"
    )
    if r.get("identity_reused"):
        responses = []
        r["acknowledged"] = False
        r["state"] = "timed-out" if now >= r["deadline"] else "unconfirmed"
        r["correlation_warning"] = (
            "Packet ID reused for this destination; response attribution unknown."
        )
    if responses:
        response = responses[0]
        stamp = response["observed_at"]
        r.update(
            state="late-response" if stamp > r["deadline"] else "responded",
            response_time=stamp,
            elapsed=stamp - r["requested"],
            transport=transport(response),
        )
        data = response.get("data", {})
        r["forward"] = decode_direction(data, "route", "snrTowards", r["source"], r["destination"])
        r["back"] = decode_direction(data, "routeBack", "snrBack", r["destination"], r["source"])
        r["route_complete"] = r["forward"]["complete"] and r["back"]["complete"]
        r["rf_evidence"] = classify_rf_evidence(response, r["forward"], r["back"])
        r["rf_verified"] = bool(
            r["route_complete"]
            and r["rf_evidence"]["rf_class"] in {"direct_rf", "relayed_rf"}
            and not r["rf_evidence"]["mqtt_assisted"]
        )
    else:
        r["rf_evidence"] = classify_rf_evidence({})
    return r


class DiagnosticsStore:
    """Mixin for Store; additive tables do not change any existing writer schema."""

    def reserve_trace(self, scope, now=None):
        now = time.time() if now is None else now
        with self.lock, self.db:
            cursor = self.db.execute(
                "INSERT INTO diagnostic_cooldowns VALUES (?, ?) ON CONFLICT(scope) DO UPDATE "
                "SET sent=excluded.sent WHERE diagnostic_cooldowns.sent <= ?",
                (scope, now, now - COOLDOWN),
            )
            if not cursor.rowcount:
                raise MeshError(
                    f"Traceroute cooldown: allow {COOLDOWN}s between requests. No resend."
                )

    def save_diagnostic_session(self, scope, label):
        label = session_label(label)
        with self.lock, self.db:
            self.db.execute(
                "INSERT OR IGNORE INTO diagnostic_sessions VALUES (?, ?, ?)",
                (scope, label, time.time()),
            )
        return label

    def record_diagnostic(self, scope, event):
        kind = event.get("kind")
        if kind in {"trace_submission", "trace_request"}:
            safe = safe_event(event)
            ident = safe.get("diagnostic_id") or safe.get("event_id")
            if not ident:
                return
            requested = safe["time"]
            self.save_diagnostic_session(scope, safe.get("label", ""))
            self.db.execute(
                "INSERT INTO diagnostic_requests VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(scope, ident) DO UPDATE SET packet_id="
                "COALESCE(excluded.packet_id, diagnostic_requests.packet_id), "
                "submission=CASE WHEN excluded.packet_id IS NOT NULL THEN excluded.submission "
                "ELSE diagnostic_requests.submission END",
                (
                    scope,
                    ident,
                    safe.get("packet_id"),
                    safe["target"],
                    safe["sender"],
                    requested,
                    requested + safe.get("timeout", DEFAULT_TIMEOUT),
                    safe.get("label", ""),
                    json.dumps(safe),
                ),
            )
        elif kind in {"traceroute", "ack"}:
            safe = safe_event(event)
            self.db.execute(
                "INSERT OR IGNORE INTO diagnostic_events VALUES (?, ?, ?, ?, ?)",
                (
                    scope,
                    safe.get("event_id") or uuid.uuid4().hex,
                    safe.get("request_id"),
                    safe.get("observed_at", time.time()),
                    json.dumps(safe),
                ),
            )
        # Node observation metadata only; never persist chat or shell content.
        # Do not let local/implicit routing ACKs (which lack hop_start/hop_limit) overwrite real RF hop observations.  # noqa: E501
        if (
            event.get("sender")
            and kind
            in {
                "traceroute",
                "telemetry",
                "position",
                "user",
                "message",
                "packet",
                "neighborinfo",
            }
            or (kind == "ack" and isinstance(event.get("hop_start"), int))
        ):
            if event.get("direction") == "out":
                return
            safe = safe_event(event)
            safe.pop("data", None)
            stamp = safe.get("observed_at", time.time())
            self.db.execute(
                "INSERT INTO diagnostic_observations VALUES (?, ?, ?, ?) "
                "ON CONFLICT(scope,node) DO UPDATE SET observed=excluded.observed, "
                "event=excluded.event "
                "WHERE excluded.observed > diagnostic_observations.observed",
                (scope, safe["sender"], stamp, json.dumps(safe)),
            )

    def diagnostic_history(self, scope, now=None, limit=500, ident=None):
        now = time.time() if now is None else now
        with self.lock:
            rows = self.db.execute(
                "SELECT * FROM diagnostic_requests WHERE scope=? AND (? IS NULL OR ident=?) "
                "ORDER BY requested DESC LIMIT ?",
                (scope, ident, ident, max(1, min(limit, 5000))),
            ).fetchall()
            result = []
            for row in rows:
                events = [
                    json.loads(e[0])
                    for e in self.db.execute(
                        "SELECT event FROM diagnostic_events WHERE scope=? AND request_id=? "
                        "AND observed>=? AND observed < COALESCE((SELECT MIN(requested) FROM "
                        "diagnostic_requests WHERE scope=? AND packet_id=? AND destination=? "
                        "AND requested>?), 1e99) ORDER BY observed",
                        (
                            scope,
                            row["packet_id"],
                            row["requested"],
                            scope,
                            row["packet_id"],
                            row["destination"],
                            row["requested"],
                        ),
                    )
                ]
                request = dict(row)
                request["identity_reused"] = bool(
                    self.db.execute(
                        "SELECT 1 FROM diagnostic_requests WHERE scope=? AND packet_id=? "
                        "AND destination=? AND source=? AND requested < ? LIMIT 1",
                        (
                            scope,
                            row["packet_id"],
                            row["destination"],
                            row["source"],
                            row["requested"],
                        ),
                    ).fetchone()
                )
                result.append(summarize(request, events, now))
            return result

    def diagnostic_observations(self, scope):
        with self.lock:
            return {
                r[0]: json.loads(r[1])
                for r in self.db.execute(
                    "SELECT node,event FROM diagnostic_observations WHERE scope=?", (scope,)
                )
            }

    def diagnostic_unmatched(self, scope):
        """Preserve orphaned evidence too; no inferred outgoing request."""
        with self.lock:
            return [
                json.loads(r[0])
                for r in self.db.execute(
                    "SELECT event FROM diagnostic_events WHERE scope=? "
                    "ORDER BY observed DESC LIMIT 200",
                    (scope,),
                )
            ]
