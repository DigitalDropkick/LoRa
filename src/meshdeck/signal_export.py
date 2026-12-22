"""Read-only, combined phone journals and scoped radio signal archives."""

import hashlib
import json
import re
import sqlite3
import tempfile
import time
import zipfile
import zlib
from collections import Counter
from contextlib import ExitStack
from datetime import UTC, datetime
from functools import lru_cache
from heapq import merge
from itertools import repeat
from threading import BoundedSemaphore

from meshdeck.home_signals import SOURCES
from meshdeck.pocket_history import JOIN, SITE

HOURS = (6, 12, 24, 72, 168)
MODES = ("complete", "incremental", "diagnostic", "period")
MAX_ZIP = 512 * 1024**2
MAX_BLOCK = 32 * 1024**2
SLUG = re.compile("[a-z][a-z0-9_-]{0,31}")
FORMAT = "meshdeck.signals/1"


class InvalidSelection(ValueError):
    """Requested receiver, mode or window is invalid."""


class CheckpointChanged(ValueError):
    """The previous selection no longer describes the same history."""


class ArchiveTooLarge(ValueError):
    """Choose a shorter window to avoid exhausting private temporary storage."""


def receivers(history, *, strict=False):
    root = history.folder / "receivers"
    if strict and (root.is_symlink() or (root.exists() and not root.is_dir())):
        raise ValueError("Unsafe receiver directory")
    if not root.is_dir() or root.is_symlink():
        return {}
    choices = {}
    for path in sorted(root.iterdir()):
        index = path / "history.sqlite3"
        if strict and SLUG.fullmatch(path.name) and (path.is_dir() or path.is_symlink()):
            if path.is_symlink() or index.is_symlink() or not index.is_file():
                raise ValueError("Receiver history unavailable")
        if (
            SLUG.fullmatch(path.name)
            and not path.is_symlink()
            and index.is_file()
            and not index.is_symlink()
        ):
            choices["station." + path.name] = type(history)(path)
    return choices


def _json(value):
    return json.dumps(value, separators=(",", ":"), allow_nan=False).encode() + b"\n"


def _checkpoint(db, scope, private, high):
    anchor = db.execute(
        "SELECT installation,cursor,signature FROM reading WHERE id=?", (high,)
    ).fetchone()
    if high and not anchor:
        raise CheckpointChanged
    # A site reassignment could add older evidence below the last exported ID.
    assignments = []
    if scope == "home":
        assignments = [
            tuple(r)
            for r in db.execute(
                "SELECT installation,assignment_digest FROM home_signal_checkpoint ORDER BY 1"
            )
        ]
        if not assignments:
            raise CheckpointChanged
    key = [FORMAT, scope, private, high, tuple(anchor) if anchor else None, assignments]
    return str(high) + "-" + hashlib.sha256(_json(key)).hexdigest()


def _original_reader(db):
    @lru_cache(maxsize=1)
    def lines(ident):
        row = db.execute("SELECT data,digest FROM block WHERE id=?", (ident,)).fetchone()
        if not row:
            raise ValueError("Missing archived block")
        inflater = zlib.decompressobj()
        data = inflater.decompress(row[0], MAX_BLOCK + 1)
        if (
            not inflater.eof
            or inflater.unused_data
            or len(data) > MAX_BLOCK
            or hashlib.sha256(data).hexdigest() != row[1]
        ):
            raise ValueError("Unverifiable archived block")
        return data.splitlines()

    def original(row):
        block = lines(row["block"])
        offset = row["offset"]
        if not 0 <= offset < len(block):
            raise ValueError("Invalid journal offset")
        line = block[offset]
        record = json.loads(line)
        if (
            not isinstance(record, dict)
            or record.get("record_id") != f"{row['installation']}/{row['cursor']}"
            or record.get("source") != row["source"]
            or record.get("journal_time_ms") != row["journal"]
        ):
            raise ValueError("Journal reference mismatch")
        return line + b"\n"

    return original


