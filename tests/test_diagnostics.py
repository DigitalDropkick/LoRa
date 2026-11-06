import json
import time
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock

import pytest
from meshtastic.protobuf import mesh_pb2
from textual.widgets import DataTable, Input, Static

from meshdeck.connection import Session
from meshdeck.diagnostics import decode_direction, safe_event, transport
from meshdeck.diagnostics_ui import DiagnosticsPane, node_rows, route_text, spark
from meshdeck.model import ConnectionSpec, MeshError
from meshdeck.radio import packet_event
from meshdeck.storage import Store
from meshdeck.ui import MeshDeckApp

SCOPE = "radio:!00000001"
SRC, DEST, OTHER = "!00000001", "!00000002", "!00000003"


def request(ident="request", packet_id=123, at=100, dest=DEST, label="Indoor/window"):
    return dict(
        kind="trace_request",
        event_id=ident,
        diagnostic_id=ident,
        packet_id=packet_id,
        sender=SRC,
        target=dest,
        time=at,
        timeout=60,
        label=label,
    )


def response(ident="response", at=110, **extra):
    return dict(
        kind="traceroute",
        event_id=ident,
        request_id=123,
        sender=DEST,
        target=SRC,
        time=at,
        observed_at=at,
        data=extra.pop("data", dict(snrTowards=[-12], snrBack=[0])),
        **extra,
    )


def ack(ident="ack", at=105, error="NONE", sender=SRC):
    return dict(
        kind="ack",
        event_id=ident,
        request_id=123,
        sender=sender,
        target=SRC,
        observed_at=at,
        time=at,
        error=error,
    )


@pytest.fixture
def store(tmp_path):
    with_store = Store(tmp_path)
    yield with_store
    with_store.close()


def row(store, now=120):
    return store.diagnostic_history(SCOPE, now=now)[0]


def test_direct_snr_quarters_zero_is_real_and_lora_is_not_rf_only(store):
    store.record(SCOPE, request())
    store.record(SCOPE, response(transport="TRANSPORT_LORA"))
    r = row(store)
    assert r["state"] == "responded" and r["route_complete"]
    assert r["forward"]["nodes"] == [SRC, DEST]
    assert r["forward"]["snr_db"] == [-3.0]
    assert r["back"]["snr_db"] == [0.0]
    assert r["forward"]["hops"] == r["back"]["hops"] == 1
    assert r["forward"]["intermediates"] == 0
    assert r["elapsed"] == 10
    assert r["transport"] == "LoRa reception; full path Unknown"
    assert r["rf_verified"] is False


def test_multihop_return_order_and_unknown_hops(store):
    store.record(SCOPE, request())
    store.record(
        SCOPE,
        response(
            data=dict(
                route=[3, 0xFFFFFFFF, 4],
                routeBack=[5, 6],
                snrTowards=[12, -128, -40, 0],
                snrBack=[8, 4, -8],
            )
        ),
    )
    r = row(store)
    assert r["state"] == "responded" and not r["route_complete"]
    assert r["forward"]["nodes"] == [SRC, OTHER, None, "!00000004", DEST]
    assert r["back"]["nodes"] == [DEST, "!00000005", "!00000006", SRC]
    assert r["forward"]["snr_db"] == [3, None, -10, 0]
    assert r["back"]["snr_db"] == [2, 1, -2]
    assert r["forward"]["hops"] == 4 and r["back"]["hops"] == 3
    rendered = route_text(r["forward"], {SRC: "Rook", DEST: "Mobile", OTHER: "Relay"})
    assert "Unknown hop" in rendered and "Relay (!00000003)" in rendered
    assert rendered.index("Rook") < rendered.index("Relay") < rendered.index("Mobile")


@pytest.mark.parametrize(
    "data",
    [
        dict(),
        dict(route=None, snrTowards="bad"),
        dict(route=[3], snrTowards=[3]),
        dict(route=[0, -1], snrTowards=[999, -129, True]),
        dict(snrTowards=[-128], snrBack=[-128]),
        dict(snrTowards=[12, 24], snrBack=[12]),
    ],
)
def test_missing_invalid_measurements_do_not_prevent_response(store, data):
    store.record(SCOPE, request())
    store.record(SCOPE, response(data=data))
    assert row(store)["state"] == "responded"
    assert not row(store)["route_complete"]
    assert row(store)["rf_verified"] is False
    if not data:
        assert row(store)["forward"]["hops"] is None
        assert "directness unknown" in route_text(row(store)["forward"], {})


def test_ack_duplicates_one_state_preserve_individual_events(store):
    store.record(SCOPE, request())
    store.record(SCOPE, ack())
    store.record(SCOPE, ack())  # Same fanout event stored by another UI: idempotent.
    store.record(SCOPE, ack("second", sender=DEST))  # Another observed ACK preserved.
    assert row(store)["state"] == "acknowledged"
    assert row(store)["ack_count"] == 2
    assert row(store)["forward"] is None
    assert row(store, now=161)["state"] == "timed-out"
    assert row(store, now=161)["response_time"] is None


