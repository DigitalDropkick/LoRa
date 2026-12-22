"""Read timing sidecars without synthesizing measurements, frequencies or coverage."""

import hashlib
import json
import re
from statistics import median

from .pocket_evidence import stamp

NAME = re.compile(r"([0-9]{4})[.]dwell[.]json")
LIMIT = 48


def verified(folder, row, limit=8388608):
    digest, size = row["digest"], row["bytes"]
    if not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
        raise ValueError("Invalid digest")
    root = folder / "native"
    path = root / digest
    if (
        root.is_symlink()
        or path.is_symlink()
        or not path.is_file()
        or type(size) is not int
        or not 0 <= size <= limit
        or path.stat().st_size != size
    ):
        raise ValueError("Native metadata changed")
    with path.open("rb") as f:
        data = f.read(limit + 1)
    if len(data) != size or hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("Native metadata failed verification")
    return data


def evidence(folder, row):
    match = NAME.fullmatch(row["name"])
    if not match:
        return None
    mhz = int(match[1])
    try:
        data = json.loads(verified(folder, row, 4096))
        seconds, ms = data["requested_seconds"], data["listening_ms"]
        started, state = data.get("started_ms"), data["state"]
        if (
            type(data["frequency_mhz"]) is not int
            or data["frequency_mhz"] != mhz
            or type(seconds) is not int
            or not 5 <= seconds <= 900
            or type(ms) is not int
            or not 0 <= ms <= 86400000
            or state not in ("complete", "cancelled", "low_storage", "capture_failed")
            or (started is None and (ms or state == "complete"))
            or (
                started is not None
                and (type(started) is not int or not 0 < started <= 253402300799999)
            )
        ):
            raise ValueError("Invalid dwell metadata")
        short = ms < seconds * 1000
        status = state.replace("_", " ")
        if short:
            status += " · shorter than requested"
        label = f"{mhz} MHz · {ms / 1000:.3f} s listening / {seconds} s requested · {status}"
        if started:
            label += " · " + stamp(started)
        return dict(
            mhz=mhz,
            verified=True,
            digest=row["digest"],
            state=state,
            started_ms=started,
            requested_seconds=seconds,
            listening_ms=ms,
            short=short,
            line=label,
        )
    except (OSError, TypeError, ValueError, KeyError, OverflowError, RecursionError):
        return dict(
            mhz=mhz,
            verified=False,
            line=f"{mhz} MHz · timing unavailable · report failed verification",
        )


def available(db):
    return db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='native_file'"
    ).fetchone()


