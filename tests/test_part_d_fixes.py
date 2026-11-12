import queue
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock

from meshdeck.daemon import RadioDaemon
from meshdeck.storage import Store

SCOPE = "radio:!00000001"
LOCAL = "!00000001"
TARGET = "!000000aa"


def _make_daemon(store, *, sweep_state="idle", ch_util=5.0, tx_util=1.0):
    daemon = RadioDaemon.__new__(RadioDaemon)
    daemon.store = store
    daemon.session_lock = threading.RLock()
    daemon._opp_probe_lock = threading.Lock()
    daemon._last_opp_probe = -1e9
    daemon._last_nodeinfo_req = -1e9
    daemon._nodeinfo_cooldowns = {}
    daemon._own_sent_packet_ids = set()
    daemon._fleet_cache_mtime = -1
    daemon._fleet_cache_ids = set()
    daemon._swh_queue = queue.Queue(maxsize=256)
    daemon.shell_stop = threading.Event()
    daemon.sweeps = MagicMock()
    daemon.sweeps.command.return_value = {"state": sweep_state}
    daemon.session = MagicMock()
    daemon.session.snapshot = {
        "scope": SCOPE,
        "local_id": LOCAL,
        "nodes": [
            {
                "id": LOCAL,
                "name": "Base",
                "local": True,
                "metrics": {"channelUtilization": ch_util, "airUtilTx": tx_util},
            },
        ],
    }
    return daemon


def test_d1_auto_transmitters_off_by_default_hop_limit_3_daily_cap_and_holds(tmp_path):
    store = Store(tmp_path)
    daemon = _make_daemon(store)
    now = 50000.0
    ev = {
        "kind": "message",
        "direction": "in",
        "sender": TARGET,
        "observed_at": now,
        "transport": "TRANSPORT_LORA",
        "via_mqtt": False,
        "hop_start": 4,
        "hop_limit": 2,
    }

    # 1. Off by default -> zero calls
    daemon._maybe_opportunistic_probe(ev, config={})
    assert daemon.session.call.call_count == 0

    # 2. Airtime hold blocks even when enabled
    daemon_busy = _make_daemon(store, ch_util=30.0)
    daemon_busy._maybe_opportunistic_probe(
        ev,
        config={"auto_probe_enabled": True, "auto_nodeinfo_enabled": True},
    )
    assert daemon_busy.session.call.call_count == 0

    # 3. Sweep paused/running holds even when enabled
    daemon_paused = _make_daemon(store, sweep_state="paused")
    daemon_paused._maybe_opportunistic_probe(
        ev,
        config={"auto_probe_enabled": True, "auto_nodeinfo_enabled": True},
    )
    assert daemon_paused.session.call.call_count == 0

    # 4. Enabled auto_probe uses hops=3, reserve_trace, and stops at daily cap
    cfg_probe = {"auto_probe_enabled": True, "auto_probe_daily_cap": 2}
    daemon._maybe_opportunistic_probe(ev, config=cfg_probe)
    assert daemon.session.call.call_count == 1
    args, kwargs = daemon.session.call.call_args
    assert args[0] == "traceroute" and kwargs["hops"] == 3 and kwargs["to"] == TARGET

    # Second call 61s later (< 180s interval) is held by 180s interval; 200s later to another node fires  # noqa: E501
    ev2 = dict(ev, sender="!000000bb", observed_at=now + 200.0)
    daemon._maybe_opportunistic_probe(ev2, config=cfg_probe)
    assert daemon.session.call.call_count == 2

    # Third call 400s later to a third node is stopped by daily cap of 2
    ev3 = dict(ev, sender="!000000cc", observed_at=now + 400.0)
    daemon._maybe_opportunistic_probe(ev3, config=cfg_probe)
    assert daemon.session.call.call_count == 2

    # 5. Enabled auto_nodeinfo uses hops=3 and stops at daily cap
    cfg_ni = {"auto_nodeinfo_enabled": True, "auto_nodeinfo_daily_cap": 1}
    ev4 = dict(ev, sender="!000000dd", observed_at=now + 600.0)
    daemon._maybe_opportunistic_probe(ev4, config=cfg_ni)
    assert daemon.session.call.call_count == 3
    args_ni, kwargs_ni = daemon.session.call.call_args
    assert (
        args_ni[0] == "request_nodeinfo"
        and kwargs_ni["hops"] == 3
        and kwargs_ni["to"] == "!000000dd"
    )

    ev5 = dict(ev, sender="!000000ee", observed_at=now + 1000.0)
    daemon._maybe_opportunistic_probe(ev5, config=cfg_ni)
    assert daemon.session.call.call_count == 3

    # Verify docs/transmitters.md exists
    tx_doc = Path(__file__).resolve().parents[1] / "docs/transmitters.md"
    assert tx_doc.is_file()
    store.close()


