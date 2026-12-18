"""Synthetic integration with the separate DD Pocket station writer on PYTHONPATH."""

import tempfile
import json
import sqlite3
from pathlib import Path
import history_store as h
from meshdeck.storage import Store
from sync import radio_rows
from receive import publish, checksum


def test():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        base = root / "relay"
        (base / "incoming").mkdir(parents=True)
        Store(root).close()
        original = root / "pocket-history"
        db = h.connect(original)
        sid = "a" * 32
        inst = "fixture"
        rx = "!12345678"
        obs = dict(
            source="!abcdef01",
            time=1001,
            rx_time=1000,
            transport=1,
            packet_id=1,
            rssi=-76,
            receiver_node=rx,
            via_mqtt=False,
            observer_gps=dict(time=1000, lat=38, lon=-84, accuracy_m=5),
        )
        obs["class"] = "fresh"

        def line(n, source, body):
            return (
                h.packed(
                    dict(
                        kind="observation",
                        cursor=n,
                        record_id=inst + "/" + str(n),
                        source=source,
                        measurement={"retained_original": body},
                        original_session_id=sid,
                        journal_time_ms=1001000,
                    )
                ).encode()
                + b"\n"
            )

        with db:
            db.execute("insert into installation values(?,1)", (inst,))
            h.survey(
                db,
                inst,
                "receiver_run",
                dict(id=sid, started=99, ended=1010, body=dict(node=rx, id=sid, ended=1010, gps=1)),
            )
            h.write_block(db, line(1, "USB receiving radio", obs))
        path = base / "incoming/history.sqlite3"
        pending = sqlite3.connect(path)
        db.backup(pending)
        db.close()
        with pending:
            delta = line(
                2, "LoRa", dict(key=sid + "/8", addr=obs["source"], received=1001000, packet_id=1)
            )
            assert h.write_block(pending, delta) == 1
            assert h.write_block(pending, delta) == 0
            pending.execute("update installation set cursor=2")
        data = radio_rows(pending)
        pending.close()
        assert len(data.splitlines()) == 2
        rows = base / "incoming/station.jsonl"
        rows.write_bytes(data)
        status = dict(
            cursor=2,
            version="v2",
            outcome="verified",
            last_success_ms=1002,
            hash=checksum(path),
            rows_hash=checksum(rows),
        )
        try:
            publish(root, base, "publish", dict(status, hash="broken"))
        except ValueError:
            pass
        else:
            raise AssertionError("Damaged transfer accepted")
        assert publish(root, base, "publish", status)["added"] == 2
        publish(root, base, "held")
        assert publish(root, base, "publish", status)["added"] == 0
        db = sqlite3.connect(root / "history.sqlite3")
        assert db.execute("select count(*) from station_receipts").fetchone()[0] == 2
        db.close()
        print("Synthetic journal growth, receipt verification, corrupt transfer and retry passed")


if __name__ == "__main__":
    test()
