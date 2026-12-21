"""Read final recorder measurements without treating them as additional observations."""

import json
from itertools import pairwise
from statistics import median

from . import radio_id
from .delivery_windows import delivery_quarters
from .pocket_environment import receiver_context
from .pocket_evidence import originals, stamp
from .pocket_interpretation import attach

SOURCES = {
    "Bluetooth LE": "advertisement",
    "Bluetooth Classic": "classic_response",
    "Android Wi-Fi": "platform_update",
}
COUNTS = (
    "active_ms omitted_intervals callbacks filtered_callbacks accepted inserted cached duplicates "
    "rejected failed queue_peak commit_lag_count commit_lag_total_ms"
).split()
TIMES = "last_callback_ms last_commit_ms committed_measurement_ms".split()
TERMINAL = {"complete", "stopped", "interrupted", "partial", "failed", "cancelled", "insufficient"}
LIMIT = 512


def natural(x):
    return type(x) is int and 0 <= x < (1 << 53)


def field_source(db, installation, session):
    """Only expose a known recorder choice from a matching survey header."""
    rows = db.execute(
        "SELECT * FROM survey WHERE installation=? AND session=? LIMIT 2",
        (installation, session),
    ).fetchall()
    if len(rows) != 1 or rows[0]["kind"] != "field_run":
        return None
    row = dict(rows[0])
    try:
        header = json.loads(row["body"])
    except (KeyError, TypeError, ValueError, RecursionError):
        return None
    if (
        isinstance(header, dict)
        and header.get("id") == session
        and natural(header.get("started"))
        and header["started"] == row["started"]
        and header.get("ended") == row["ended"]
        and header.get("sources") in (*SOURCES, "BLE + Android Wi-Fi")
    ):
        return header["sources"]
    return None


def receiver_coverage(db, installation, session, filters=None):
    """Compare one explicit GPS request with its own indexed fixes, including zero."""
    if not installation or not session:
        return []
    if filters and (
        any(filters.get(k) for k in ("start", "end", "site", "address", "receiver"))
        or filters.get("source") not in (None, "", "Handset location provider", "Receiver journal")
        or filters.get("category") not in (None, "", "fix", "receipt")
    ):
        return []
    rows = db.execute(
        "SELECT * FROM survey WHERE installation=? AND session=? LIMIT 2",
        (installation, session),
    ).fetchall()
    if len(rows) != 1 or rows[0]["kind"] != "receiver_run":
        return []
    row = dict(rows[0])
    start, end = row["started"], row["ended"]
    unavailable = ["GPS request unavailable"]
    try:
        header = json.loads(row["body"])
        config = header["body"]
        if isinstance(config, str):
            config = json.loads(config)
        if (
            header.get("id") != session
            or header.get("started") != start
            or header.get("ended") != end
            or not isinstance(config, dict)
            or config.get("id") != session
            or type(config.get("gps")) is not int
            or config["gps"] not in (0, 1)
        ):
            return unavailable
    except (KeyError, TypeError, ValueError, RecursionError):
        return unavailable

    enabled = config["gps"] == 1
    label = "GPS requested" if enabled else "GPS off for this survey"
    if not natural(start) or start >= 253402214400000:
        return [label + " · start time unverified"]
    if end is None or (type(end) is int and end == 0):
        return [label + " · no survey end in history"]
    if not natural(end) or not start < end < 253402214400000:
        return [label + " · survey times inconsistent"]
    # Coordinates on a packet or a normalized copy never count as another fix.
    count, valid, first, last = db.execute(
        "SELECT count(*), count(CASE WHEN typeof(journal)='integer' AND journal>=? "
        "AND journal<? THEN 1 END), min(journal), max(journal) FROM reading "
        "WHERE installation=? AND session=? AND source='Handset location provider' "
        "AND category='fix'",
        (start, end, installation, session),
    ).fetchone()
    if (not enabled and count) or count != valid:
        return [label + " · conflicting fix records, check original timestamps and settings"]
    if not enabled:
        return [label]
    lines = [f"{label} · {count:,} {'fix' if count == 1 else 'fixes'} in history"]
    if filters is None:
        return lines
    lines.append(f"Whole receiver survey · {(end - start) / 1000:,.1f} s elapsed")
    if not count:
        lines.append("No station fix to plot. Check sync status and the handset's last saved fix.")
    else:
        lines.append(
            f"First fix {stamp(first)} · {(first - start) / 1000:,.1f} s after start · "
            f"last fix {stamp(last)} · {(end - last) / 1000:,.1f} s before end"
        )
        lines.append("Counts include saved fixes before map quality checks.")
    return lines


