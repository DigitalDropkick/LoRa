"""Verify catalog publication using tiny synthetic pyramids in the imagery environment."""

import io
import json
import runpy
import tempfile
from pathlib import Path

import mercantile
from PIL import Image
from pmtiles.tile import Compression, TileType, zxy_to_tileid
from pmtiles.writer import Writer

publish = runpy.run_path(str(Path(__file__).with_name("station-aerial.py")))["publish"]


def check():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        dest = root / "maps"
        dest.mkdir()
        manifest = dest / "manifest.json"
        manifest.write_text('{"kentucky-streets":{"kind":"streets"}}')
        for name, zmax in [("georgetown-aerial", 20), ("bluegrass-aerial", 18)]:
            bounds = [-84.56001, 38.21001, -84.56, 38.21002]
            path = root / (name + ".pmtiles")
            with path.open("wb") as handle:
                writer = Writer(handle)
                for z in range(7, zmax + 1):
                    buf = io.BytesIO()
                    Image.new("RGB", (512, 512), (100, 120, z * 10)).save(buf, format="WEBP")
                    tiles = mercantile.tiles(*bounds, z)
                    for tid in sorted(zxy_to_tileid(t.z, t.x, t.y) for t in tiles):
                        writer.write_tile(tid, buf.getvalue())
                writer.finalize(
                    dict(tile_type=TileType.WEBP, tile_compression=Compression.NONE),
                    dict(
                        name=name,
                        source="KyFromAbove orthos-phase3",
                        tile_size=512,
                        bounds=bounds,
                        dates=["2024"],
                        stored_pixel_m=0.0762001524 * (4 if zmax == 18 else 1),
                    ),
                )
            publish(path, dest, name)
            assert (dest / path.name).samefile(path)
            try:
                publish(path, dest, "lexington-aerial")
            except ValueError:
                pass
            else:
                raise AssertionError("Wrong region published")
        assert len(json.loads(manifest.read_text())) == 3


if __name__ == "__main__":
    check()