def test_d2_two_packets_100ms_apart_produce_single_send_and_failure_does_not_unclaim(tmp_path):
    store = Store(tmp_path)
    now = 10000.0
    q_item = store.enqueue_when_heard(SCOPE, TARGET, "wake up ping", now=now)
    assert store.has_queued_target(SCOPE, TARGET) is True
    assert store.has_queued_target(SCOPE, "!000000ff") is False

    daemon = _make_daemon(store)
    send_calls = []

    def slow_send(*args, **kwargs):
        time.sleep(0.15)
        send_calls.append((args, kwargs))
        return {"packet_id": 800 + len(send_calls)}

    daemon.session.call.side_effect = slow_send

    ev1 = {
        "kind": "telemetry",
        "direction": "in",
        "sender": TARGET,
        "observed_at": now + 10.0,
        "transport": "TRANSPORT_LORA",
        "via_mqtt": False,
        "hop_start": 3,
        "hop_limit": 3,
    }
    ev2 = dict(ev1, observed_at=now + 10.1)

    t1 = threading.Thread(target=daemon._maybe_dispatch_when_heard, args=(ev1,))
    t2 = threading.Thread(target=daemon._maybe_dispatch_when_heard, args=(ev2,))
    t1.start()
    time.sleep(0.1)  # 100 ms apart
    t2.start()
    t1.join()
    t2.join()

    # Exactly ONE send produced!
    assert len(send_calls) == 1
    updated = store.queue_items(SCOPE, ident=q_item["ident"], now=now + 11.0)[0]
    assert updated["attempts"] == 1

    # Verify failed send records failure against the attempt and does NOT un-claim
    target_fail = "!000000bb"
    qf = store.enqueue_when_heard(SCOPE, target_fail, "fail test", now=now)
    daemon.session.call.side_effect = RuntimeError("radio write timeout")
    ev_fail = dict(ev1, sender=target_fail, observed_at=now + 20.0)
    daemon._maybe_dispatch_when_heard(ev_fail)
    qf_after = store.queue_items(SCOPE, ident=qf["ident"], now=now + 21.0)[0]
    assert qf_after["attempts"] == 1
    assert qf_after["last_attempt"] == now + 20.0
    assert "radio write timeout" in (qf_after.get("error") or "")
    store.close()


def test_d3_paused_sweep_does_not_block_queue_and_hold_reasons_recorded(tmp_path):
    store = Store(tmp_path)
    now = 20000.0
    q1 = store.enqueue_when_heard(SCOPE, TARGET, "status check", now=now)

    # Initial reason is 'waiting: not heard yet'
    summary0 = store.queue_summary(SCOPE, now=now + 1)
    assert summary0["items"][0]["wait_reason"] == "waiting: not heard yet"
    assert summary0["waiting_reasons"]["waiting: not heard yet"] == 1

    ev = {
        "kind": "position",
        "direction": "in",
        "sender": TARGET,
        "observed_at": now + 5.0,
        "transport": "TRANSPORT_LORA",
        "via_mqtt": False,
        "hop_start": 3,
        "hop_limit": 3,
    }

    # 1. Running sweep holds and records 'waiting: sweep running'
    daemon_running = _make_daemon(store, sweep_state="running")
    daemon_running._maybe_dispatch_when_heard(ev)
    assert daemon_running.session.call.call_count == 0
    s_run = store.queue_summary(SCOPE, now=now + 6)
    assert s_run["items"][0]["wait_reason"] == "waiting: sweep running"
    assert s_run["waiting_reasons"]["waiting: sweep running"] == 1

    # 2. Busy channel holds and records 'waiting: channel busy'
    daemon_busy = _make_daemon(store, sweep_state="idle", ch_util=35.0)
    daemon_busy._maybe_dispatch_when_heard(ev)
    assert daemon_busy.session.call.call_count == 0
    s_busy = store.queue_summary(SCOPE, now=now + 7)
    assert s_busy["items"][0]["wait_reason"] == "waiting: channel busy"
    assert s_busy["waiting_reasons"]["waiting: channel busy"] == 1

    # 3. Paused sweep does NOT block the queue -> sends immediately!
    daemon_paused = _make_daemon(store, sweep_state="paused", ch_util=5.0)
    daemon_paused.session.call.return_value = {"packet_id": 999}
    daemon_paused._maybe_dispatch_when_heard(ev)
    assert daemon_paused.session.call.call_count == 1
    q_after = store.queue_items(SCOPE, ident=q1["ident"], now=now + 8)[0]
    assert q_after["attempts"] == 1 and q_after["last_packet_id"] == 999
    store.close()
