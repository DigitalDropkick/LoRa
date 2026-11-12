"""Fail-closed, resource-bounded Linux command worker.

Only this module starts shell processes. Every command gets a transient user
systemd service (aggregate memory/task/runtime bounds) and a bubblewrap sandbox.
There is deliberately no subprocess-only fallback. Neither worker nor sandbox
opens the radio. Commands reach the worker over stdin, never argv or the journal.
"""

from __future__ import annotations

import ctypes
import fcntl
import importlib.util
import json
import math
import os
import pwd
import re
import resource
import selectors
import shlex
import signal
import stat
import subprocess
import sys
import time
import uuid
from pathlib import Path

MEMORY_MAX = 128 * 1024 * 1024
TASKS_MAX = 32
SCRIPT_MAX = 32 * 1024
REQUEST_MAX = 256 * 1024
SCRIPT_NAME = re.compile(r"[a-z][a-z0-9_-]{0,31}\Z")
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


def sandbox_argv(
    command: str | None, *, script: dict | None = None, script_fd=None, status_fd=None
) -> list[str]:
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
    ]
    if status_fd is not None:
        argv += ["--perms", "0400", "--ro-bind-data", str(status_fd), "/run/host-status.json"]
    if script is not None:
        suffix = "sh" if script["language"] == "sh" else "py"
        script_path = f"/commands/{script['name']}.{suffix}"
        argv += [
            "--dir",
            "/commands",
            "--perms",
            "0400",
            "--ro-bind-data",
            str(script_fd),
            script_path,
        ]
        interpreter = ["/bin/sh"] if suffix == "sh" else ["/usr/bin/python3", "-I"]
        execute = [*interpreter, script_path, *script["args"]]
    else:
        execute = ["/bin/sh", "-c", command]
    argv += [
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
    return argv + ["--", *execute]


def _validated_script(script: dict) -> dict:
    """Copy the bounded job description; never accept host paths or caller-selected interpreters."""
    if not isinstance(script, dict):
        raise ValueError("invalid script")
    name, language, source, args = (script.get(k) for k in ("name", "language", "source", "args"))
    if not isinstance(name, str) or not SCRIPT_NAME.fullmatch(name):
        raise ValueError("invalid script name")
    if language not in ("sh", "python"):
        raise ValueError("unsupported script language")
    if (
        not isinstance(source, str)
        or not source
        or "\x00" in source
        or len(source.encode("utf-8")) > SCRIPT_MAX
    ):
        raise ValueError("invalid script source")
    if (
        not isinstance(args, list)
        or len(args) > 16
        or any(not isinstance(arg, str) or "\x00" in arg for arg in args)
        or sum(len(arg.encode("utf-8")) for arg in args) > 1024
    ):
        raise ValueError("invalid script arguments")
    return {"name": name, "language": language, "source": source, "args": list(args)}


def _sealed_memfd(name: str, data: bytes) -> int:
    fd = os.memfd_create(name, os.MFD_CLOEXEC | os.MFD_ALLOW_SEALING)
    try:
        while data:
            data = data[os.write(fd, data) :]
        os.lseek(fd, 0, os.SEEK_SET)
        fcntl.fcntl(
            fd,
            fcntl.F_ADD_SEALS,
            fcntl.F_SEAL_WRITE | fcntl.F_SEAL_GROW | fcntl.F_SEAL_SHRINK | fcntl.F_SEAL_SEAL,
        )
        os.set_inheritable(fd, True)
        return fd
    except BaseException:
        os.close(fd)
        raise


def _script_memfd(script: dict) -> int:
    return _sealed_memfd("meshdeck-script", script["source"].encode("utf-8"))


def _status_module():
    # The transient worker executes this file with python -I, outside package import
    # paths. Load only the sibling trusted module, never caller-selected code or paths.
    if __package__:
        from meshdeck import host_status

        return host_status
    name = "meshdeck_host_status"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            name, Path(__file__).with_name("host_status.py")
        )
        if spec is None or spec.loader is None:
            raise RuntimeError("host telemetry validator unavailable")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        sys.modules[name] = module
    return sys.modules[name]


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
    line = sys.stdin.buffer.readline(REQUEST_MAX + 1)
    if len(line) > REQUEST_MAX or not line.endswith(b"\n"):
        raise ValueError("invalid worker request")
    request = json.loads(line)
    command = request.get("command")
    script = _validated_script(request["script"]) if "script" in request else None
    timeout = request["timeout"]
    status_data = _status_module().encode(request.get("host_status"))
    if script is None and (
        not isinstance(command, str)
        or not command
        or len(command.encode()) > 2048
        or "\x00" in command
    ):
        raise ValueError("invalid command")
    if type(timeout) not in (int, float) or not 0 < timeout <= 60:
        raise ValueError("invalid worker timeout")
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
    script_fd = _script_memfd(script) if script is not None else None
    status_fd = _sealed_memfd("meshdeck-host-status", status_data)
    try:
        os.execve(
            str(BWRAP),
            sandbox_argv(command, script=script, script_fd=script_fd, status_fd=status_fd),
            SAFE_ENV,
        )
    finally:
        os.close(status_fd)
        if script_fd is not None:
            os.close(script_fd)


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


