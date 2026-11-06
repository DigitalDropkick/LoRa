import json
import socket
import sqlite3
import threading
import time

import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request

from meshdeck.storage import Store
from meshdeck.web import create_app
from meshdeck.web_auth import AccessPolicy, ServeAccess
from meshdeck.web_data import (
    ObservatoryData,
    ReadOnlyHistory,
    cached_daemon_snapshot,
    csv_export,
    export_report,
)

SCOPE, SRC, DEST = "radio:!00000001", "!00000001", "!00000002"
HOST = "observer.example.ts.net:8443"
HEADERS = {
    "x-forwarded-for": "100.100.100.1",
    "x-forwarded-host": HOST,
    "x-forwarded-proto": "https",
    "tailscale-user-login": "owner@example.test",
}
IDENTITY = {
    "Node": {"StableID": "trusted", "Tags": []},
    "UserProfile": {"LoginName": "owner@example.test"},
}


def req(headers=None, peer="127.0.0.1"):
    return Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/",
            "client": (peer, 1234),
            "headers": [(k.encode(), v.encode()) for k, v in (headers or HEADERS).items()],
        }
    )


def test_auth_untagged_owner_requires_both_lookup_and_header():
    guard = ServeAccess(AccessPolicy(HOST, ("owner@example.test",)), lambda ip: IDENTITY)
    assert guard.allowed(req())
    assert not guard.allowed(req(dict(HEADERS, **{"tailscale-user-login": "another@example.test"})))
    assert not guard.allowed(req(peer="100.100.100.1"))
    assert not guard.allowed(req(dict(HEADERS, **{"x-forwarded-host": "attacker.test"})))
    assert not guard.allowed(req(dict(HEADERS, **{"x-forwarded-proto": "http"})))
    assert not guard.allowed(req(dict(HEADERS, **{"tailscale-funnel-request": "?1"})))
    assert not guard.allowed(req(dict(HEADERS, **{"x-forwarded-for": "100.100.100.1, 1.2.3.4"})))
    assert not guard.allowed(req(dict(HEADERS, **{"x-forwarded-for": "127.0.0.1"})))
    duplicate = req()
    duplicate.scope["headers"].append((b"x-forwarded-for", b"100.100.100.2"))
    assert not guard.allowed(duplicate)


def test_tagged_customer_denied_specific_owner_device_allowed():
    identity = {
        "Node": {"StableID": "owner-phone", "Tags": ["tag:internal"]},
        "UserProfile": {"LoginName": "tagged-devices"},
    }
    headers = {k: v for k, v in HEADERS.items() if k != "tailscale-user-login"}
    guard = ServeAccess(AccessPolicy(HOST, ("owner@example.test",)), lambda ip: identity)
    assert not guard.allowed(req(headers))
    guard = ServeAccess(AccessPolicy(HOST, devices=("owner-phone",)), lambda ip: identity)
    assert guard.allowed(req(headers))
    identity["Node"]["StableID"] = "customer-phone"
    assert not guard.allowed(req(headers))
    identity["Node"].update(StableID="owner-phone", Expired=True)
    assert not guard.allowed(req(headers))


def test_failed_lookup_denies():
    def unavailable(ip):
        raise OSError("unavailable")

    guard = ServeAccess(AccessPolicy(HOST, devices=("trusted",)), unavailable)
    assert not guard.allowed(req())


@pytest.fixture
def data(tmp_path):
    store = Store(tmp_path)
    now = time.time()
    store.record(
        SCOPE,
        dict(
            kind="trace_request",
            diagnostic_id="trace",
            sender=SRC,
            target=DEST,
            packet_id=1,
            time=now - 20,
            timeout=60,
            label="Indoor baseline",
        ),
    )
    store.record(
        SCOPE,
        dict(
            kind="traceroute",
            event_id="response",
            sender=DEST,
            target=SRC,
            request_id=1,
            time=now - 10,
            observed_at=now - 10,
            via_mqtt=True,
            snr=3,
            rssi=-110,
            data={"snrTowards": [4], "snrBack": [-8]},
        ),
    )
    store.record(
        SCOPE,
        dict(
            kind="telemetry",
            event_id="metrics",
            sender=DEST,
            observed_at=now,
            data={"time": now - 2, "deviceMetrics": {"batteryLevel": 101, "voltage": 4.2}},
        ),
    )
    store.close()
    snap = dict(
        scope=SCOPE,
        local_id=SRC,
        connected=True,
        snapshot_at=now,
        mqtt_proxy="connected",
        nodes=[
            dict(
                id=SRC,
                name="Home observer",
                local=True,
                metrics={"voltage": 4.2},
                position={"latitude": 38.20, "longitude": -84.55},
            ),
            dict(
                id=DEST,
                name="Solar relay",
                last_heard=now,
                metrics={"batteryLevel": 101},
                position={"latitude": 38.21, "longitude": -84.56},
            ),
        ],
    )
    reader = ObservatoryData(
        tmp_path / "history.sqlite3", tmp_path / "unused.sock", snapshot_reader=lambda p: snap
    )
    yield reader
    reader.close()


