#!/usr/bin/env python3
"""Validate completed staged archives and write their public catalog atomically.

Does not install files or restart a service. Run only after all downloads/builds finish.
"""

import argparse
import hashlib
import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path

KY = [-89.72, 36.48, -81.95, 39.16]
SPLIT = 36.5978891
REGIONS = {
    "kentucky-streets": ("Kentucky streets & places", "streets", KY),
    "kentucky-terrain-low": ("Kentucky terrain overview", "terrain", KY),
    "kentucky-terrain-west": (
        "Western Kentucky terrain detail",
        "terrain",
        [-89.72, SPLIT, -84.375, 39.16],
    ),
    "kentucky-terrain-east": (
        "Eastern Kentucky terrain detail",
        "terrain",
        [-84.375, SPLIT, -81.95, 39.16],
    ),
    "kentucky-terrain-southwest": (
        "Southwest border terrain",
        "terrain",
        [-89.72, 36.48, -84.375, SPLIT],
    ),
    "kentucky-terrain-southeast": (
        "Southeast border terrain",
        "terrain",
        [-84.375, 36.48, -81.95, SPLIT],
    ),
    "bluegrass-aerial": (
        "Georgetown–Lexington aerial corridor",
        "aerial",
        [-84.72, 37.95, -84.35, 38.31],
    ),
    "georgetown-aerial": (
        "Georgetown native-detail aerial",
        "aerial",
        [-84.62, 38.17, -84.49, 38.29],
    ),
    "lexington-aerial": (
        "Central Lexington native-detail aerial",
        "aerial",
        [-84.548, 38.005, -84.455, 38.156],
    ),
}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("directory", type=Path)
    p.add_argument("--pmtiles", required=True)
    args = p.parse_args()
    catalog = {}
    for name, (title, kind, bounds) in REGIONS.items():
        archive = args.directory / (name + ".pmtiles")
        if not archive.is_file() or archive.is_symlink():
            raise RuntimeError(f"Missing completed archive: {name}")
        subprocess.run([args.pmtiles, "verify", str(archive)], check=True)
        header = json.loads(
            subprocess.check_output(
                [args.pmtiles, "show", str(archive), "--header-json"], text=True
            )
        )
        digest = hashlib.sha256()
        with archive.open("rb") as source:
            while chunk := source.read(8 * 1024 * 1024):
                digest.update(chunk)
        entry = dict(
            title=title,
            kind=kind,
            bounds=bounds,
            minzoom=header["minzoom"],
            maxzoom=header["maxzoom"],
            downloaded=datetime.fromtimestamp(archive.stat().st_mtime, UTC).isoformat(),
            bytes=archive.stat().st_size,
            sha256=digest.hexdigest(),
        )
        if kind == "streets":
            entry.update(
                source="https://build.protomaps.com/20261107.pmtiles",
                attribution="© OpenStreetMap contributors · Protomaps",
                data_date="Protomaps build 2026-11-07",
                resolution="Vector geometry through zoom 15",
                description="Roads, buildings, names, water and land-cover where mapped. "
                "Kentucky bounding rectangle; zooming farther enlarges existing geometry.",
            )
        elif kind == "terrain":
            key = {
                "low": "planet",
                "west": "6-16-24",
                "east": "6-17-24",
                "southwest": "6-16-25",
                "southeast": "6-17-25",
            }[name.split("-")[-1]]
            entry.update(
                source=f"https://download.mapterhorn.com/{key}.pmtiles",
                attribution="Mapterhorn · USGS and contributing elevation sources",
                data_date="Downloaded 2026-11-07; underlying measurement dates vary",
                resolution="Terrarium elevation tiles; source resolution varies "
                "(USGS 10 m and finer coverage where available)",
                description="Ground shading and sampled profiles, not RF coverage. "
                "Fine tile pixels do not establish survey accuracy; vertical datums vary.",
            )
        else:
            meta = json.loads(
                subprocess.check_output(
                    [args.pmtiles, "show", str(archive), "--metadata"], text=True
                )
            )
            entry.update(
                bounds=meta["bounds"],
                source="https://registry.opendata.aws/kyfromabove/",
                tile_size=meta["tile_size"],
                attribution="Kentucky DGI / KyFromAbove · aerial imagery",
                data_date="Phase 3 acquisition windows: " + ", ".join(meta["dates"]),
                resolution="3-inch native input sampling"
                if name != "bluegrass-aerial"
                else "1-foot preparation sampling, from 3-inch inputs",
                description="Historical leaf-off photography, cropped and reprojected "
                "to a WebP tile pyramid with transparent boundaries. "
                "Display pixel spacing varies with zoom and latitude. "
                "Extent is an imagery boundary, not RF coverage.",
            )
        catalog[name] = entry
        print(name, round(archive.stat().st_size / 1e9, 3), "GB", entry["sha256"], flush=True)
    temporary = args.directory / "manifest.partial"
    temporary.write_text(json.dumps(catalog, indent=2, allow_nan=False) + "\n")
    temporary.replace(args.directory / "manifest.json")


if __name__ == "__main__":
    main()
