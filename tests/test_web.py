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
        assert client.post("/api/action", headers=HEADERS, json={}).status_code == 405
        dossier = client.get("/api/node-dossier", headers=HEADERS, params={"node": DEST})
        assert dossier.status_code == 200
        assert "messages" not in dossier.json() and "queued_messages" not in dossier.json()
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


def test_monitor_api_is_readonly_and_exports_power_safely(data):
    guard = ServeAccess(AccessPolicy(HOST, ("owner@example.test",)), lambda ip: IDENTITY)
    with TestClient(create_app(data, guard), client=("127.0.0.1", 1234)) as client:
        result = client.get("/api/intelligence?days=7", headers=HEADERS)
        assert result.status_code == 200, result.text
        report = result.json()
        assert report["notification_delivery"] == "disabled"
        assert report["collection"]["targets"] == []
        assert client.post("/api/collection", headers=HEADERS).status_code == 405
        solar = next(n for n in report["power"] if n["node"] == DEST)
        assert solar["external_power"] is True and solar["reported_percent"] is None
        assert solar["charging"] is None
        assert solar["samples"][0]["evidence"]["sender"] == DEST
        assert client.get("/api/intelligence").status_code == 403
        assert client.post("/api/intelligence", headers=HEADERS).status_code == 405
        assert client.get("/api/intelligence?days=2", headers=HEADERS).status_code == 422
        exported = client.get("/api/intelligence/export.json?days=1", headers=HEADERS)
        assert exported.status_code == 200, exported.text
        for private in (SRC, DEST, "Solar relay", "latitude", "longitude"):
            assert private not in exported.text
        assert client.get("/api/intelligence/export.csv", headers=HEADERS).text.startswith(
            "node,observed"
        )
        assert client.get("/assets/vendor/leaflet/leaflet.js", headers=HEADERS).status_code == 200
        assert client.get("/assets/vendor/leaflet/../../web.py", headers=HEADERS).status_code != 200
        assert client.get("/assets/intelligence.js", headers=HEADERS).status_code == 200
        with pytest.raises(sqlite3.OperationalError):
            data.history.set_monitoring_policy(SCOPE, DEST, {"enabled": True})


def test_monitoring_exports_never_leak_private_fields(data):
    from meshdeck.web_data import monitoring_export

    report = data.analysis()
    report["coverage"]["field_tests"] = [
        dict(
            destination=DEST,
            station_id=SCOPE,
            tested=1,
            outcome="unconfirmed",
            transport="Unknown",
            label="Private field label",
            configuration="Private antenna label",
            privacy="private",
            latitude=38.234567,
            longitude=-84.567891,
        )
    ]
    for precision in ("omit", "coarse"):
        encoded = json.dumps(monitoring_export(report, coordinates=precision))
        for private in (
            DEST,
            SCOPE,
            "Private field label",
            "Private antenna label",
            "latitude",
            "38.234567",
        ):
            assert private not in encoded
    assert monitoring_export(report, session="other")["field_tests"] == []


def test_plot_downsampling_keeps_extreme_power_and_restart_evidence():
    from meshdeck.web_data import plot_samples

    samples = [
        dict(effective_time=i, metrics=dict(voltage=4.0, batteryLevel=80, uptimeSeconds=i))
        for i in range(5000)
    ]
    samples[123]["metrics"].update(voltage=3.3, batteryLevel=0)
    samples[130]["metrics"]["batteryLevel"] = 101
    samples[141]["metrics"]["uptimeSeconds"] = 0
    points = plot_samples(samples)
    assert samples[0] in points and samples[-1] in points
    assert samples[123] in points and samples[130] in points and samples[141] in points
    assert len(points) < 1200


