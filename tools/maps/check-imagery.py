"""Synthetic alignment/alpha checks in the isolated imagery build environment."""

import importlib.util
import io
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import mercantile
import numpy as np
import rasterio
from PIL import Image
from rasterio.io import MemoryFile
from rasterio.transform import from_bounds

spec = importlib.util.spec_from_file_location(
    "imagery_builder", Path(__file__).with_name("build-aerial.py")
)
module = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = module
spec.loader.exec_module(module)


def main():
    tile = mercantile.tile(-84.56, 38.21, 15)
    left, bottom, right, top = mercantile.xy_bounds(tile)
    # A known synthetic raster occupies exactly the central half of a map tile.
    width, height = right - left, top - bottom
    with MemoryFile() as source:
        with source.open(
            driver="GTiff",
            width=128,
            height=128,
            count=3,
            dtype="uint8",
            crs="EPSG:3857",
            transform=from_bounds(
                left + width / 4, bottom + height / 4, right - width / 4, top - height / 4, 128, 128
            ),
        ) as ds:
            pixels = np.full((3, 128, 128), 100, dtype="uint8")
            pixels[:, 48:80, 48:80] = 0  # Real black pixels must remain opaque.
            ds.write(pixels)
        with source.open() as ds:
            image = Image.open(io.BytesIO(module.render_tile(ds, tile))).convert("RGBA")
            assert image.size == (512, 512)
            assert image.getpixel((0, 0))[3] == 0
            assert image.getpixel((256, 256))[3] == 255
            assert max(image.getpixel((256, 256))[:3]) < 5
            assert image.getpixel((160, 160))[3] == 255
            assert 90 <= image.getpixel((160, 160))[0] <= 110
            assert image.getpixel((127, 256))[3] == 0
            assert image.getpixel((129, 256))[3] == 255
    print("Synthetic imagery passed: tile alignment, alpha boundaries, real black pixels")

    asset = dict(
        href="https://kyfromabove.s3.us-west-2.amazonaws.com/imagery/orthos/Phase3/test.tif",
        type="image/tiff; application=geotiff",
        roles=["data", "visual"],
    )
    for key in ("data", "asset"):
        assert module.imagery_url({"assets": {key: asset}}) == asset["href"]
    assert module.source_name({"id": "N079E297_2024_Season1_3IN_cog.tif"}).endswith(".tif")
    for name in (None, "../private", "/absolute.tif", "nested/tile.tif", "x" * 200):
        try:
            module.source_name({"id": name})
            raise AssertionError("Unsafe source filename was accepted")
        except ValueError:
            pass
    for assets in (
        {"thumbnail": dict(asset, roles=["thumbnail"])},
        {"data": dict(asset, href="http://127.0.0.1/private")},
        {"first": asset, "second": asset},
    ):
        try:
            module.imagery_url({"assets": assets})
            raise AssertionError("Invalid or ambiguous source was accepted")
        except ValueError:
            pass
    print("STAC checks passed: both catalog generations; reject ambiguous or unexpected sources")

    # Offset tiles within a shared warp and spawned workers must match single-tile output.
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "synthetic.tif"
        with rasterio.open(
            path,
            "w",
            driver="GTiff",
            width=512,
            height=512,
            count=3,
            dtype="uint8",
            crs="EPSG:3857",
            transform=from_bounds(left, bottom, right, top, 512, 512),
        ) as ds:
            ds.write(np.full((3, 512, 512), 100, dtype="uint8"))
        adjacent = mercantile.Tile(tile.x + 1, tile.y, tile.z)
        indexes = [(module.zxy_to_tileid(t.z, t.x, t.y), t) for t in (tile, adjacent)]
        indexes.sort()
        with rasterio.open(path) as ds:
            expected = [(i, module.render_tile(ds, t)) for i, t in indexes]
        assert list(module.render_ordered(path, indexes, 1)) == expected
        assert list(module.render_ordered(path, indexes, 2)) == expected
        with rasterio.open(path, "r+") as ds:
            ds.build_overviews([2, 4, 8], module.Resampling.average)
        original_grid, selected_shapes = module.tile_grid, []

        @contextmanager
        def record_source(ds, tiles):
            selected_shapes.append(ds.shape)
            with original_grid(ds, tiles) as grid:
                yield grid

        module.tile_grid = record_source
        try:
            low = mercantile.parent(tile, zoom=tile.z - 2)
            module.render_batch((path, [(module.zxy_to_tileid(low.z, low.x, low.y), low)]))
        finally:
            module.tile_grid = original_grid
        assert selected_shapes and max(selected_shapes[0]) <= 256
        # The native-source virtual mosaic preserves grid position and missing coverage.
        west, south, _, north = mercantile.bounds(tile)
        east = mercantile.bounds(adjacent).east
        vrt = Path(tmp) / "mosaic.vrt"
        module.native_mosaic([path], [west, south, east, north], vrt)
        with rasterio.open(vrt) as ds:
            assert ds.overviews(1) == [2, 4, 8]
            inside = Image.open(io.BytesIO(module.render_tile(ds, tile))).convert("RGBA")
            outside = Image.open(io.BytesIO(module.render_tile(ds, adjacent))).convert("RGBA")
            assert inside.getpixel((256, 256)) == (100, 100, 100, 255)
            assert outside.getpixel((256, 256))[3] == 0
            assert ds.count == 4
        newer = Path(tmp) / "newer.tif"
        with rasterio.open(path) as ds:
            profile = ds.profile
        with rasterio.open(newer, "w", **profile) as ds:
            ds.write(np.full((3, 512, 512), 150, dtype="uint8"))
        module.native_mosaic([newer, path], [west, south, east, north], vrt)
        with rasterio.open(vrt) as ds:
            inside = Image.open(io.BytesIO(module.render_tile(ds, tile))).convert("RGBA")
            assert 148 <= inside.getpixel((256, 256))[0] <= 152
        try:
            list(module.render_ordered(Path(tmp) / "missing.tif", indexes, 2))
            raise AssertionError("Worker failure was suppressed")
        except rasterio.errors.RasterioIOError:
            pass

        # Reuse preserves encoded interior bytes, while new and boundary tiles render anew.
        b = mercantile.bounds(tile)
        dx, dy = (b.east - b.west) / 10, (b.north - b.south) / 10
        old_bounds = [b.west - dx, b.south - dy, b.east + dx, b.north + dy]
        assert module.safely_inside(tile, old_bounds)
        assert not module.safely_inside(tile, list(b))
        assert not module.safely_inside(adjacent, old_bounds)
        cached = io.BytesIO()
        Image.new("RGBA", (512, 512), (10, 20, 30, 255)).save(cached, format="WEBP")
        cached = cached.getvalue()
        ident = module.zxy_to_tileid(tile.z, tile.x, tile.y)
        other_ident = module.zxy_to_tileid(adjacent.z, adjacent.x, adjacent.y)
        archive = Path(tmp) / "previous.pmtiles"
        dates = ["2024-02-01T00:00:00Z"]

        def archive_with(payloads, **updates):
            with archive.open("wb") as f:
                writer = module.Writer(f)
                for number, payload in sorted(payloads):
                    writer.write_tile(number, payload)
                meta = dict(
                    name="georgetown-aerial", source="KyFromAbove orthos-phase3", tile_size=512,
                    bounds=old_bounds, dates=dates, stored_pixel_m=0.0762001524,
                )
                meta.update(updates)
                writer.finalize(dict(
                    tile_type=module.TileType.WEBP, tile_compression=module.Compression.NONE,
                ), meta)

        archive_with([(ident, cached)])
        result = list(module.expanded_tiles(path, indexes, 2, archive, "georgetown-aerial", dates))
        assert [i for i, _ in result] == [i for i, _ in indexes]
        assert dict(result)[ident] == cached
        newly_rendered = dict(module.render_ordered(path, indexes, 1))
        assert dict(result)[other_ident] == newly_rendered[other_ident]
        for updates in (dict(dates=["2023"]), dict(name="lexington-aerial"), dict(bounds=[0])):
            archive_with([(ident, cached)], **updates)
            try:
                list(module.expanded_tiles(path, indexes, 1, archive, "georgetown-aerial", dates))
                raise AssertionError("Incompatible reuse archive accepted")
            except ValueError:
                pass
        archive_with([(other_ident, cached)])
        try:
            list(module.expanded_tiles(path, indexes, 1, archive, "georgetown-aerial", dates))
            raise AssertionError("Missing reusable tile was silently dropped")
        except ValueError:
            pass
        with patch.object(
            module.shutil, "disk_usage", return_value=SimpleNamespace(free=81*1024**3)
        ):
            module.require_space(tmp, 80)
            try:
                module.require_space(tmp, 80, 2*1024**3)
                raise AssertionError("Finalization copy could exceed the disk reserve")
            except RuntimeError:
                pass
    print("Expansion passed: byte reuse, new edges, missing/incompatible tiles, space reserve")
    print("Bounded renderer passed: tile offsets, spawn workers, order and error propagation")


if __name__ == "__main__":
    main()