def test_readonly_projection_and_outage(data):
    state = data.state()
    assert state["summary"]["responses"] == 1 and state["summary"]["rf_verified"] == 0
    assert state["history"][0]["transport"] == "MQTT-assisted"
    assert "events" not in state["history"][0]
    assert data.evidence("trace")["ack_count"] == 0
    with pytest.raises(sqlite3.OperationalError):
        data.history.db.execute("DELETE FROM diagnostic_requests")

    def outage(path):
        raise OSError()

    data.snapshot_reader = outage
    data.last_poll = 0
    state = data.state()
    assert not state["daemon_available"] and not state["connected"]
    assert state["total_tests"] == 1 and len(state["nodes"]) == 2


def test_anonymous_exports_remap_routes_and_omit_location(data):
    state = data.state()
    report = export_report(state)
    encoded = json.dumps(report)
    for private in (
        SRC,
        DEST,
        "Home observer",
        "Solar relay",
        "Indoor baseline",
        "latitude",
        "longitude",
    ):
        assert private not in encoded
    assert report["tests"][0]["forward"]["nodes"][1] == report["tests"][0]["destination"]
    assert report["measurements"][0]["values"]["deviceMetrics"]["batteryLevel"] == 101
    assert report["measurements"][0]["measurement_time"] < report["measurements"][0]["observed"]
    named = export_report(state, identities=True, coordinates="precise")
    assert named["nodes"][0]["position"]["latitude"] == 38.2
    named["tests"][0]["session"] = '=HYPERLINK("bad")'
    assert "'=HYPERLINK" in csv_export(named)


def test_api_security_no_mutations_and_safe_assets(data):
    # lifespan would close the fixture twice; sqlite close itself is idempotent.
    guard = ServeAccess(AccessPolicy(HOST, ("owner@example.test",)), lambda ip: IDENTITY)
    with TestClient(create_app(data, guard), client=("127.0.0.1", 1234)) as client:
        assert client.get("/").status_code == 403
        assert client.get("/api/state").status_code == 403
        response = client.get("/api/state", headers=HEADERS)
        assert response.status_code == 200
        assert (
            client.get(
                "/api/state", headers=dict(HEADERS, **{"if-none-match": response.headers["etag"]})
            ).status_code
            == 304
        )
        assert response.headers["cache-control"] == "private, no-store"
        assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
        assert client.post("/api/traceroute", headers=HEADERS, json={"to": DEST}).status_code == 405
        assert client.get("/api/shell", headers=HEADERS).status_code == 404
        assert client.get("/docs", headers=HEADERS).status_code == 404
        assert client.get("/assets/web.py", headers=HEADERS).status_code == 422
        assert client.get("/api/evidence/trace", headers=HEADERS).json()["state"] == "responded"
        assert client.get("/api/export.json", headers=HEADERS).json()["identities"] is False
        assert client.get("/assets/app.js", headers=HEADERS).status_code == 200
        assert client.get("/api/state?window_minutes=0", headers=HEADERS).status_code == 422


def test_cached_socket_only_sends_read_rpc(tmp_path):
    path = tmp_path / "daemon.sock"
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(path))
    server.listen(1)
    captured = []

    def respond():
        sock, _ = server.accept()
        with sock:
            captured.append(json.loads(sock.recv(4096)))
            # Unsolicited private data never enters the web projection.
            sock.sendall(b'{"event":{"kind":"message","text":"PRIVATE"}}\n')
            sock.sendall(
                json.dumps(
                    dict(
                        id="observatory",
                        result=dict(
                            observatory_version=1,
                            scope=SCOPE,
                            connected=False,
                            nodes=[],
                            config="PRIVATE",
                        ),
                    )
                ).encode()
                + b"\n"
            )

    thread = threading.Thread(target=respond)
    thread.start()
    try:
        result = cached_daemon_snapshot(path)
        assert not result["connected"] and "PRIVATE" not in json.dumps(result)
        assert captured == [dict(id="observatory", operation="observatory_snapshot", args={})]
    finally:
        thread.join(timeout=3)
        server.close()


def test_web_does_not_migrate_old_database(tmp_path):
    path = tmp_path / "old.sqlite3"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE owner_work(value TEXT)")
    conn.commit()
    conn.close()
    with pytest.raises(RuntimeError, match="upgrade required"):
        ReadOnlyHistory(path)
    conn = sqlite3.connect(path)
    assert [r[0] for r in conn.execute('SELECT name FROM sqlite_master WHERE type="table"')] == [
        "owner_work"
    ]
    conn.close()
