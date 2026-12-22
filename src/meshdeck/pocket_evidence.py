"""Historical Pocket evidence. No collector, control socket or network access."""

import datetime as dt
import json
import math
import re
import statistics
import zlib
from bisect import bisect_right
from collections import defaultdict
from functools import lru_cache
from itertools import pairwise
from zoneinfo import ZoneInfo

USB = "USB receiving radio"
LORA = "LoRa"
NODE = re.compile(r"![0-9a-f]{8}")


def number(v, lo, hi):
    return type(v) in (float, int) and lo <= v <= hi and math.isfinite(v)


def second_ms(v):
    return int(v * 1000) if number(v, 0, 1e11) and 0 < v < 1e11 else None


def packet(raw):
    start, limit = raw.get("hop_start"), raw.get("hop_limit")
    relay = raw.get("relay_node")
    hops = None
    if type(start) is int and type(limit) is int and 0 <= limit <= start <= 7 and start > 0:
        hops = start - limit
    normalized = "addr" in raw and "received" in raw
    received = raw.get("received") if normalized else second_ms(raw.get("time"))
    radio = raw.get("rx_time") if normalized else second_ms(raw.get("rx_time"))
    fix = raw.get("fix" if normalized else "observer_gps")
    measured = second_ms(fix.get("time")) if isinstance(fix, dict) and not fix.get("mock") else None
    return dict(
        origin=raw.get("source", raw.get("addr")),
        receiver=raw.get("receiver_node"),
        packet=raw.get("packet_id"),
        relay=f"0x{relay:02X}" if type(relay) is int and 1 <= relay <= 255 else None,
        hops=hops,
        start=start,
        limit=limit,
        rssi=raw.get("rssi"),
        snr=raw.get("snr"),
        mqtt=raw.get("via_mqtt"),
        arrival=raw.get("arrival_phase"),
        classification=raw.get("class"),
        transport=raw.get("transport"),
        fix_reason=raw.get("gps_reason"),
        radio_ms=radio or None,
        received_ms=received,
        fix_lag_ms=received - measured if measured and type(received) is int else None,
    )


def describe(p):
    def val(k):
        return "unknown" if p[k] is None else str(p[k])

    return (
        f"Origin {val('origin')} · packet {val('packet')} · receiver {val('receiver')} · "
        f"relay byte {val('relay')} · hops used {val('hops')} "
        f"(start {val('start')}, left {val('limit')}) · "
        f"last link {val('rssi')} dBm / {val('snr')} dB SNR · MQTT {val('mqtt')} · "
        f"transport {val('transport')} · arrival {val('arrival')} · {val('classification')} · "
        f"receiver fix {val('fix_reason')}"
    )


def originals(db, *, private=False):
    # Request-local cache. A page, its predecessors and its normalized twins
    # often share the same compressed blocks.
    @lru_cache(maxsize=3)
    def lines(block):
        found = db.execute("SELECT data FROM block WHERE id=?", (block,)).fetchone()
        if not found:
            raise ValueError("Missing journal block")
        try:
            return zlib.decompress(found[0]).splitlines()
        except zlib.error as exc:
            raise ValueError("Invalid journal block") from exc

    def raw(ident, installation):
        index = db.execute(
            "SELECT block,offset,cursor FROM reading WHERE id=? AND installation=?",
            (ident, installation),
        ).fetchone()
        if not index:
            raise ValueError("Missing journal entry")
        block, offset, cursor = index
        rows = lines(block)
        if not 0 <= offset < len(rows):
            raise ValueError("Invalid journal offset")
        rec = json.loads(rows[offset])
        if rec.get("record_id") != f"{installation}/{cursor}":
            raise ValueError("Journal identity mismatch")
        measurement = rec.get("measurement", {})
        return measurement.get("retained_original", None if private else measurement)

    return raw


def fresh(p, receiver):
    transport = p["transport"]
    return (
        receiver
        and p["receiver"] == receiver
        and isinstance(p["origin"], str)
        and p["origin"]
        and p["origin"] != receiver
        and p["mqtt"] is False
        and p["classification"] == "fresh"
        and (transport is None or type(transport) is int and 1 <= transport <= 4)
    )


