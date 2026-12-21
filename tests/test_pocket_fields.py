"""The inspector reads one private original, never an indexed approximation."""

import sqlite3

from meshdeck.pocket_environment import period_hint
from meshdeck.pocket_fields import describe


def detail(source, **fields):
    return describe({"source": source, "original": {"measurement": {"retained_original": fields}}})


def test_unknown_repeat_and_missing_bytes():
    first = {"id": 238, "bytes": 3, "hex": "00ff81"}
    fields = [first, {"id": 255, "extension": 26, "bytes": 0, "hex": ""}, first]
    info = {
        "version": "android-ie/1",
        "state": "retained",
        "supplied": 3,
        "retained": 3,
        "fields": fields,
    }
    lines = detail("Android Wi-Fi", wifi_elements=info)
    assert "retained" in lines[0] and "00ff81" in lines[1] and "00ff81" in lines[3]
    assert "ID 255 · ext 26 · 0 bytes" in lines[2]
    fields.append({"id": 22, "hex": "\x1b[31m", "bytes": 1})
    lines = detail("Android Wi-Fi", wifi_elements=info)
    assert "inconsistent" in lines[0] and "invalid" in lines[4] and "\x1b" not in str(lines)
    assert "cannot recreate" in detail("Android Wi-Fi")[0]
    assert "PCAP" in detail("Native Wi-Fi", advertisement={"element_ids": [11, 222]})[-1]


def test_ble_and_receiver_original():
    lines = detail("Bluetooth LE", metadata={"raw_hex": "02ee0301ee00c0", "raw_bytes": 7})
    assert "0xEE" in lines[1] and "0 bytes" in lines[2] and "00c0" in lines[-1]
    partial = detail(
        "Bluetooth LE", metadata={"raw_hex": "04ff01", "raw_bytes": 9, "data_status": 2}
    )
    assert "storage" in partial[1] and "Controller" in partial[2] and "ff01" in partial[3]
    assert "Malformed" in detail("Bluetooth LE", metadata={"raw_hex": "abc"})[0]
    packet = detail("USB receiving radio", wire_fields=[{"bytes": 2, "id": 9, "hex": "4802"}])
    assert "ID 9" in packet[1] and "4802" in packet[1]
    assert describe({"source": "Bluetooth LE", "original": {"measurement": {"metadata": {}}}}) == []


def test_optional_run_header_remains_scoped():
    db = sqlite3.connect(":memory:")
    assert period_hint(db, "i", "s") is None
    db.execute("create table run_scope(installation,session,authoritative)")
    db.execute("insert into run_scope values('i','s',0)")
    assert "selected sources" in period_hint(db, "i", "s")
    assert period_hint(db, "other", "s") is None
    db.execute("update run_scope set authoritative=1")
    assert period_hint(db, "i", "s") is None
    db.close()


def test_native_replayed_fields_preserve_offsets():
    item = {"source": "Native Wi-Fi", "original": {"measurement": {"retained_original": {}}}}
    info = {"offset": 60, "hex": "3303510106ff026c01f000ee03ab", "stored": 74, "complete": False}
    lines = describe(item, {"elements": info})
    assert "incomplete" in lines[0]
    assert "Offset 60" in lines[1] and "class 81" in lines[1] and "1, 6" in lines[1]
    assert "ext 108" in lines[2] and "EHT capabilities" in lines[2]
    assert "Fast initial" in lines[3]
    assert "incomplete" in lines[4] and lines[4].endswith("ab")
    assert "withheld" in describe(item, {"elements": {"state": "conflict"}})[0]
    info["stored"] = 25
    assert "Unverified" in describe(item, {"elements": info})[0]