def run(command: str, timeout: float = 15, capture_limit: int = 1024, *, host_status=None) -> dict:
    """Run one literal shell command; returned output is at most capture_limit bytes."""
    if (
        not isinstance(command, str)
        or not command
        or "\x00" in command
        or len(command.encode()) > 2048
    ):
        return _failed("invalid command")
    return _run_request({"command": command}, timeout, capture_limit, host_status)


def run_script(
    script: dict, timeout: float = 15, capture_limit: int = 1024, *, host_status=None
) -> dict:
    """Execute one locally loaded script with literal arguments inside the existing boundary."""
    try:
        script = _validated_script(script)
    except (ValueError, UnicodeError):
        return _failed("invalid script")
    return _run_request({"script": script}, timeout, capture_limit, host_status)


def _failed(message):
    return {"output": message, "exit_code": None, "status": "failed", "truncated": False}


def _run_request(request: dict, timeout: float, capture_limit: int, host_status=None) -> dict:
    result = {"output": "", "exit_code": None, "status": "unavailable", "truncated": False}
    available, reason = _available()
    if not available:
        return {**result, "output": reason}
    if (
        type(timeout) not in (int, float)
        or not 0 < timeout <= 60
        or type(capture_limit) is not int
        or not 0 < capture_limit <= 1024
    ):
        return {**result, "output": "invalid worker limits", "status": "failed"}
    status_module = _status_module()
    snapshot = status_module.collect() if host_status is None else host_status
    safe_status = json.loads(status_module.encode(snapshot))
    encoded = (
        json.dumps(
            {**request, "timeout": timeout, "host_status": safe_status}, ensure_ascii=False
        ).encode()
        + b"\n"
    )
    if len(encoded) > REQUEST_MAX:
        return _failed("worker request too large")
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
        # Script payloads can exceed a pipe buffer; a stalled worker must not block the timeout.
        os.set_blocking(process.stdin.fileno(), False)
        written = 0
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdin, selectors.EVENT_WRITE)
            selector.register(process.stdout, selectors.EVENT_READ)
            while selector.get_map():
                if time.monotonic() - started >= timeout:
                    timed_out = True
                    _kill_worker(unit)
                    if process.poll() is None:
                        os.killpg(process.pid, signal.SIGKILL)
                    break
                for key, _ in selector.select(min(0.1, timeout)):
                    if key.fileobj is process.stdin:
                        written += os.write(key.fd, encoded[written : written + 4096])
                        if written == len(encoded):
                            selector.unregister(key.fileobj)
                            process.stdin.close()
                        continue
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
        process.stdin.close()


def probe() -> tuple[bool, str]:
    """Exercise the real boundary; a successful binary lookup alone is insufficient."""
    available, reason = _available()
    if not available:
        return available, reason
    home_q = shlex.quote(pwd.getpwuid(os.getuid()).pw_dir)  # noqa: E501
    result = run(
        "test ! -e /run/user && test ! -e /dev/ttyACM0 && "
        f"test ! -e {home_q} && test ! -e /etc/shadow && "
        f"test ! -e /proc/1/root{home_q} && "
        'test "$(hostname)" = meshdeck-worker && '
        "grep -q '^NoNewPrivs:[[:space:]]*1$' /proc/self/status && printf sandbox-ready",
        timeout=5,
        host_status={},  # Boundary health probes must not perform WAN or service probes.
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
