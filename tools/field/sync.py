"""Acer relay. Uses DD Pocket's pinned reader and the existing private SSH identities."""

import collections
import fcntl
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import time
import zlib
from pathlib import Path

root = Path(__file__).resolve().parent
sys.path.insert(0, str(root / "writer"))
import history_pull as hp
import history_store as h
import pocket_records as pr
import pocket_sync as ps


def radio_rows(db):
    sessions = {
        sid: (json.loads(body) if isinstance((body := json.loads(raw)["body"]), str) else body)
        for sid, raw in db.execute("select session,body from survey where kind='receiver_run'")
    }
    mirrors = collections.defaultdict(list)
    packets = []
    survey = pr.Survey("receiver")
    prev = None
    for block, off, source, sid in db.execute(
        "select block,offset,source,session from reading where source in ('USB receiving radio','LoRa') order by block,offset"
    ):
        if block != prev:
            lines = zlib.decompress(
                db.execute("select data from block where id=?", (block,)).fetchone()[0]
            ).splitlines()
            prev = block
        v = h.original(json.loads(lines[off]))
        if source == "LoRa":
            if v.get("key", "").startswith(sid + "/"):
                mirrors[(sid, v.get("addr"), v.get("received"), v.get("packet_id", 0))].append(
                    int(v["key"].split("/")[-1])
                )
        else:
            packets.append((sid, v))
    for sid, v in packets:
        s = sessions.get(sid, {})
        if (
            not s.get("node")
            or not pr.NODE.fullmatch(s["node"])
            or s.get("id") != sid
            or not pr.SESSION.fullmatch(sid)
            or not s.get("ended")
        ):
            continue
        ids = mirrors.get(
            (sid, v.get("source"), int((v.get("time") or 0) * 1000), v.get("packet_id", 0)), []
        )
        if len(ids) != 1 or ids[0] <= 0 or (v.get("observer_gps") or {}).get("mock"):
            continue
        _, rows = pr.packet_rows(v, s, ids[0], s["node"])
        for r in rows:
            survey.add(r)
    return "".join(h.packed(r) + "\n" for r in survey.rows.values()).encode()


def run(config):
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
                    "ConnectTimeout=12",
                    station,
                    f"{base}/start {action}",
                ],
                input=body,
                timeout=300,
            )
        )

    def send(src, dest, *opts):
        subprocess.run(
            [
                "rsync",
                "-r",
                "-e",
                "ssh -o BatchMode=yes -o ConnectTimeout=12",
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
        if phone.command("whoami;getprop ro.product.model").decode().splitlines() != [
            config["user"],
            config["device"],
        ]:
            raise ValueError("Handset mismatch")
        db = h.connect(root / "history")
        try:
            inst, cursor = db.execute("select id,cursor from installation").fetchone()
            result = hp.fetch(db, phone, batches=24, folder=root / "history")
            digest = db.execute(
                "select digest from context_checkpoint where installation=?", (inst,)
            ).fetchone()[0]
            version = h.sha(
                h.packed(
                    [
                        inst,
                        result["cursor"],
                        digest,
                        db.execute(
                            "select digest,capture,name from native_file order by capture,name"
                        ).fetchall(),
                    ]
                ).encode()
            )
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
        print("Sync held", type(error).__name__, flush=True)
        call("held")
        raise SystemExit(1)


if __name__ == "__main__":
    os.umask(0o077)
    os.chdir(root)
    with open("relay.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        run(json.loads(Path("settings.json").read_text()))