def previous_packet(db, raw, row, p):
    # Even when sorted by recording time, compare in radio event order. A
    # same-time tie is broken by the journal cursor, never by import order.
    if (
        not row["session"]
        or not row["event"]
        or row["event"] != p["radio_ms"]
        or row["address"] != p["origin"].upper()
    ):
        return None, "missing survey, event time or origin"
    earlier = db.execute(
        """SELECT id,event FROM reading WHERE installation=? AND session=?
        AND source='USB receiving radio' AND category='fresh'
        AND receiver=? AND address=? AND (event,cursor)<(?,?)
        ORDER BY event DESC,cursor DESC LIMIT 33""",
        (
            row["installation"],
            row["session"],
            row["receiver"],
            row["address"],
            row["event"],
            row["cursor"],
        ),
    )
    for n, (ident, event) in enumerate(earlier):
        if n == 32:
            return None, "preceding 32 candidates ineligible"
        prior = packet(raw(ident, row["installation"]))
        if (
            fresh(prior, row["receiver"])
            and prior["origin"] == p["origin"]
            and prior["radio_ms"] == event
        ):
            return prior, None
    return None, None


def packet_identity(source, data, *, explicit=False):
    received = second_ms(data.get("time")) if source == USB else data.get("received")
    origin = data.get("source") if source == USB else data.get("addr")
    # RfEvidence.packet normalizes an absent wire ID to zero. Accept that
    # correspondence only when both event sequences were independently indexed.
    pid = data.get("packet_id", 0) if explicit else data.get("packet_id")
    if (
        type(received) is not int
        or received <= 0
        or type(pid) is not int
        or not 0 <= pid <= 0xFFFFFFFF
        or not origin
        or not data.get("receiver_node")
    ):
        return None
    radio = second_ms(data.get("rx_time")) if source == USB else data.get("rx_time") or None
    fields = (
        "class",
        "via_mqtt",
        "transport",
        "rssi",
        "snr",
        "relay_node",
        "hop_start",
        "hop_limit",
    )
    return (origin, data["receiver_node"], pid, received, radio, *(data.get(k) for k in fields))