def summarize(raw, session, timestamp):
    """Only fixed fields from a single, closed, versioned receipt may enter an aggregate."""
    c = raw.get("capture")
    if (
        raw.get("receipt_id") != "capture_summary-" + session
        or not natural(raw.get("at"))
        or raw["at"] >= 253402214400000
        or raw["at"] != timestamp
        or not isinstance(c, dict)
        or type(c.get("version")) is not int
        or c["version"] != 1
        or c.get("session") != session
        or c.get("source") not in tuple(SOURCES)
        or c.get("state") not in tuple(TERMINAL)
        or c.get("listener_registered") is not False
        or type(c.get("interrupted")) is not bool
        or not all(natural(c.get(k)) for k in COUNTS + TIMES)
        or any(c[k] >= 253402214400000 for k in TIMES)
    ):
        raise ValueError("Incomplete capture summary")
    spans = c.get("intervals")
    if (
        not isinstance(spans, list)
        or len(spans) > 64
        or not all(
            isinstance(s, list)
            and len(s) == 3
            and all(map(natural, s))
            and max(s[:2]) < 253402214400000
            for s in spans
        )
    ):
        raise ValueError("Invalid listener intervals")
    duration = sum(s[2] for s in spans)
    lag, total, peak = c["commit_lag_count"], c["commit_lag_total_ms"], c.get("max_commit_lag_ms")
    if (
        duration > c["active_ms"]
        or (not c["omitted_intervals"] and duration != c["active_ms"])
        or c["inserted"] > c["accepted"]
        or (c["state"] == "insufficient" and c["inserted"])
        or lag > c["inserted"]
        or c["filtered_callbacks"] > c["callbacks"]
        or type(peak) is not int
        or (not lag and (peak != -1 or total))
        or (lag and not (0 <= peak <= total <= lag * peak))
    ):
        raise ValueError("Inconsistent recorder totals")
    requests = {}
    if c["source"] == "Bluetooth LE":
        for key in ("ble_balanced_requests", "ble_low_power_requests", "ble_scan_gaps"):
            if key in c:
                if not natural(c[key]):
                    raise ValueError("Invalid BLE request counters")
                requests[key] = c[key]
        if c.get("ble_overlap_version") == 1:
            overlaps = c.get("ble_overlap_callbacks")
            skew = c.get("ble_overlap_max_skew_ns")
            filtered = c["filtered_callbacks"]
            if (
                type(c["ble_overlap_version"]) is not int
                or not natural(overlaps)
                or overlaps > min(filtered, c["callbacks"] - filtered)
                or not natural(skew)
                or skew > 5_000_000
                or bool(overlaps) != bool(skew)
                or overlaps + c["accepted"] + c["duplicates"] + c["rejected"] > c["callbacks"]
            ):
                raise ValueError("Invalid BLE overlap counters")
            requests.update(
                ble_overlap_version=1, ble_overlap_callbacks=overlaps, ble_overlap_max_skew_ns=skew
            )
        if "interval_modes" in c:
            modes = c["interval_modes"]
            if (
                not isinstance(modes, list)
                or len(modes) != len(spans)
                or any(v not in ("low_power", "balanced", "unknown") for v in modes)
            ):
                raise ValueError("Invalid BLE interval modes")
            requests["interval_modes"] = modes
    return dict(
        **requests,
        **{k: c[k] for k in COUNTS + TIMES},
        source=c["source"],
        state=c["state"],
        interrupted=c["interrupted"],
        mean_commit_lag_ms=round(total / lag, 1) if lag else None,
        max_commit_lag_ms=peak if lag else None,
        clock_changed=any(abs(end - start - ms) > 2000 for start, end, ms in spans),
        intervals=spans,
        rf_loss="unknown",
    )


