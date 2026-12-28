"""Read the NAS export tree through the router (the only SMB talker).

The 705 has no SMB client. The router exports each sealed job to the NAS and
serves listings and file bytes from it, so the 705 asks the router over ssh.
"""
import base64
import json
import os
import re
import subprocess
from pathlib import Path

SAFE = re.compile(r"[A-Za-z0-9._/-]*")


class NasUnreachable(RuntimeError):
    """The router could not list or read the NAS export."""


def _ssh(host, command, timeout=120, input=None):
    return subprocess.run(
        [
            "ssh", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
            "-o", "ConnectTimeout=12", host, command,
        ],
        capture_output=True, text=True, timeout=timeout, input=input,
    )


def list_entries(host, prefix="", runner=_ssh):
    """Every exported file under prefix, as paths relative to the share root."""
    if not SAFE.fullmatch(prefix) or ".." in prefix:
        raise ValueError("Invalid NAS prefix")
    result = runner(host, "/usr/libexec/ddk-nas-export list '" + prefix + "'")
    if result.returncode != 0:
        raise NasUnreachable((result.stderr or result.stdout).strip()[:200] or "router unreachable")
    try:
        entries = json.loads(result.stdout)
    except ValueError:
        raise NasUnreachable("router returned no NAS listing") from None
    if not isinstance(entries, list):
        raise NasUnreachable("router returned no NAS listing")
    return [entry for entry in entries if isinstance(entry, str)]


def fetch(host, relpath, destination, runner=_ssh):
    """Copy one exported file to destination, byte for byte."""
    if not SAFE.fullmatch(relpath) or ".." in relpath or not relpath:
        raise ValueError("Invalid NAS path")
    result = runner(host, "/usr/libexec/ddk-nas-export get-b64 '" + relpath + "'", timeout=1800)
    if result.returncode != 0 or not result.stdout.strip():
        raise NasUnreachable((result.stderr or result.stdout).strip()[:200] or "NAS file unavailable")
    try:
        data = base64.b64decode(result.stdout, validate=True)
    except ValueError:
        raise NasUnreachable("router returned an invalid NAS payload") from None
    target = Path(destination)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return len(data)


def upload(host, relpath, data, runner=_ssh):
    """Write bytes to the NAS export tree through the router (the only SMB talker)."""
    if not SAFE.fullmatch(relpath) or ".." in relpath or not relpath:
        raise ValueError("Invalid NAS path")
    payload = base64.b64encode(data).decode()
    result = runner(host, "/usr/libexec/ddk-nas-export put-b64 '" + relpath + "'", input=payload)
    if result.returncode != 0:
        raise NasUnreachable((result.stderr or result.stdout).strip()[:200] or "NAS write failed")
    return len(data)


def pull_folder(host, folder, destination, runner=_ssh):
    """Pull every file under one scan folder from the NAS to local disk."""
    prefix = folder.rstrip("/") + "/"
    entries = list_entries(host, prefix, runner=runner)
    if not entries:
        raise NasUnreachable("No files exported for " + folder)
    written = {}
    for entry in entries:
        relative = entry[len(prefix):] if entry.startswith(prefix) else entry
        if not relative or ".." in relative:
            continue
        written[relative] = fetch(host, entry, Path(destination) / relative, runner=runner)
    return written


def default_host():
    """Router ssh target: MESHDECK_NAS_SSH, else the x750 pull config's ssh field."""
    host = os.environ.get("MESHDECK_NAS_SSH", "").strip()
    if host:
        return host
    config = Path.home() / ".local/share/meshdeck-field/x750.json"
    try:
        return str(json.loads(config.read_text()).get("ssh", "")).strip()
    except (OSError, ValueError):
        return ""