def _readings(db, scope, after, high, start, end):
    base = JOIN if scope == "home" else " FROM reading r "
    clause = " AND " + SITE + "='home'" if scope == "home" else ""
    args = [after, high]
    if start is not None:
        clause += " AND r.journal>=? AND r.journal<?"
        args.extend((start, end))
    pairs = " OR ".join("(r.source=? AND r.category=?)" for _ in SOURCES)
    for pair in SOURCES.items():
        args.extend(pair)
    return db.execute(
        "SELECT r.id,r.installation,r.cursor,r.source,r.category,r.session,r.address,"
        "r.journal,r.recorded,r.rssi,r.block,r.offset"
        + base
        + "WHERE r.id>? AND r.id<=? AND r.address<>'' AND r.journal IS NOT NULL"
        + clause
        + " AND ("
        + pairs
        + ") ORDER BY r.id",
        args,
    )


def _records(db, rows, stream, private, output):
    original = _original_reader(db) if private else None
    signals, sessions = {}, {}
    counts = Counter()
    digest = hashlib.sha256()
    first = last = prev = None
    missing = 0
    for row in rows:
        if prev is not None and row["id"] <= prev:
            raise ValueError("Ambiguous site assignment")
        prev = row["id"]
        source, t = row["source"], row["journal"]
        counts[source] += 1
        first = t if first is None else min(first, t)
        last = t if last is None else max(last, t)
        missing += row["rssi"] is None
        if stream is None:
            continue
        if private:
            line = original(row)
        else:
            # Labels are local to this ZIP. Never emit public hashes of addresses.
            family = "wifi" if source.endswith("Wi-Fi") else source
            key = (family, row["address"].upper())
            session = (row["installation"], row["session"])
            line = _json(
                dict(
                    id=prev,
                    source=source,
                    category=row["category"],
                    signal=signals.setdefault(key, len(signals) + 1),
                    recording=sessions.setdefault(session, len(sessions) + 1)
                    if row["session"]
                    else None,
                    measured_ms=t,
                    recorded_ms=row["recorded"],
                    rssi_dbm=row["rssi"],
                )
            )
        digest.update(line)
        stream.write(line)
        if output.tell() > MAX_ZIP:
            raise ArchiveTooLarge
    return dict(
        rows=sum(counts.values()),
        by_source=dict(counts),
        first_ms=first,
        last_ms=last,
        missing_rssi=missing,
        records_sha256=digest.hexdigest() if stream else None,
    )


# Phone histories are append-only. Pin a high water mark per store and read in
# short pages, so compressing a large ZIP never holds a station writer lock.
PAGE = 2048
PUBLIC_CLASSES = {
    "Bluetooth LE": {"advertisement", "historical_import"},
    "Bluetooth Classic": {"classic_response"},
    "Android Wi-Fi": {"platform_update", "platform_cache"},
    "Native Wi-Fi": {"beacon", "dwell"},
    "Phone Bluetooth": {"local_event"},
    "Receiver journal": {"receipt"},
    "Handset location provider": {"fix"},
    "LoRa": {"fresh", "historical", "local", "mqtt", "undated"},
    "USB receiving radio": {"fresh", "historical", "local", "mqtt", "undated"},
}


def _journal_rows(db, high, start, end):
    bounds = "" if start is None else " AND journal>=? AND journal<?"
    args = () if start is None else (start, end)
    key = ("", -1)
    while True:
        page = db.execute(
            "SELECT installation,cursor,signature,source,category,session,address,journal,"
            "recorded,rssi,block,offset FROM reading WHERE (installation,cursor)>(?,?) "
            "AND id<=?" + bounds + " ORDER BY installation,cursor LIMIT ?",
            (*key, high, *args, PAGE),
        ).fetchall()
        for row in page:
            here = row["installation"], row["cursor"]
            if here <= key or not here[0] or not row["signature"]:
                raise ValueError("Invalid journal key")
            key = here
            yield row
        if len(page) < PAGE:
            break