def _instrument(rows, source):
    """Use only the selected recording's own diagnostic anchors, never adjacent sessions."""
    samples = {}
    for t, row in rows:
        tick = row.get("elapsed_ms")
        sources = row.get("sources")
        if (
            not natural(row.get("version"))
            or row["version"] != 1
            or not natural(t)
            or not natural(row.get("at"))
            or row["at"] != t
            or not natural(tick)
            or tick in samples
            or row.get("anchor") != source
            or not isinstance(sources, dict)
            or not isinstance(sources.get(source), dict)
        ):
            return {"unverified": True}
        samples[tick] = row
    ordered = sorted(samples)
    out = {"count": len(ordered)}
    context = receiver_context(samples[t] for t in ordered)
    if context:
        out["receiver_context"] = context
    # A health tick can lack either platform reading. Preserve the denominator
    # separately so missing values never become battery or interactive time.
    power = [row.get("plugged") for row in samples.values()]
    valid_power = [v for v in power if type(v) is int and v in (0, 1, 2, 4, 8)]
    interactive = [
        row["interactive"] for row in samples.values() if type(row.get("interactive")) is bool
    ]
    out.update(
        power_samples=len(valid_power),
        external_power_count=sum(v != 0 for v in valid_power),
        screen_samples=len(interactive),
        noninteractive_count=interactive.count(False),
    )
    for field, low, high in (
        ("battery_pct", 0, 100),
        ("battery_deci_c", -500, 1000),
        ("thermal_status", 0, 6),
        ("reported_current_ua", -30_000_000, 30_000_000),
    ):
        values = [samples[t][field] for t in ordered if field in samples[t]]
        if values and all(type(v) is int and low <= v <= high for v in values):
            out[field] = {
                "count": len(values),
                "first": values[0],
                "last": values[-1],
                "high": max(values),
                "median": median(values),
            }
    cpu = elapsed = 0
    for a, b in pairwise(ordered):
        step = samples[b].get("interval_ms")
        busy = samples[b].get("app_cpu_ms")
        if natural(step) and natural(busy) and step == b - a:
            cpu += busy
            elapsed += step
    if elapsed:
        out.update(app_cpu_one_core_pct=round(100 * cpu / elapsed, 2), covered_ms=elapsed)
    out["longest_gap_ms"] = max((b - a for a, b in pairwise(ordered)), default=None)
    return out


def capture(db, installation, session, filters):
    """Scope summaries to a resolved private session. Never scale a receipt to a time window."""
    if not session or not installation:
        return None
    if any(filters.get(k) for k in ("start", "end", "site", "address", "receiver")):
        return {"status": "Open the whole survey to see listener timing"}
    # Every receipt is checked or the scope is rejected. Sorting by cursor can
    # make SQLite walk the entire installation to find an absent summary.
    rows = db.execute(
        "SELECT id,journal FROM reading WHERE installation=? AND session=? AND "
        "source='Receiver journal' AND category='receipt' LIMIT ?",
        (installation, session, LIMIT + 1),
    ).fetchall()
    if len(rows) > LIMIT:
        return {"status": "Too many receipts to verify a single final summary"}
    get = originals(db, private=True)
    final, diagnostics = [], []
    for ident, t in rows:
        raw = get(ident, installation)
        if isinstance(raw, dict) and raw.get("state") == "capture_summary":
            final.append((ident, raw, t))
        if isinstance(raw, dict) and raw.get("state") == "sweep_health":
            diagnostics.append((t, raw))
    if not final:
        return {"status": "Final recorder timing unavailable · RF loss unknown"}
    if len(final) != 1:
        return {"status": "Conflicting final receipts · timing unavailable"}
    ident, raw, timestamp = final[0]
    try:
        info = summarize(raw, session, timestamp)
    except ValueError:
        return {"status": "Unverified recorder receipt · timing unavailable"}
    source = info["source"]
    if filters.get("source") and filters["source"] not in (source, "Receiver journal"):
        return None
    (retained,) = db.execute(
        "SELECT count(*) FROM reading WHERE installation=? AND session=? "
        "AND source=? AND category=?",
        (installation, session, source, SOURCES[source]),
    ).fetchone()

    def measurements():
        for (t,) in db.execute(
            "SELECT journal FROM reading WHERE installation=? AND session=? AND source=? "
            "AND category=? ORDER BY journal",
            (installation, session, source, SOURCES[source]),
        ):
            yield t

    if not info["failed"] and not filters.get("category"):
        windows = delivery_quarters(info, retained, measurements())
        if windows:
            info["delivery_quarters"] = windows
    if diagnostics:
        info["instrument"] = _instrument(diagnostics, source)
    return dict(info, id=ident, status="Whole survey · final receipt", retained=retained)


