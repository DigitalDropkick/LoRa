"""Synthetic integration with the separate DD Pocket station writer on PYTHONPATH."""

import json
import sqlite3
import tempfile
import time
from contextlib import closing
from pathlib import Path

import history_store as h
from receive import check_cursors, checksum, publish
from sync import publication_version, radio_rows

from meshdeck.pocket_history import PocketHistory
from meshdeck.storage import Store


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
            time=1730001001,
            rx_time=1730001000,
            transport=1,
            packet_id=1,
            rssi=-76,
            receiver_node=rx,
            via_mqtt=False,
            observer_gps=dict(time=1730001000, lat=38, lon=-84, accuracy_m=5),
        )
        obs["class"] = "fresh"
        mirror = dict(
            key=sid + "/8",
            session=sid,
            addr=obs["source"],
            received=1730001001000,
            packet_id=1,
            receiver_node=rx,
            rx_time=1730001000000,
            rssi=-76,
            transport=1,
            via_mqtt=False,
            **{"class": "fresh"},
        )
        session = dict(
            id=sid, started=99, ended=1010, body=dict(node=rx, id=sid, ended=1010, gps=1)
        )

        def line(n, source, body, **fields):
            return (
                h.packed(
                    dict(
                        kind="receiver_event" if source == "USB receiving radio" else "observation",
                        cursor=n,
                        record_id=inst + "/" + str(n),
                        source=source,
                        measurement={"retained_original": body},
                        original_session_id=sid,
                        journal_time_ms=1730001001000,
                        **fields,
                    )
                ).encode()
                + b"\n"
            )

        # Older handsets omitted receiver_node in both copies. A closed survey
        # can still link them for history without supplying a map observation.
        with closing(h.connect(root / "legacy")) as legacy:
            packet, copy = obs.copy(), mirror.copy()
            del packet["receiver_node"], copy["receiver_node"]
            with legacy:
                h.survey(legacy, inst, "receiver_run", session)
                h.write_block(
                    legacy, line(1, "USB receiving radio", packet) + line(2, "LoRa", copy)
                )
            reader = PocketHistory(root / "legacy")
            link = reader.record(1)["link"]
            assert link["counterpart"]["id"] == 2 and "session receiver only" in link["pairing"]
            assert not reader.route(inst, sid)["packets"]
            assert not radio_rows(legacy)

        with db:
            db.execute("insert into installation values(?,1)", (inst,))
            h.survey(db, inst, "receiver_run", session)
            h.write_block(db, line(1, "USB receiving radio", obs))
        path = base / "incoming/history.sqlite3"
        pending = sqlite3.connect(path)
        db.backup(pending)
        db.close()
        with pending:
            delta = line(2, "LoRa", mirror)
            assert h.write_block(pending, delta) == 1
            assert h.write_block(pending, delta) == 0
            pending.execute("update installation set cursor=2")
        version = publication_version(pending, inst, 2, "ctx")
        pending.execute("INSERT INTO broadcast_progress VALUES(1,'r1',1)")
        assert publication_version(pending, inst, 2, "ctx") == version
        pending.execute("UPDATE broadcast_progress SET last_id=2")
        first = publication_version(pending, inst, 2, "ctx")
        assert first != version
        pending.execute("INSERT OR REPLACE INTO broadcast_ready VALUES(1,'r1')")
        pending.execute("UPDATE broadcast_progress SET revision='r2',last_id=1")
        assert publication_version(pending, inst, 2, "ctx") == first
        assert publication_version(pending, inst, 3, "ctx") != first
        pending.execute("UPDATE broadcast_progress SET last_id=2")
        prior = publication_version(pending, inst, 2, "ctx")
        assert prior not in {first, version}
        data = radio_rows(pending)
        pending.commit()
        conflict = line(1, "USB receiving radio", obs, event_seq=9)
        assert h.write_block(pending, conflict) == 0
        contradictory = publication_version(pending, inst, 2, "ctx")
        assert contradictory != prior
        assert not radio_rows(pending)
        pending.rollback()
        assert publication_version(pending, inst, 2, "ctx") == prior
        confirmed = line(1, "USB receiving radio", obs, event_seq=8)
        assert h.write_block(pending, confirmed) == 0
        linked = publication_version(pending, inst, 2, "ctx")
        assert linked not in {prior, contradictory}
        assert h.write_block(pending, confirmed) == 0
        assert publication_version(pending, inst, 2, "ctx") == linked
        assert radio_rows(pending) == data
        pending.rollback()
        check_cursors(pending, inst, 2)
        tomb = (
            h.packed(
                dict(kind="removed", record_id=inst + "/4", cursor=4, removed_record_id=inst + "/3")
            ).encode()
            + b"\n"
        )
        h.write_block(pending, tomb)
        check_cursors(pending, inst, 4)
        pending.execute("DELETE FROM reading WHERE cursor=2")
        try:
            check_cursors(pending, inst, 4)
        except ValueError:
            pass
        else:
            raise AssertionError("Unexplained gap accepted")
        pending.rollback()
        pending.close()
        assert len(data.splitlines()) == 2
        rows = base / "incoming/station.jsonl"
        rows.write_bytes(data)
        status = dict(
            cursor=2,
            version=prior,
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
        receipts_query = "SELECT * FROM station_receipts ORDER BY event_ident"
        with closing(sqlite3.connect(root / "history.sqlite3")) as station:
            receipts = station.execute(receipts_query).fetchall()
            assert len(receipts) == 2
        # A later contradictory link must publish at the same cursor and leave
        # previously accepted immutable station receipts intact.
        with (
            closing(sqlite3.connect(original / "history.sqlite3")) as prior_db,
            closing(sqlite3.connect(path)) as replay,
        ):
            prior_db.backup(replay)
            with replay:
                assert h.write_block(replay, conflict) == 0
            assert publication_version(replay, inst, 2, "ctx") == contradictory
            rows.write_bytes(radio_rows(replay))
        assert rows.read_bytes() == b""
        status.update(version=contradictory, hash=checksum(path), rows_hash=checksum(rows))
        assert publish(root, base, "publish", status)["added"] == 0
        assert publish(root, base, "state")["version"] == contradictory
        assert PocketHistory(original).record(1)["link"]["counterpart"] is None
        now = round(time.time() * 1000)
        sample = dict(
            schema=1,
            checked_ms=now,
            expires_ms=now + 30000,
            window_s=60,
            latency_ms=100,
            state="available",
            groups=[],
            field_runs=1,
            receiver_runs=0,
        )
        before = checksum(original / "status.json")
        assert publish(root, base, "preview", sample) == {"preview": True}
        assert json.loads((original / "preview-v1.json").read_bytes()) == sample
        assert checksum(original / "status.json") == before
        try:
            publish(root, base, "preview", dict(sample, address="private"))
        except ValueError:
            pass
        else:
            raise AssertionError("Preview privacy failure")
        with closing(sqlite3.connect(root / "history.sqlite3")) as station:
            assert station.execute(receipts_query).fetchall() == receipts
        print("Journal growth, legacy receiver exclusion, link replay, receipts and retry passed")


if __name__ == "__main__":
    test()
