"""Acer relay. Uses DD Pocket's pinned reader and the existing private SSH identities."""

import argparse
import fcntl
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

root = Path(__file__).resolve().parent
sys.path.insert(0, str(root / "writer"))
import history_pull as hp  # noqa: E402
import history_store as h  # noqa: E402
import pocket_records as pr  # noqa: E402
import pocket_sync as ps  # noqa: E402

# The installed relay can use the standalone copy of Pocket evidence without
# the station application or a radio client. Development uses the source package.
try:
    import pocket_evidence as evidence
except ModuleNotFoundError:
    from meshdeck import pocket_evidence as evidence


def radio_rows(db):
    sessions = {
        (inst, sid): (
            json.loads(body) if isinstance((body := json.loads(raw)["body"]), str) else body
        )
        for inst, sid, raw in db.execute(
            "select installation,session,body from survey where kind='receiver_run'"
        )
    }
    survey = pr.Survey("receiver")
    refs = db.execute("SELECT 1 FROM sqlite_master WHERE name='packet_ref'").fetchone()
    raw = evidence.originals(db, private=True)
    results = db.execute(
        "SELECT id,installation,session,source,receiver,address,event FROM reading "
        "WHERE source='USB receiving radio' AND category='fresh' ORDER BY block,offset"
    )
    fields = [c[0] for c in results.description]
    for data in results:
        row = dict(zip(fields, data, strict=True))
        inst, sid = row["installation"], row["session"]
        s = sessions.get((inst, sid), {})
        if (
            not s.get("node")
            or not pr.NODE.fullmatch(s["node"])
            or s.get("id") != sid
            or not pr.SESSION.fullmatch(sid)
            or not s.get("ended")
        ):
            continue
        v = raw(row["id"], inst)
        # A closed session may establish a historical pair without identifying the
        # receiver in the original. Only explicitly attributed packets can be mapped.
        # packet_rows still rejects a reported receiver that contradicts the survey.
        if not v or not v.get("receiver_node") or (v.get("observer_gps") or {}).get("mock"):
            continue
        linked, _ = evidence.counterpart(db, raw, row, v, refs)
        if not linked:
            continue
        mirror = raw(linked["id"], inst)
        key = mirror.get("key", "")
        suffix = key.removeprefix(sid + "/") if isinstance(key, str) else ""
        if not (
            suffix
            and key != suffix
            and suffix.isascii()
            and suffix.isdecimal()
            and len(suffix) <= 19
            and not suffix.startswith("0")
            and int(suffix) < 2**63
            and mirror.get("session", sid) == sid
        ):
            continue
        _, rows = pr.packet_rows(v, s, int(suffix), s["node"])
        for r in rows:
            survey.add(r)
    return "".join(h.packed(r) + "\n" for r in survey.rows.values()).encode()


def publication_version(db, inst, cursor, digest):
    """Publish a rule-only rebuild once complete, never once per background chunk."""
    parts = [
        inst,
        cursor,
        digest,
        db.execute("select digest,capture,name from native_file order by capture,name").fetchall(),
    ]
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='packet_ref'").fetchone():
        # A private replay may supply event sequences without adding a reading.
        # Hash the ordered links so a changed pairing reaches the station even
        # when survey context, source cursor and classifier revision are unchanged.
        links = hashlib.sha256()
        for row in db.execute(
            "SELECT ident,installation,session,source,event_seq FROM packet_ref ORDER BY ident"
        ):
            links.update(h.packed(tuple(row)).encode())
            links.update(b"\n")
        parts.append(["packet_ref", links.hexdigest()])
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='broadcast_progress'").fetchone():
        complete = db.execute(
            "SELECT revision FROM broadcast_progress WHERE singleton=1 "
            "AND last_id >= (SELECT coalesce(max(id),0) FROM reading)"
        ).fetchone()
        if (
            not complete
            and db.execute("SELECT 1 FROM sqlite_master WHERE name='broadcast_ready'").fetchone()
        ):
            complete = db.execute(
                "SELECT revision FROM broadcast_ready WHERE singleton=1"
            ).fetchone()
        if complete:
            parts.append(["broadcast", complete[0]])
    return h.sha(h.packed(parts).encode())


