"""Only bounded owner aggregates cross from the optional preview into MeshDeck."""

import json
import os

import pytest

from meshdeck import pocket_preview

T = 1700000000000
BLE = {"label": "BLE advertisements", "records": 17, "last_ms": T - 2000, "min": -94, "max": -57}
CACHE = {"label": "Wi-Fi cached rows", "records": 5, "last_ms": T - 9000, "min": None, "max": None}


def sample(**changes):
    return dict(
        dict(
            schema=1,
            state="available",
            checked_ms=T,
            expires_ms=T + 30000,
            latency_ms=475,
            window_s=60,
            field_runs=1,
            receiver_runs=0,
            groups=[BLE, CACHE],
        ),
        **changes,
    )


@pytest.fixture
def publish(tmp_path, monkeypatch):
    os.chmod(tmp_path, 0o700)
    path = tmp_path / pocket_preview.NAME
    monkeypatch.setattr(pocket_preview.time, "time", lambda: T / 1000)

    def save(data):
        path.write_text(json.dumps(data))
        path.chmod(0o600)
        return path

    return save


def test_disabled_until_requested_then_age_and_expiry(tmp_path, publish, monkeypatch):
    assert pocket_preview.preview(tmp_path) is None
    publish(sample())
    data = pocket_preview.preview(tmp_path)
    assert data["state"] == "available" and data["latency_ms"] == 475
    assert data["groups"][0]["measured"] and data["groups"][0]["age_ms"] == 2000
    assert not data["groups"][1]["measured"]
    monkeypatch.setattr(pocket_preview.time, "time", lambda: T / 1000 + 29)
    assert pocket_preview.preview(tmp_path)["groups"][0]["stale"]
    monkeypatch.setattr(pocket_preview.time, "time", lambda: T / 1000 + 30)
    stale = pocket_preview.preview(tmp_path)
    assert stale["state"] == "stale" and not stale["groups"] and stale["field_runs"] is None
    monkeypatch.setattr(pocket_preview.time, "time", lambda: T / 1000 + 120)
    assert pocket_preview.preview(tmp_path) is None


def test_disconnected_and_clock_uncertain_never_show_recent_groups(tmp_path, publish, monkeypatch):
    for state in ("disconnected", "clock_uncertain"):
        publish(sample(state=state, groups=[], field_runs=None, receiver_runs=None))
        view = pocket_preview.preview(tmp_path)
        assert view["state"] == state and not view["groups"]
    publish(sample())
    monkeypatch.setattr(pocket_preview.time, "time", lambda: T / 1000 - 4)
    view = pocket_preview.preview(tmp_path)
    assert view["state"] == "clock_uncertain" and view["age_ms"] is None and not view["groups"]


@pytest.mark.parametrize(
    "changes",
    [
        {"schema": True},
        {"window_s": 3600},
        {"expires_ms": T + 30001},
        {"groups": [dict(BLE, payload="hidden")]},
        {"location": [1, 2]},
        {"groups": [dict(BLE, label="unrecognized")]},
        {"groups": [BLE, BLE]},
        {"groups": [dict(CACHE, min=-91, max=-42)]},
        {"groups": [dict(BLE, max=127)]},
        {"groups": [dict(BLE, max=float("nan"))]},
        {"groups": [dict(BLE, records=True)]},
        {"groups": [dict(BLE, last_ms=T - 81000)]},
        {"state": "disconnected"},
    ],
)
def test_reject_invalid_or_extended_snapshots(tmp_path, publish, changes):
    publish(sample(**changes))
    assert pocket_preview.preview(tmp_path) is None


def test_nonprivate_symlink_pipe_and_size_limit(tmp_path, publish):
    path = publish(sample())
    path.chmod(0o644)
    assert pocket_preview.preview(tmp_path) is None
    path.chmod(0o600)
    real = tmp_path / "other"
    path.rename(real)
    path.symlink_to(real)
    assert pocket_preview.preview(tmp_path) is None
    path.unlink()
    os.mkfifo(path, 0o600)
    assert pocket_preview.preview(tmp_path) is None
    path.unlink()
    path.write_text(" " * 8192 + real.read_text())
    path.chmod(0o600)
    assert pocket_preview.preview(tmp_path) is None


def test_read_only_web_and_terminal_use_same_local_sample(tmp_path, publish, monkeypatch, capsys):
    from types import SimpleNamespace

    from fastapi.testclient import TestClient

    from meshdeck import pocket_history
    from meshdeck.web import create_app

    path = publish(sample())
    before = path.read_bytes()
    # The guard stub exercises dispatch on either side of MeshDeck's existing
    # authorization middleware. The Serve ACL itself has separate tests.
    access = SimpleNamespace(allowed=lambda req: False)
    data = SimpleNamespace(close=lambda: None)
    app = create_app(data, access, pocket_dir=tmp_path, maps_dir=tmp_path)
    with TestClient(app) as client:
        route = "/api/pocket/preview"
        assert client.get(route).status_code == 403
        access.allowed = lambda req: True
        assert client.get(route + "?target=forbidden").status_code == 400
        assert client.post(route).status_code == 405
        response = client.get(route)
        assert response.status_code == 200
        assert "no-store" in response.headers["cache-control"]
        assert response.json() == pocket_preview.preview(tmp_path)
    monkeypatch.setattr("sys.argv", ["pocket_history", "--folder", str(tmp_path), "--preview"])
    pocket_history.main()
    terminal = capsys.readouterr().out
    assert "available" in terminal and "BLE advertisements" in terminal
    assert "Wi-Fi cached rows" in terminal and "context" in terminal
    assert path.read_bytes() == before
    assert not (tmp_path / "history.sqlite3").exists()
