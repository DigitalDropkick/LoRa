"""Synthetic alignment/alpha checks in the isolated imagery build environment."""

import importlib.util
import io
from pathlib import Path

import mercantile
import numpy as np
from PIL import Image
from rasterio.io import MemoryFile
from rasterio.transform import from_bounds

spec = importlib.util.spec_from_file_location(
    "imagery_builder", Path(__file__).with_name("build-aerial.py")
)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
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
print("Synthetic imagery passed: georeferenced tile alignment, alpha boundaries, real black pixels")
