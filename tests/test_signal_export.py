"""Synthetic Home and receiver archives, with no access to a live device."""

import hashlib
import io
import json
import sqlite3
import zipfile
import zlib
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from meshdeck import signal_export
from meshdeck.pocket_history import PocketHistory
from meshdeck.web import create_app

NOW = 1800000000000
HOUR = 3600000
ENDPOINT = "/api/home-signals/export"
HEADERS = {"X-MeshDeck-Export": "signals"}


def insert(
    db,
    n,
    stamp,
    source="Bluetooth LE",
    category="advertisement",
    session="at",
    address="hidden-address",
):
    row = dict(
        record_id=f"receiver-private/{n}",
        source=source,
        journal_time_ms=stamp,
        measurement=dict(
            retained_original={"label": "hidden-device", "lat": 44.123, "addr": address}
        ),
    )
    raw = json.dumps(row).encode() + b"\n"
    digest = hashlib.sha256(raw).hexdigest()
    db.execute("INSERT INTO block VALUES(?,?,?)", (n, zlib.compress(raw), digest))
    db.execute(
        "INSERT INTO reading VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            n,
            "receiver-private",
            n,
            source,
            category,
            session,
            address,
            stamp,
            NOW + HOUR,
            -65,
            n,
            0,
            digest,
            None,
        ),
    )
    return raw


def seed(folder):
    folder.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(folder / "history.sqlite3")
    db.executescript("""
        PRAGMA user_version=1;
        CREATE TABLE block(id INTEGER PRIMARY KEY,data,digest);
        CREATE TABLE reading(id INTEGER PRIMARY KEY,installation,cursor,source,category,session,
                address,journal,recorded,rssi,block,offset,signature,receiver);
        CREATE TABLE capture_reading(ident,capture);
        CREATE TABLE association(installation,session,site);
        CREATE TABLE segment(installation,session,lo,hi,site);
        CREATE TABLE home_signal_checkpoint(installation,high_id,assignment_digest);
        CREATE TABLE home_signal_day(samples);
        CREATE TABLE collector_slice(received,issues);
        INSERT INTO association VALUES('receiver-private','at','home'),
            ('receiver-private','travel','elsewhere'),('receiver-private','capture/test','home');
        INSERT INTO home_signal_checkpoint VALUES('receiver-private',9,'assigned');
        INSERT INTO home_signal_day VALUES(4);
        INSERT INTO collector_slice VALUES(12345,0);
        INSERT INTO capture_reading VALUES(4,'test');
    """)
    db.execute(
        "INSERT INTO segment VALUES(?,?,?,?,?)",
        ("receiver-private", "at", NOW - 10, NOW - 5, "car"),
    )
    insert(db, 1, NOW - 6 * HOUR)
    insert(db, 2, NOW - 6 * HOUR - 1, "Android Wi-Fi", "platform_update")
    insert(db, 3, NOW, "Bluetooth Classic", "classic_response")
    insert(db, 4, NOW - 1, "Native Wi-Fi", "beacon", "")
    insert(db, 5, NOW - 10)
    insert(db, 6, NOW - 2, category="snapshot")
    insert(db, 7, NOW - 2, session="travel")
    insert(db, 8, NOW - 2, address="")
    insert(db, 9, NOW - 2, source="USB receiving radio", category="fresh")
    db.commit()
    return db


@pytest.fixture
def history(tmp_path):
    db = seed(tmp_path)
    yield PocketHistory(tmp_path), db
    db.close()


def check(data):
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        assert z.testzip() is None
        for item in z.read("SHA256SUMS").decode().splitlines():
            digest, name = item.split()
            assert hashlib.sha256(z.read(name)).hexdigest() == digest
        manifest = json.loads(z.read("manifest.json"))
        if manifest["mode"] == "diagnostic":
            assert set(z.namelist()) == {"manifest.json", "SHA256SUMS"}
            return manifest, b""
        raw = z.read("records.jsonl")
        assert hashlib.sha256(raw).hexdigest() == manifest["records_sha256"]
        assert len(raw.splitlines()) == manifest["rows"]
        return manifest, raw


def export(reader, mode, **kwargs):
    out = io.BytesIO()
    signal_export.write_archive(reader, out, mode=mode, now=NOW, **kwargs)
    return check(out.getvalue())


