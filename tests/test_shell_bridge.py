"""Focused offline acceptance tests; these never open a radio or invoke a shell."""

import base64
import json
import sqlite3
import threading
import time
from unittest.mock import Mock

import pytest

from meshdeck.shell_bridge import DEFAULTS, ShellBridge, chunks, fingerprint, main, save_config

KEY = base64.b64encode(bytes(range(32))).decode()
OTHER = base64.b64encode(bytes(range(1, 33))).decode()


def event(packet=1, text="!sh hostname", **changes):
    data = {
        "text": text,
        "sender": "!1000001c",
        "target": "!10000077",
        "packet_id": packet,
        "pki_encrypted": True,
        "public_key": KEY,
        "rx_time": time.time(),
        "via_mqtt": False,
        "transport_mechanism": 1,
        "firmware_verified": True,
        "reply_policy_safe": True,
        "port": "TEXT_MESSAGE_APP",
    }
    data.update(changes)
    return data


@pytest.fixture
def bridge(tmp_path):
    station_toml = tmp_path / "config/station.toml"
    station_toml.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    station_toml.write_text(
        '[station]\nlocal_node_id = "!10000077"\npinned_node_id = "!1000001c"\n'
    )
    station_toml.chmod(0o600)
    cfg = dict(DEFAULTS, public_key=KEY, enabled=True)
    save_config(tmp_path / "config/shell-bridge.json", cfg)
    runner = Mock()
    runner.probe.return_value = (True, "sandbox verified")
    runner.run.return_value = {
        "output": "test-host\n",
        "status": "completed",
        "exit_code": 0,
        "truncated": False,
    }
    send = Mock()
    result = ShellBridge(send, tmp_path / "config", runner, tmp_path / "state")
    result._host_status = lambda: {"mesh": {"connected": False}}
    # Remove the actual sleep only: assertions still verify production interval settings.
    result._reply = lambda text, e, c: send(text, e["sender"], c["public_key"], e["packet_id"])
    yield result
    result.close()


def deliver(bridge, data):
    assert bridge.consume(data, "!10000077")
    bridge.queue.join()


def next_request(bridge):
    # Age test ledger timestamps without waiting; transport timestamps remain current.
    with sqlite3.connect(bridge.db_path) as db:
        db.execute("UPDATE requests SET created=created-10")


def test_authenticated_execution_and_reply_route(bridge):
    deliver(bridge, event())
    bridge.runner.run.assert_called_once_with(
        "hostname", timeout=15, capture_limit=1024, host_status={"mesh": {"connected": False}}
    )
    text, to, key, reply = bridge.send.call_args.args
    assert "completed; exit=0" in text and "test-host" in text
    assert (to, key, reply) == ("!1000001c", KEY, 1)
    assert not bridge.consume(event(text="ping"), "!10000077")
    assert not bridge.consume(event(text="hello Rook"), "!10000077")


@pytest.mark.parametrize(
    "changes",
    [
        {"sender": "!12345678"},
        {"target": "^all"},
        {"target": "!87654321"},
        {"pki_encrypted": False},
        {"pki_encrypted": None},
        {"pki_encrypted": 1},
        {"public_key": OTHER},
        {"public_key": None},
        {"public_key": "broken"},
        {"via_mqtt": True},
        {"via_mqtt": None},
        {"transport_mechanism": 0},
        {"firmware_verified": False},
        {"reply_policy_safe": False},
        {"reply_policy_safe": None},
        {"packet_id": 0},
        {"packet_id": True},
        {"rx_time": 1},
        {"rx_time": float("nan")},
        {"rx_time": None},
        {"port": "TEXT_MESSAGE_COMPRESSED_APP"},
    ],
)
def test_auth_rejections_are_consumed_without_execution_or_reply(bridge, changes):
    deliver(bridge, event(**changes))
    bridge.runner.run.assert_not_called()
    bridge.send.assert_not_called()


@pytest.mark.parametrize("text", ["!sh", "!shell id", "!sh\x00 id", "!SH id", "!sh " + "x" * 300])
def test_malformed_prefix_never_falls_through(bridge, text):
    deliver(bridge, event(text=text))
    bridge.runner.run.assert_not_called()


def test_dedup_and_rate_limit(bridge):
    deliver(bridge, event())
    deliver(bridge, event())
    deliver(bridge, event(packet=2))
    assert bridge.runner.run.call_count == 1
    assert bridge.send.call_count == 1
    # A rate-limited request remains deduplicated, even after the interval passes.
    next_request(bridge)
    deliver(bridge, event(packet=2))
    assert bridge.runner.run.call_count == 1


