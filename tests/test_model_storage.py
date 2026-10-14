import json
import stat

import pytest

from meshdeck.model import (
    ConnectionSpec,
    MeshError,
    coordinates,
    display,
    geojson,
    node_id,
    redact,
    terminal_map,
    validate_text,
)
from meshdeck.storage import Store, private_create


@pytest.mark.parametrize("value", ["!aabbccdd", 2864434397, "2864434397"])
def test_node_identity(value):
    assert node_id(value) == "!aabbccdd"


@pytest.mark.parametrize("value", ["!xyz", "Alice", "^local", "!00000000", -1, 0x100000000])
def test_invalid_destination_cannot_become_broadcast(value):
    with pytest.raises(MeshError):
        node_id(value)


def test_validation():
    assert validate_text("a" * 233)
    with pytest.raises(MeshError):
        validate_text("é" * 117)
    with pytest.raises(MeshError):
        ConnectionSpec("serial")
    with pytest.raises(MeshError):
        ConnectionSpec("tcp", "localhost", timeout=float("nan"))
    with pytest.raises(MeshError):
        coordinates(float("nan"), 0)


def test_redaction_and_terminal_controls():
    sample = {
        "private_key": "PRIVATE",
        "sessionPasskey": "SESSION",
        "nested": {"psk": "PSK", "wifi_password": "PASS", "text": "ok"},
        "raw": "PROTOBUF",
        "payload": b"PRIVATE",
        "bytes": b"SECRET",
    }
    safe = json.dumps(redact(sample))
    for secret in ("PRIVATE", "SESSION", "PSK", "PASS", "PROTOBUF", "SECRET"):
        assert secret not in safe
    assert "ok" in safe
    assert "\x1b" not in display("\x1b[2Jhello")


def test_map_handles_zero_and_date_line():
    nodes = [
        {"id": "!00000001", "name": "zero", "position": {"latitudeI": 0, "longitudeI": 0}},
        {"id": "!00000002", "name": "east", "position": {"latitude": 20, "longitude": 179.9}},
    ]
    result = geojson(nodes)
    assert result["features"][0]["geometry"]["coordinates"] == [0.0, 0.0]
    assert "zero" in terminal_map(nodes)
    assert "No nodes" in terminal_map([])


def message(packet_id=1, **overrides):
    return {
        "kind": "message",
        "packet_id": packet_id,
        "sender": "!00000001",
        "target": "^all",
        "channel": 0,
        "text": "hello",
        "direction": "out",
        "status": "queued",
        "time": 1,
        **overrides,
    }


def test_history_dedup_scopes_dms_and_early_ack(tmp_path):
    store = Store(tmp_path)
    try:
        store.record("radio:a", {"kind": "ack", "request_id": 1, "error": "NONE"})
        store.record("radio:a", message())
        store.record("radio:a", message())
        store.record("radio:b", message(text="other radio"))
        store.record("radio:a", message(2, target="!00000002"))
        store.record("radio:a", message(3, channel=1))
        assert len(store.history("radio:a", channel=0)) == 1
        assert len(store.history("radio:a", peer="!00000002")) == 1
        assert store.message_status("radio:a", 1) == "acknowledged"
        store.unconfirmed("radio:a", 1)
        assert store.message_status("radio:a", 1) == "acknowledged"
        store.unconfirmed("radio:a", 2)
        assert store.message_status("radio:a", 2) == "unconfirmed"
        store.record("radio:a", {"kind": "ack", "request_id": 2, "error": "NO_ROUTE"})
        assert store.message_status("radio:a", 2) == "failed: NO_ROUTE"
        store.save_profile("Frankenstein", ConnectionSpec("serial", "/dev/ttyACM0"))
        assert store.profiles()["Frankenstein"]["target"] == "/dev/ttyACM0"
    finally:
        store.close()
    assert stat.S_IMODE((tmp_path / "history.sqlite3").stat().st_mode) == 0o600
    reopened = Store(tmp_path)
    assert reopened.history("radio:b")[0]["text"] == "other radio"
    reopened.close()


def test_export_no_overwrite_and_private_permissions(tmp_path):
    path = tmp_path / "reference.json"
    private_create(path, "{}")
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    with pytest.raises(FileExistsError):
        private_create(path, "replacement")
    link = tmp_path / "link"
    link.symlink_to(path)
    with pytest.raises(FileExistsError):
        private_create(link, "replacement")
    assert path.read_text() == "{}"
