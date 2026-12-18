#!/usr/bin/env python3
"""Read-only acceptance of expanded imagery: retained interiors and real new edges.

Run in the isolated imagery environment after pmtiles verify. Coordinates are
derived only from public archive bounds, never from radio observations.
"""

import argparse
import io
import json
import os
from pathlib import Path

import mercantile
from PIL import Image
from pmtiles.reader import Reader


def data_at(reader, lon, lat):
    tile = mercantile.tile(lon, lat, reader.header()["max_zoom"])
    data = reader.get(tile.z, tile.x, tile.y)
    if not data:
        raise AssertionError("No imagery tile at a required acceptance point")
    return tile, data


def check(old_path, new_path):
    with old_path.open("rb") as old_file, new_path.open("rb") as new_file:
        old = Reader(lambda offset, length: os.pread(old_file.fileno(), length, offset))
        new = Reader(lambda offset, length: os.pread(new_file.fileno(), length, offset))
        before, after = old.metadata(), new.metadata()
        w, s, e, n = before["bounds"]
        west, south, east, north = after["bounds"]
        assert west <= w and south <= s and east >= e and north >= n
        assert after["source_pixel_m"] == before["source_pixel_m"]
        assert after["dates"] == before["dates"]
        assert new.header()["max_zoom"] == old.header()["max_zoom"]
        # Deterministic interior samples must preserve the original encoded bytes.
        interiors = [(0.5, 0.5), (0.3, 0.3), (0.3, 0.7), (0.7, 0.3), (0.7, 0.7)]
        for x, y in interiors:
            lon, lat = w + x * (e - w), s + y * (n - s)
            assert data_at(old, lon, lat)[1] == data_at(new, lon, lat)[1]
        edges, outer_x, outer_y = [], [], []
        if west < w:
            outer_x.append((west + w) / 2)
            edges.append((outer_x[-1], (s + n) / 2))
        if east > e:
            outer_x.append((east + e) / 2)
            edges.append((outer_x[-1], (s + n) / 2))
        if south < s:
            outer_y.append((south + s) / 2)
            edges.append(((w + e) / 2, outer_y[-1]))
        if north > n:
            outer_y.append((north + n) / 2)
            edges.append(((w + e) / 2, outer_y[-1]))
        assert len(edges) >= 3
        edges.extend((x, y) for x in outer_x for y in outer_y)
        for lon, lat in edges:
            tile, encoded = data_at(new, lon, lat)
            with Image.open(io.BytesIO(encoded)) as image:
                rgba = image.convert("RGBA")
                assert rgba.size == (512, 512)
                box = mercantile.xy_bounds(tile)
                x, y = mercantile.xy(lon, lat)
                col = max(0, min(511, int((x - box.left) / (box.right - box.left) * 512)))
                row = max(0, min(511, int((box.top - y) / (box.top - box.bottom) * 512)))
                assert rgba.getpixel((col, row))[3] == 255, "Expanded edge is missing imagery"
        return dict(
            archive=new_path.name, bytes=new_path.stat().st_size,
            identical_interior_samples=len(interiors), valid_new_edges=len(edges),
            bounds=after["bounds"],
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("old_directory", type=Path)
    parser.add_argument("new_directory", type=Path)
    args = parser.parse_args()
    for name in ("georgetown-aerial.pmtiles", "lexington-aerial.pmtiles"):
        print(json.dumps(check(args.old_directory / name, args.new_directory / name)))


if __name__ == "__main__":
    main()
