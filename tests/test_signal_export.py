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


def combined_fixture(reader):
    # The primary already has the first phone's earlier station rows. A second
    # phone uses the same cursors and signal addresses independently.
    same = seed(reader.folder / "receivers" / "east")
    same.execute("DELETE FROM reading WHERE id>2")
    insert(same, 10, NOW - 3, "Handset location provider", "fix", address="")
    same.commit()
    same.close()
    west = seed(reader.folder / "receivers" / "west")
    west.execute("DELETE FROM reading WHERE id>2")
    west.execute("UPDATE reading SET installation='other-private'")
    for n, data in west.execute("SELECT id,data FROM block WHERE id<=2").fetchall():
        raw = zlib.decompress(data).replace(b"receiver-private", b"other-private")
        digest = hashlib.sha256(raw).hexdigest()
        west.execute("UPDATE block SET data=?,digest=? WHERE id=?", (zlib.compress(raw), digest, n))
        west.execute("UPDATE reading SET signature=? WHERE id=?", (digest, n))
    west.commit()
    west.close()


def test_all_journals_preserve_origins_clocks_and_private_choice(history, monkeypatch):
    reader, db = history
    combined_fixture(reader)
    monkeypatch.setattr(signal_export, "PAGE", 2)
    before = list(db.iterdump())
    meta, raw = export(reader, "complete", scope="all")
    assert meta["history_rows"] == {"primary": 9, "station.east": 3, "station.west": 2}
    assert meta["duplicates_skipped"] == 2 and meta["rows"] == 12 and meta["checkpoint"] is None
    assert sorted(x["rows"] for x in meta["phones"]) == [2, 10]
    assert all(x["missing_cursors"] == 0 for x in meta["phones"])
    assert all(token not in raw for token in (b"hidden", b"private", b"44.123"))
    rows = [json.loads(line) for line in raw.splitlines()]
    assert len({r["id"] for r in rows}) == 12
    assert len({r["phone"] for r in rows}) == 2
    assert any(r["category"] == "fix" and r["signal"] is None for r in rows)
    assert meta["by_source"]["USB receiving radio"] == 1
    assert meta["by_source"]["Bluetooth Classic"] == 1
    assert meta["by_source"]["Native Wi-Fi"] == 1
    private, exact = export(reader, "complete", scope="all", private=True)
    originals = {json.loads(line)["record_id"]: line + b"\n" for line in exact.splitlines()}
    assert len(originals) == private["rows"] == 12
    assert originals["receiver-private/1"] == zlib.decompress(
        db.execute("SELECT data FROM block WHERE id=1").fetchone()[0]
    )
    assert "receiver-private/10" in originals and "other-private/1" in originals
    sample, body = export(reader, "period", scope="all", hours=6)
    assert sample["rows"] == 9 and sample["duplicates_skipped"] == 1
    assert sample["first_ms"] == NOW - 6 * HOUR and sample["last_ms"] == NOW - 1
    assert all(
        NOW - 6 * HOUR <= json.loads(line)["measured_ms"] < NOW for line in body.splitlines()
    )
    assert before == list(db.iterdump())
    assert export(reader, "complete", scope="all")[1] == raw


def test_combined_fails_closed_and_reports_gaps(history):
    reader, db = history
    combined_fixture(reader)
    for mode in ("diagnostic", "incremental"):
        with pytest.raises(signal_export.InvalidSelection):
            export(reader, mode, scope="all")
    db.execute("DELETE FROM reading WHERE cursor=7")
    db.commit()
    assert (
        sum(x["missing_cursors"] for x in export(reader, "complete", scope="all")[0]["phones"]) == 1
    )
    db.execute("UPDATE reading SET signature='conflict' WHERE id=1")
    db.commit()
    with pytest.raises(ValueError, match="Divergent"):
        export(reader, "complete", scope="all")
    (reader.folder / "receivers" / "absent").mkdir()
    with pytest.raises(ValueError, match="unavailable"):
        export(reader, "complete", scope="all")


def test_combined_http_summary_and_bounds(history, monkeypatch):
    reader, _ = history
    combined_fixture(reader)
    app = create_app(
        SimpleNamespace(close=lambda: None),
        SimpleNamespace(allowed=lambda r: True),
        pocket_dir=reader.folder,
    )
    with TestClient(app, headers=HEADERS) as client:
        path = ENDPOINT + "?mode=complete&scope=all"
        r = client.get(path)
        assert r.status_code == 200
        m, _ = check(r.content)
        assert json.loads(r.headers["X-Signal-Phones"]) == m["phones"]
        assert json.loads(r.headers["X-Signal-Histories"]) == m["history_rows"]
        assert not r.headers["X-Signal-Checkpoint"]
        assert client.get(ENDPOINT + "?mode=diagnostic&scope=all").status_code == 400
        monkeypatch.setattr(signal_export, "MAX_ZIP", 16)
        assert client.get(path).status_code == 413
