#!/usr/bin/env python3
"""Fetch whole 1-degree Central Kentucky 1-arc-second (.hgt) tiles and write SHA-256 manifest."""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import urllib.request
from pathlib import Path

TILES = (
    ("N38", "N38W085.hgt"),
    ("N38", "N38W084.hgt"),
    ("N37", "N37W085.hgt"),
    ("N37", "N37W084.hgt"),
)
BASE_URL = "https://s3.amazonaws.com/elevation-tiles-prod/skadi"
EXPECTED_BYTES = 3601 * 3601 * 2


def main():
    dest_dir = Path.home() / ".local/share/meshdeck/terrain"
    dest_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    tiles_manifest = {}
    for lat_band, name in TILES:
        url = f"{BASE_URL}/{lat_band}/{name}.gz"
        out_path = dest_dir / name
        if not out_path.exists() or out_path.stat().st_size != EXPECTED_BYTES:
            req = urllib.request.Request(url, headers={"User-Agent": "MeshDeck-Terrain-Fetcher/1.0"})
            with urllib.request.urlopen(req, timeout=60) as resp:
                compressed = resp.read()
            raw = gzip.decompress(compressed)
            if len(raw) != EXPECTED_BYTES:
                raise RuntimeError(f"Tile {name} size {len(raw)} != {EXPECTED_BYTES}")
            out_path.write_bytes(raw)
            os.chmod(out_path, 0o600)
        raw_bytes = out_path.read_bytes()
        sha = hashlib.sha256(raw_bytes).hexdigest()
        tiles_manifest[name] = {
            "name": name,
            "source_url": url,
            "bytes": len(raw_bytes),
            "sha256": sha,
        }
    manifest = {
        "dataset": "USGS SRTM 1 Arc-Second Global (via AWS Open Data Skadi)",
        "version": "SRTMGL1-v3",
        "license": "Public Domain (USGS / NASA)",
        "resolution": "1 arc-second (~30 m)",
        "tiles": tiles_manifest,
    }
    mpath = dest_dir / "manifest.json"
    mpath.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    os.chmod(mpath, 0o600)
    print("TERRAIN TILES FETCHED:", list(tiles_manifest))


if __name__ == "__main__":
    main()
