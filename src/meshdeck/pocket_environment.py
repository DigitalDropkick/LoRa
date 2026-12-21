"""Read-only, bounded environmental interpretations. Supports the original v1 station."""

import json
import re

from .pocket_ap import POLICY, PRODUCT, explain

LOAD = "bss-load/1"
ELEMENTS = "beacon-elements/1"
RANGES = {"stations": 65535, "utilization_255": 255, "admission_32us_per_s": 31250}


def available(db, table):
    return (
        db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
        is not None
    )


def checked(load):
    if not isinstance(load, dict) or load.get("version") != LOAD:
        return {"state": "summary"}
    state = load.get("state")
    if state in ("ambiguous", "truncated", "unavailable", "malformed", "absent"):
        return {"state": state}
    if state != "reported" or not all(
        type(load.get(key)) is int and 0 <= load[key] <= limit for key, limit in RANGES.items()
    ):
        return {"state": "malformed"}
    return {"state": state, **{key: load[key] for key in RANGES}}


def describe(value):
    state = value["state"]
    if state == "summary":
        return "BSS load unavailable · summary only. Element numbers alone give no values."
    if state != "reported":
        return f"BSS load · {state}. No usable values."
    busy = value["utilization_255"]
    return (
        f"AP-reported BSS load · {value['stations']} associated stations · "
        f"{100 * busy / 255:.2f}% busy ({busy}/255) · available admission capacity "
        f"{value['admission_32us_per_s']} × 32 µs/s. Beacons may repeat a reporting window."
    )


def verified(db, row, raw, revision=LOAD):
    name = {LOAD: "load", PRODUCT: "wps_type", POLICY: "association_policy", ELEMENTS: "elements"}[
        revision
    ]
    conflict = {
        name: (
            {"state": "ambiguous", "version": LOAD}
            if revision == LOAD
            else {"state": "conflict", "revision": revision}
        )
    }
    if not available(db, "environment_fact") or not available(db, "environment_file"):
        return None
    result = None
    for idx, item in enumerate(
        db.execute(
            "SELECT f.artifact,f.body FROM environment_fact f JOIN reading r ON "
            "r.id=f.ident AND r.signature=f.signature WHERE f.ident=? AND f.revision=? "
            "ORDER BY f.artifact LIMIT 17",
            (row["id"], revision),
        )
    ):
        if idx >= 16:
            return conflict
        evidence = json.loads(item["body"])
        offset = evidence.get("offset")
        mhz = evidence.get("frequency_mhz")
        file = db.execute(
            "SELECT digest,bytes FROM environment_file WHERE artifact=? AND "
            "installation=? AND session=? AND name=?",
            (item["artifact"], row["installation"], row["session"], evidence.get("member")),
        ).fetchone()
        if (
            not file
            or file["digest"] != evidence.get("pcap_sha256")
            or not re.fullmatch("[0-9a-f]{64}", file["digest"])
            or type(offset) is not int
            or not 24 <= offset < file["bytes"] - 16
            or type(mhz) is not int
            or mhz != raw.get("mhz")
            or raw.get("at") != evidence.get("measurement_ms")
            or raw.get("session") != row["session"]
            or raw.get("raw_ref") != f"{raw.get('survey')}/{mhz}.beacons.pcap@{offset}"
        ):
            return conflict
        if result and any(
            result.get(k) != evidence.get(k)
            for k in ("pcap_sha256", "offset", name, "neighbor_report")
        ):
            return conflict
        result = evidence
    return result


def environment(db, row):
    native = row["source"] == "Native Wi-Fi"
    if not (native or row["source"] == "Android Wi-Fi"):
        return None
    original = row["original"].get("measurement", {})
    raw = original.get("retained_original", original)
    ad = raw.get("advertisement") or {}
    field = ad if native else raw
    load = checked(field.get("bss_load"))
    if native and ad.get("information_elements_complete") is False:
        load = {"state": "truncated"}
    fact = verified(db, row, raw) if native else None
    lines = []
    if fact:
        other = checked(fact.get("load"))
        if load["state"] != "summary" and load != other:
            load = {"state": "ambiguous"}
        else:
            load = other
        if "offset" in fact:
            lines.append(
                f"Matched original · {LOAD} · PCAP SHA-256 "
                f"{fact['pcap_sha256']} · offset {fact['offset']} bytes"
            )
            hold = fact.get("hold", {})
            duration = hold.get("measured_dwell_ms")
            if type(duration) is int and 0 <= duration <= 86400000:
                label = "complete" if hold.get("coverage") == "complete" else "partial"
                if hold.get("coverage") == "outside receipt":
                    label = "reading outside receipt · exclude from timed comparisons"
                lines.append(f"Measured listening · {duration / 1000:.3f} s · {label}")
            elif not row.get("dwell"):
                lines.append("Measured dwell unavailable. Packet spans only.")
    neighbors = (fact or field).get("neighbor_report")
    if isinstance(neighbors, dict) and neighbors.get("state") == "reported":
        n = neighbors.get("six_ghz_references")
        if type(n) is int and 0 < n <= 65535:
            lines.append(f"{n} advertised 6 GHz neighbor references. Direct reception unknown.")
    prefix = "Android cache · " if row["category"] == "platform_cache" else ""
    lines.insert(0, prefix + describe(load))
    product_info, admission, details = explain(
        field,
        raw,
        verified(db, row, raw, PRODUCT) if native else None,
        verified(db, row, raw, POLICY) if native else None,
        native,
    )
    if load["state"] == "reported":
        lines.insert(
            1,
            "The count belongs to this BSSID. Channel use includes other transmitters. "
            "Traffic volume and client names are unknown.",
        )
    lines[1:1] = details
    return {"load": load, "product": product_info, "association_policy": admission, "lines": lines}