def test_late_response_after_timeout_and_failure_wins_over_later_ack(store):
    store.record(SCOPE, request())
    assert row(store, now=161)["state"] == "timed-out"
    store.record(SCOPE, ack(error="NO_ROUTE"))
    assert row(store)["state"] == "failed"
    store.record(SCOPE, response(at=170))
    store.record(SCOPE, ack("late-error", at=180, error="TIMEOUT"))
    store.record(SCOPE, response("duplicate-response", at=190))
    assert row(store, now=200)["state"] == "late-response"
    assert row(store)["response_time"] == 170
    assert len(row(store)["events"]) == 4


def test_response_before_request_and_identity_correlation(store):
    store.record(SCOPE, response())
    assert store.diagnostic_history(SCOPE) == []
    store.record(SCOPE, request())
    assert row(store)["state"] == "responded"
    store.record(SCOPE, request("another", dest=OTHER))
    assert (
        next(r for r in store.diagnostic_history(SCOPE, now=120) if r["destination"] == OTHER)[
            "state"
        ]
        == "submitted"
    )
    wrong = response("wrong-target")
    wrong["target"] = OTHER
    store.record(SCOPE, wrong)
    assert (
        len(
            next(r for r in store.diagnostic_history(SCOPE, now=120) if r["destination"] == DEST)[
                "events"
            ]
        )
        == 1
    )


def test_packet_id_reuse_does_not_assign_old_result_to_new_test(store):
    store.record(SCOPE, request())
    store.record(SCOPE, response())
    store.record(SCOPE, request("reuse", at=200, label="Outdoor solar M6"))
    rows = store.diagnostic_history(SCOPE, now=210)
    assert rows[0]["state"] == "unconfirmed"
    assert rows[1]["state"] == "responded"
    store.record(SCOPE, response("new-response", at=220))
    rows = store.diagnostic_history(SCOPE, now=230)
    assert rows[0]["response_time"] is None and rows[1]["response_time"] == 110
    assert "reused" in rows[0]["correlation_warning"]


@pytest.mark.parametrize(
    "event,expected",
    [
        ({}, "Unknown"),
        ({"via_mqtt": False}, "Unknown"),
        ({"snr": 12, "rssi": -70}, "Unknown"),
        ({"transport": 5}, "MQTT-assisted"),
        ({"via_mqtt": True, "transport": 1}, "MQTT-assisted"),
        ({"transport": "TRANSPORT_MQTT"}, "MQTT-assisted"),
        ({"transport": 2}, "LoRa reception; full path Unknown"),
        ({"simulated": True, "transport": 1}, "Simulated"),
    ],
)
def test_transport_evidence(event, expected):
    assert transport(event) == expected
    assert mesh_pb2.MeshPacket.TRANSPORT_MQTT == 5


def test_fresh_cache_does_not_mean_direct_or_reachable():
    nodes = [dict(id=DEST, name="Cached node", last_heard=100, hops=0, snr=12)]
    r = node_rows(nodes, [], {}, 60, 110)[0]
    assert r["recent"] and r["reception"] == "Unknown" and r["success"] is None
    observation = dict(observed_at=105, transport=1, hop_start=3, hop_limit=3)
    assert node_rows(nodes, [], {DEST: observation}, 60, 110)[0]["reception"] == "Direct indication"
    assert node_rows(nodes, [], {DEST: observation}, 60, 200)[0]["reception"] == "Unknown"
    observation["via_mqtt"] = True
    assert node_rows(nodes, [], {DEST: observation}, 60, 110)[0]["reception"] == "MQTT-reported"


def test_persistence_additive_migration_and_privacy(tmp_path):
    s = Store(tmp_path)
    s.record(SCOPE, request())
    s.record(SCOPE, response())
    dangerous = dict(
        kind="traceroute",
        sender=DEST,
        target=SRC,
        request_id=123,
        observed_at=110,
        data=dict(route=[3], snrTowards=["SECRET"], password="SECRET"),
        payload="SECRET",
        text="SECRET",
        privateKey="SECRET",
    )
    s.record(SCOPE, dangerous)
    assert "SECRET" not in json.dumps(s.diagnostic_unmatched(SCOPE))
    assert "SECRET" not in json.dumps(safe_event(dangerous))
    s.db.execute(
        "INSERT INTO messages VALUES (?,?,?,?,?,?,?,?,?,?)",
        (SCOPE, 1, SRC, DEST, 0, "existing chat", "in", "received", 1, None),
    )
    s.db.commit()
    s.close()
    s = Store(tmp_path)
    assert row(s)["state"] == "responded"
    assert row(s)["label"] == "Indoor/window"
    assert s.history(SCOPE)[0]["text"] == "existing chat"
    assert (tmp_path / "history.sqlite3").stat().st_mode & 0o777 == 0o600
    s.close()