def counterpart(db, raw, row, data, refs):
    """Prove a one-to-one correspondence in either direction, or leave both rows separate."""
    inst, sid = row["installation"], row["session"]
    if not sid or not row["event"]:
        return None, "insufficient packet evidence"
    session_receiver = None
    if not row["receiver"]:
        # Early packets and their normalized copies both omitted the node.
        # Use only a single closed session's node to scope the pair. The packet
        # itself still has unknown receiver and remains ineligible for routing.
        sessions = db.execute(
            "SELECT receiver FROM survey WHERE installation=? AND session=? "
            "AND kind='receiver_run' AND ended>0 LIMIT 2",
            (inst, sid),
        ).fetchall()
        if len(sessions) != 1 or not NODE.fullmatch(sessions[0][0] or ""):
            return None, "insufficient packet evidence"
        session_receiver = sessions[0][0]

    def identity(source, original, *, explicit=False):
        if not isinstance(original, dict):
            return None
        if session_receiver:
            if original.get("receiver_node"):
                return None
            original = dict(original, receiver_node=session_receiver)
            # In this legacy writer, normalized rows could omit the false
            # MQTT flag. Require an explicit false on the USB original.
            if source == LORA and "via_mqtt" not in original:
                original["via_mqtt"] = False
        return packet_identity(source, original, explicit=explicit)

    def method(label):
        return label + " · session receiver only" if session_receiver else label

    seq = None
    if refs:
        seq = db.execute("SELECT event_seq FROM packet_ref WHERE ident=?", (row["id"],)).fetchone()
    if seq:
        candidates = db.execute(
            """SELECT r.id,r.cursor,r.source FROM packet_ref p JOIN reading r ON r.id=p.ident
            WHERE p.installation=? AND p.session=? AND p.event_seq=?
            AND r.installation=p.installation AND r.session=p.session AND r.source=p.source
            LIMIT 3""",
            (inst, sid, seq[0]),
        ).fetchall()
        if len(candidates) > 1:
            if len(candidates) != 2 or {r[2] for r in candidates} != {USB, LORA}:
                return None, "ambiguous event sequence"
            ident, cursor, source = next(r for r in candidates if r[0] != row["id"])
            key = identity(row["source"], data, explicit=True)
            if not key or identity(source, raw(ident, inst), explicit=True) != key:
                return None, "event sequence conflicts with original"
            return dict(
                id=ident, cursor=cursor, source=source, method=method("event sequence")
            ), method("event sequence")

    # Legacy exports omit USB event_seq. Never link by packet ID or nearest
    # timestamp alone. Require a single match on BOTH sides in the same scope.
    key = identity(row["source"], data)
    if not key:
        return None, "insufficient packet evidence"
    candidates = db.execute(
        """SELECT id,cursor,source FROM reading
        WHERE installation=? AND session=? AND source IN ('USB receiving radio','LoRa')
        AND receiver=? AND address=? AND event=? LIMIT 33""",
        (inst, sid, row["receiver"], row["address"], row["event"]),
    ).fetchall()
    if len(candidates) > 32:
        return None, "too many simultaneous candidates"
    matches = [
        (ident, cursor, source)
        for ident, cursor, source in candidates
        if identity(source, raw(ident, inst)) == key
    ]
    if len(matches) < 2:
        return None, "no matching original available"
    if len(matches) != 2 or {r[2] for r in matches} != {USB, LORA}:
        return None, "ambiguous legacy evidence"
    ident, cursor, source = next(r for r in matches if r[0] != row["id"])
    if refs:
        candidate = db.execute(
            "SELECT event_seq FROM packet_ref WHERE ident=?", (ident,)
        ).fetchone()
        if candidate and (
            seq
            or db.execute(
                "SELECT 1 FROM packet_ref WHERE installation=? AND session=? "
                "AND event_seq=? AND ident<>? LIMIT 1",
                (inst, sid, candidate[0], ident),
            ).fetchone()
        ):
            return None, "conflicting event sequences"
    reason = method("unique matching packet and arrival")
    return dict(id=ident, cursor=cursor, source=source, method=reason), reason


def enrich(db, rows):
    raw = originals(db)
    refs = db.execute("SELECT 1 FROM sqlite_master WHERE name='packet_ref'").fetchone()
    legacy = {}
    for row in reversed(rows):
        if row["source"] not in (USB, LORA):
            continue
        data = raw(row["id"], row["installation"])
        p = row["link"] = packet(data)
        prefix = (
            "Normalized observation · excluded from USB totals · " if row["source"] == LORA else ""
        )
        row["evidence"] = prefix + describe(p)
        complete = "event" in row and "session" in row
        if complete:
            twin, reason = counterpart(db, raw, row, data, refs)
            p.update(counterpart=twin, pairing=reason)
            if twin:
                row["evidence"] += f" · Linked {twin['source']} #{twin['id']} ({reason})"
            else:
                row["evidence"] += f" · Unlinked ({reason})"
        if row["source"] != USB or not fresh(p, row["receiver"]):
            continue
        if complete:
            before, issue = previous_packet(db, raw, row, p)
            if issue:
                row["evidence"] += " · Path comparison unavailable (" + issue + ")"
        else:
            # Compatibility for legacy callers passing partial rows without
            # event/cursor columns. Keep even these scoped by original session.
            sid = db.execute("SELECT session FROM reading WHERE id=?", (row["id"],)).fetchone()[0]
            key = (row["installation"], sid, row["receiver"], p["origin"])
            before = legacy.get(key)
            legacy[key] = p
        if before and any(
            before[k] is not None and p[k] is not None and before[k] != p[k]
            for k in ("relay", "hops")
        ):
            p["path_change"] = {k: before[k] for k in ("packet", "relay", "hops", "rssi")}
            prior = {k: v if v is not None else "unknown" for k, v in p["path_change"].items()}
            row["evidence"] += (
                f" · Path evidence changed since packet {prior['packet']}"
                f" (relay {prior['relay']}, hops used {prior['hops']}, "
                f"last link {prior['rssi']} dBm)"
            )


