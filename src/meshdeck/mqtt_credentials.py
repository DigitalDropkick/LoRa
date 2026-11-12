"""Read host-only MQTT proxy credentials without putting values in source or logs."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

from meshdeck.model import MeshError


def broker_credentials(path: Path | None = None) -> tuple[str, str]:
    path = (
        Path(path)
        if path
        else Path(
            os.environ.get("MESHDECK_MQTT_CONFIG")
            or (Path.home() / ".config/meshdeck/mqtt-proxy.json")
        )
    )
    if path.is_symlink() or not path.is_file():
        raise MeshError("Missing private MQTT proxy credentials file.")
    mode = stat.S_IMODE(path.stat().st_mode)
    if mode & 0o077:
        raise MeshError("MQTT proxy credentials must be owner-only (chmod 600).")
    raw = json.loads(path.read_text(encoding="utf-8"))
    user = str(raw.get("username", "")).strip()
    password = str(raw.get("password", "")).strip()
    if not user or not password:
        raise MeshError("MQTT proxy credentials require username and password.")
    return user, password