def test_persistent_cross_connection_cooldown(tmp_path):
    a, b = Store(tmp_path), Store(tmp_path)
    a.reserve_trace(SCOPE, now=100)
    with pytest.raises(MeshError, match="cooldown"):
        b.reserve_trace(SCOPE, now=129)
    b.reserve_trace(SCOPE, now=130)
    a.close()
    b.close()


def test_concurrent_waiters_do_not_consume_each_others_or_activity_events(store):
    session = Session(ConnectionSpec("demo"), store)
    session.scope, session.connected = SCOPE, True
    for ident, dest, packet in [("a", DEST, 123), ("b", OTHER, 124)]:
        session._event(request(ident, packet, dest=dest))
        event = response(ident + "-response")
        event.update(sender=dest, request_id=packet)
        session._event(event)
    with ThreadPoolExecutor(2) as pool:
        futures = [
            pool.submit(
                session.await_response, dict(packet_id=p, to=d, response_kind="traceroute"), 1
            )
            for p, d in [(123, DEST), (124, OTHER)]
        ]
        assert [f.result()["sender"] for f in futures] == [DEST, OTHER]
    assert len(session.drain()) == 4


def test_legacy_daemon_cannot_bypass_cooldown(store):
    session = Session(ConnectionSpec("socket"), store)
    session.connected, session.scope = True, SCOPE
    session.client = Mock()
    with pytest.raises(MeshError, match="upgrade required"):
        session.call("traceroute", to=DEST)
    session.client.call.assert_not_called()


def test_normalizer_transports_and_sentinel():
    event = packet_event(
        dict(
            id=4,
            **{"from": 2, "to": 1},
            transportMechanism="TRANSPORT_LORA",
            viaMqtt=True,
            hopStart=3,
            hopLimit=2,
            decoded=dict(
                portnum="TRACEROUTE_APP",
                requestId=123,
                traceroute=dict(snrTowards=[-128], snrBack=[4]),
            ),
        )
    )
    assert event["transport"] == "TRANSPORT_LORA" and event["via_mqtt"] is True
    assert event["hop_start"] == 3 and event["hop_limit"] == 2
    assert event["event_id"] and event["observed_at"]
    route = decode_direction(event["data"], "route", "snrTowards", SRC, DEST)
    assert route["snr_db"] == [None]
    assert spark([0, None, 0]) == "▄?▄ [0…0 dB]"


@pytest.mark.parametrize("size", [(80, 24), (120, 42)])
async def test_ui_diagnostics_render_filter_labels_and_raw(tmp_path, size):
    store = Store(tmp_path)
    app = MeshDeckApp(store)
    async with app.run_test(size=size) as pilot:
        app.session = Session(ConnectionSpec("demo"), store)
        app.session.scope, app.session.connected = SCOPE, True
        app.snap = dict(
            nodes=[
                dict(id=SRC, name="Rook", local=True),
                dict(id=DEST, name="Mobile", last_heard=time.time(), hops=0),
            ]
        )
        store.record(SCOPE, request())
        store.record(SCOPE, response())
        app.activate_tab("diagnostics-tab")
        await pilot.pause()
        pane = app.query_one(DiagnosticsPane)
        pane.refresh_data()
        await pilot.pause()
        assert app.query_one("#diag-history", DataTable).row_count == 1
        assert "Forward" in str(app.query_one("#diag-detail", Static).render())
        assert "-3 dB" in str(app.query_one("#diag-detail", Static).render())
        assert "request_id" in str(app.query_one("#diag-raw", Static).render())
        assert app.query_one("#diag-trace").region.right <= size[0]
        app.query_one("#diag-filter", Input).value = "no such node"
        await pilot.pause()
        assert app.query_one("#diag-history", DataTable).row_count == 0
        app.query_one("#diag-filter", Input).value = ""
        app.query_one("#diag-label", Input).value = "Alfa antenna"
        pane.query_one("#diag-save").press()
        await pilot.pause()
        assert pane.active_label == "Alfa antenna"
        assert store.db.execute(
            "SELECT label FROM diagnostic_sessions WHERE label=?", ("Alfa antenna",)
        ).fetchone()
        assert not app.session.client  # Rendering and labels never open radio or send.
    store.close()


