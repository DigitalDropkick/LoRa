import json
import sqlite3
import zlib
from datetime import date

from meshdeck.pocket_history import PocketHistory, midnight, window


def test_eastern_bounds_and_measured_baseline(tmp_path):
    assert midnight(date(2026, 3, 9)) - midnight(date(2026, 3, 8)) == 23 * 3600000
    assert window({"start": "2026-12-10", "end": "2026-12-10"})[1] == [
        midnight(date(2026, 12, 10)),
        midnight(date(2026, 12, 11)),
    ]
    db = sqlite3.connect(tmp_path / "history.sqlite3")
    db.executescript("""PRAGMA user_version=1;
      CREATE TABLE reading(id INTEGER PRIMARY KEY,installation,cursor,source,category,session,address,recorded,event,journal,rssi,receiver,latitude,longitude,accuracy,block,offset);
      CREATE TABLE block(id PRIMARY KEY,data); CREATE TABLE association(installation,session,site,evidence);
      CREATE TABLE segment(installation,session,lo,hi,site);CREATE TABLE capture_reading(ident,capture);
      CREATE TABLE survey(installation,session,kind,started,ended,receiver,antenna);
      CREATE TABLE expected(installation,site,protocol,address);CREATE TABLE refresh(last_success,outcome,session);
      CREATE TABLE registry_status(installation,protocol,address,status);
      CREATE TABLE review_status(installation,site,protocol,address);
      INSERT INTO registry_status VALUES('i','ble','A','verified equipment association');
      INSERT INTO review_status VALUES('i','home','ble','B');
      INSERT INTO association VALUES('i','s','home','operator'),('i','other','car','operator');
      INSERT INTO survey VALUES('i','s','field',1,55,'','');""")  # noqa: E501
    for id, sid, cat, addr, t in [
        (1, "s", "advertisement", "A", 12),
        (2, "s", "advertisement", "B", 13),
        (3, "other", "advertisement", "A", 5),
        (4, "s", "cached", "C", 14),
        (5, "s", "advertisement", "C", 50),
    ]:
        db.execute(
            "INSERT INTO reading VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                id,
                "i",
                id,
                "Bluetooth LE",
                cat,
                sid,
                addr,
                t,
                t,
                t,
                -51,
                "",
                None,
                None,
                None,
                id,
                0,
            ),
        )
        db.execute(
            "INSERT INTO block VALUES(?,?)",
            (id, zlib.compress(json.dumps({"record_id": "i/" + str(id)}).encode())),
        )
    db.execute("INSERT INTO segment VALUES('i','s',49,51,'brightview')")
    db.commit()
    db.close()
    data = PocketHistory(tmp_path)
    assert data.explore({"site": "home"})["total"] == 3
    assert data.explore({"session": "s"})["total"] == 4
    rows = data.review({"site": "home"})["rows"]
    assert {x["address"]: x["status"] for x in rows} == {
        "A": "known elsewhere",
        "B": "first recorded here",
    }
    assert {x["address"]: (x["reviewed"], x["identity_status"]) for x in rows} == {
        "A": (0, "verified equipment association"),
        "B": (1, "unclassified"),
    }
    assert data.record(rows[0]["evidence_id"])["original"]["record_id"] == "i/2"
    assert data.explore({"site": "brightview"})["total"] == 1


def test_native_original_requires_a_verified_manifest(tmp_path):
    import hashlib

    import pytest

    data = b"frequency,frames\n2412,3\n"
    digest = hashlib.sha256(data).hexdigest()
    (tmp_path / "native").mkdir()
    (tmp_path / "native" / digest).write_bytes(data)
    db = sqlite3.connect(tmp_path / "history.sqlite3")
    db.executescript(
        "PRAGMA user_version=1; CREATE TABLE native_file(installation,capture,name,digest,bytes);"
    )
    db.execute(
        "INSERT INTO native_file VALUES('fixture','survey-1','coverage.csv',?,?)",
        (digest, len(data)),
    )
    db.commit()
    db.close()
    reader = PocketHistory(tmp_path)
    assert reader.native({})["rows"][0]["digest"] == digest
    assert reader.native({"digest": digest})["original"] == data.decode()
    with pytest.raises(KeyError):
        reader.native({"digest": "../etc/passwd"})
    (tmp_path / "native" / digest).write_bytes(b"x" * len(data))
    with pytest.raises(ValueError):
        reader.native({"digest": digest})