def receiver_context(samples):
    """Aggregate only adjacent, bounded recorder-clock summaries. Never return arbitrary text."""
    counts = {}
    previous = None
    for sample in samples:
        if "receiver_context" not in sample:
            continue
        row = sample["receiver_context"]
        if not isinstance(row, dict):
            counts["unverified"] = counts.get("unverified", 0) + 1
            continue
        a, b, n = (row.get(k) for k in ("from_elapsed_ms", "through_elapsed_ms", "samples"))
        gap = row.get("max_gap_ms")
        if (
            row.get("version") != 1
            or type(row.get("version")) is not int
            or any(type(x) is not int or x < 0 for x in (a, b, n, gap, row.get("discarded")))
            or not 0 <= b - a <= 120000
            or type(sample.get("elapsed_ms")) is not int
            or b != sample["elapsed_ms"]
            or gap > b - a
            or n > 1 + (b - a) // 500
            or (previous is not None and a < previous)
            or type(row.get("clock_change")) is not bool
            or row.get("sensor") not in ("registered", "declined", "unavailable")
            or row.get("motion") not in ("quiet", "variation", "unknown")
            or row.get("tilt") not in ("similar", "changed", "unknown")
            or row.get("position")
            not in ("not_requested", "stale", "no_fix", "up_to_10m", "up_to_30m", "over_30m")
        ):
            counts["unverified"] = counts.get("unverified", 0) + 1
            continue
        if previous is not None and a != previous:
            counts["unverified"] = counts.get("unverified", 0) + 1
        previous = b
        useful = (
            row["sensor"] == "registered"
            and b - a >= 5000
            and n >= 5
            and gap <= 5000
            and not row["discarded"]
            and not row["clock_change"]
        )
        for key in ("sensor", "motion", "tilt", "position"):
            label = row[key] if useful or key in ("sensor", "position") else "unknown"
            total = counts.setdefault(key, {})
            total[label] = total.get(label, 0) + 1
        counts["intervals"] = counts.get("intervals", 0) + 1
        counts["clock_changes"] = counts.get("clock_changes", 0) + int(row["clock_change"])
        counts["samples"] = counts.get("samples", 0) + n
        counts["discarded"] = counts.get("discarded", 0) + row["discarded"]
    return counts


def period_hint(db, installation, session):
    if not installation or not session:
        return None
    if (
        available(db, "run_scope")
        and db.execute(
            "SELECT 1 FROM run_scope WHERE installation=? AND session=? "
            "AND authoritative=0 LIMIT 1",
            (installation, session),
        ).fetchone()
    ):
        return "Saved run export · selected sources only · full history unverified"
    if not available(db, "period_scope"):
        return None
    rows = db.execute(
        "SELECT header,clipped FROM period_scope WHERE installation=? "
        "AND session=? AND authoritative=0 LIMIT 2",
        (installation, session),
    ).fetchall()
    if not rows:
        return None
    if len(rows) > 1:
        return "Multiple period slices · full coverage unverified"
    header, clipped = rows[0]
    if header not in ("field_run", "receiver_run"):
        return "Period slice · original survey header unverified · ownership unknown"
    if clipped:
        return "Clipped by the export window · partial history"
    return "Period export · header retained · full coverage unverified"


def changes(db, row):
    if not available(db, "broadcast_change"):
        return []
    lines = []
    for old, new, reason in db.execute(
        "SELECT c.previous,c.revision,c.reason FROM broadcast_change c JOIN reading r "
        "ON c.ident=r.id AND c.signature=r.signature WHERE c.ident=? "
        "ORDER BY c.changed_ms DESC LIMIT 5",
        (row["id"],),
    ):
        if not all(
            isinstance(v, str) and re.fullmatch(r"radio/[0-9.]{1,20}", v) for v in (old, new)
        ):
            continue
        if reason in ("decoder changed interpretation", "version only"):
            lines.append(f"{old} → {new} · {reason}. Same original reading.")
    return lines
