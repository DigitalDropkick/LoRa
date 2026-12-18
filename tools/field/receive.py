"""705 receiver. Serialize verified database publication and idempotent packet receipts."""

import fcntl
import hashlib
import json
import os
import sqlite3
import sys
import threading
import time
from contextlib import closing
from pathlib import Path

from meshdeck.observations import ObservationStore
from pocket_sync import station_verify, write_atomic


def checksum(p):
    with p.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def read(p):
    return sqlite3.connect(p.absolute().as_uri() + "?mode=ro", uri=True, timeout=10)


def publish(root, base, action, state=None):
    folder = root / "pocket-history"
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
            if db.execute(
                "select min(cursor),max(cursor),count(*) from reading where installation=?", (inst,)
            ).fetchone() != (1, n, n):
                raise ValueError
            if old.execute("select distinct installation from reading").fetchall() != [(inst,)]:
                raise ValueError
            if old.execute("select max(cursor) from reading").fetchone()[0] > n:
                raise ValueError
            db.execute("attach database ? as prior", (current.absolute().as_uri() + "?mode=ro",))
            if db.execute(
                "select 1 from prior.reading p left join main.reading r on r.installation=p.installation and r.cursor=p.cursor where r.signature is not p.signature limit 1"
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
                    json.load(sys.stdin) if sys.argv[1] == "publish" else None,
                )
            )
        )