def test_more_is_key_scoped_and_duplicate_does_not_advance(bridge):
    bridge.runner.run.return_value["output"] = "é🙂" * 120
    deliver(bridge, event())
    request = next(iter(bridge.cache))[1]
    next_request(bridge)
    deliver(bridge, event(packet=2, text=f"!sh more {request}"))
    assert "2/" in bridge.send.call_args.args[0]
    deliver(bridge, event(packet=2, text=f"!sh more {request}"))
    assert bridge.send.call_count == 2
    next_request(bridge)
    deliver(bridge, event(packet=3, text="!sh more"))
    assert "3/" in bridge.send.call_args.args[0]
    deliver(bridge, event(packet=4, text=f"!sh more {request}", public_key=OTHER))
    assert bridge.send.call_count == 3
    assert bridge.runner.run.call_count == 1
    assert all(len(call.args[0].encode()) <= 180 for call in bridge.send.call_args_list)


def test_cache_expiry_and_unknown_request(bridge):
    bridge.runner.run.return_value["output"] = "a" * 800
    deliver(bridge, event())
    for item in bridge.cache.values():
        item["expires"] = 0
    next_request(bridge)
    deliver(bridge, event(packet=2, text="!sh more deadbeef"))
    assert "No eligible cached output" in bridge.send.call_args.args[0]
    assert bridge.runner.run.call_count == 1


def test_restart_uncertain_never_reexecutes(bridge):
    deliver(bridge, event())
    bridge.close()
    with sqlite3.connect(bridge.db_path) as db:
        db.execute("UPDATE requests SET state='running'")
    restarted = ShellBridge(bridge.send, bridge.path.parent, bridge.runner, bridge.state_dir)
    try:
        deliver(restarted, event())
        assert "outcome uncertain" in bridge.send.call_args.args[0]
        assert bridge.runner.run.call_count == 1
    finally:
        restarted.close()


def test_no_sandbox_or_disabled_means_no_execution(bridge):
    bridge.runner.probe.return_value = (False, "bwrap unavailable")
    deliver(bridge, event())
    bridge.runner.run.assert_not_called()
    assert "Execution disabled" in bridge.send.call_args.args[0]
    cfg = dict(DEFAULTS, public_key=KEY, enabled=False)
    save_config(bridge.path, cfg)
    next_request(bridge)
    deliver(bridge, event(packet=2))
    bridge.runner.run.assert_not_called()


def test_ledger_full_fails_closed_without_eviction(bridge):
    save_config(bridge.path, dict(DEFAULTS, public_key=KEY, enabled=True, max_requests=1))
    deliver(bridge, event())
    next_request(bridge)
    deliver(bridge, event(packet=2))
    assert bridge.runner.run.call_count == 1
    assert "ledger full" in bridge.error


def test_queue_is_bounded_while_execution_does_not_block_callback(bridge):
    gate = threading.Event()
    entered = threading.Event()

    def slow(*args, **kwargs):
        entered.set()
        gate.wait(2)
        return {"output": "", "status": "completed", "exit_code": 0}

    bridge.runner.run.side_effect = slow
    bridge.consume(event(), "!10000077")
    assert entered.wait(1)
    try:
        for i in range(2, 12):
            bridge.consume(event(packet=i), "!10000077")
        assert bridge.queue.qsize() == 4
        assert bridge.audit["queue_full"] == 6
    finally:
        gate.set()
        bridge.queue.join()


def test_utf8_chunks_and_truncation(bridge):
    pages = chunks("🙂é" * 200, "deadbeef")
    assert all(len(page.encode()) <= 180 for page in pages)
    assert "".join(page.split("] ", 1)[1] for page in pages) == "🙂é" * 200
    bridge.runner.run.return_value.update(output="x" * 2000, truncated=True)
    deliver(bridge, event())
    assert "TRUNCATED" in bridge.send.call_args.args[0]
    assert sum(e["bytes"] for e in bridge.cache.values()) < 1400


