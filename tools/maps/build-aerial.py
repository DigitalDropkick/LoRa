#!/usr/bin/env python3
"""Build bounded, public KY imagery archives offline; never reads MeshDeck node positions.

Build environment: rasterio 1.4.3, Pillow 11.3.0, requests 2.32.5,
mercantile 1.2.1, pmtiles 3.7.0. Use a staging disk, not the service process.
"""

import argparse
import concurrent.futures
import fcntl
import importlib.util
import io
import json
import math
import os
import shutil
import time
from pathlib import Path

import mercantile
import numpy as np
import rasterio
import requests
from PIL import Image
from pmtiles.tile import Compression, TileType, zxy_to_tileid
from pmtiles.writer import Writer
from rasterio.enums import Resampling
from rasterio.merge import merge
from rasterio.transform import from_bounds
from rasterio.vrt import WarpedVRT
from rasterio.warp import transform_bounds

_spec = importlib.util.spec_from_file_location(
    "range_download", Path(__file__).with_name("range-download.py")
)
_downloader = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_downloader)

PROFILES = {
    "bluegrass-aerial": {"bounds": [-84.65, 38.0, -84.42, 38.29], "factor": 4, "maxzoom": 18},
    "lexington-aerial": {"bounds": [-84.53, 38.02, -84.47, 38.07], "factor": 1, "maxzoom": 20},
    "georgetown-aerial": {"bounds": [-84.62, 38.17, -84.49, 38.29], "factor": 1, "maxzoom": 20},
}
API = "https://spved5ihrl.execute-api.us-west-2.amazonaws.com/search"


def get(url, **kw):
    for attempt in range(4):
        try:
            r = requests.get(url, timeout=180, **kw)
            r.raise_for_status()
            return r
        except requests.RequestException:
            if attempt == 3:
                raise
            time.sleep(2**attempt)


