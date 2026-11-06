"""Stale-only collection: simulated daemon and clock, never a physical radio."""

import json
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from meshdeck.cli import parser
from meshdeck.model import MeshError
from meshdeck.monitor_cli import execute
from meshdeck.storage import Store
from meshdeck.telemetry_collection import collect_once, collection_hold, shell_busy

SRC, DEST, OTHER = "!00000001", "!00000002", "!00000003"
SCOPE, NOW = "radio:" + SRC, 1_800_000_000
SNAP = dict(scope=SCOPE, local_id=SRC, connected=True)


def packet(store, node=DEST, t=NOW, request=42, target=SRC, ident=None, measured=None, **metrics):
    store.record(
        SCOPE,
        dict(
            kind="telemetry",
            sender=node,
            target=target,
            request_id=request,
            event_id=ident or f"{node}-{t}-{request}",
            observed_at=t,
            data=dict(time=t if measured is None else measured, deviceMetrics=metrics),
            transport_mechanism="TRANSPORT_LORA",
            via_mqtt=None,
        ),
    )


def local(store, t=NOW, **metrics):
    packet(store, SRC, t, **dict(voltage=4.1, channelUtilization=1, airUtilTx=0.1, **metrics))


class Clock:
    def __init__(self):
        self.now = NOW

    def __call__(self):
        return self.now

    def wait(self, seconds):
        self.now += seconds


class Client:
    def __init__(self, on_send=None, snapshot=None, queue=0):
        self.sent, self.closed = [], False
        self.on_send = on_send or (lambda **args: {"packet_id": 42})
        self.snapshot, self.queue = snapshot or dict(SNAP), queue

    def ready(self):
        return dict(shell_status=dict(queue_size=self.queue))

    def call(self, operation, **args):
        if operation == "observatory_snapshot":
            return self.snapshot
        assert operation == "telemetry"
        assert args == dict(to=DEST, metric="device_metrics", channel=0, hops=3)
        self.sent.append(args)
        return self.on_send(**args)

    def close(self):
        self.closed = True


@pytest.fixture
def setup(tmp_path):
    store = Store(tmp_path)
    store.set_monitoring_policy(SCOPE, DEST, dict(enabled=True))
    store.configure_collection(SCOPE, DEST, 30, now=NOW - 1800)
    local(store)
    yield store, Clock(), tmp_path / "meshdeck.sock"
    store.close()


def run(setup, client=None, **kwargs):
    store, clock, sock = setup
    return collect_once(
        store,
        SCOPE,
        sock,
        clock=clock,
        wait=clock.wait,
        client_factory=lambda: client or Client(),
        **kwargs,
    )


def reserve(store, ident="r", t=NOW, packet_id=42, state="submitted"):
    with store.lock, store.db:
        store.db.execute(
            "INSERT INTO telemetry_collection_requests VALUES (?,?,?,?,?,?,?,?,NULL,NULL,NULL)",
            (ident, SCOPE, DEST, SRC, t, t + 30, packet_id, state),
        )


def test_default_preview_never_connects_and_startup_never_sends(setup):
    store, clock, _ = setup
    client = Client()
    assert run(setup, client)["state"] == "preview"
    assert not client.closed and not client.sent
    store.configure_collection(SCOPE, DEST, 30, now=clock())
    assert run(setup, client, allow_transmit=True)["state"] == "waiting"
    assert not client.closed and not client.sent
    assert store.collection_status(SCOPE, clock())["targets"][0]["next_eligible"] == NOW + 1800


@pytest.mark.parametrize("minutes", [0, 1, 29.9, True, float("inf"), 1441])
def test_interval_validation(setup, minutes):
    with pytest.raises(MeshError):
        setup[0].configure_collection(SCOPE, DEST, minutes)


@pytest.mark.parametrize("change", [dict(enabled=False), dict(maintenance_until=NOW + 100)])
def test_monitoring_disable_and_maintenance_stop_collection(setup, change):
    setup[0].set_monitoring_policy(SCOPE, DEST, change)
    assert run(setup, allow_transmit=True)["state"] == "waiting"


def test_fresh_passive_sample_defers_without_connecting(setup):
    store, clock, _ = setup
    packet(store, voltage=3.8, batteryLevel=101, t=NOW - 1799)
    assert run(setup, allow_transmit=True)["state"] == "waiting"
    clock.now += 1
    assert run(setup)["state"] == "preview"


@pytest.mark.parametrize(
    "measured,observed", [(NOW - 9000, NOW), (NOW + 9999, NOW), (NOW + 1, NOW + 1)]
)
def test_replay_and_future_samples_do_not_hide_due_target(setup, measured, observed):
    packet(setup[0], t=observed, measured=measured, voltage=3.8)
    assert run(setup)["state"] == "preview"