def test_enrollment_requires_expected_ownership_and_stays_disabled(tmp_path, capsys):
    st_toml = tmp_path / "station.toml"
    st_toml.write_text('[station]\nlocal_node_id = "!10000077"\npinned_node_id = "!1000001c"\n')
    st_toml.chmod(0o600)
    args = [
        "--config-dir",
        str(tmp_path),
        "enroll",
        "--candidate-key",
        KEY,
        "--expected-fingerprint",
        fingerprint(OTHER),
    ]
    with pytest.raises(SystemExit):
        main(args)
    assert not (tmp_path / "shell-bridge.json").exists()
    args[-1] = fingerprint(KEY)
    main(args)
    cfg = json.loads((tmp_path / "shell-bridge.json").read_text())
    assert cfg["public_key"] == KEY and cfg["enabled"] is False
    assert "execution remains disabled" in capsys.readouterr().out


def test_failed_send_never_reexecutes(bridge):
    # Use the production send wrapper, with no waiting needed for the first response.
    bridge._reply = ShellBridge._reply.__get__(bridge)
    bridge.send.side_effect = OSError("disconnected")
    deliver(bridge, event())
    deliver(bridge, event())
    assert bridge.runner.run.call_count == 1
    assert bridge.send.call_count == 1
    assert bridge.audit["send_failed"] == 1


def test_completed_restart_retains_dedup(bridge):
    deliver(bridge, event())
    bridge.close()
    restarted = ShellBridge(bridge.send, bridge.path.parent, bridge.runner, bridge.state_dir)
    try:
        deliver(restarted, event())
        assert bridge.runner.run.call_count == 1
        assert bridge.send.call_count == 1
    finally:
        restarted.close()


def test_pagination_cannot_read_previous_pinned_identity_result(bridge):
    bridge.runner.run.return_value["output"] = "old identity private output\n" * 20
    deliver(bridge, event())
    request_id = next(iter(bridge.cache))[1]
    save_config(bridge.path, dict(DEFAULTS, public_key=OTHER, enabled=True))
    deliver(bridge, event(packet=2, public_key=OTHER, text=f"!sh more {request_id}"))
    text, _, key, _ = bridge.send.call_args.args
    assert "No eligible cached output" in text
    assert key == OTHER
    assert bridge.runner.run.call_count == 1


def test_runner_exception_reports_uncertainty_without_retry(bridge):
    bridge.runner.run.side_effect = RuntimeError("do not log sensitive content")
    deliver(bridge, event())
    assert "outcome uncertain" in bridge.send.call_args.args[0]
    deliver(bridge, event())
    assert bridge.runner.run.call_count == 1


def test_setup_failure_still_exclusively_consumes_prefix(monkeypatch):
    from meshdeck import shell_bridge

    monkeypatch.setattr(
        shell_bridge.ShellBridge, "__init__", Mock(side_effect=OSError("unavailable"))
    )
    disabled = shell_bridge.create_bridge(Mock())
    assert disabled.consume(event(), "!10000077")
    assert disabled.consume(event(text="!SH id"), "!10000077")
    assert not disabled.consume(event(text="ping"), "!10000077")
    assert "disabled" in disabled.status()["error"]


def test_script_dispatch_literal_arguments_dedup_and_pagination(bridge, monkeypatch):
    from meshdeck import shell_scripts

    source = {
        "name": "hello",
        "language": "sh",
        "source": "printf '%s\\n' \"$1\"\n",
        "args": ["a; $(touch /work/unexpected)"],
    }
    loader = Mock(return_value=source)
    monkeypatch.setattr(shell_scripts, "load", loader)
    bridge.runner.run_script.return_value = {
        "output": "script output\n" * 50,
        "status": "completed",
        "exit_code": 0,
        "truncated": False,
    }
    request = event(text='!sh run hello "a; $(touch /work/unexpected)"')
    deliver(bridge, request)
    loader.assert_called_once_with("hello", source["args"])
    bridge.runner.run_script.assert_called_once_with(
        source, timeout=15, capture_limit=1024, host_status={"mesh": {"connected": False}}
    )
    bridge.runner.run.assert_not_called()
    deliver(bridge, request)
    next_request(bridge)
    deliver(bridge, event(packet=2, text="!sh more"))
    assert bridge.runner.run_script.call_count == 1
    assert "2/" in bridge.send.call_args.args[0]


def test_script_auth_gate_and_malformed_run_never_execute(bridge, monkeypatch):
    from meshdeck import shell_scripts

    loader = Mock(side_effect=shell_scripts.ScriptError("Unknown run word"))
    monkeypatch.setattr(shell_scripts, "load", loader)
    deliver(bridge, event(text="!sh run hello", pki_encrypted=False))
    loader.assert_not_called()
    for ident, text in enumerate(["!sh run", '!sh run hello "', "!sh run ../hidden"], 2):
        next_request(bridge)
        deliver(bridge, event(packet=ident, text=text))
        assert "Script refused" in bridge.send.call_args.args[0]
    bridge.runner.run_script.assert_not_called()
    bridge.runner.run.assert_not_called()