def test_daemon_socket_roundtrip_and_shared_rate_limit(tmp_path, monkeypatch):
    from meshdeck.daemon import RadioDaemon

    bridge = Mock()
    bridge.consume.return_value = False
    bridge.status.return_value = {}
    monkeypatch.setattr("meshdeck.shell_bridge.create_bridge", lambda *a, **kw: bridge)
    store = Store(tmp_path / "daemon")
    client_store = Store(tmp_path / "client")
    daemon = RadioDaemon(ConnectionSpec("demo"), store, tmp_path / "test.sock")
    daemon.start()
    try:
        with Session(ConnectionSpec("socket", str(tmp_path / "test.sock")), client_store) as client:
            assert client.snapshot["diagnostics_version"] == 1
            result = client.call("traceroute", to="!12340002", label="Solar M6")
            reply = client.await_response(result, 2)
            assert reply["sender"] == "!12340002"
            with pytest.raises(MeshError, match="cooldown"):
                client.call("traceroute", to="!12340003")
            assert client.client.call("ping") == "pong"
            assert store.diagnostic_history("demo:frankenstein")[0]["state"] == "responded"
            assert client_store.diagnostic_history("demo:frankenstein")[0]["label"] == "Solar M6"
        # Persistence continues without UI clients.
        event = response("background")
        event.update(
            request_id=result["packet_id"],
            sender="!12340002",
            target="!12340001",
            observed_at=time.time(),
        )
        daemon.session._event(event)
        assert len(store.diagnostic_history("demo:frankenstein")[0]["events"]) == 2
    finally:
        daemon.stop()
        client_store.close()
        store.close()


def test_mismatched_snr_array_is_not_assigned_to_hops():
    for values in ([12], [12, 24, 36]):
        r = decode_direction(dict(route=[3], snrTowards=values), "route", "snrTowards", SRC, DEST)
        assert r["snr_db"] == [None, None]
        assert "SNR length" in r["warnings"][0]


@pytest.mark.parametrize("timeout", [0, -1, float("nan"), float("inf"), 301])
def test_invalid_timeout_never_submits(store, timeout):
    session = Session(ConnectionSpec("demo"), store)
    session.client = Mock()
    session.connected, session.scope = True, SCOPE
    with pytest.raises(MeshError, match="timeout"):
        session.call("traceroute", to=DEST, trace_timeout=timeout)
    session.client.call.assert_not_called()
    assert store.diagnostic_history(SCOPE) == []


async def test_ui_filters_historical_status_independently_and_metrics(tmp_path):
    from textual.widgets import Select

    store = Store(tmp_path)
    app = MeshDeckApp(store)
    async with app.run_test(size=(120, 42)) as pilot:
        app.session = Session(ConnectionSpec("demo"), store)
        app.session.scope, app.session.connected = SCOPE, True
        now = time.time()
        app.snap = dict(
            nodes=[
                dict(id=SRC, name="Rook", local=True, position=dict(latitude=38, longitude=-84)),
                dict(
                    id=DEST,
                    name="Mobile",
                    last_heard=now,
                    hops=2,
                    position=dict(latitude=38.01, longitude=-84),
                ),
            ]
        )
        store.record(SCOPE, request())
        store.record(SCOPE, response())
        store.record(SCOPE, request("new", 124, at=now))
        app.activate_tab("diagnostics-tab")
        await pilot.pause()
        app.query_one("#diag-status", Select).value = "responded"
        await pilot.pause()
        assert app.query_one("#diag-history", DataTable).row_count == 1
        app.query_one("#diag-hops", Input).value = "1"
        await pilot.pause()
        assert app.query_one("#diag-history", DataTable).row_count == 0
        app.query_one("#diag-hops", Input).value = ""
        app.query_one("#diag-distance", Input).value = "0.5"
        await pilot.pause()
        assert app.query_one("#diag-history", DataTable).row_count == 0
        app.query_one("#diag-distance", Input).value = "2"
        await pilot.pause()
        assert app.query_one("#diag-history", DataTable).row_count == 1
    store.close()


def test_cli_diagnostics_offline_review(tmp_path):
    from meshdeck.cli import execute, parser

    store = Store(tmp_path)
    store.record(SCOPE, request())
    store.record(SCOPE, response())
    output = []
    args = parser().parse_args(
        ["diagnostics", "--scope", SCOPE, "--to", DEST, "--label", "Indoor/window", "--evidence"]
    )
    assert execute(args, store, output=lambda value, **kw: output.append(value)) == 0
    assert output[0]["requests"][0]["state"] == "responded"
    assert len(output[0]["evidence"]) == 1
    store.close()


def test_waiter_never_uses_success_from_previous_packet_id(store):
    session = Session(ConnectionSpec("demo"), store)
    session.scope, session.connected = SCOPE, True
    store.record(SCOPE, request())
    store.record(SCOPE, response())
    store.record(SCOPE, request("reuse", at=time.time()))
    with pytest.raises(MeshError, match="unconfirmed"):
        session.await_response(
            dict(packet_id=123, to=DEST, response_kind="traceroute", diagnostic_id="reuse"), 1
        )