def test_archive_and_incremental_preserve_ledger_and_private_fields(history):
    reader, db = history
    before = list(db.execute("SELECT * FROM reading"))
    manifest, raw = export(reader, "complete")
    assert manifest["rows"] == 4 and len(manifest["by_source"]) == 4
    assert all(token not in raw for token in (b"hidden", b"receiver-private", b"44.123"))
    private, original = export(reader, "complete", private=True)
    assert original == b"".join(
        zlib.decompress(r[0]) for r in db.execute("SELECT data FROM block WHERE id<=4 ORDER BY id")
    )
    assert private["checkpoint"] != manifest["checkpoint"]
    after = manifest["checkpoint"]
    assert export(reader, "incremental", after=after)[1] == b""
    assert list(db.execute("SELECT * FROM reading")) == before
    insert(db, 10, NOW - 10 * HOUR)
    db.commit()
    delta, raw = export(reader, "incremental", after=after)
    assert delta["rows"] == 1 and json.loads(raw)["id"] == 10
    assert export(reader, "incremental", after=delta["checkpoint"])[1] == b""
    with pytest.raises(signal_export.CheckpointChanged):
        export(reader, "incremental", private=True, after=after)
    db.execute("UPDATE home_signal_checkpoint SET assignment_digest='changed'")
    db.commit()
    with pytest.raises(signal_export.CheckpointChanged):
        export(reader, "incremental", after=after)


@pytest.mark.parametrize("hours", signal_export.HOURS)
def test_rolling_window_is_half_open_on_measurement_time(history, hours):
    reader, _ = history
    manifest, raw = export(reader, "period", hours=hours)
    assert manifest["start_ms"] == NOW - hours * HOUR
    assert manifest["end_exclusive_ms"] == NOW and manifest["checkpoint"] is None
    assert [json.loads(s)["id"] for s in raw.splitlines()] == ([1, 4] if hours == 6 else [1, 2, 4])


def test_receivers_separate_and_diagnostic_only(history):
    reader, _ = history
    seed(reader.folder / "receivers/east").close()
    (reader.folder / "receivers/fake").symlink_to(reader.folder)
    assert list(signal_export.receivers(reader)) == ["station.east"]
    meta, body = export(reader, "diagnostic")
    assert not body and meta["index"]["chart_matches"] and not meta["checkpoint"]
    station, _ = export(reader, "diagnostic", scope="station.east")
    assert station["rows"] == 6 and station["index"]["archives"] == 1
    checkpoint = export(reader, "complete", scope="station.east")[0]["checkpoint"]
    with pytest.raises(signal_export.CheckpointChanged):
        export(reader, "incremental", after=checkpoint)
    with pytest.raises(ValueError):
        export(reader, "complete", scope="station.fake")


def test_verify_download_and_no_cross_site_or_unreadable_export(history, monkeypatch):
    reader, db = history
    access = SimpleNamespace(allowed=lambda r: r.headers.get("x-local") == "yes")
    app = create_app(SimpleNamespace(close=lambda: None), access, pocket_dir=reader.folder)
    with TestClient(app) as client:
        assert client.get(ENDPOINT, headers=HEADERS).status_code == 403
        client.headers["X-Local"] = "yes"
        assert client.get(ENDPOINT).status_code == 403
        client.headers.update(HEADERS)
        assert client.post(ENDPOINT).status_code == 405
        assert client.get(ENDPOINT, headers={"sec-fetch-site": "cross-site"}).status_code == 403
        assert client.get("/api/home-signals/sources").json() == {"receivers": []}
        for p in (
            "mode=bad",
            "mode=complete&mode=period",
            "mode=period&hours=2",
            "mode=diagnostic&private=1",
            "mode=complete&private=true",
            "mode=complete&unknown=1",
        ):
            assert client.get(ENDPOINT + "?" + p).status_code == 400
        assert client.get(ENDPOINT + "?mode=incremental&after=bad").status_code == 409
        db.execute("UPDATE block SET digest='corrupt' WHERE id=1")
        db.commit()
        assert client.get(ENDPOINT + "?mode=complete&private=1").status_code == 503
        res = client.get(ENDPOINT + "?mode=complete")
        assert res.status_code == 200
        assert res.headers["content-type"] == "application/zip"
        assert res.headers["cache-control"] == "private, no-store"
        assert res.headers["x-signal-sha256"] == hashlib.sha256(res.content).hexdigest()
        assert int(res.headers["content-length"]) == len(res.content)
        assert check(res.content)[0]["checkpoint"] == res.headers["x-signal-checkpoint"]
        monkeypatch.setattr(signal_export, "MAX_ZIP", 16)
        assert client.get(ENDPOINT + "?mode=complete").status_code == 413