def test_script_listing_is_bounded_and_does_not_execute(bridge, monkeypatch):
    from meshdeck import shell_scripts

    monkeypatch.setattr(
        shell_scripts,
        "discover",
        lambda: [{"name": "script" + str(i) + "x" * 20, "language": "python"} for i in range(64)],
    )
    deliver(bridge, event(text="!sh scripts"))
    pages = next(iter(bridge.cache.values()))["chunks"]
    assert "TRUNCATED" in "".join(pages)
    assert all(len(page.encode()) <= 180 for page in pages)
    bridge.runner.run.assert_not_called()
    bridge.runner.run_script.assert_not_called()


@pytest.mark.parametrize("word", ["vitals", "pwr", "net", "mesh", "svcs"])
def test_shorthand_and_run_share_validated_loader(bridge, monkeypatch, word):
    from meshdeck import shell_scripts

    source = {"name": word, "language": "python", "source": "print('test')", "args": []}
    loader = Mock(return_value=source)
    monkeypatch.setattr(shell_scripts, "load", loader)
    bridge.runner.run_script.return_value = {
        "output": "x" * 144 + "\n",
        "status": "completed",
        "exit_code": 0,
    }
    deliver(bridge, event(text="!sh ." + word))
    assert len(next(iter(bridge.cache.values()))["chunks"]) == 1
    next_request(bridge)
    deliver(bridge, event(packet=2, text="!sh run " + word))
    assert loader.call_count == bridge.runner.run_script.call_count == 2
    assert loader.call_args.args == (word, [])
    assert all(len(call.args[0].encode()) <= 180 for call in bridge.send.call_args_list)


def test_audit_stream_is_sanitized(bridge):
    events = []
    bridge.on_event = events.append
    bridge.runner.run.return_value["output"] = "PRIVATE_OUTPUT"
    deliver(bridge, event(text="!sh printf PRIVATE_COMMAND"))
    next_request(bridge)
    deliver(bridge, event(packet=2, text="!sh .../PRIVATE_NAME", public_key=OTHER))
    assert [item["outcome"] for item in events] == ["accepted", "done", "rejected"]
    assert events[0]["category"] == events[1]["category"] == events[2]["category"] == "cmd"
    assert events[1]["exit_code"] == 0 and events[1]["chunk_count"] == 1
    serialized = json.dumps(events)
    assert "PRIVATE_" not in serialized and KEY not in serialized and OTHER not in serialized
    assert all(
        set(item)
        == {
            "kind",
            "timestamp",
            "sender",
            "request_id",
            "category",
            "outcome",
            "exit_code",
            "chunk_count",
        }
        for item in events
    )


def test_audit_bad_sender_and_rate_limit(bridge):
    events = []
    bridge.on_event = events.append
    deliver(bridge, event(sender="!bad PRIVATE_ID"))
    assert events[-1]["sender"] is None and events[-1]["outcome"] == "rejected"
    deliver(bridge, event(packet=2, text="!sh help"))
    deliver(bridge, event(packet=3, text="!sh help"))
    assert events[-1]["outcome"] == "rate_limited"
    assert bridge.audit["rate_limited"] == 1


def test_status_readonly_snapshot_is_bounded_and_probe_cached(bridge, monkeypatch):
    from meshdeck import shell_scripts

    monkeypatch.setattr(
        shell_scripts, "discover", lambda: [{"name": "vitals", "language": "python"}]
    )
    deliver(bridge, event())
    first = bridge.status()
    second = bridge.status()
    assert first["execution_enabled"] is True and second["sandbox_ok"] is True
    assert first["pinned_node"] == "!1000001c"
    assert first["fingerprint_prefix"] == fingerprint(KEY)[:12]
    assert first["ledger_count"] == 1 and first["scripts"][0]["name"] == "vitals"
    assert bridge.runner.probe.call_count == 1
    assert KEY not in json.dumps(first) and fingerprint(KEY) not in json.dumps(first)


