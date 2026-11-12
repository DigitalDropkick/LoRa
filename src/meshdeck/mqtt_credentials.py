"""Read host-only MQTT proxy credentials without putting values in source or logs."""

import json
import os
import stat
from pathlib import Path


def broker_credentials(path=None):
    path = Path(path) if path else Path.home() / ".config/meshdeck/mqtt-proxy.json"
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("MQTT credential file must be owned by this user and private.")
        with os.fdopen(fd, encoding="utf-8") as stream:
            fd = None
            raw = stream.read(4097)
        if len(raw) > 4096:
            raise ValueError("MQTT credential file is too large.")
        data = json.loads(raw)
        if not isinstance(data, dict) or set(data) != {"username", "password"}:
            raise ValueError("Invalid MQTT credential file.")
        if not all(isinstance(data[k], str) and data[k] for k in ("username", "password")):
            raise ValueError("Invalid MQTT credential file.")
        return data["username"], data["password"]
    finally:
        if fd is not None:
            os.close(fd)
