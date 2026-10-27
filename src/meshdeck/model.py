"""Validation and safe, transport-independent views of radio data."""

from __future__ import annotations

import math
import re
from dataclasses import asdict, dataclass
from typing import Any

BROADCAST = "^all"
MAX_TEXT_BYTES = 233


class MeshError(Exception):
    """An actionable error safe to display (never wrap raw SDK exception text)."""


@dataclass(frozen=True)
class ConnectionSpec:
    kind: str
    target: str = ""
    port: int = 4403
    timeout: float = 20

    def __post_init__(self):
        if self.kind not in {"serial", "tcp", "ble", "demo", "socket", "daemon"}:
            raise MeshError("Choose USB serial, TCP, Bluetooth, socket, or demo.")
        if self.kind not in {"demo", "socket", "daemon"} and not self.target.strip():
            raise MeshError("Specify a USB port, hostname, or Bluetooth address.")
        if not 1 <= self.port <= 65535:
            raise MeshError("TCP port must be between 1 and 65535.")
        if not math.isfinite(self.timeout) or not 1 <= self.timeout <= 120:
            raise MeshError("Connection timeout must be between 1 and 120 seconds.")

    def as_dict(self):
        return asdict(self)


def node_id(value: Any, *, broadcast: bool = True) -> str:
    if value in (BROADCAST, "!ffffffff", 0xFFFFFFFF, "4294967295"):
        if broadcast:
            return BROADCAST
        raise MeshError("Choose a specific node for this operation.")
    if isinstance(value, int) and 0 < value < 0xFFFFFFFF:
        return f"!{value:08x}"
    if isinstance(value, str):
        if re.fullmatch(r"![0-9a-fA-F]{8}", value):
            return node_id(int(value[1:], 16), broadcast=broadcast)
        if value.isdecimal():
            return node_id(int(value), broadcast=broadcast)
    raise MeshError("Node ID must be ! followed by eight hex digits, or a decimal node number.")


def channel_index(value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 7:
        raise MeshError("Channel index must be between 0 and 7.")
    return value


def validate_text(text: str) -> str:
    if not text.strip():
        raise MeshError("Enter a message first.")
    if len(text.encode("utf-8")) > MAX_TEXT_BYTES:
        raise MeshError(f"Messages are limited to {MAX_TEXT_BYTES} UTF-8 bytes.")
    return text


def coordinates(latitude: float, longitude: float) -> tuple[float, float]:
    if not math.isfinite(latitude) or not -90 <= latitude <= 90:
        raise MeshError("Latitude must be between -90 and 90.")
    if not math.isfinite(longitude) or not -180 <= longitude <= 180:
        raise MeshError("Longitude must be between -180 and 180.")
    return latitude, longitude


def secret_field(key: str) -> bool:
    compact = re.sub(r"[^a-z0-9]", "", key.lower())
    return any(
        word in compact
        for word in (
            "password",
            "passkey",
            "privatekey",
            "publickey",
            "psk",
            "adminkey",
            "sessionkey",
            "token",
            "credential",
            "fixedpin",
            "wifissid",
            "username",
        )
    )


def redact(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            str(k): "<redacted>" if secret_field(str(k)) else redact(v)
            for k, v in value.items()
            if k not in {"raw", "payload", "encrypted"}
        }
    if isinstance(value, (tuple, list)):
        return [redact(v) for v in value]
    if isinstance(value, bytes):
        return "<redacted>"
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return "<omitted>"


def display(value: Any) -> str:
    """Prevent terminal control injection; render strings with markup disabled too."""
    return re.sub(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]", "\ufffd", str(value))


def position(node: dict) -> tuple[float, float] | None:
    pos = node.get("position", {})
    lat, lon = pos.get("latitude"), pos.get("longitude")
    if lat is None and "latitudeI" in pos:
        lat = pos["latitudeI"] * 1e-7
    if lon is None and "longitudeI" in pos:
        lon = pos["longitudeI"] * 1e-7
    if lat is None or lon is None:
        return None
    try:
        return coordinates(float(lat), float(lon))
    except (ValueError, TypeError, MeshError):
        return None


def geojson(nodes: list[dict]) -> dict:
    features = []
    for node in nodes:
        if (pos := position(node)) is not None:
            features.append(
                {
                    "type": "Feature",
                    "geometry": {"type": "Point", "coordinates": [pos[1], pos[0]]},
                    "properties": {
                        "id": node["id"],
                        "name": node.get("name", ""),
                        "lastHeard": node.get("last_heard"),
                    },
                }
            )
    return {"type": "FeatureCollection", "features": features}


def terminal_map(nodes: list[dict], width: int = 64, height: int = 15) -> str:
    located = [(n, position(n)) for n in nodes if position(n) is not None]
    if not located:
        return "No nodes have reported coordinates yet."
    lats = [p[0] for _, p in located]
    lons = [p[1] for _, p in located]
    # Unwrap around the first point so the date line does not span the whole map.
    anchor = lons[0]
    lons = [anchor + (lon - anchor + 180) % 360 - 180 for lon in lons]
    west, east = min(lons), max(lons)
    south, north = min(lats), max(lats)
    grid = [[" " for _ in range(width)] for _ in range(height)]
    legend = []
    for i, ((node, pos), lon) in enumerate(zip(located, lons, strict=True)):
        marker = "123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"[i % 35]
        x = round((lon - west) / (east - west) * (width - 1)) if east != west else width // 2
        y = (
            round((north - pos[0]) / (north - south) * (height - 1))
            if north != south
            else height // 2
        )
        grid[y][x] = marker if grid[y][x] == " " else "*"
        legend.append(f"{marker}  {display(node['name'])}  {pos[0]:.5f}, {pos[1]:.5f}")
    return "\n".join(
        [
            "N  Relative positions (axes scaled independently; * = overlap)",
            "+" + "-" * width + "+",
            *("|" + "".join(row) + "|" for row in grid),
            "+" + "-" * width + "+",
            *legend,
        ]
    )