def render_tile(src, tile):
    """Preserve transparent imagery boundaries so street context remains visible."""
    box = mercantile.xy_bounds(tile)
    with WarpedVRT(
        src,
        crs="EPSG:3857",
        transform=from_bounds(*box, 512, 512),
        width=512,
        height=512,
        add_alpha=True,
        resampling=Resampling.bilinear,
    ) as vrt:
        pixels = vrt.read([1, 2, 3, 4])
    encoded = io.BytesIO()
    Image.fromarray(np.moveaxis(pixels, 0, 2)).save(encoded, format="WEBP", quality=90, method=1)
    return encoded.getvalue()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profile", choices=PROFILES)
    parser.add_argument("root", type=Path)
    parser.add_argument("--workers", type=int, choices=(1, 2, 4), default=2)
    args = parser.parse_args()
    profile = PROFILES[args.profile]
    bounds, factor = profile["bounds"], profile["factor"]
    work = args.root / "work" / args.profile
    work.mkdir(parents=True, exist_ok=True)
    lock = (work / "build.lock").open("a")
    fcntl.flock(lock, fcntl.LOCK_EX)
    if (args.root / "maps" / (args.profile + ".pmtiles")).exists():
        print("Completed archive already exists; verify it before use", flush=True)
        return
    catalog = work / "sources.json"
    if not catalog.exists():
        r = get(
            API,
            params={
                "collections": "orthos-phase3",
                "bbox": ",".join(map(str, bounds)),
                "limit": 1000,
            },
        ).json()
        if any(link["rel"] == "next" for link in r.get("links", [])):
            raise RuntimeError("Unexpected pagination: narrow the region or implement paging")
        if not r.get("features"):
            raise RuntimeError("No imagery available")
        catalog.write_text(json.dumps(r))
    features = sorted(
        json.loads(catalog.read_text())["features"],
        key=lambda item: item["properties"]["datetime"],
        reverse=True,
    )
    tiles = []
    print(args.profile, "source tiles", len(features), "factor", factor, flush=True)

    def prepare(pair):
        i, feature = pair
        dest = work / (feature["id"] + ".rgb.tif")
        if dest.exists():
            return str(dest)
        if shutil.disk_usage(args.root).free < 40 * 1024**3:
            raise RuntimeError("Staging reserve below 40 GiB; stop before disk exhaustion")
        url = feature["assets"]["data"]["href"]
        # Full-resolution core tiles are downloaded once; overview reads elsewhere
        # use COG ranges. The upstream source sees only a fixed public region.
        if factor == 1:
            source = work / feature["id"]
            if not source.exists():
                _downloader.download(url, source)
            url = str(source)
        with rasterio.open(url) as src:
            if src.crs.to_epsg() != 3089 or not math.isclose(src.res[0], 0.25):
                raise RuntimeError("Unexpected imagery projection or native resolution")
            height, width = math.ceil(src.height / factor), math.ceil(src.width / factor)
            transform = src.transform * src.transform.scale(src.width / width, src.height / height)
            options = dict(
                driver="GTiff",
                width=width,
                height=height,
                count=3,
                dtype="uint8",
                crs=src.crs,
                transform=transform,
                tiled=True,
                blockxsize=512,
                blockysize=512,
                compress="JPEG",
                jpeg_quality=92,
                photometric="YCBCR",
                BIGTIFF="IF_SAFER",
            )
            partial = dest.with_suffix(".part")
            with rasterio.open(partial, "w", **options) as dst:
                if factor > 1:
                    data = src.read(
                        [1, 2, 3], out_shape=(3, height, width), resampling=Resampling.average
                    )
                    dst.write(data)
                else:
                    for _, window in dst.block_windows(1):
                        dst.write(src.read([1, 2, 3], window=window), window=window)
            partial.rename(dest)
        print("prepared", i + 1, "/", len(features), flush=True)
        return str(dest)

    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
        tiles = list(pool.map(prepare, enumerate(features)))
    mosaic = work / "mosaic.tif"
    if not mosaic.exists():
        projected = transform_bounds("EPSG:4326", "EPSG:3089", *bounds, densify_pts=21)
        partial = work / "mosaic.part.tif"
        merge(
            tiles,
            bounds=projected,
            mem_limit=48,
            dst_path=str(partial),
            dst_kwds=dict(
                tiled=True,
                blockxsize=512,
                blockysize=512,
                compress="JPEG",
                jpeg_quality=92,
                photometric="YCBCR",
                BIGTIFF="YES",
            ),
        )
        partial.rename(mosaic)
    with rasterio.open(mosaic, "r+") as src:
        if not src.overviews(1):
            src.build_overviews([2, 4, 8, 16, 32, 64, 128, 256], Resampling.average)
    output = args.root / "maps" / (args.profile + ".pmtiles")
    partial = output.with_suffix(".partial")
    indexes = []
    for z in range(7, profile["maxzoom"] + 1):
        indexes.extend((zxy_to_tileid(t.z, t.x, t.y), t) for t in mercantile.tiles(*bounds, z))
    indexes.sort(key=lambda x: x[0])
    print("rendering", len(indexes), "tiles", flush=True)
    with rasterio.open(mosaic) as src:
        with partial.open("wb") as out:
            writer = Writer(out)
            for i, (tile_id, tile) in enumerate(indexes):
                encoded = render_tile(src, tile)
                writer.write_tile(tile_id, encoded)
                if i % 5000 == 0:
                    print("rendered", i, "/", len(indexes), flush=True)
            writer.finalize(
                dict(
                    tile_type=TileType.WEBP,
                    tile_compression=Compression.NONE,
                    min_lon_e7=int(bounds[0] * 1e7),
                    min_lat_e7=int(bounds[1] * 1e7),
                    max_lon_e7=int(bounds[2] * 1e7),
                    max_lat_e7=int(bounds[3] * 1e7),
                    center_zoom=12,
                    center_lon_e7=int((bounds[0] + bounds[2]) * 5e6),
                    center_lat_e7=int((bounds[1] + bounds[3]) * 5e6),
                ),
                dict(
                    name=args.profile,
                    tile_size=512,
                    attribution="Kentucky Division of Geographic Information / KyFromAbove",
                    source="KyFromAbove orthos-phase3",
                    bounds=bounds,
                    source_pixel_m=0.0762001524,
                    stored_pixel_m=0.0762001524 * factor,
                    dates=sorted({f["properties"]["datetime"] for f in features}),
                ),
            )
    partial.rename(output)
    print("completed", output.name, output.stat().st_size, flush=True)


if __name__ == "__main__":
    # Resource limits belong to the build, not the production dashboard.
    os.environ["CPL_VSIL_CURL_CHUNK_SIZE"] = "4194304"
    os.environ["CPL_VSIL_CURL_CACHE_SIZE"] = "67108864"
    os.environ["GDAL_DISABLE_READDIR_ON_OPEN"] = "EMPTY_DIR"
    os.environ["GDAL_HTTP_MAX_RETRY"] = "3"
    os.environ["GDAL_HTTP_RETRY_DELAY"] = "2"
    with rasterio.Env(GDAL_CACHEMAX=64 * 1024 * 1024, GDAL_NUM_THREADS="1"):
        main()