def _combined(history, stream, output, private, start, end):
    with ExitStack() as stack:
        readers = {"primary": history, **receivers(history, strict=True)}
        stores = {}
        cursors = []
        for name, reader in readers.items():
            db = stack.enter_context(reader.open())
            high = db.execute("SELECT coalesce(max(id),0) FROM reading").fetchone()[0]
            anchor = _checkpoint(db, "all", private, high)
            stores[name] = (db, high, anchor, _original_reader(db) if private else None)
            cursors.append(zip(_journal_rows(db, high, start, end), repeat(name)))

        # Merge by the original phone's identity and cursor, never by a radio
        # address, timestamp, session label or per-database row ID.
        counts, inputs = Counter(), Counter()
        phones, sessions, signals = {}, {}, {}
        digest = hashlib.sha256()
        last_key = last_signature = None
        first = last = None
        total = 0
        for r, name in merge(*cursors, key=lambda pair: (pair[0][0], pair[0][1])):
            device, cursor, signature = r[0], r[1], r[2]
            if device not in phones:
                phones[device] = dict(
                    phone=len(phones) + 1,
                    histories=[],
                    rows=0,
                    first_ms=None,
                    last_ms=None,
                    missing_cursors=0 if start is None else None,
                )
            phone = phones[device]
            if name not in phone["histories"]:
                phone["histories"].append(name)
            inputs[name] += 1
            if last_key == (device, cursor):
                if signature != last_signature:
                    raise ValueError("Divergent copies of a phone journal record")
                continue
            if start is None:
                prior = last_key[1] if last_key and last_key[0] == device else 0
                phone["missing_cursors"] += max(0, cursor - prior - 1)
            last_key, last_signature = (device, cursor), signature
            t = r["journal"]
            if t is not None:
                first = t if first is None else min(first, t)
                last = t if last is None else max(last, t)
                for k, op in (("first_ms", min), ("last_ms", max)):
                    phone[k] = t if phone[k] is None else op(phone[k], t)
            total += 1
            phone["rows"] += 1
            source, category = r["source"], r["category"]
            if source not in PUBLIC_CLASSES:
                source = "Other"
            if category not in PUBLIC_CLASSES.get(source, ()):
                category = "other"
            counts[source] += 1
            if private:
                line = stores[name][3](r)
            else:
                family = "wifi" if source.endswith("Wi-Fi") else source
                signal = (family, (r["address"] or "").upper())
                session = (device, r["session"])
                line = _json(
                    dict(
                        id=total,
                        phone=phone["phone"],
                        source=source,
                        category=category,
                        signal=signals.setdefault(signal, len(signals) + 1)
                        if r["address"]
                        else None,
                        recording=sessions.setdefault(session, len(sessions) + 1)
                        if r["session"]
                        else None,
                        measured_ms=t,
                        recorded_ms=r["recorded"],
                        rssi_dbm=r["rssi"],
                    )
                )
            digest.update(line)
            stream.write(line)
            if output.tell() > MAX_ZIP:
                raise ArchiveTooLarge
        for name, (db, high, anchor, _) in stores.items():
            if _checkpoint(db, "all", private, high) != anchor:
                raise CheckpointChanged
            if (
                start is None
                and inputs[name]
                != db.execute("SELECT count(*) FROM reading WHERE id<=?", (high,)).fetchone()[0]
            ):
                raise ValueError("Incomplete journal")
        return dict(
            format="meshdeck.phone-journal/1",
            scope="all",
            selection=(
                "All synced phone journals, all sites. Includes cache, location, "
                "receipt and parallel radio records."
            ),
            deduplication=(
                "One row per installation and cursor. Multiple representations "
                "of a packet may remain."
            ),
            contents="original Pocket journal rows" if private else "pseudonyms local to this ZIP",
            mode="complete" if start is None else "period",
            clock="Measurement time (Pocket journal_time_ms), UTC epoch milliseconds",
            created_ms=end,
            start_ms=start,
            end_exclusive_ms=end if start is not None else None,
            checkpoint=None,
            after=None,
            rows=total,
            by_source=dict(counts),
            first_ms=first,
            last_ms=last,
            records_sha256=digest.hexdigest(),
            phones=list(phones.values()),
            history_rows={n: inputs[n] for n in readers},
            duplicates_skipped=sum(inputs.values()) - total,
        )


