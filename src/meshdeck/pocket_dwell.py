"""Read timing sidecars without synthesizing measurements, frequencies or coverage."""

import hashlib
import json
import re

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