def stamp(t):
    if not t:
        return "unknown"
    return dt.datetime.fromtimestamp(t / 1000, ZoneInfo("America/New_York")).strftime(
        "%Y-%m-%d %H:%M:%S ET"
    )


def timeline(test):
    edits = {e["index"]: e for e in test.get("edits", [])}
    moved = False
    phases = []
    notices = []
    for i, mark in enumerate(test["marks"]):
        kind = mark.get("kind") or ("end" if mark.get("end") else "phase")
        if kind == "receiver" or "kind" not in mark and mark["label"] == "Receiver moved":
            moved = True
            notices.append(stamp(mark["at"]) + " · Receiver moved · repeat with a fixed receiver")
            continue
        basis = mark.get("basis", "operator")
        at = mark["at"]
        edit = edits.get(i, {})
        if edit.get("action") == "correct":
            basis, at = "corrected", edit["actual_at"]
        elif edit.get("action") == "missed":
            basis = "missed"
        if phases and at <= phases[-1]["at"]:
            raise ValueError("Crossed isolation phase boundaries")
        phases.append(
            dict(
                index=i,
                label=mark["label"],
                kind=kind,
                basis=basis,
                at=at,
                raw_at=mark["at"],
                planned_at=mark.get("planned_at"),
                actual_at=at if basis in ("operator", "corrected") else None,
                cue_at=mark.get("cue_at"),
                recorded_at=mark.get("recorded_at"),
            )
        )
    return phases, moved, notices


def selected(test):
    chosen = {a.upper(): ("reference", a) for a in test.get("references", []) if a}
    items = test.get("items", [])
    for index, address in test.get("targets", {}).items():
        if address and index.isdecimal() and int(index) < len(items):
            chosen.setdefault(address.upper(), ("target", items[int(index)]))
    return chosen


def experiment_samples(db, installation, session, phases, chosen):
    # One pass per experiment. All-address counts remain distinct from selected
    # exact-interface statistics. Missing seconds carry no value.
    starts = [p["at"] for p in phases]
    samples = [defaultdict(list) for _ in phases]
    counts = [0] * len(starts)
    timing = [dict(late=0, clock=0, checked=0) for _ in starts]
    if len(starts) < 2:
        return counts, samples, timing
    read = originals(db, private=True)
    address = "address" if chosen else "NULL"
    for t, addr, rssi, ident in db.execute(
        f"""SELECT journal,{address},rssi,id FROM reading WHERE installation=? AND session=?
        AND source='Bluetooth LE' AND category='advertisement'
        AND journal>=? AND journal<? AND rssi IS NOT NULL""",
        (installation, session, starts[0], starts[-1]),
    ):
        index = bisect_right(starts, t) - 1
        counts[index] += 1
        if addr in chosen and number(rssi, -127, 126):
            samples[index][addr].append((t, rssi))
            raw = read(ident, installation)
            if isinstance(raw, dict):
                cb = raw.get("callback_ms")
                if type(cb) is int:
                    timing[index]["checked"] += 1
                    timing[index]["late"] += int(cb >= starts[index + 1])
                shift = raw.get("wall_change_ms")
                if type(shift) is int and abs(shift) >= 2000:
                    timing[index]["clock"] += 1
    return counts, samples, timing