def test_real_matching_power_response_and_early_arrival(setup):
    store, clock, _ = setup

    def send(**args):
        packet(store, voltage=3.726, batteryLevel=101)
        return dict(packet_id=42)

    client = Client(send)
    result = run(setup, client, allow_transmit=True)
    assert result["state"] == "responded" and result["transmissions"] == 1
    assert len(client.sent) == 1 and client.closed
    status = store.collection_status(SCOPE, clock())
    assert status["targets"][0]["next_eligible"] == NOW + 1800
    assert status["targets"][0]["failures"] == 0
    assert status["requests"][0]["response_ident"]
    assert store.telemetry_history(SCOPE, node=DEST)[0]["evidence"]["via_mqtt"] is None


def test_duplicate_ack_is_unconfirmed_then_late_response_reconciles_once(setup):
    store, clock, _ = setup

    def send(**args):
        for ident in ("ack1", "ack2"):
            store.record(
                SCOPE,
                dict(
                    kind="ack",
                    request_id=42,
                    event_id=ident,
                    sender=SRC,
                    error="NONE",
                    observed_at=NOW,
                ),
            )
        return dict(packet_id=42)

    assert run(setup, Client(send), allow_transmit=True)["state"] == "unconfirmed"
    target = store.collection_status(SCOPE, clock())["targets"][0]
    assert target["failures"] == 1 and target["next_eligible"] == NOW + 3600
    packet(store, t=NOW + 45, voltage=3.8, ident="late")
    packet(store, t=NOW + 45, voltage=3.8, ident="late")
    store.reconcile_collection(SCOPE, NOW + 60)
    row = store.collection_requests(SCOPE)[0]
    assert row["state"] == "late-response" and row["response_time"] == NOW + 45
    assert len(store.telemetry_history(SCOPE, node=DEST)) == 1
    assert store.db.execute("SELECT count(*) FROM diagnostic_events").fetchone()[0] == 2
    assert store.collection_status(SCOPE, NOW + 60)["targets"][0]["failures"] == 0


@pytest.mark.parametrize("overrides", [dict(request=7), dict(node=OTHER), dict(target=OTHER)])
def test_unrelated_response_does_not_complete_request(setup, overrides):
    store = setup[0]
    reserve(store)
    packet(store, voltage=3.8, **overrides)
    store.reconcile_collection(SCOPE, NOW + 31)
    assert store.collection_requests(SCOPE)[0]["state"] == "unconfirmed"


def test_packet_id_reuse_is_ambiguous_and_old_reservation_expires(setup):
    store = setup[0]
    reserve(store, "first", t=NOW - 100)
    reserve(store, "second")
    reserve(store, "crashed", t=NOW - 90000, packet_id=None, state="reserved")
    packet(store, voltage=3.8)
    store.reconcile_collection(SCOPE, NOW + 31)
    assert {r["state"] for r in store.collection_requests(SCOPE)} == {"unconfirmed"}


def test_lost_rpc_result_is_not_retried_and_survives_reopen(setup):
    store, clock, _ = setup

    def fail(**args):
        raise MeshError("untrusted secret payload must never be stored")

    client = Client(fail)
    assert run(setup, client, allow_transmit=True)["transmissions"] == "unknown"
    assert len(client.sent) == 1
    again = Store(store.root)
    try:
        assert "secret" not in json.dumps(again.collection_status(SCOPE, clock()))
        assert collect_once(again, SCOPE, "absent", clock=clock)["state"] == "waiting"
    finally:
        again.close()


def test_long_intervals_never_shorten_and_backoff_caps(setup):
    store, clock, _ = setup
    store.configure_collection(SCOPE, DEST, 1440, now=NOW - 90000)
    for i in range(10):
        reserve(store, str(i), t=NOW - i * 200, state="unconfirmed")
    target = store.collection_status(SCOPE, clock())["targets"][0]
    assert target["next_eligible"] == NOW + 86400
    store.configure_collection(SCOPE, DEST, 30, now=NOW - 90000)
    target = store.collection_status(SCOPE, clock())["targets"][0]
    assert target["backoff_seconds"] == 21600


@pytest.mark.parametrize(
    "metrics",
    [
        dict(channelUtilization=25),
        dict(airUtilTx=5),
        dict(airUtilTx=None),
        dict(channelUtilization=-1),
    ],
)
def test_airtime_holds(setup, metrics):
    store = setup[0]
    values = dict(voltage=4, channelUtilization=1, airUtilTx=0.1)
    values.update(metrics)
    packet(store, SRC, NOW + 1, **values)
    setup[1].now += 1
    client = Client()
    assert run(setup, client, allow_transmit=True)["state"] == "held"
    assert not client.sent


