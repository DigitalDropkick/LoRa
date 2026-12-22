"""705 receiver. Serialize verified database publication and idempotent packet receipts."""

import fcntl
import hashlib
import json
import os
import sqlite3
import sys
import threading
import time
import zlib
from contextlib import closing
from pathlib import Path

from pocket_sync import station_verify, write_atomic

from meshdeck.observations import ObservationStore


def checksum(p):
    with p.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def read(p):
    return sqlite3.connect(p.absolute().as_uri() + "?mode=ro", uri=True, timeout=10)


def check_cursors(db, inst, n):
    """Private archives may retain a removed row or only its later tombstone."""
    if db.execute("SELECT 1 FROM reading WHERE installation<>? LIMIT 1", (inst,)).fetchone():
        raise ValueError("Mixed Pocket installations")
    lo, hi, total = db.execute("SELECT min(cursor),max(cursor),count(*) FROM reading").fetchone()
    if hi != n or lo is None or lo < 1 or total > n:
        raise ValueError("Journal bounds disagree")
    if total == n:
        return
    missing = set()
    for seq, data, pos in db.execute(
        "SELECT r.cursor,b.data,r.offset FROM reading r JOIN block b ON b.id=r.block "
        "WHERE r.source='removed' AND r.category='removed'"
    ):
        row = json.loads(zlib.decompress(data).splitlines()[pos])
        key = row.get("removed_record_id", "")
        value = key.removeprefix(inst + "/")
        if (
            row.get("kind") != "removed"
            or row.get("record_id") != f"{inst}/{seq}"
            or row.get("cursor") != seq
            or value == key
            or len(value) > 19
            or not value.isascii()
            or not value.isdecimal()
            or value.startswith("0")
            or int(value) >= seq
        ):
            raise ValueError("Invalid removal reference")
        if not db.execute(
            "SELECT 1 FROM reading WHERE installation=? AND cursor=?", (inst, int(value))
        ).fetchone():
            missing.add(int(value))
    if len(missing) != n - total:
        raise ValueError("Unexplained missing cursor")


def publish(root, base, action, state=None):
    folder = root / "pocket-history"
    if action == "preview":
        # Never mix ephemeral counters with history, sync status or station receipts.
        from meshdeck import pocket_preview

        sample = pocket_preview.validate(state)
        if not sample or sample["state"] == "stale" or sample["state"] != state["state"]:
            raise ValueError("Invalid or expired preview")
        if (
            folder.is_symlink()
            or folder.stat().st_uid != os.geteuid()
            or folder.stat().st_mode & 0o077
        ):
            raise ValueError("Private history folder required")
        body = json.dumps(state, allow_nan=False, separators=(",", ":")).encode()
        if len(body) > 8192:
            raise ValueError("Oversize preview")
        write_atomic(folder / pocket_preview.NAME, body)
        return {"preview": True}
    current = folder / "history.sqlite3"
    status = folder / "status.json"
    prev = json.loads(status.read_text()) if status.exists() else {}
    if action == "state":
        return {"version": prev.get("version")}
    if action == "held":
        prev.update(
            outcome="sync held · automatic retry pending", last_attempt_ms=int(time.time() * 1000)
        )
        write_atomic(status, json.dumps(prev).encode())
        return {"held": True}
    if action != "publish":
        raise ValueError
    state["last_attempt_ms"] = state["last_success_ms"]
    added = 0
    if state["version"] != prev.get("version"):
        incoming = base / "incoming/history.sqlite3"
        file = base / "incoming/station.jsonl"
        if checksum(incoming) != state["hash"] or checksum(file) != state["rows_hash"]:
            raise ValueError("Transfer mismatch")
        with closing(read(incoming)) as db, closing(read(current)) as old:
            inst, n = db.execute("select id,cursor from installation").fetchone()
            if n != state["cursor"] or db.execute("pragma quick_check").fetchone() != ("ok",):
                raise ValueError
            check_cursors(db, inst, n)
            if old.execute("select distinct installation from reading").fetchall() != [(inst,)]:
                raise ValueError
            if old.execute("select max(cursor) from reading").fetchone()[0] > n:
                raise ValueError
            db.execute("attach database ? as prior", (current.absolute().as_uri() + "?mode=ro",))
            if db.execute(
                "select 1 from prior.reading p left join main.reading r on "
                "r.installation=p.installation and r.cursor=p.cursor "
                "where r.signature is not p.signature limit 1"
            ).fetchone():
                raise ValueError("History divergence")
            for (digest,) in db.execute("select distinct digest from native_file"):
                if (
                    len(digest) != 64
                    or not all(c in "0123456789abcdef" for c in digest)
                    or checksum(folder / "native" / digest) != digest
                ):
                    raise ValueError
        raw = file.read_text()
        rows = {r["ident"]: r for r in map(json.loads, raw.splitlines())}
        if len(rows) != len(raw.splitlines()) or any(not key.startswith("ddp/") for key in rows):
            raise ValueError
        with closing(
            sqlite3.connect((root / "history.sqlite3").as_uri() + "?mode=rw", uri=True, timeout=10)
        ) as live:
            missing, _ = station_verify(live, rows)
            if missing:
                store = ObservationStore()
                store.db = live
                store.lock = threading.RLock()
                added = store.import_observations_jsonl(raw, station_label="dd-pocket")[
                    "imported_observations"
                ]
            if station_verify(live, rows) != (0, []):
                raise ValueError("Receipt mismatch")
        # Only the relay writes this DELETE-journal index. Readers keep the old inode.
        tmp = base / "previous.tmp"
        tmp.unlink(missing_ok=True)
        os.link(current, tmp)
        os.replace(tmp, base / "previous.sqlite3")
        if tmp.exists():
            tmp.unlink()
        os.replace(incoming, current)
    else:
        with closing(read(current)) as db:
            if db.execute("select max(cursor) from reading").fetchone()[0] != state["cursor"]:
                raise ValueError
    state["last_added"] = added
    state["last_import_ms"] = state["last_success_ms"] if added else prev.get("last_import_ms")
    write_atomic(status, json.dumps(state).encode())
    return dict(cursor=state["cursor"], added=added, outcome=state["outcome"])


if __name__ == "__main__":
    os.umask(0o077)
    base = Path(__file__).resolve().parent
    with (base / "publish.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        print(
            json.dumps(
                publish(
                    Path.home() / ".local/share/meshdeck",
                    base,
                    sys.argv[1],
                    json.loads(sys.stdin.buffer.read(8193))
                    if sys.argv[1] in ("publish", "preview")
                    else None,
                )
            )
        )