def measure(address, choice, samples, lo, hi, baseline):
    role, label = choice
    values = [value for _, value in samples]
    median = statistics.median(values) if values else None
    earlier = baseline.get(address)
    base = earlier["median"] if earlier else median
    delta = median - base if median is not None and base is not None else None
    times = sorted(t for t, _ in samples)
    gap = max(b - a for a, b in pairwise([lo, *times, hi])) if times else None
    lag = hi - times[-1] if times else None
    bins = len({t // 10000 for t, _ in samples})
    stale = lag is not None and lag > 30000
    supported = bins >= 3 and hi - lo >= 30000 and gap <= 30000
    usable = (
        role == "reference"
        and delta is not None
        and not stale
        and (not earlier or not earlier["stale"])
    )
    seconds = defaultdict(list)
    truncated = False
    for t, value in samples:
        relative = (t - lo) // 1000
        if relative < 180:
            seconds[relative].append(value)
        else:
            truncated = True
    return dict(
        role=role,
        address=address,
        label=label,
        n=len(values),
        median=median,
        min=min(values, default=None),
        max=max(values, default=None),
        delta=delta,
        lag_ms=lag,
        max_gap_ms=gap,
        bins=bins,
        supported=supported,
        stale=stale,
        missing=not values,
        usable_ref=usable,
        shifted=usable and abs(delta) >= 6,
        points=[[k, statistics.fmean(v), len(v)] for k, v in sorted(seconds.items())],
        truncated=truncated,
    )


def experiments(db, installation, session, isolation=None):
    if not session or not installation:
        return []
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='context'").fetchone():
        return []
    output = []
    for (body,) in db.execute(
        "SELECT body FROM context WHERE installation=? AND kind='receipt' AND ident GLOB "
        "'isolation/v1/*' ORDER BY ident",
        (installation,),
    ):
        test = json.loads(json.loads(body)["row"])
        if test["session"] != session:
            continue
        try:
            phases, moved, notices = timeline(test)
        except ValueError:
            output.append("Invalid isolation phase order · statistics unavailable")
            continue
        chosen = selected(test)
        ref_count = sum(role == "reference" for role, _ in chosen.values())
        counts, samples, timing = experiment_samples(db, installation, session, phases, chosen)
        result = dict(
            id=test.get("id"),
            session=session,
            timed=test.get("timed", False),
            method="Raw BLE median dBm, min…max, change vs baseline. "
            "Points are 1 s means from phase start. Occupied 10 s bins use epoch time.",
            interrupted=test.get("interrupted"),
            receiver_moved=moved,
            phases=[],
        )
        baseline = {}
        output.extend(notices)
        if result["interrupted"]:
            output.append("Trial interrupted · " + str(result["interrupted"]))
        for i, m in enumerate(phases):
            line = stamp(m["at"]) + " · " + m["label"] + " · " + m["basis"]
            if m["kind"] == "end":
                output.append(line)
                break
            hi = phases[i + 1]["at"] if i + 1 < len(phases) else None
            issue = ""
            if hi is None:
                issue = "Open interval · waiting for next marker"
            elif m["basis"] == "missed":
                issue = "Missed step · exclude"
            elif m["basis"] == "planned":
                issue = ("Cue sent" if m["cue_at"] else "Cue missed") + " · movement unconfirmed"
            elif phases[i + 1]["basis"] == "interrupted":
                issue = "Recording or clock interrupted"
            series = []
            if hi is not None:
                line += f" · {counts[i]} BLE observations across all addresses"
                series = [
                    measure(addr, choice, samples[i].get(addr, []), m["at"], hi, baseline)
                    for addr, choice in chosen.items()
                ]
                if i == 0:
                    baseline = {r["address"]: r for r in series}
            usable = sum(r["usable_ref"] for r in series)
            shifted = sum(r["shifted"] for r in series)
            if shifted:
                line += " · " + (
                    "Simultaneous reference changes" if shifted >= 2 else "Reference changed"
                )
                line += f" · {shifted}/{usable} shifted ≥6 dB"
            if timing[i]["late"]:
                line += f" · {timing[i]['late']} selected callbacks crossed the phase boundary"
            if timing[i]["clock"]:
                issue = (
                    issue + " · " if issue else ""
                ) + "Recorder clock shifted. Repeat this phase."
            if issue:
                line += " · " + issue
            output.append(line)
            result["phases"].append(
                dict(
                    **m,
                    end_ms=hi,
                    issue=issue,
                    receiver_moved=moved,
                    shifted=shifted,
                    usable_refs=usable,
                    references_incomplete=usable < ref_count,
                    series=series,
                    samples=counts[i] if hi is not None else None,
                )
            )
        if isolation is not None:
            isolation.append(result)
    return output


def fix_exclusion(row, packet_row, survey):
    """Mirror the private receiver importer. No coordinates from packet origins."""
    receiver = survey.get("node")
    if not receiver or not NODE.fullmatch(receiver) or packet_row.get("receiver_node") != receiver:
        return "unverified receiver"
    origin = packet_row.get("source")
    if not isinstance(origin, str) or not NODE.fullmatch(origin) or origin == receiver:
        return "unknown or local source"
    if packet_row.get("class") != "fresh" or packet_row.get("via_mqtt") is not False:
        return "non-local transport or historical"
    transport = packet_row.get("transport")
    if type(transport) is not int or not 1 <= transport <= 4:
        return "unsupported transport"
    fix = packet_row.get("observer_gps")
    if (
        survey.get("gps") != 1
        or not isinstance(fix, dict)
        or fix.get("mock")
        or packet_row.get("gps_reason") not in (None, "paired")
    ):
        return "unpaired receiver fix"
    measured = second_ms(fix.get("time"))
    received = second_ms(packet_row.get("rx_time"))
    arrival = second_ms(packet_row.get("time"))
    if not all((measured, received, arrival)):
        return "missing measurement time"
    if abs(measured - received) > 15000 or not 0 <= arrival - measured <= 15000:
        return "stale receiver fix"
    if (
        row["latitude"] != fix.get("lat")
        or row["longitude"] != fix.get("lon")
        or row["accuracy"] != fix.get("accuracy_m")
    ):
        return "receiver fix differs from original"
    if not number(packet_row.get("rssi"), -160, 0) or (
        packet_row.get("snr") is not None and not number(packet_row["snr"], -128, 128)
    ):
        return "invalid link measurement"
    return None


def receiver_route(db, inst, sid):
    info = db.execute(
        "SELECT * FROM survey WHERE installation=? AND session=? "
        "ORDER BY kind='receiver_run' DESC LIMIT 1",
        (inst, sid),
    ).fetchone()
    survey = {}
    if info:
        info = dict(info)
        body = json.loads(info.pop("body", "{}"))
        if info["kind"] == "receiver_run" and body.get("id") == sid:
            survey = body.get("body", {})
            if isinstance(survey, str):
                survey = json.loads(survey)
            if survey.get("node") != info.get("receiver") or survey.get("id", sid) != sid:
                survey = {}
        info = {k: info[k] for k in ("kind", "started", "ended", "receiver", "antenna")}
    rows = db.execute(
        """SELECT id,source,recorded,latitude,longitude,accuracy FROM reading
        WHERE installation=? AND session=? AND latitude IS NOT NULL AND
          (source='Handset location provider' OR
           (source='USB receiving radio' AND category='fresh'))
        ORDER BY recorded,id""",
        (inst, sid),
    )
    raw = originals(db)
    fixes, packets = [], []
    excluded = defaultdict(int)
    total = 0
    for row in rows:
        usb = row["source"] == USB
        if (
            not number(row["latitude"], -90, 90)
            or not number(row["longitude"], -180, 180)
            or not number(row["accuracy"], 0, 1e12)
            or not row["recorded"]
        ):
            excluded["invalid receiver fix"] += 1
            continue
        if usb:
            reason = fix_exclusion(row, raw(row["id"], inst), survey)
            if reason:
                excluded[reason] += 1
                continue
        bucket = packets if usb else fixes
        if len(bucket) < 10000:
            bucket.append(dict(row))
        total += 1
    return {
        "survey": info,
        "fixes": fixes,
        "packets": packets,
        "total": total,
        "excluded": dict(excluded),
        "truncated": total > len(fixes) + len(packets),
    }