def test_empty_monitoring_and_cold_daemon_outage(tmp_path):
    store = Store(tmp_path)

    def unavailable(path):
        raise OSError("disconnected")

    data = ObservatoryData(
        tmp_path / "history.sqlite3", tmp_path / "unused.sock", snapshot_reader=unavailable
    )
    report = data.analysis(1)
    assert report["power"] == [] and report["days"] == 1
    from meshdeck.web_data import monitoring_export

    assert monitoring_export(report)["nodes"] == []
    store.set_monitoring_policy(SCOPE, DEST, {"critical": True})
    store.station_heartbeat(
        dict(scope=SCOPE, nodes=[dict(id=DEST, name="Retained name")]), False, time.time()
    )
    data.last_poll = 0
    report = data.analysis(7)
    assert report["critical_nodes"][0]["name"] == "Retained name"
    assert not data.state()["connected"]
    store.close()
    data.close()


def test_concurrent_analysis_stays_readonly(data):
    from concurrent.futures import ThreadPoolExecutor

    before = data.history.db.total_changes
    with ThreadPoolExecutor(6) as pool:
        reports = list(pool.map(lambda i: data.analysis(1 if i % 2 else 7), range(20)))
    assert all(len(r["power"]) == 2 for r in reports)
    assert data.history.db.total_changes == before


def test_collection_status_readonly_and_missing_optional_tables(tmp_path):
    store = Store(tmp_path)
    store.set_monitoring_policy(SCOPE, DEST, {"enabled": True})
    store.configure_collection(SCOPE, DEST, 30, now=time.time())
    store.collection_note(SCOPE, "waiting", "Fresh data; no request.", time.time())
    reader = ReadOnlyHistory(tmp_path / "history.sqlite3")
    status = reader.collection_status(SCOPE)
    assert status["targets"][0]["interval_seconds"] == 1800
    assert status["collector"]["state"] == "waiting"
    assert not status["requests"]
    with pytest.raises(sqlite3.OperationalError):
        reader.configure_collection(SCOPE, DEST, 60)
    reader.close()
    with store.db:
        for name in (
            "telemetry_collection",
            "telemetry_collection_requests",
            "telemetry_collection_status",
        ):
            store.db.execute(f'DROP TABLE "{name}"')
    store.close()
    reader = ReadOnlyHistory(tmp_path / "history.sqlite3")
    assert reader.collection_status(SCOPE)["targets"] == []
    assert not reader.db.execute(
        "SELECT 1 FROM sqlite_master WHERE name='telemetry_collection'"
    ).fetchone()
    reader.close()


def test_concurrent_reports_use_independent_read_only_connections(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    Store(tmp_path).close()
    reader = ReadOnlyHistory(tmp_path / "history.sqlite3")
    barrier = Barrier(3, timeout=5)

    def read():
        db = reader.db
        barrier.wait()
        assert reader.db is db
        assert db.execute("pragma query_only").fetchone()[0] == 1
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            db.execute("CREATE TABLE synthetic_write_attempt (id INTEGER)")
        return id(db)

    try:
        with ThreadPoolExecutor(max_workers=3) as pool:
            futures = [pool.submit(read) for _ in range(3)]
            assert len({f.result() for f in futures}) == 3
    finally:
        reader.close()


def test_bridge_access_inputs_and_missing_terrain(data):
    guard = ServeAccess(AccessPolicy(HOST, ("owner@example.test",)), lambda ip: IDENTITY)
    with TestClient(create_app(data, guard), client=("127.0.0.1", 1234)) as client:
        url = "/api/bridge"
        assert client.get(url).status_code == 403
        params = dict(mode="sites", origin=SRC, point=["38.21,-84.56", "38.22,-84.57"])
        response = client.get(url, headers=HEADERS, params=params)
        assert response.status_code == 200
        assert response.json()["unknown"] == 2
        assert [row["site"]["verdict"] for row in response.json()["rows"]] == ["unknown"] * 2
        for invalid in [
            {"mode": "route"},
            {"mode": "compass"},
            {"point": ["38.2,-84.56"] * 11},
            {"point": "NaN,10"},
            {"origin": "!ffffffff"},
            {"limit": 21},
            {"mast": -1},
        ]:
            assert client.get(url, headers=HEADERS, params=params | invalid).status_code == 422
        assert client.post(url, headers=HEADERS).status_code == 405
