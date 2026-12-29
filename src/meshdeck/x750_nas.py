"""Read the NAS export tree and push bulk artifacts straight to the NAS.

The router is the single SMB talker for text exports and serves listings and
file bytes over ssh. Bulk artifacts (over 1 MiB) are listed in manifest.bulk:
the 705 pulls those from the router over ssh and uploads them to the NAS
itself, because the router's SMB path runs at about 100 KiB/s.
"""
import base64
import hashlib
import json
import os
import re
import subprocess
import tempfile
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


SMB_SHARE = os.environ.get("MESHDECK_NAS_SHARE", "//10.0.0.144/Overflow")
SMB_BIN = Path(os.environ.get("MESHDECK_SMB_BIN", str(Path.home() / ".local/samba/usr/bin/smbclient")))
SMB_LIBS = (
    Path.home() / ".local/samba/usr/lib/x86_64-linux-gnu",
    Path.home() / ".local/samba/usr/lib/x86_64-linux-gnu/samba",
)


def _ssh_bytes(host, command, timeout=1800):
    """Binary-safe ssh read (pcaps must not go through text decoding)."""
    return subprocess.run(
        [
            "ssh", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
            "-o", "ConnectTimeout=12", host, command,
        ],
        capture_output=True, timeout=timeout,
    )


def _smb(command, timeout=900):
    env = dict(os.environ)
    env["LD_LIBRARY_PATH"] = ":".join(str(path) for path in SMB_LIBS)
    return subprocess.run(
        [str(SMB_BIN), "-s", "/dev/null", "-N", SMB_SHARE, "-c", command],
        capture_output=True, text=True, timeout=timeout, env=env,
    )


def direct_put(relpath, source, timeout=900):
    """Upload one local file straight to the NAS from the 705 (no router hop)."""
    if not SAFE.fullmatch(relpath) or ".." in relpath or not relpath:
        raise ValueError("Invalid NAS path")
    parts = relpath.split("/")
    commands = ["mkdir " + "/".join(parts[:depth]) for depth in range(1, len(parts))]
    commands.append('put "' + str(source) + '" "' + relpath + '"')
    result = _smb("; ".join(commands), timeout=timeout)
    if result.returncode != 0:
        raise NasUnreachable((result.stderr or result.stdout).strip()[:200] or "NAS upload failed")
    return Path(source).stat().st_size


def direct_get(relpath, destination, timeout=900):
    """Download one file straight from the NAS to the 705 (no router hop)."""
    if not SAFE.fullmatch(relpath) or ".." in relpath or not relpath:
        raise ValueError("Invalid NAS path")
    result = _smb('get "' + relpath + '" "' + str(destination) + '"', timeout=timeout)
    if result.returncode != 0 or not Path(destination).is_file():
        raise NasUnreachable((result.stderr or result.stdout).strip()[:200] or "NAS download failed")
    return Path(destination).stat().st_size


def upload_bulk(host, folder, runner=_ssh, putter=direct_put):
    """Pull manifest.bulk artifacts from the router over ssh and upload them to the NAS."""
    folder = folder.rstrip("/")
    with tempfile.TemporaryDirectory() as tmp:
        local = Path(tmp) / "manifest.json"
        fetch(host, folder + "/manifest.json", local, runner=runner)
        manifest = json.loads(local.read_text())
        pending = [entry for entry in manifest.get("bulk", [])
                   if isinstance(entry, dict) and entry.get("name")]
        if not pending:
            return {"uploaded": 0, "bytes": 0, "folder": folder}
        files = {entry["name"]: entry for entry in manifest.get("files", [])
                 if isinstance(entry, dict) and entry.get("name")}
        jobs = [job for job in manifest.get("jobs", []) if isinstance(job, str)]
        if manifest.get("job") and manifest["job"] not in jobs:
            jobs.append(manifest["job"])
        uploaded = 0
        total = 0
        for entry in pending:
            name = entry["name"]
            if not SAFE.fullmatch(name) or ".." in name or "/" in name:
                continue
            data = None
            for job in reversed(jobs):
                result = _ssh_bytes(host, "cat /overlay/ddk-field-console/artifacts/"
                                    + job + "/" + name)
                if result.returncode == 0 and result.stdout:
                    data = result.stdout
                    break
            if data is None:
                continue
            digest = hashlib.sha256(data).hexdigest()
            staged = Path(tmp) / name
            staged.write_bytes(data)
            putter(folder + "/artifacts/" + name, staged)
            files[name] = {"name": name, "size": len(data), "sha256": digest}
            uploaded += 1
            total += len(data)
        manifest["files"] = [files[key] for key in sorted(files)]
        manifest["bulk"] = []
        local.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
        putter(folder + "/manifest.json", local)
        return {"uploaded": uploaded, "bytes": total, "folder": folder}


def bulk_folders(host, runner=_ssh):
    """Every exported folder whose manifest still lists bulk artifacts."""
    entries = list_entries(host, "", runner=runner)
    folders = sorted({entry.rsplit("/manifest.json", 1)[0] for entry in entries
                      if entry.endswith("/manifest.json")})
    pending = []
    for folder in folders:
        manifest = {}
        with tempfile.TemporaryDirectory() as tmp:
            local = Path(tmp) / "manifest.json"
            try:
                fetch(host, folder + "/manifest.json", local, runner=runner)
                manifest = json.loads(local.read_text())
            except (NasUnreachable, ValueError):
                continue
        if manifest.get("bulk"):
            pending.append(folder)
    return pending


def main(argv=None):
    import sys
    args = list(sys.argv[1:] if argv is None else argv)
    host = default_host()
    if not host:
        print("no router ssh target configured")
        return 2
    if args[:1] == ["bulk"] and len(args) == 2:
        print(json.dumps(upload_bulk(host, args[1])))
        return 0
    if args[:1] == ["bulk-all"]:
        done = []
        for folder in bulk_folders(host):
            done.append(upload_bulk(host, folder))
        print(json.dumps({"folders": done}))
        return 0
    if args[:1] == ["pending"]:
        print(json.dumps(bulk_folders(host)))
        return 0
    print("usage: x750_nas.py bulk <folder> | bulk-all | pending")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
