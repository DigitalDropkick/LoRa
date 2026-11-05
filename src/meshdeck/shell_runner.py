"""Fail-closed, resource-bounded Linux command worker.

Only this module starts shell processes. Every command gets a transient user
systemd service (aggregate memory/task/runtime bounds) and a bubblewrap sandbox.
There is deliberately no subprocess-only fallback. Neither worker nor sandbox
opens the radio. Commands reach the worker over stdin, never argv or the journal.
"""

from __future__ import annotations

import ctypes
import json
import math
import os
import resource
import selectors
import signal
import stat
import subprocess
import sys
import time
import uuid
from pathlib import Path

MEMORY_MAX = 128 * 1024 * 1024
TASKS_MAX = 32
BWRAP = Path("/usr/bin/bwrap")
SYSTEMD_RUN = "/usr/bin/systemd-run"
SYSTEMCTL = "/usr/bin/systemctl"
SAFE_ENV = {"PATH": "/usr/bin:/bin", "HOME": "/home/worker", "LANG": "C.UTF-8"}


def _manager_env() -> dict[str, str]:
    runtime = f"/run/user/{os.getuid()}"
    return {
        **SAFE_ENV,
        "XDG_RUNTIME_DIR": runtime,
        "DBUS_SESSION_BUS_ADDRESS": f"unix:path={runtime}/bus",
    }


def _available() -> tuple[bool, str]:
    if os.geteuid() == 0:
        return False, "worker refuses root execution"
    try:
        mode = BWRAP.stat()
    except OSError:
        return (
            False,
            "bubblewrap missing: operator must install the distribution bubblewrap package",
        )
    if mode.st_uid != 0 or mode.st_mode & (stat.S_ISUID | stat.S_ISGID | 0o022):
        return False, "bubblewrap must be root-owned, non-setuid, and not group/world writable"
    if not Path(SYSTEMD_RUN).is_file():
        return False, "systemd user worker support missing"
    return True, "available"


def sandbox_argv(command: str) -> list[str]:
    """Explicit allowlist mounts; host homes, configs, devices and sockets stay hidden."""
    argv = [
        str(BWRAP),
        "--unshare-user",
        "--unshare-pid",
        "--unshare-net",
        "--unshare-ipc",
        "--unshare-uts",
        "--unshare-cgroup",
        "--disable-userns",
        "--die-with-parent",
        "--new-session",
        "--cap-drop",
        "ALL",
        "--clearenv",
        "--hostname",
        "meshdeck-worker",
        "--ro-bind",
        "/usr/bin",
        "/usr/bin",
        "--ro-bind",
        "/usr/lib",
        "/usr/lib",
        "--symlink",
        "usr/bin",
        "/bin",
        "--symlink",
        "usr/lib",
        "/lib",
    ]
    if Path("/usr/lib64").is_dir():
        argv += ["--ro-bind", "/usr/lib64", "/usr/lib64", "--symlink", "usr/lib64", "/lib64"]
    argv += [
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "--size",
        "1048576",
        "--tmpfs",
        "/dev/shm",
        "--size",
        "4194304",
        "--tmpfs",
        "/tmp",
        "--size",
        "4194304",
        "--tmpfs",
        "/work",
        "--size",
        "1048576",
        "--tmpfs",
        "/home",
        "--dir",
        "/home/worker",
        "--dir",
        "/etc",
        "--dir",
        "/run",
        "--remount-ro",
        "/proc",
        "--remount-ro",
        "/dev",
        "--remount-ro",
        "/",
        "--chdir",
        "/work",
    ]
    for key, value in SAFE_ENV.items():
        argv += ["--setenv", key, value]
    return argv + ["--", "/bin/sh", "-c", command]


def _verify_cgroup() -> None:
    """Do not trust accepted systemd options when controllers are not delegated."""
    record = next(
        (
            line[3:]
            for line in Path("/proc/self/cgroup").read_text().splitlines()
            if line.startswith("0::")
        ),
        None,
    )
    if not record:
        raise RuntimeError("cgroup v2 required")
    group = Path("/sys/fs/cgroup") / record.lstrip("/")
    for name, maximum in (
        ("memory.max", MEMORY_MAX),
        ("pids.max", TASKS_MAX),
        ("memory.swap.max", 0),
    ):
        value = (group / name).read_text().strip()
        if value == "max" or int(value) > maximum:
            raise RuntimeError(f"worker bound is not enforced: {name}")


def _worker() -> None:
    """Single-threaded child: safe place to apply prctl/rlimits before exec."""
    request = json.loads(sys.stdin.buffer.readline(4097))
    command = request["command"]
    timeout = request["timeout"]
    if not isinstance(command, str) or len(command.encode()) > 2048 or "\x00" in command:
        raise ValueError("invalid command")
    _verify_cgroup()
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(38, 1, 0, 0, 0) != 0:  # PR_SET_NO_NEW_PRIVS
        raise OSError(ctypes.get_errno(), "no_new_privs failed")
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_FSIZE, (1024 * 1024, 1024 * 1024))
    resource.setrlimit(resource.RLIMIT_NOFILE, (64, 64))
    resource.setrlimit(resource.RLIMIT_AS, (MEMORY_MAX, MEMORY_MAX))
    cpu = max(1, math.ceil(timeout))
    resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu))
    # stdin cannot become a password prompt or an interactive input channel.
    null = os.open(os.devnull, os.O_RDONLY)
    os.dup2(null, 0)
    if null > 2:
        os.close(null)
    os.execve(str(BWRAP), sandbox_argv(command), SAFE_ENV)