def run(config, *, preview=False, watch=False):
    station = config["station"]
    base = ".local/share/meshdeck-field"

    def call(action, body=None):
        return json.loads(
            subprocess.check_output(
                [
                    "ssh",
                    "-o",
                    "BatchMode=yes",
                    "-o",
                    "StrictHostKeyChecking=yes",
                    "-o",
                    "ConnectTimeout=12",
                    station,
                    f"{base}/start {action}",
                ],
                input=body,
                timeout=10 if action == "preview" else 300,
            )
        )

    def send(src, dest, *opts):
        subprocess.run(
            [
                "rsync",
                "-r",
                "-e",
                "ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=12",
                "--chmod=Du=rwx,Fu=rw",
                "--no-whole-file",
                *opts,
                src,
                f"{station}:{dest}",
            ],
            check=True,
            timeout=1200,
        )

    phone = hp.Phone.__new__(hp.Phone)
    phone.args = config["ssh"]
    try:
        if phone.command(
            "whoami;getprop ro.product.model", timeout=7 if preview else 120
        ).decode().splitlines() != [
            config["user"],
            config["device"],
        ]:
            raise ValueError("Handset mismatch")
        if preview:
            import preview as sample

            def relay(data):
                reply = call("preview", data)
                if reply.get("preview") is not True:
                    raise ValueError("No preview acknowledgement")

            return sample.run(phone, root / "history", watch=watch, send=relay)
        db = h.connect(root / "history")
        try:
            inst, cursor = db.execute("select id,cursor from installation").fetchone()
            result = hp.fetch(db, phone, batches=24, folder=root / "history")
            digest = db.execute(
                "select digest from context_checkpoint where installation=?", (inst,)
            ).fetchone()[0]
            version = publication_version(db, inst, result["cursor"], digest)
            status = dict(
                cursor=result["cursor"],
                phone_cursor=result["phone_cursor"],
                last_success_ms=int(time.time() * 1000),
                outcome=result["outcome"],
                version=version,
                verified_native_files=result["verified_native_files"],
            )
            prior = call("state")
            if prior.get("version") != version:
                records = radio_rows(db)
                ps.write_atomic(root / "station.jsonl", records)
                with (root / "history/history.sqlite3").open("rb") as f:
                    status["hash"] = h.stream_hash(f)
                status["rows_hash"] = h.sha(records)
                send(
                    "history/native/",
                    ".local/share/meshdeck/pocket-history/native/",
                    "--ignore-existing",
                )
                send(
                    "history/history.sqlite3",
                    base + "/incoming/",
                    "--copy-dest=../../meshdeck/pocket-history",
                )
                send("station.jsonl", base + "/incoming/")
        finally:
            db.close()
        print(call("publish", json.dumps(status).encode()), flush=True)
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        ps.SyncError,
        sqlite3.Error,
        subprocess.SubprocessError,
    ) as error:
        if preview:
            print("Preview unavailable", type(error).__name__, flush=True)
            return False
        print("Sync held", type(error).__name__, flush=True)
        call("held")
        raise SystemExit(1) from error


if __name__ == "__main__":
    os.umask(0o077)
    os.chdir(root)
    parser = argparse.ArgumentParser(description=__doc__)
    flags = parser.add_mutually_exclusive_group()
    flags.add_argument("--preview", action="store_true", help="Read recent counts once, no sync")
    flags.add_argument(
        "--preview-watch", action="store_true", help="Up to eight samples in two minutes"
    )
    args = parser.parse_args()
    preview = args.preview or args.preview_watch
    with open("preview.lock" if preview else "relay.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        config = json.loads(Path("settings.json").read_text())
        if run(config, preview=preview, watch=args.preview_watch) is False:
            raise SystemExit(1)