def _finish(z, manifest):
    data = _json(manifest)
    z.writestr("manifest.json", data)
    sums = hashlib.sha256(data).hexdigest() + "  manifest.json\n"
    if manifest["records_sha256"]:
        sums += manifest["records_sha256"] + "  records.jsonl\n"
    z.writestr("SHA256SUMS", sums)


def write_archive(
    history, output, *, mode, scope="home", private=False, hours=None, after="", now=None
):
    if mode not in MODES or (mode == "diagnostic" and private):
        raise InvalidSelection("Invalid mode")
    if (mode == "period" and hours not in HOURS) or (mode != "period" and hours is not None):
        raise InvalidSelection("Invalid time window")
    if scope == "all" and mode not in ("complete", "period"):
        raise InvalidSelection("Choose one history for this mode")
    if mode == "incremental":
        if not re.fullmatch(r"[0-9]{1,19}-[0-9a-f]{64}", after):
            raise CheckpointChanged
    elif after:
        raise InvalidSelection("Unexpected checkpoint")
    now = int(time.time() * 1000) if now is None else now
    start = now - hours * 3600000 if hours else None
    if scope == "all":
        with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED, compresslevel=3) as z:
            with z.open("records.jsonl", "w", force_zip64=True) as stream:
                manifest = _combined(history, stream, output, private, start, now)
            _finish(z, manifest)
        if output.tell() > MAX_ZIP:
            raise ArchiveTooLarge
        date = datetime.fromtimestamp(now / 1000, UTC).strftime("%Y%m%dT%H%M%SZ")
        return manifest, f"meshdeck-phones-all-{mode}-{date}.zip"
    reader = history if scope == "home" else receivers(history).get(scope)
    if reader is None:
        raise InvalidSelection("Unknown receiver")
    with (
        reader.open() as db,
        zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED, compresslevel=3) as z,
    ):
        db.execute("BEGIN")
        high = db.execute("SELECT coalesce(max(id),0) FROM reading").fetchone()[0]
        low = int(after.split("-")[0]) if after else 0
        if after and (low > high or after != _checkpoint(db, scope, private, low)):
            raise CheckpointChanged
        cursor = ""
        if mode in ("complete", "incremental"):
            cursor = _checkpoint(db, scope, private, high)
        rows = _readings(db, scope, low, high, start, now)
        if mode == "diagnostic":
            stats = _records(db, rows, None, False, output)
        else:
            with z.open("records.jsonl", "w", force_zip64=True) as stream:
                stats = _records(db, rows, stream, private, output)
        manifest = dict(
            format=FORMAT,
            mode=mode,
            scope=scope,
            created_ms=now,
            start_ms=start,
            end_exclusive_ms=now if hours else None,
            clock="Measurement time (Pocket journal_time_ms), UTC epoch milliseconds",
            selection="Home-assigned measurements"
            if scope == "home"
            else "One station history, all sites",
            sources=SOURCES,
            after=after or None,
            checkpoint=cursor or None,
            contents="counts only"
            if mode == "diagnostic"
            else "original Pocket journal rows"
            if private
            else "pseudonyms local to this ZIP",
            **stats,
        )
        if mode == "diagnostic":
            manifest["index"] = dict(
                retained_readings=db.execute("SELECT count(*) FROM reading").fetchone()[0],
                latest_measurement_age_ms=now - stats["last_ms"] if stats["last_ms"] else None,
            )
            if scope != "home":
                row = db.execute(
                    "SELECT count(*),max(received),sum(issues) FROM collector_slice"
                ).fetchone()
                manifest["index"].update(archives=row[0], last_receipt_ms=row[1], issues=row[2])
            else:
                projected = db.execute(
                    "SELECT coalesce(sum(samples),0) FROM home_signal_day"
                ).fetchone()[0]
                manifest["index"].update(
                    home_chart_samples=projected, chart_matches=projected == stats["rows"]
                )
        _finish(z, manifest)
    if output.tell() > MAX_ZIP:
        raise ArchiveTooLarge
    date = datetime.fromtimestamp(now / 1000, UTC).strftime("%Y%m%dT%H%M%SZ")
    return manifest, f"meshdeck-signals-{scope}-{mode}-{date}.zip"


