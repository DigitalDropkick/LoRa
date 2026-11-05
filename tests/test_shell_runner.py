"""Focused real boundary checks; unavailable machines skip live sandbox cases."""

import os
import subprocess
import uuid
from pathlib import Path

import pytest

from meshdeck import shell_runner


@pytest.fixture(scope="module")
def boundary():
    ready, reason = shell_runner.probe()
    if not ready:
        pytest.skip(reason)


def test_missing_bubblewrap_fails_closed(monkeypatch, tmp_path):
    monkeypatch.setattr(shell_runner, "BWRAP", tmp_path / "missing")
    result = shell_runner.run("touch /tmp/must-not-execute")
    assert result["status"] == "unavailable"
    assert result["exit_code"] is None


def test_allowlist_mount_policy():
    args = shell_runner.sandbox_argv("true")
    assert "--unshare-pid" in args
    assert "--unshare-net" in args
    assert "--disable-userns" in args
    sources = [args[i + 1] for i, word in enumerate(args) if word == "--ro-bind"]
    assert sources == [
        "/usr/bin",
        "/usr/lib",
        *(["/usr/lib64"] if Path("/usr/lib64").is_dir() else []),
    ]
    assert "--bind" not in args
    assert "--dev-bind" not in args


def test_literal_output_exit_code_and_clean_environment(boundary, monkeypatch):
    monkeypatch.setenv("MESHDECK_TEST_SECRET", "synthetic-hidden-value")
    result = shell_runner.run(
        'printf "out:%s:%s\\n" "$PWD" "${MESHDECK_TEST_SECRET-unset}"; printf "err\\n" >&2; exit 7'
    )
    assert result == {
        "output": "out:/work:unset\nerr\n",
        "exit_code": 7,
        "status": "completed",
        "truncated": False,
    }


def test_host_files_processes_devices_and_sockets_hidden(boundary, tmp_path):
    sentinel = tmp_path / "sentinel"
    sentinel.write_text("synthetic secret")
    result = shell_runner.run(
        f"test ! -e '{sentinel}' && test ! -e /proc/{os.getpid()} && "
        "test ! -e /dev/ttyACM0 && test ! -e /run/systemd/private && "
        "test ! -e /run/user && test ! -e /etc/shadow && "
        "test ! -e /home/ddropkick/.ssh && test ! -e /home/astro && "
        "test ! -e /usr/local && printf isolated"
    )
    assert result["exit_code"] == 0
    assert result["output"] == "isolated"


def test_output_flood_bounded_during_execution(boundary):
    result = shell_runner.run("yes abc", timeout=0.6)
    assert result["status"] == "timeout"
    assert result["truncated"] is True
    assert len(result["output"].encode()) <= 1024


def test_timeout_kills_setsid_and_double_fork_descendants(boundary):
    marker = "meshdeck-sandbox-test-" + uuid.uuid4().hex
    # Child escapes the shell process group, then double-forks. cgroup and PID
    # namespace lifetime must still remove it; killpg alone would not suffice.
    command = (
        "python3 -c 'import os,time; os.setsid(); "
        "pid=os.fork(); "
        "os._exit(0) if pid else None; pid=os.fork(); "
        'os._exit(0) if pid else None; print("escaped-ready", flush=True); '
        "time.sleep(30)' " + marker + " & wait; sleep 30"
    )
    result = shell_runner.run(command, timeout=1)
    assert result["status"] == "timeout"
    assert "escaped-ready" in result["output"]
    remaining = subprocess.run(["pgrep", "-f", marker], capture_output=True, check=False)
    assert remaining.returncode == 1, "escaped command descendants survived timeout"


def test_shell_state_is_fresh_and_host_systemd_unavailable(boundary):
    first = shell_runner.run("touch /work/previous; cd /tmp; printf changed")
    second = shell_runner.run("test ! -e /work/previous && pwd; systemctl is-active tailscaled")
    assert first["exit_code"] == 0
    assert second["output"].startswith("/work\n")
    assert second["exit_code"] != 0
