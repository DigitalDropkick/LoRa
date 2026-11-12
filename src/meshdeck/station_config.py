"""Step 9: Local station configuration loaded from ~/.config/meshdeck/station.toml (0600)."""

from __future__ import annotations

import os
import stat
import tomllib
from pathlib import Path

from meshdeck.model import MeshError


def station_config_path(config_dir: Path | None = None) -> Path:
    env_p = os.environ.get("MESHDECK_STATION_CONFIG")
    if config_dir is None and env_p:
        return Path(env_p)
    base = Path(config_dir) if config_dir else (Path.home() / ".config/meshdeck")
    return base / "station.toml"


def load_station_config(path: Path | None = None) -> dict:
    """Read station.toml with strict owner-only permission checks. Returns empty dict if absent."""
    target = path or station_config_path()
    if not target.exists():
        return {}
    if target.is_symlink():
        raise MeshError("station.toml must not be a symlink.")
    st = target.stat()
    if not stat.S_ISREG(st.st_mode):
        raise MeshError("station.toml must be a regular file.")
    if st.st_uid != os.getuid():
        raise MeshError("station.toml must be owned by the current user.")
    if st.st_mode & 0o077:
        raise MeshError("station.toml must not be accessible by group or others (chmod 600).")
    with target.open("rb") as f:
        data = tomllib.load(f)
    return data if isinstance(data, dict) else {}


def base_coordinates(
    config: dict | None = None, path: Path | None = None
) -> tuple[float, float] | None:
    """Return configured (latitude, longitude) or None if not configured. Never falls back to built-in coordinates."""  # noqa: E501
    cfg = config if isinstance(config, dict) else load_station_config(path)
    station = cfg.get("station") if isinstance(cfg.get("station"), dict) else cfg
    lat = station.get("base_latitude")
    lon = station.get("base_longitude")
    if isinstance(lat, (int, float)) and isinstance(lon, (int, float)):
        if -90.0 <= float(lat) <= 90.0 and -180.0 <= float(lon) <= 180.0:
            return float(lat), float(lon)
    return None


def hub_node_id(config: dict | None = None, path: Path | None = None) -> str | None:
    cfg = config if isinstance(config, dict) else load_station_config(path)
    station = cfg.get("station") if isinstance(cfg.get("station"), dict) else cfg
    hub = station.get("hub_node_id")
    return str(hub) if isinstance(hub, str) and hub.startswith("!") else None


def pinned_node_id(config: dict | None = None, path: Path | None = None) -> str | None:
    cfg = config if isinstance(config, dict) else load_station_config(path)
    station = cfg.get("station") if isinstance(cfg.get("station"), dict) else cfg
    pin = station.get("pinned_node_id") or station.get("mobile_node_id")
    return str(pin) if isinstance(pin, str) and pin.startswith("!") else None


def local_station_id(config: dict | None = None, path: Path | None = None) -> str | None:
    cfg = config if isinstance(config, dict) else load_station_config(path)
    station = cfg.get("station") if isinstance(cfg.get("station"), dict) else cfg
    loc = station.get("local_node_id")
    return str(loc) if isinstance(loc, str) and loc.startswith("!") else None


def antenna_heights(config: dict | None = None, path: Path | None = None) -> dict[str, float]:
    cfg = config if isinstance(config, dict) else load_station_config(path)
    raw = cfg.get("antenna_heights")
    if not isinstance(raw, dict):
        return {}
    return {
        str(k): float(v)
        for k, v in raw.items()
        if isinstance(k, str) and isinstance(v, (int, float)) and 0.0 <= float(v) <= 500.0
    }


def notification_command(config: dict | None = None, path: Path | None = None) -> list[str] | None:
    """Return configured local notification command argv list, or None when disabled/unset."""
    cfg = config if isinstance(config, dict) else load_station_config(path)
    notif = cfg.get("notifications") if isinstance(cfg.get("notifications"), dict) else {}
    if notif.get("enabled") is False:
        return None
    cmd = notif.get("command")
    if isinstance(cmd, list) and cmd and all(isinstance(x, str) and x.strip() for x in cmd):
        if notif.get("enabled") is True or "enabled" not in notif:
            return [str(x) for x in cmd]
    return None


def auto_transmitter_config(config: dict | None = None, path: Path | None = None) -> dict:
    """D1: Return automatic transmitter switches and daily caps from station.toml. Both disabled by default."""  # noqa: E501
    cfg = config if isinstance(config, dict) else load_station_config(path)
    st = cfg.get("station") if isinstance(cfg.get("station"), dict) else {}
    tx = cfg.get("transmitters") if isinstance(cfg.get("transmitters"), dict) else {}
    merged = {**cfg, **st, **tx}

    def _cap(key: str, default: int) -> int:
        val = merged.get(key)
        if type(val) is int and 0 <= val <= 500:
            return val
        return default

    return {
        "auto_probe_enabled": merged.get("auto_probe_enabled") is True,
        "auto_nodeinfo_enabled": merged.get("auto_nodeinfo_enabled") is True,
        "auto_probe_daily_cap": _cap("auto_probe_daily_cap", 24),
        "auto_nodeinfo_daily_cap": _cap("auto_nodeinfo_daily_cap", 12),
    }


def own_fleet_ids(config: dict | None = None, path: Path | None = None) -> set[str]:
    """Return all configured own/fleet node IDs from station.toml."""
    cfg = config if isinstance(config, dict) else load_station_config(path)
    st = cfg.get("station") if isinstance(cfg.get("station"), dict) else {}
    merged = {**cfg, **st}
    ids: set[str] = set()
    for key in ("local_node_id", "hub_node_id", "pinned_node_id", "mobile_node_id"):
        val = merged.get(key)
        if isinstance(val, str) and val.startswith("!"):
            ids.add(val)
    for item in merged.get("own_node_ids") or []:
        if isinstance(item, str) and item.startswith("!"):
            ids.add(item)
    return ids


def responder_config(config: dict | None = None, path: Path | None = None) -> dict:
    """3.6: Return responder off-switches from station.toml (enabled by default unless set false)."""  # noqa: E501
    cfg = config if isinstance(config, dict) else load_station_config(path)
    st = cfg.get("station") if isinstance(cfg.get("station"), dict) else {}
    tx = cfg.get("transmitters") if isinstance(cfg.get("transmitters"), dict) else {}
    merged = {**cfg, **st, **tx}
    return {
        "responder_enabled": merged.get("responder_enabled") is not False,
        "responder_followup_enabled": merged.get("responder_followup_enabled") is not False,
        "responder_roundtrip_dm_enabled": merged.get("responder_roundtrip_dm_enabled") is not False,
    }