def add_routes(app, history):
    from fastapi import HTTPException, Request
    from fastapi.responses import StreamingResponse

    slot = BoundedSemaphore(1)

    @app.get("/api/home-signals/sources")
    def sources():
        try:
            return {"receivers": list(receivers(history))}
        except OSError:
            raise HTTPException(503, "Receiver index unavailable.") from None

    @app.get("/api/home-signals/export")
    def export(request: Request):
        # Enforce an explicit same-origin fetch even for an authorized browser.
        if (
            request.headers.get("sec-fetch-site", "same-origin") != "same-origin"
            or request.headers.get("x-meshdeck-export") != "signals"
        ):
            raise HTTPException(403, "Use Export on Home signals.")
        p = request.query_params
        if (
            len(p) != len(p.multi_items())
            or set(p) - {"mode", "scope", "hours", "after", "private"}
            or p.get("mode") not in MODES
            or p.get("private", "0") not in ("0", "1")
            or ("hours" in p and p["hours"] not in {str(h) for h in HOURS})
        ):
            raise HTTPException(400, "Invalid export options.")
        if not slot.acquire(blocking=False):
            raise HTTPException(429, "Another signals export is in progress.")
        file = None
        handed_off = False
        try:
            # Finish and hash an anonymous temporary file before sending HTTP 200.
            # The reader transaction ends before the first network byte.
            file = tempfile.TemporaryFile()
            meta, name = write_archive(
                history,
                file,
                mode=p["mode"],
                scope=p.get("scope", "home"),
                private=p.get("private") == "1",
                hours=int(p["hours"]) if "hours" in p else None,
                after=p.get("after", ""),
            )
            size = file.tell()
            file.seek(0)
            digest = hashlib.file_digest(file, "sha256").hexdigest()
            file.seek(0)
            headers = {
                "Content-Disposition": f'attachment; filename="{name}"',
                "Content-Length": str(size),
                "X-Signal-SHA256": digest,
                "X-Signal-Rows": str(meta["rows"]),
                "X-Signal-Checkpoint": meta["checkpoint"] or "",
            }

            if "phones" in meta:
                headers["X-Signal-Phones"] = json.dumps(meta["phones"], separators=(",", ":"))
                headers["X-Signal-Histories"] = json.dumps(
                    meta["history_rows"], separators=(",", ":")
                )

            class Download(StreamingResponse):
                async def __call__(self, scope, receive, send):
                    try:
                        await super().__call__(scope, receive, send)
                    finally:
                        file.close()
                        slot.release()

            response = Download(
                iter(lambda: file.read(256 * 1024), b""),
                headers=headers,
                media_type="application/zip",
            )
            handed_off = True
            return response
        except InvalidSelection:
            raise HTTPException(400, "Invalid export options.") from None
        except CheckpointChanged:
            raise HTTPException(409, "History changed. Verify a new Complete ZIP.") from None
        except ArchiveTooLarge:
            raise HTTPException(413, "Use a shorter time window.") from None
        except (ValueError, TypeError, OverflowError, sqlite3.Error, zlib.error, OSError):
            raise HTTPException(503, "Cannot verify this signal history.") from None
        finally:
            if not handed_off:
                if file is not None:
                    file.close()
                slot.release()
