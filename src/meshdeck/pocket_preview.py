"""Read an optional, owner-published aggregate. This module never contacts the handset."""

import json
import os
import stat
import time

NAME = "preview-v1.json"
MEASURED = {
    "BLE advertisements": 30,
    "Bluetooth Classic responses": 45,
    "Native Wi-Fi beacons": 20,
    "Wi-Fi scan updates": 90,
}
CONTEXT = {
    "Wi-Fi cached rows",
    "Native dwell reports",
    "Local Bluetooth events",
    "Other recorded rows",
    "Receiver fixes",
    "Mesh packet journal rows",
    "Receiver status records",
}
FIELDS = {
    "schema",
    "state",
    "checked_ms",
    "expires_ms",
    "latency_ms",
    "window_s",
    "field_runs",
    "receiver_runs",
    "groups",
}


def _read(folder):
    directory = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(directory)
        if info.st_uid != os.geteuid() or info.st_mode & 0o077:
            return None
        # O_NONBLOCK keeps a substituted pipe from occupying a web worker.
        fd = os.open(NAME, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        try:
            file = os.fstat(fd)
            if (
                not stat.S_ISREG(file.st_mode)
                or file.st_uid != os.geteuid()
                or file.st_mode & 0o077
                or file.st_nlink != 1
                or file.st_size > 8192
            ):
                return None
            return json.loads(os.read(fd, 8193))
        finally:
            os.close(fd)
    finally:
        os.close(directory)


def _valid(value, lo, hi):
    return type(value) is int and lo <= value <= hi


def _groups(data, now):
    checked = data["checked_ms"]
    output = []
    labels = set()
    for g in data["groups"]:
        if not isinstance(g, dict) or g.keys() != {"label", "records", "last_ms", "min", "max"}:
            return None
        label = g["label"]
        if label in labels or (label not in MEASURED and label not in CONTEXT):
            return None
        labels.add(label)
        if not _valid(g["records"], 1, 10_000_000) or not _valid(
            g["last_ms"], checked - 80_000, checked + 12_000
        ):
            return None
        low, high = g["min"], g["max"]
        if low is not None or high is not None:
            if label not in MEASURED or not all(type(v) in (int, float) for v in (low, high)):
                return None
            bounds = (
                (-127, 126)
                if label in ("BLE advertisements", "Bluetooth Classic responses")
                else (-160, 0)
            )
            if not bounds[0] <= low <= high <= bounds[1]:
                return None
        age = now - g["last_ms"]
        output.append(
            dict(
                **g,
                measured=label in MEASURED,
                age_ms=max(0, age),
                stale=age < -1000 or age > MEASURED.get(label, 60) * 1000,
            )
        )
    return output


def preview(folder):
    """Suppress expired groups, briefly retaining status so stale data is unmistakable."""
    try:
        return validate(_read(folder))
    except (OSError, ValueError, TypeError, RecursionError):
        return None


def validate(data):
    """Validate the same strict aggregate for a relay transfer and a local read."""
    try:
        if not isinstance(data, dict) or data.keys() != FIELDS or not _valid(data["schema"], 1, 1):
            return None
        checked = data["checked_ms"]
        now = round(time.time() * 1000)
        if not _valid(checked, now - 119_999, now + 120_000):
            return None
        if (
            not _valid(data["window_s"], 60, 60)
            or not _valid(data["latency_ms"], 0, 30_000)
            or not _valid(data["expires_ms"], checked + 1, checked + 30_000)
            or not isinstance(data["groups"], list)
        ):
            return None
        state = data["state"]
        if state == "available":
            if not all(_valid(data[k], 0, 1024) for k in ("field_runs", "receiver_runs")):
                return None
        elif (
            state not in ("clock_uncertain", "disconnected")
            or data["groups"]
            or data["field_runs"] is not None
            or data["receiver_runs"] is not None
        ):
            return None
        groups = _groups(data, now)
        if groups is None:
            return None
        if now < checked or any(g["last_ms"] > checked + 1000 for g in groups):
            state = "clock_uncertain"
        elif now >= data["expires_ms"]:
            state = "stale"
        available = state == "available"
        return dict(
            state=state,
            checked_ms=checked,
            age_ms=now - checked if now >= checked else None,
            latency_ms=data["latency_ms"],
            expires_ms=data["expires_ms"],
            window_s=60,
            field_runs=data["field_runs"] if available else None,
            receiver_runs=data["receiver_runs"] if available else None,
            groups=groups if available else [],
        )
    except (OSError, ValueError, TypeError, RecursionError):
        return None