def _instrument_lines(data):
    if data.get("unverified"):
        return ["Phone health unverified · check the original recording receipts"]
    parts = [f"Phone health · {data['count']} readings"]
    if data["longest_gap_ms"] is not None:
        parts.append(f"largest internal gap {data['longest_gap_ms'] / 1000:.1f} s")
    if t := data.get("battery_deci_c"):
        parts.append(f"battery peak {t['high'] / 10:.1f} °C")
    if b := data.get("battery_pct"):
        parts.append(f"charge {b['first']}% → {b['last']}%")
    if h := data.get("thermal_status"):
        parts.append(f"peak Android thermal status {h['high']}")
    lines = [" · ".join(parts)]
    if c := data.get("receiver_context"):
        motion = c.get("motion", {})
        lines.append(
            f"Receiver motion · {c.get('intervals', 0)} intervals · "
            f"{motion.get('variation', 0)} varied · {motion.get('quiet', 0)} quiet · "
            f"{motion.get('unknown', 0)} unknown · "
            f"{c.get('tilt', {}).get('changed', 0)} tilt changes"
            f" · {c.get('clock_changes', 0)} clock shifts · {c.get('unverified', 0)} unverified. "
            "Quiet alone cannot establish a fixed receiver."
        )
        if c.get("position"):
            lines.append(
                "GPS accuracy samples · "
                + " · ".join(f"{key.replace('_', ' ')} {n}" for key, n in c["position"].items())
            )
    observed = []
    for label, key, total in (
        ("external power", "external_power_count", "power_samples"),
        ("noninteractive", "noninteractive_count", "screen_samples"),
    ):
        known = data[total]
        missing = data["count"] - known
        text = f"{label} {data[key]}/{known}" if known else f"{label} unknown"
        if known and missing:
            text += f" ({missing} unknown)"
        observed.append(text)
    lines.append("Phone samples · " + " · ".join(observed) + " · sampled states only")
    if "app_cpu_one_core_pct" in data:
        lines.append(
            f"Pocket CPU · {data['app_cpu_one_core_pct']:.1f}% of one core"
            f" over {data['covered_ms'] / 1000:.1f} s of matched intervals"
        )
    if v := data.get("reported_current_ua"):
        lines.append(
            f"Android current field · median {v['median']:g} µA as reported · n={v['count']}"
            " · sign and scale unverified"
        )
        if b and b["count"] == v["count"] == data["count"]:
            change = b["last"] - b["first"]
            if abs(change) >= 2 and change * v["median"] < 0:
                lines.append(
                    "Charge trend and median current sign disagree. Check sensor calibration "
                    "before estimating battery life."
                )
    return lines


def coverage_lines(info):
    if not info:
        return []
    lines = [info["status"]]
    if "source" not in info:
        return lines
    c = info
    lines.append(
        f"{c['source']} · {c['state']} · listener {c['active_ms'] / 1000:.3f} s"
        + (" since restart · gap" if c["interrupted"] else "")
        + f" · {c['callbacks']} callbacks · {c['inserted']} fresh commits"
        + f" · {c['retained']} fresh rows in history · {c['cached']} cache entries"
    )
    lines.append(
        f"{c['duplicates']} repeats · {c['rejected']} excluded · {c['failed']} failed writes"
        + f" · peak queue {c['queue_peak']} batches · RF loss unknown"
    )
    if c["source"] == "Bluetooth LE":
        subset = c["filtered_callbacks"]
        if "ble_overlap_callbacks" in c:
            lines.append(
                f"BLE callbacks · {c['callbacks'] - subset} unfiltered · {subset} filtered · "
                f"{c['ble_overlap_callbacks']} probable overlaps counted once"
            )
        elif 0 < subset < c["callbacks"]:
            lines.append(
                "Both BLE scans delivered. Saved row counts may include overlapping callbacks."
            )
    if "ble_balanced_requests" in c and "ble_low_power_requests" in c:
        lines.append(
            f"BLE starts requested · {c['ble_balanced_requests']} balanced · "
            f"{c['ble_low_power_requests']} low power · Android controls delivery"
        )
    if quarters := c.get("delivery_quarters"):
        minutes = sum(q["duration_ms"] for q in quarters) / 240000
        lines.append(
            f"Listener quarters · {minutes:.1f} min each, earliest first · fresh readings "
            + " / ".join(str(q["fresh"]) for q in quarters)
        )
        occupied = " / ".join(str(q["occupied_seconds"]) for q in quarters)
        gaps = " / ".join(f"{q['largest_gap_ms'] / 1000:.1f}" for q in quarters)
        lines.append(
            f"Seconds with readings · {occupied} · longest gaps (s) · {gaps}. "
            "Includes each window’s edges. A drop alone cannot distinguish reception "
            "changes from fewer broadcasts."
        )
    if c.get("ble_scan_gaps"):
        lines.append(f"Known BLE scan gaps · {c['ble_scan_gaps']} · coverage incomplete")
    lag = c["commit_lag_count"]
    lines.append(
        f"Callback to commit · mean {c['mean_commit_lag_ms']} ms"
        + f" · max {c['max_commit_lag_ms']} ms · n={lag}"
        if lag
        else "Callback to commit unavailable"
    )
    if c["clock_changed"]:
        lines.append("Wall clock changed · listener duration uses elapsed time")
    if c["omitted_intervals"]:
        lines.append(f"{c['omitted_intervals']} earlier intervals outside receipt detail")
    if c["retained"] != c["inserted"]:
        lines.append("Counts differ · check interruption, partial history or sync progress")
    if c["state"] == "insufficient" or not c["inserted"]:
        lines.append("No fresh commits · cached entries cannot establish receiver coverage")
    if "instrument" in c:
        lines.extend(_instrument_lines(c["instrument"]))
    return lines


