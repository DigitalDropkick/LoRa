"""Focused real boundary checks; unavailable machines skip live sandbox cases."""

import os
import subprocess
import time
import uuid
from pathlib import Path

import pytest

from meshdeck import shell_runner


@pytest.fixture(autouse=True)
def offline_host_probes(monkeypatch):
    from meshdeck import host_status

    monkeypatch.setattr(host_status, "collect", lambda mesh_snapshot=None: host_status.sanitize({}))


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


def test_named_shell_arguments_are_literal(boundary):
    arguments = ["hello world", "$(touch /work/injected)", "; printf bad", "'quoted'", "é"]
    result = shell_runner.run_script(
        {
            "name": "say",
            "language": "sh",
            "args": arguments,
            "source": 'printf "%s\\n" "$@"; test ! -e /work/injected',
        }
    )
    assert result["status"] == "completed" and result["exit_code"] == 0
    assert result["output"] == "\n".join(arguments) + "\n"


def test_named_python_is_readonly_selected_only_and_closes_script_fd(boundary):
    source = """import os, sys
assert sys.flags.isolated == 1
assert os.listdir('/commands') == ['verify.py']
assert not os.path.exists('/home/astro')
assert not os.path.exists('/home/ddropkick')
assert sys.argv[1:] == ['$(false)', 'two words']
try:
    open(__file__, 'a')
except OSError:
    pass
else:
    raise AssertionError('script writable')
for fd in range(3, 64):
    try:
        os.fstat(fd)
    except OSError:
        continue
    raise AssertionError('inherited descriptor')
print('isolated named script')
"""
    result = shell_runner.run_script(
        {
            "name": "verify",
            "language": "python",
            "source": source,
            "args": ["$(false)", "two words"],
        }
    )
    assert result["status"] == "completed" and result["exit_code"] == 0
    assert result["output"] == "isolated named script\n"


def test_invalid_named_scripts_do_not_launch(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("invalid script started a subprocess")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    script = {"name": "hello", "language": "sh", "source": "echo hello", "args": []}
    for change in (
        {"name": "../../secret"},
        {"language": "bash -c"},
        {"source": "x" * 32769},
        {"source": "\x00"},
        {"args": ["x"] * 17},
        {"args": ["é" * 513]},
        {"args": ["\x00"]},
        {"args": "eval me"},
    ):
        assert shell_runner.run_script(script | change)["status"] == "failed"


def test_large_script_transport_is_bounded_and_works(boundary):
    source = "#" + "x" * 32700 + "\nprintf large-script-ok\n"
    result = shell_runner.run_script(
        {
            "name": "large",
            "language": "sh",
            "source": source,
            "args": [],
        }
    )
    assert result["exit_code"] == 0 and result["output"] == "large-script-ok"


def test_stalled_request_reader_cannot_block_timeout(monkeypatch, tmp_path):
    # A harmless stand-in for systemd-run accepts no stdin. A request larger than
    # its pipe capacity must still hit the deadline, before any script executes.
    stub = tmp_path / "stalled-manager"
    stub.write_text("#!/usr/bin/python3\nimport time\ntime.sleep(20)\n")
    stub.chmod(0o700)
    monkeypatch.setattr(shell_runner, "SYSTEMD_RUN", str(stub))
    monkeypatch.setattr(shell_runner, "_available", lambda: (True, "test stub"))
    monkeypatch.setattr(shell_runner, "_kill_worker", lambda unit: None)
    started = time.monotonic()
    result = shell_runner.run_script(
        {
            "name": "large",
            "language": "sh",
            "source": "#" + "x" * 32700,
            "args": [],
        },
        timeout=0.3,
    )
    assert result["status"] == "timeout"
    assert time.monotonic() - started < 2


def test_host_status_is_readonly_whitelisted_and_closes_descriptor(boundary):
    source = """import json, os, stat
path = '/run/host-status.json'
with open(path) as stream:
    data = json.load(stream)
assert data['vitals']['cpu_temp_c'] == 53
assert data['services']['meshdeck'] == 'active'
assert 'credentials' not in data and 'secret' not in data['vitals']
assert stat.S_IMODE(os.stat(path).st_mode) == 0o400
try:
    open(path, 'w')
except OSError:
    pass
else:
    raise AssertionError('telemetry writable')
assert not os.path.exists('/run/systemd/private')
assert not os.path.exists('/home/ddropkick')
assert not os.path.exists('/sys')
for fd in range(3, 64):
    try:
        os.fstat(fd)
    except OSError:
        continue
    raise AssertionError('telemetry descriptor leaked')
print('safe read-only telemetry')
"""
    result = shell_runner.run_script(
        {"name": "telemetry", "language": "python", "source": source, "args": []},
        host_status={
            "credentials": "SYNTHETIC",
            "vitals": {"cpu_temp_c": 53, "secret": "SYNTHETIC"},
            "services": {"meshdeck": "active"},
        },
    )
    assert result["status"] == "completed" and result["exit_code"] == 0, result
    assert result["output"] == "safe read-only telemetry\n"
