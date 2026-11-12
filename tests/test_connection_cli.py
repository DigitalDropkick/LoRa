import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from meshdeck.connection import Session, WorkerClient
from meshdeck.model import ConnectionSpec, MeshError
from meshdeck.storage import Store


def hung_worker(spec, pipe):
    pipe.send({"id": 0, "result": {"ready": True}})
    pipe.recv()
    time.sleep(4)
    Path(spec.target).write_text("late write")


def crashed_worker(spec, pipe):
    pipe.send({"id": 0, "result": {"ready": True}})
    pipe.recv()
    os._exit(1)


def test_hung_command_is_killed_before_late_write(tmp_path):
    marker = tmp_path / "must-not-exist"
    client = WorkerClient(
        ConnectionSpec("demo", str(marker), timeout=1), lambda event: None, target=hung_worker
    )
    assert client.ready()["ready"]
    started = time.monotonic()
    with pytest.raises(MeshError, match="timed out"):
        client.call("write")
    assert time.monotonic() - started < 3
    assert client.closed and not client.process.is_alive()
    assert not marker.exists()


def test_worker_crash_is_not_success():
    client = WorkerClient(
        ConnectionSpec("demo", timeout=1), lambda event: None, target=crashed_worker
    )
    client.ready()
    try:
        with pytest.raises(MeshError, match="stopped"):
            client.call("send")
    finally:
        client.close()


def test_real_worker_demo_lifecycle_and_requests(tmp_path):
    store = Store(tmp_path)
    with Session(ConnectionSpec("demo"), store) as session:
        assert session.snapshot["demo"] is True
        result = session.call("send", text="hello", to="!12340002", channel=1)
        assert store.message_status(session.scope, result["packet_id"]) == "simulated"
        request = session.call("traceroute", to="!12340002", channel=1)
        response = session.await_response(request, 3)
        assert response["kind"] == "traceroute" and response["simulated"]
    assert not session.client.process.is_alive()
    store.close()


def cli(tmp_path, *args):
    return subprocess.run(
        [sys.executable, "-m", "meshdeck", "--data-dir", str(tmp_path), "--json", *args],
        capture_output=True,
        text=True,
        timeout=10,
    )


def test_cli_json_and_send_history(tmp_path):
    result = cli(tmp_path, "--demo", "info")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["demo"] is True
    sent = cli(tmp_path, "--demo", "send", "synthetic message", "--wait", "0")
    assert sent.returncode == 0, sent.stderr
    assert json.loads(sent.stdout)["status"] == "simulated"
    assert "synthetic message" not in sent.stdout
    history = cli(tmp_path, "history", "--scope", "demo:frankenstein")
    first_rows = [r for r in json.loads(history.stdout) if r["direction"] == "out"]
    assert [r["text"] for r in first_rows] == ["synthetic message"]
    # New processes must not reuse demo packet IDs and silently discard the next message.
    # DemoRadio._send_text schedules a 0.15s inbound simulated reply,
    # so assert on the two outbound sent messages by text and direction rather than total row count.
    cli(tmp_path, "--demo", "send", "second", "--wait", "0")
    history = cli(tmp_path, "history", "--scope", "demo:frankenstein")
    all_rows = json.loads(history.stdout)
    out_rows = [r for r in all_rows if r["direction"] == "out"]
    in_rows = [r for r in all_rows if r["direction"] == "in"]
    assert [r["text"] for r in out_rows] == ["synthetic message", "second"]
    assert all(r["text"] == "Demo reply: message received." for r in in_rows)


def test_cli_changes_require_deliberate_apply_and_invalid_input_is_nonzero(tmp_path):
    result = cli(tmp_path, "--demo", "config", "set", "lora.hop_limit", "4")
    assert result.returncode == 0
    assert "preview only" in result.stdout
    result = cli(tmp_path, "--demo", "reboot")
    assert result.returncode == 2 and "--yes" in result.stderr
    result = cli(tmp_path, "--demo", "send", "x" * 234)
    assert result.returncode == 2 and "233" in result.stderr
    result = cli(tmp_path, "--demo", "config", "set", "security.private_key", "SENSITIVE_FIXTURE")
    assert result.returncode == 2
    assert "SENSITIVE_FIXTURE" not in result.stdout + result.stderr


def test_cli_missing_device_fails_with_bounded_clean_error(tmp_path):
    result = cli(tmp_path, "--serial", "/dev/meshdeck-nonexistent-test-port", "info")
    assert result.returncode == 2
    assert "Could not connect" in result.stderr
    assert "Traceback" not in result.stderr


@pytest.mark.parametrize("seconds", ["-1", "86401", "nan", "inf"])
def test_cli_rejects_invalid_listen_duration(tmp_path, seconds):
    result = cli(tmp_path, "--demo", "listen", "--seconds", seconds)
    assert result.returncode == 2
    assert "--seconds must be" in result.stderr


def test_script_management_never_connects_radio(tmp_path, monkeypatch, capsys):
    from meshdeck import cli as cli_module

    def forbidden(*args, **kwargs):
        raise AssertionError("Local script management attempted a radio connection")

    monkeypatch.setattr(cli_module, "connection_spec", forbidden)
    library = tmp_path / "scripts"
    for tail in (["new", "hello"], ["list"], ["check", "hello"]):
        args = cli_module.parser().parse_args(["scripts", "--directory", str(library), *tail])
        assert cli_module.execute(args, None) == 0
    assert (library / "hello.sh").is_file()
    assert "hello" in capsys.readouterr().out