def test_local_preview_uses_same_queue_without_rf_or_enrollment(bridge, monkeypatch):
    from meshdeck import shell_scripts
    from meshdeck.shell_bridge import format_result

    save_config(bridge.path, dict(DEFAULTS))
    source = {"name": "vitals", "language": "python", "source": "print('safe')", "args": []}
    monkeypatch.setattr(shell_scripts, "load", lambda name, args: source)
    result = {"output": "UP:1h\n", "exit_code": 0, "status": "completed", "truncated": False}
    bridge.runner.run_script.return_value = result
    events = []
    bridge.on_event = events.append
    preview = bridge.test_script("vitals")
    assert preview["output"] == "UP:1h\n" and preview["exit_code"] == 0
    assert preview["byte_length"] == len(preview["output"].encode())
    assert preview["response"] == format_result(result)
    assert preview["chunks"] == chunks(preview["response"], "localtst")
    bridge.send.assert_not_called()
    assert [item["outcome"] for item in events] == ["accepted", "done"]
    assert all(item["category"] == "script:vitals" for item in events)
    assert "UP:1h" not in json.dumps(events)
    assert bridge.status()["ledger_count"] == 0


def test_local_and_rf_commands_never_execute_concurrently(bridge, monkeypatch):
    from meshdeck import shell_scripts

    gate, entered = threading.Event(), threading.Event()
    order = []

    def slow(*args, **kwargs):
        order.append("rf_started")
        entered.set()
        assert gate.wait(2)
        order.append("rf_finished")
        return {"output": "", "exit_code": 0, "status": "completed"}

    bridge.runner.run.side_effect = slow
    bridge.runner.run_script.side_effect = lambda *a, **kw: (
        order.append("local") or {"output": "", "exit_code": 0, "status": "completed"}
    )
    monkeypatch.setattr(shell_scripts, "load", lambda name, args: {"name": name})
    bridge.consume(event(), "!10000077")
    assert entered.wait(1)
    previews = []
    test = threading.Thread(target=lambda: previews.append(bridge.test_script("vitals")))
    test.start()
    time.sleep(0.05)
    assert order == ["rf_started"]
    gate.set()
    test.join(2)
    assert not test.is_alive() and previews
    assert order == ["rf_started", "rf_finished", "local"]


def test_local_test_rejects_invalid_name_and_missing_sandbox(bridge, monkeypatch):
    from meshdeck import shell_scripts

    with pytest.raises(ValueError, match="name"):
        bridge.test_script("../secret")
    monkeypatch.setattr(shell_scripts, "load", lambda name, args: {"name": name})
    bridge.runner.probe.return_value = (False, "sandbox unavailable")
    with pytest.raises(ValueError, match="refused"):
        bridge.test_script("vitals")
    bridge.runner.run_script.assert_not_called()
    bridge.send.assert_not_called()


def test_timed_out_queued_local_test_never_runs_later(bridge, monkeypatch):
    from meshdeck import shell_bridge, shell_scripts

    gate, entered = threading.Event(), threading.Event()

    def slow(*args, **kwargs):
        entered.set()
        gate.wait(2)
        return {"output": "", "exit_code": 0, "status": "completed"}

    bridge.runner.run.side_effect = slow
    loader = Mock(return_value={"name": "vitals"})
    monkeypatch.setattr(shell_scripts, "load", loader)
    monkeypatch.setattr(shell_bridge, "LOCAL_TEST_WAIT", 0.03)
    bridge.consume(event(), "!10000077")
    assert entered.wait(1)
    try:
        with pytest.raises(ValueError, match="cancelled before"):
            bridge.test_script("vitals")
    finally:
        gate.set()
        bridge.queue.join()
    loader.assert_not_called()
    bridge.runner.run_script.assert_not_called()


def test_disabled_fallback_keeps_sanitized_audit(monkeypatch):
    from meshdeck import shell_bridge

    monkeypatch.setattr(ShellBridge, "__init__", Mock(side_effect=ValueError("private config")))
    events = []
    fallback = shell_bridge.create_bridge(Mock(), on_event=events.append)
    assert fallback.consume(event(text="!sh cat private-file"), "!10000077")
    assert events[0]["outcome"] == "rejected"
    assert "private" not in json.dumps(events)
    assert fallback.status()["audit"]["rejected"] == 1


def test_unconfigured_pinned_node_stays_disabled_without_raising(tmp_path):
    send = Mock()
    bridge = ShellBridge(send, tmp_path / "empty_cfg", Mock(), tmp_path / "state")
    try:
        st = bridge.status()
        assert st["enabled"] is False
        assert st["execution_enabled"] is False
        assert st["pinned_node"] is None
        assert "pinned node not configured" in st["error"]
    finally:
        bridge.close()