def _kill_worker(unit: str) -> None:
    # Unlike killpg, this also covers setsid/double-forked descendants.
    for action in (
        ["kill", "--kill-whom=all", "--signal=KILL", unit],
        ["stop", unit],
    ):
        try:
            subprocess.run(
                [SYSTEMCTL, "--user", *action],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env=_manager_env(),
                close_fds=True,
                timeout=3,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            pass  # RuntimeMaxSec + KillMode=control-group remain independently enforced.


def run(command: str, timeout: float = 15, capture_limit: int = 1024) -> dict:
    """Run one literal shell command; returned output is at most capture_limit bytes."""
    result = {"output": "", "exit_code": None, "status": "unavailable", "truncated": False}
    available, reason = _available()
    if not available:
        return {**result, "output": reason}
    if (
        not isinstance(command, str)
        or not command
        or "\x00" in command
        or len(command.encode()) > 2048
    ):
        return {**result, "output": "invalid command", "status": "failed"}
    if not 0 < timeout <= 60 or not 0 < capture_limit <= 1024:
        return {**result, "output": "invalid worker limits", "status": "failed"}
    unit = f"meshdeck-shell-{uuid.uuid4().hex}.service"
    argv = [SYSTEMD_RUN, "--user", "--quiet", "--wait", "--pipe", "--collect", f"--unit={unit}"]
    for prop in (
        f"MemoryMax={MEMORY_MAX}",
        "MemorySwapMax=0",
        f"TasksMax={TASKS_MAX}",
        f"RuntimeMaxSec={timeout + 2}",
        "TimeoutStopSec=1",
        "KillMode=control-group",
        "KillSignal=SIGKILL",
        "SendSIGKILL=yes",
        "NoNewPrivileges=yes",
        "UMask=0077",
    ):
        argv += ["--property", prop]
    argv += [
        "/usr/bin/env",
        "-i",
        *(f"{key}={value}" for key, value in SAFE_ENV.items()),
        "/usr/bin/python3",
        "-I",
        str(Path(__file__).resolve()),
        "--worker",
    ]
    started = time.monotonic()
    captured = bytearray()
    try:
        process = subprocess.Popen(
            argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            env=_manager_env(),
            start_new_session=True,
            close_fds=True,
        )
    except OSError:
        return {**result, "output": "cannot start isolated worker"}
    timed_out = False
    try:
        process.stdin.write(
            json.dumps({"command": command, "timeout": timeout}, ensure_ascii=False).encode()
            + b"\n"
        )
        process.stdin.close()
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            while selector.get_map():
                if time.monotonic() - started >= timeout:
                    timed_out = True
                    _kill_worker(unit)
                    if process.poll() is None:
                        os.killpg(process.pid, signal.SIGKILL)
                    break
                for key, _ in selector.select(min(0.1, timeout)):
                    data = os.read(key.fd, 4096)
                    if not data:
                        selector.unregister(key.fileobj)
                        continue
                    remaining = capture_limit - len(captured)
                    captured.extend(data[:remaining])
                    result["truncated"] |= len(data) > remaining
        try:
            returncode = process.wait(timeout=max(0.1, timeout - (time.monotonic() - started)))
        except subprocess.TimeoutExpired:
            timed_out = True
            _kill_worker(unit)
            process.kill()
            returncode = process.wait(timeout=3)
        result.update(
            output=captured.decode("utf-8", errors="replace")
            .encode("utf-8")[:capture_limit]
            .decode("utf-8", errors="ignore"),
            exit_code=returncode,
            status="timeout" if timed_out else "completed",
        )
        return result
    except (BrokenPipeError, OSError):
        return {
            **result,
            "output": "worker transport failed; outcome uncertain",
            "status": "failed",
        }
    finally:
        _kill_worker(unit)
        if process.poll() is None:
            process.kill()
            process.wait(timeout=3)
        process.stdout.close()


def probe() -> tuple[bool, str]:
    """Exercise the real boundary; a successful binary lookup alone is insufficient."""
    available, reason = _available()
    if not available:
        return available, reason
    result = run(
        "test ! -e /run/user && test ! -e /dev/ttyACM0 && "
        "test ! -e /home/ddropkick && test ! -e /etc/shadow && "
        "test ! -e /proc/1/root/home/ddropkick && "
        'test "$(hostname)" = meshdeck-worker && '
        "grep -q '^NoNewPrivs:[[:space:]]*1$' /proc/self/status && printf sandbox-ready",
        timeout=5,
    )
    if (
        result["status"] == "completed"
        and result["exit_code"] == 0
        and result["output"] == "sandbox-ready"
    ):
        return True, "bubblewrap namespaces and bounded systemd user worker verified"
    return False, "sandbox probe failed: " + (result["output"][:400] or result["status"])


if __name__ == "__main__":
    if sys.argv[1:] == ["--worker"]:
        try:
            _worker()
        except Exception as exc:
            print(f"sandbox setup failed: {type(exc).__name__}", file=sys.stderr)
            sys.exit(125)
    else:
        ready, explanation = probe()
        print(explanation)
        sys.exit(0 if ready else 1)