def ble_during_wifi(db, folder, installation, filters, receipt):
    """Compare recorded BLE density only where two independent timers overlap."""
    session = filters.get("session")
    if (
        not installation
        or not session
        or not receipt
        or receipt.get("source") != "Bluetooth LE"
        or filters.get("source") not in (None, "", "Bluetooth LE")
        or filters.get("category") not in (None, "", "advertisement")
        or any(filters.get(k) for k in ("site", "start", "end", "address", "receiver"))
        or not available(db)
    ):
        return []
    # Earlier recorders could count one advertisement on two subscriptions.
    # Restrict the comparison to one closed, uninterrupted listener interval.
    if (
        receipt.get("ble_overlap_version") != 1
        or receipt.get("ble_scan_gaps") != 0
        or receipt["state"] not in ("complete", "stopped")
        or receipt["interrupted"]
        or receipt["clock_changed"]
        or receipt["omitted_intervals"]
        or receipt["failed"]
        or receipt["rejected"]
        or receipt["accepted"] != receipt["inserted"]
        or receipt["inserted"] != receipt["retained"]
        or len(receipt["intervals"]) != 1
    ):
        return []
    start, end, _ = receipt["intervals"][0]
    if not 0 < start < end:
        return []
    # Native and BLE session IDs differ. Anchor the capture to an indexed native
    # measurement on this installation, then include its quiet channels too.
    rows = db.execute(
        """
        SELECT name, digest, bytes FROM native_file WHERE installation=?
        AND name GLOB '[0-9][0-9][0-9][0-9].dwell.json'
        AND capture IN (
            SELECT c.capture FROM reading r JOIN capture_reading c ON c.ident=r.id
            WHERE r.installation=? AND r.source='Native Wi-Fi' AND r.category='beacon'
            AND r.event>=? AND r.event<? AND r.event=r.journal
        ) LIMIT ?
        """,
        (installation, installation, start, end, LIMIT + 1),
    ).fetchall()
    if not rows:
        return []
    if len(rows) > LIMIT:
        return ["BLE comparison unavailable · too many channel timers for one comparison."]
    holds = []
    invalid = ["BLE comparison unavailable · channel timing incomplete or inconsistent."]
    for row in rows:
        info = evidence(folder, row)
        if not info or not info["verified"]:
            return invalid
        if info["state"] != "complete" or info["short"]:
            continue
        a, mhz = info["started_ms"], info["mhz"]
        b = a + info["listening_ms"]
        if 2400 <= mhz <= 2500:
            band = "2.4 GHz"
        elif 5000 <= mhz < 5900:
            band = "5 GHz"
        else:
            continue
        if start <= a < b <= end:
            holds.append((a, b, band))
    # Allocate only complete wall-clock bins. Measured t belongs to [a,b).
    bands = {}
    previous = start
    for a, b, band in sorted(holds):
        if a < previous:
            return invalid
        previous = b
        for bucket in range((a + 9999) // 10000, b // 10000):
            bands[bucket] = band
    if not bands:
        return []
    single = len(set(bands.values())) == 1
    # A partial, short or cropped second band must not turn into a clean
    # single-band result. Account for every linked timer before reporting one.
    if single and (len(holds) != len(rows) or len({h[2] for h in holds}) != 1):
        return []
    samples = db.execute(
        """
        SELECT journal/10000, count(*), count(DISTINCT journal/1000)
        FROM reading WHERE installation=? AND session=? AND source='Bluetooth LE'
        AND category='advertisement' AND journal>=? AND journal<? GROUP BY journal/10000
        """,
        (installation, session, start, end),
    )
    occupied = {k: (count, seconds) for k, count, seconds in samples if k in bands}
    lines = [
        "Saved BLE during native Wi-Fi · same installation, separate sessions.",
        "Measurement time · full 10 s bins inside completed holds and a single BLE interval.",
        "Medians count advertisements per occupied bin. Empty bins are shown separately.",
    ]
    for name in ("2.4 GHz", "5 GHz"):
        keys = [k for k, band in bands.items() if band == name]
        if not keys:
            continue
        totals = [occupied[k][0] for k in keys if k in occupied]
        seconds = sum(occupied[k][1] for k in keys if k in occupied)
        typical = f"{median(totals):g}" if totals else "unavailable"
        lines.append(
            f"{name} · {sum(totals):,} ads · {len(totals)}/{len(keys)} bins with readings"
            f" · {seconds}/{len(keys) * 10} seconds with readings · median {typical}"
        )
    if single:
        lines.append(
            f"One band in {len(holds)} verified {'hold' if len(holds) == 1 else 'holds'} · "
            "no cross-band comparison. These counts cannot establish interference, "
            "missed packets or successful Wi-Fi recovery."
        )
    else:
        lines.append(
            "Channel order, screen state and activity can"
            " differ. This comparison cannot establish interference or count missed packets."
        )
    return lines


def survey_dwell(db, folder, installation, session):
    """Read all frequencies of each matched capture, including channels with no beacons."""
    if not session or not installation or not available(db):
        return []
    reports = db.execute(
        """
        SELECT capture,name,digest,bytes FROM native_file WHERE installation=?
        AND capture IN (
            SELECT cr.capture FROM capture_reading cr JOIN reading r ON r.id=cr.ident
            WHERE r.installation=? AND r.session=? AND r.source='Native Wi-Fi'
        ) AND name GLOB '[0-9][0-9][0-9][0-9].dwell.json'
        ORDER BY capture,name LIMIT ?
    """,
        (installation, installation, session, LIMIT + 1),
    ).fetchall()
    if not reports:
        return []
    output = ["Whole linked captures · channel timers. Quiet intervals cannot establish RF loss."]
    previous = None
    for r in reports[:LIMIT]:
        if previous != r["capture"]:
            previous = r["capture"]
            output.append("Capture " + previous)
        info = evidence(folder, r)
        if info:
            output.append(info["line"])
    if len(reports) > LIMIT:
        output.append("First 48 channel reports shown. Open Saved native Wi-Fi reports for more.")
    return output


def attach_dwell(db, folder, out):
    if out["source"] != "Native Wi-Fi":
        return
    missing = "No matching channel timer receipt · listening time unknown"
    out["dwell"] = {"verified": False, "line": missing}
    raw = out["original"].get("measurement", {}).get("retained_original")
    if not isinstance(raw, dict) or not available(db):
        return
    mhz = raw.get("mhz")
    if type(mhz) is not int or not 1000 <= mhz <= 9999 or not isinstance(raw.get("survey"), str):
        return
    rows = db.execute(
        """
        SELECT f.name,f.digest,f.bytes FROM native_file f
        JOIN capture_reading cr ON cr.capture=f.capture
        WHERE cr.ident=? AND f.installation=? AND f.capture=? AND f.name=? LIMIT 2
    """,
        (out["id"], out["installation"], raw["survey"], f"{mhz}.dwell.json"),
    ).fetchall()
    if len(rows) != 1:
        return
    info = evidence(folder, rows[0])
    if not info:
        return
    out["dwell"] = info
    if info["verified"] and info["started_ms"] and type(raw.get("at")) is int:
        offset = raw["at"] - info["started_ms"]
        info["inside"] = 0 <= offset < info["listening_ms"]
        if not info["inside"]:
            delta = offset if offset < 0 else offset - info["listening_ms"]
            info["line"] += f" · measurement outside reported interval ({delta:+d} ms from edge)"
