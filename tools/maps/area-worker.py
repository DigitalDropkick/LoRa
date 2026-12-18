"""Build a requested public imagery rectangle. Runs outside the station web process."""

import fcntl
import hashlib
import json
import math
import os
import re
import runpy
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path.home() / ".local/share/meshdeck"
DESK = ROOT / "workspace"
MAPS = ROOT / "maps"
TOOLS = Path(__file__).resolve().parent


def write(path, data):
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as f:
        json.dump(data, f, allow_nan=False)
    os.replace(f.name, path)


def progress(state, **fields):
    write(DESK / "imagery.json", dict(state=state, at=time.time(), **fields))


def work():
    request = DESK / "request.json"
    current = DESK / "active.json"
    transfer = DESK / "transfer.json"
    if transfer.exists():
        status = json.loads(transfer.read_text())
        proof = DESK / "verified.sha256"
        if not proof.exists() or proof.read_text().strip() != status["sha256"]:
            return
        name = status["name"]
        if not re.fullmatch("aerial-[a-f0-9]{16}", name):
            raise ValueError
        entry = status["entry"]
        entry["nas"] = True
        publish(name, entry)
        progress("published on NAS", name=name)
        # Only release our temporary copy after the NAS independently verified it.
        (ROOT / (name + ".pmtiles")).unlink(missing_ok=True)
        transfer.rename(DESK / "last-transfer.json")
        proof.rename(DESK / "last-verified.sha256")
        return
    if not request.exists() and not current.exists():
        return
    if not current.exists():
        request.rename(current)
    job = json.loads(current.read_text())
    bounds = job["bounds"]
    w, s, e, n = bounds
    if not (-89.72 <= w < e <= -81.95 and 36.48 <= s < n <= 39.16):
        raise ValueError
    if (e - w) * (n - s) * 111**2 * math.cos(math.radians((n + s) / 2)) > 400.001:
        raise ValueError
    if job["storage"] not in ("ssd", "nas") or job["detail"] not in ("native", "overview"):
        raise ValueError
    name = "aerial-" + hashlib.sha256(current.read_bytes()).hexdigest()[:16]
    if name in json.loads((MAPS / "manifest.json").read_text()):
        progress("already installed", name=name)
        return
    profile = "georgetown-aerial" if job["detail"] == "native" else "bluegrass-aerial"
    if shutil.disk_usage(ROOT).free < 40 * 1024**3 + job["work_mb"] * 1000000:
        raise ValueError("Insufficient staging space")
    progress("starting", name=name)
    with tempfile.TemporaryDirectory(dir=ROOT) as tmp:
        root = Path(tmp)
        (root / "maps").mkdir()
        args = [
            sys.executable,
            "-u",
            str(TOOLS / "build-aerial.py"),
            profile,
            tmp,
            "--bounds",
            *map(str, bounds),
            "--reserve-gib",
            "40",
            "--workers",
            "1",
            "--render-workers",
            "1",
        ]
        with subprocess.Popen(
            args,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            env=dict(os.environ, TMPDIR=tmp),
        ) as child:
            for line in child.stdout:
                if re.fullmatch(r"(prepared|rendered) \d+ / \d+", line.strip()):
                    progress(line.strip(), name=name)
            if child.wait():
                raise ValueError("Builder stopped")
        fn = root / "maps" / (profile + ".pmtiles")
        progress("verifying", name=name)
        entry = runpy.run_path(str(TOOLS / "station-aerial.py"))["inspect_archive"](fn, profile)
        entry["title"] = "Saved area · " + job["detail"] + " · " + name[-6:]
        if job["storage"] == "ssd":
            os.link(fn, MAPS / (name + ".pmtiles"))
            publish(name, entry)
            progress("published on SSD", name=name)
        else:
            os.link(fn, ROOT / (name + ".pmtiles"))
            write(transfer, dict(name=name, entry=entry, sha256=entry["sha256"]))
            progress("waiting for NAS relay", name=name)


def publish(name, entry):
    with (MAPS / ".catalog.lock").open("a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        catalog = MAPS / "manifest.json"
        data = json.loads(catalog.read_text())
        data[name] = entry
        write(catalog, data)


if __name__ == "__main__":
    os.umask(0o077)
    with (DESK / "area.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            work()
        except (
            OSError,
            ValueError,
            KeyError,
            TypeError,
            RuntimeError,
            subprocess.SubprocessError,
        ) as error:
            progress("failed", reason=type(error).__name__)
            raise
        finally:
            if (DESK / "active.json").exists():
                (DESK / "active.json").rename(DESK / "last-request.json")