def test_disconnected_scope_unknown_stale_local_and_shell_queue_hold(setup):
    store, clock, _ = setup
    for snapshot in (
        dict(SNAP, connected=False),
        dict(SNAP, scope="other"),
        dict(SNAP, local_id=None),
    ):
        assert collection_hold(store, SCOPE, snapshot, clock())
    clock.now += 301
    assert collection_hold(store, SCOPE, SNAP, clock())
    clock.now = NOW
    client = Client(queue=1)
    assert run(setup, client, allow_transmit=True)["state"] == "held"
    assert not client.sent


@pytest.mark.parametrize("kind", ["running", "paused", "trace", "message", "cooldown"])
def test_owner_radio_activity_holds(setup, kind):
    store = setup[0]
    with store.db:
        if kind in {"running", "paused"}:
            store.db.execute(
                "INSERT INTO diagnostic_sweeps VALUES (?,?,?,?,?,?)",
                ("s", SCOPE, kind, NOW, NOW, "{}"),
            )
        elif kind == "trace":
            store.db.execute(
                "INSERT INTO diagnostic_requests VALUES (?,?,?,?,?,?,?,?,?)",
                (SCOPE, "r", 43, DEST, SRC, NOW, NOW + 60, "", "{}"),
            )
        elif kind == "cooldown":
            store.db.execute("INSERT INTO diagnostic_cooldowns VALUES (?,?)", (SCOPE, NOW))
        else:
            store.db.execute(
                "INSERT INTO messages VALUES (?,?,?,?,?,?,?,?,?,?)",
                (SCOPE, 45, SRC, DEST, 0, "private", "out", "queued", NOW, None),
            )
    assert run(setup, allow_transmit=True)["state"] == "held"
    assert not store.collection_requests(SCOPE)


def test_shell_running_ledger_holds_without_reading_arguments(setup):
    store, clock, sock = setup
    path = sock.parent / "shell-bridge"
    path.mkdir()
    with sqlite3.connect(path / "requests.sqlite3") as db:
        db.execute("CREATE TABLE requests(state TEXT)")
        db.execute("INSERT INTO requests VALUES ('running')")
    assert shell_busy(sock)
    assert run(setup, allow_transmit=True)["state"] == "held"


def test_competing_collectors_reserve_only_one_request(setup):
    store, _, sock = setup
    barrier, sent, guard = threading.Barrier(2), [], threading.Lock()

    def competing():
        own = Store(store.root)
        clock = Clock()

        def send(**args):
            with guard:
                sent.append(args)
            return {"packet_id": 42}

        class ConcurrentClient(Client):
            def ready(self):
                barrier.wait(timeout=5)
                return super().ready()

        try:
            return collect_once(
                own,
                SCOPE,
                sock,
                allow_transmit=True,
                client_factory=lambda: ConcurrentClient(send),
                clock=clock,
                wait=clock.wait,
            )
        finally:
            own.close()

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: competing(), range(2)))
    assert len(sent) == 1
    assert sorted(r["transmissions"] for r in results) == [0, 1]
    assert len(store.collection_requests(SCOPE)) == 1


def test_cli_configuration_status_and_preview(setup):
    store = setup[0]
    base = ["monitor", "--scope", SCOPE, "collection"]
    result = execute(parser().parse_args(base + ["set", DEST, "--minutes", "30"]), store)
    assert result["enabled"] is True
    assert execute(parser().parse_args(base + ["status"]), store)["targets"]
    assert execute(parser().parse_args(base + ["run"]), store)["transmissions"] == 0


def test_additive_migration_preserves_all_original_rows(tmp_path):
    store = Store(tmp_path)
    packet(store, voltage=3.8)
    tables = [
        r[0]
        for r in store.db.execute("SELECT name FROM sqlite_master WHERE type='table'")
        if not r[0].startswith("telemetry_collection")
    ]
    before = {t: list(store.db.execute(f'SELECT * FROM "{t}"')) for t in tables}
    with store.db:
        for name in (
            "telemetry_collection_requests",
            "telemetry_collection_status",
            "telemetry_collection",
        ):
            store.db.execute(f'DROP TABLE "{name}"')
    assert store.collection_status(SCOPE)["targets"] == []
    store.close()
    migrated = Store(tmp_path)
    again = Store(tmp_path)
    assert before == {t: list(again.db.execute(f'SELECT * FROM "{t}"')) for t in tables}
    assert migrated.collection_status(SCOPE)["targets"] == []
    migrated.close()
    again.close()