def verified_assets(db, installation, keys):
    """Match current registry records only. Absence of synced owner context is unknown."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='context'").fetchone():
        return None
    claims = {}
    for (body,) in db.execute(
        "SELECT body FROM context WHERE installation=? AND kind='asset_identity'",
        (installation,),
    ):
        item = json.loads(body)
        key = item["protocol"], item["addr"].upper()
        claims.setdefault(key, set()).add(item.get("asset_id"))
    if not claims:
        return None
    ids = set()
    for proto, addr, status in db.execute(
        "SELECT protocol,address,status FROM registry_status WHERE installation=?",
        (installation,),
    ):
        key = proto, addr.upper()
        linked = claims.get(key, set())
        if key in keys and status == "verified equipment association" and len(linked) == 1:
            ids.update(v for v in linked if isinstance(v, str) and v)
    return len(ids)


def clues(db, installation, condition, args, join, protocol):
    """Newest selected measurement per exact receiver lane, independent of page and address rate."""
    if not installation:
        return None
    # Bound on-demand decoding on stations that lack a current disposable projection.
    selection = f"""
        WITH current AS (
            SELECT r.id,r.installation,r.source,r.category,r.journal,r.address,
                {protocol} protocol,
                count(*) OVER () AS measurements,
                row_number() OVER (
                    PARTITION BY r.source,upper(r.address),r.receiver
                    ORDER BY r.journal DESC,r.cursor DESC,r.id DESC
                ) AS ranking
            {join}
            WHERE {condition} AND r.installation=? AND r.address<>'' AND r.journal IS NOT NULL
              AND ((r.source='Bluetooth LE' AND r.category='advertisement')
                OR (r.source='Bluetooth Classic' AND r.category='classic_response')
                OR (r.source='Android Wi-Fi' AND r.category='platform_update')
                OR (r.source='Native Wi-Fi' AND r.category='beacon'))
        )
        SELECT *,count(*) OVER () AS lanes FROM current WHERE ranking=1
        ORDER BY journal DESC,id DESC LIMIT 512
    """
    rows = [dict(r) for r in db.execute(selection, (*args, installation))]
    if not rows:
        return None
    attach(db, rows)
    interfaces, register, formats, types, models = set(), set(), set(), set(), set()
    unknown = 0
    for row in rows:
        desc = row.get("interpretation", {})
        unknown += desc.get("level", "unknown") == "unknown"
        codes = {key for key, _, _ in desc.get("facts", [])}
        proto = row["protocol"]
        if proto == "wifi" and codes.intersection(("wifi.client", "wifi.search", "wifi.ambiguous")):
            proto = "client or unclear"
        key = proto, row["address"].upper()
        interfaces.add(key)
        if desc and proto != "client or unclear" and desc["state"] != "withheld":
            register.add(key)
        for code in codes:
            rule = radio_id.RULES[code]
            if rule.level in ("format", "protocol", "service"):
                formats.add(rule.label)
            elif rule.level == "claimed type":
                types.add(rule.label)
            elif rule.level == "model candidate":
                models.add(rule.label)
    return dict(
        measurements=rows[0]["measurements"],
        lanes=rows[0]["lanes"],
        checked=len(rows),
        exact=len(interfaces),
        formats=len(formats),
        types=len(types),
        models=len(models),
        unknown=unknown,
        verified_registry=verified_assets(db, installation, register),
    )


def clue_lines(c):
    if not c:
        return []
    registry = c["verified_registry"]
    verified = (
        "registry unavailable"
        if registry is None
        else f"{registry} current verified registry matches"
    )
    return [
        f"{c['measurements']} measured BLE, Classic and Wi-Fi rows · "
        f"checked {c['checked']} of {c['lanes']} latest readings by source, address and receiver",
        f"Within those readings · {c['exact']} exact radio identities · {c['formats']} distinct "
        f"formats or services · {c['types']} advertised types · {c['models']} model candidates",
        f"{verified} · {c['unknown']} unclassified readings · physical device count unknown",
    ]
