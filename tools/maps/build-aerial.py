#!/usr/bin/env python3
"""Build bounded, public KY imagery archives offline; never reads MeshDeck node positions.

Build environment: rasterio 1.4.3, Pillow 11.3.0, requests 2.32.5,
mercantile 1.2.1, pmtiles 3.7.0. Use a staging disk, not the service process.
"""

import argparse
import concurrent.futures
import fcntl
import heapq
import importlib.util
import io
import itertools
import json
import math
import multiprocessing
import os
import re
import shutil
import tempfile
import time
import xml.etree.ElementTree as ET
from collections import deque
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlparse

import mercantile
import numpy as np
import rasterio
import requests
from PIL import Image
from pmtiles.reader import Reader, all_tiles
from pmtiles.tile import Compression, TileType, zxy_to_tileid
from pmtiles.writer import Writer
from rasterio.enums import ColorInterp, Resampling
from rasterio.merge import merge
from rasterio.transform import from_bounds
from rasterio.vrt import WarpedVRT
from rasterio.warp import transform_bounds
from rasterio.windows import Window

_spec = importlib.util.spec_from_file_location(
    "range_download", Path(__file__).with_name("range-download.py")
)
_downloader = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_downloader)

PROFILES = {
    "bluegrass-aerial": {"bounds": [-84.72, 37.95, -84.35, 38.31], "factor": 4, "maxzoom": 18},
    # Lexington fills out already downloaded source tiles; no additional sources needed.
    "lexington-aerial": {
        "bounds": [-84.548, 38.005, -84.455, 38.156], "factor": 1, "maxzoom": 20,
    },
    # One statute mile out from each edge of the original Georgetown rectangle.
    "georgetown-aerial": {
        "bounds": [-84.6384246348, 38.1555268416, -84.4715753652, 38.3044731584],
        "factor": 1, "maxzoom": 20,
    },
}
API = "https://spved5ihrl.execute-api.us-west-2.amazonaws.com/search"


def source_name(feature):
    name = feature.get("id")
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,160}", name):
        raise ValueError("STAC source ID must be a plain local filename")
    return name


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


def imagery_url(feature):
    """STAC asset keys changed between 2023 and 2024; identify imagery by its role."""
    candidates = [
        a
        for a in feature["assets"].values()
        if "data" in a.get("roles", []) and a.get("type", "").startswith("image/tiff")
    ]
    if len(candidates) != 1:
        raise ValueError("Expected exactly one GeoTIFF data asset")
    url = candidates[0]["href"]
    parsed = urlparse(url)
    if (
        parsed.scheme != "https"
        or parsed.hostname != "kyfromabove.s3.us-west-2.amazonaws.com"
        or not parsed.path.startswith("/imagery/orthos/Phase3/")
    ):
        raise ValueError("Imagery must come from the expected public Phase 3 bucket")
    return url


@contextmanager
def tile_grid(src, tiles):
    """Share an aligned virtual raster across a batch of tiles at one zoom."""
    z = tiles[0].z
    if any(t.z != z for t in tiles):
        raise ValueError("One zoom level is required")
    minx, miny = min(t.x for t in tiles), min(t.y for t in tiles)
    maxx, maxy = max(t.x for t in tiles), max(t.y for t in tiles)
    northwest = mercantile.xy_bounds(mercantile.Tile(minx, miny, z))
    southeast = mercantile.xy_bounds(mercantile.Tile(maxx, maxy, z))
    width, height = (maxx - minx + 1) * 512, (maxy - miny + 1) * 512
    with WarpedVRT(
        src,
        crs="EPSG:3857",
        transform=from_bounds(
            northwest.left, southeast.bottom, southeast.right, northwest.top, width, height
        ),
        width=width,
        height=height,
        add_alpha=ColorInterp.alpha not in src.colorinterp,
        resampling=Resampling.bilinear,
        warp_mem_limit=32,
    ) as vrt:
        yield vrt, minx, miny


def render_grid_tile(vrt, tile, minx, miny):
    pixels = vrt.read(
        [1, 2, 3, vrt.count],
        window=Window((tile.x - minx) * 512, (tile.y - miny) * 512, 512, 512),
    )
    encoded = io.BytesIO()
    Image.fromarray(np.moveaxis(pixels, 0, 2)).save(encoded, format="WEBP", quality=90, method=1)
    return encoded.getvalue()


def render_tile(src, tile):
    """Small single-tile validation helper using the same aligned grid as the build."""
    with tile_grid(src, [tile]) as (vrt, minx, miny):
        return render_grid_tile(vrt, tile, minx, miny)


def render_batch(task):
    """Each spawned worker owns its raster handles; only the parent writes the archive."""
    mosaic, batch = task
    with rasterio.Env(
        GDAL_CACHEMAX=64 * 1024 * 1024,
        GDAL_NUM_THREADS="1",
        GDAL_MAX_DATASET_POOL_SIZE="8",
    ):
        with rasterio.open(mosaic) as src:
            box = mercantile.xy_bounds(batch[0][1])
            left, bottom, right, top = transform_bounds("EPSG:3857", src.crs, *box)
            desired = min((right - left) / src.res[0], (top - bottom) / src.res[1]) / 512
            level = max(
                (i for i, factor in enumerate(src.overviews(1)) if factor <= desired),
                default=-1,
            )
        # Rasterio's custom WarpedVRT does not select source overviews for us.
        # Explicit selection prevents a whole native-resolution region being read
        # for a low-zoom tile, and preserves native pixels at the fine zooms.
        with rasterio.open(mosaic, overview_level=level) as src:
            with tile_grid(src, [tile for _, tile in batch]) as (vrt, minx, miny):
                return [
                    (tile_id, render_grid_tile(vrt, tile, minx, miny)) for tile_id, tile in batch
                ]


def render_ordered(mosaic, indexes, workers):
    """Bound queued pixels/results, preserve tile order and propagate any worker failure."""

    def tasks():
        for _, group in itertools.groupby(indexes, key=lambda item: item[1].z):
            while batch := list(itertools.islice(group, 64)):
                yield str(mosaic), batch

    if workers == 1:
        for task in tasks():
            yield from render_batch(task)
        return
    with concurrent.futures.ProcessPoolExecutor(
        max_workers=workers, mp_context=multiprocessing.get_context("spawn")
    ) as pool:
        remaining = iter(tasks())
        pending = deque(
            pool.submit(render_batch, task) for task in itertools.islice(remaining, workers * 2)
        )
        while pending:
            yield from pending.popleft().result()
            if (task := next(remaining, None)) is not None:
                pending.append(pool.submit(render_batch, task))


def safely_inside(tile, bounds):
    """Reuse only whole interior tiles, leaving a four-pixel interpolation margin."""
    box = mercantile.bounds(tile)
    dx, dy = (box.east - box.west) / 128, (box.north - box.south) / 128
    return (
        bounds[0] < box.west - dx and bounds[1] < box.south - dy
        and bounds[2] > box.east + dx and bounds[3] > box.north + dy
    )


def expanded_tiles(mosaic, indexes, workers, archive, profile, dates):
    """Copy unchanged interior WebP bytes; render new edges and all shared overviews.

    A verified earlier archive is optional. It must use the same imagery generation
    and encoding. Missing/duplicate/out-of-order tiles fail before publication.
    """
    if archive is None:
        yield from render_ordered(mosaic, indexes, workers)
        return
    with archive.open("rb") as source:
        def read(offset, length):
            return os.pread(source.fileno(), length, offset)

        reader = Reader(read)
        header, meta = reader.header(), reader.metadata()
        bounds = meta.get("bounds", [])
        if (
            header["tile_type"] != TileType.WEBP
            or header["tile_compression"] != Compression.NONE
            or meta.get("name") != profile
            or meta.get("source") != "KyFromAbove orthos-phase3"
            or meta.get("tile_size") != 512
            or meta.get("dates") != dates
            or meta.get("stored_pixel_m") != 0.0762001524 * PROFILES[profile]["factor"]
            or len(bounds) != 4
            or not all(type(v) in (int, float) and math.isfinite(v) for v in bounds)
            or not (-180 <= bounds[0] < bounds[2] <= 180 and -90 <= bounds[1] < bounds[3] <= 90)
        ):
            raise ValueError("Reuse archive does not match the imagery profile and generation")
        reusable = {
            ident for ident, tile in indexes
            if header["min_zoom"] <= tile.z <= header["max_zoom"] and safely_inside(tile, bounds)
        }
        fresh = [(ident, tile) for ident, tile in indexes if ident not in reusable]
        print("reuse", len(reusable), "interior tiles; render", len(fresh), flush=True)

        def existing():
            for (z, x, y), payload in all_tiles(read):
                ident = zxy_to_tileid(z, x, y)
                if ident in reusable:
                    yield ident, payload

        combined = heapq.merge(
            existing(), render_ordered(mosaic, fresh, workers), key=lambda x: x[0]
        )
        for (expected, _), (ident, payload) in zip(indexes, combined, strict=True):
            if expected != ident:
                raise ValueError("Reuse archive tile sequence is incomplete or out of order")
            yield ident, payload


def require_space(path, reserve_gib, additional=0):
    if shutil.disk_usage(path).free < reserve_gib * 1024**3 + additional:
        raise RuntimeError(f"Build would breach the {reserve_gib:g} GiB free-space reserve")


def native_mosaic(paths, bounds, output):
    """Reference original local COGs without recompressing or copying their pixels."""
    with rasterio.open(paths[0]) as first:
        crs, resolution = first.crs, first.res[0]
        anchor_x, anchor_y = first.transform.c, first.transform.f
    west, south, east, north = transform_bounds("EPSG:4326", crs, *bounds, densify_pts=21)
    left = anchor_x + math.floor((west - anchor_x) / resolution) * resolution
    top = anchor_y + math.ceil((north - anchor_y) / resolution) * resolution
    width, height = math.ceil((east - left) / resolution), math.ceil((top - south) / resolution)
    root = ET.Element("VRTDataset", rasterXSize=str(width), rasterYSize=str(height))
    ET.SubElement(root, "SRS").text = crs.to_wkt()
    ET.SubElement(root, "GeoTransform").text = f"{left}, {resolution}, 0, {top}, 0, {-resolution}"
    records, overviews = [], None
    # VRT paints later sources last; the catalog is newest first.
    for path in reversed(paths):
        with rasterio.open(path) as src:
            if (
                src.crs != crs
                or any(not math.isclose(r, resolution, rel_tol=1e-10) for r in src.res)
                or src.transform.b
                or src.transform.d
                or src.transform.e >= 0
                or src.count < 3
                or src.dtypes[:3] != ("uint8",) * 3
            ):
                raise ValueError("Mosaic sources must share one north-up RGB byte grid")
            x, y = (src.bounds.left - left) / resolution, (top - src.bounds.top) / resolution
            if abs(x - round(x)) > 1e-5 or abs(y - round(y)) > 1e-5:
                raise ValueError("Source grids are not aligned")
            records.append((Path(path).resolve(), src.width, src.height, round(x), round(y)))
            levels = set(src.overviews(1))
            overviews = levels if overviews is None else overviews & levels
    if overviews:
        ET.SubElement(root, "OverviewList").text = " ".join(map(str, sorted(overviews)))
    for band, color in enumerate(("Red", "Green", "Blue", "Alpha"), 1):
        rb = ET.SubElement(root, "VRTRasterBand", dataType="Byte", band=str(band))
        ET.SubElement(rb, "ColorInterp").text = color
        for path, w, h, x, y in records:
            node = ET.SubElement(rb, "ComplexSource" if band == 4 else "SimpleSource")
            ET.SubElement(node, "SourceFilename", relativeToVRT="0").text = str(path)
            ET.SubElement(node, "SourceBand").text = str(min(band, 3))
            ET.SubElement(node, "SrcRect", xOff="0", yOff="0", xSize=str(w), ySize=str(h))
            ET.SubElement(node, "DstRect", xOff=str(x), yOff=str(y), xSize=str(w), ySize=str(h))
            if band == 4:
                ET.SubElement(node, "ScaleRatio").text = "0"
                ET.SubElement(node, "ScaleOffset").text = "255"
    partial = output.with_suffix(".vrt.partial")
    ET.ElementTree(root).write(partial, encoding="utf-8", xml_declaration=True)
    partial.replace(output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profile", choices=PROFILES)
    parser.add_argument("root", type=Path)
    parser.add_argument("--bounds",nargs=4,type=float)
    parser.add_argument("--workers", type=int, choices=(1, 2, 4), default=2)
    parser.add_argument("--render-workers", type=int, choices=(1, 2, 4), default=2)
    parser.add_argument(
        "--reuse-archive", type=Path, help="Verified same-generation earlier archive"
    )
    parser.add_argument("--reserve-gib", type=float, default=80, help="Minimum free build space")
    parser.add_argument(
        "--prepare-only", action="store_true", help="Download/validate sources only"
    )
    args = parser.parse_args()
    if not math.isfinite(args.reserve_gib) or args.reserve_gib < 1:
        parser.error("--reserve-gib must be a finite positive number")
    profile = PROFILES[args.profile]
    bounds, factor = profile["bounds"], profile["factor"]
    if args.bounds:
        w,s,e,n=args.bounds
        if not (-89.72<=w<e<=-81.95 and 36.48<=s<n<=39.16):parser.error("Kentucky bounds required")
        bounds=args.bounds
    work = args.root / "work" / args.profile
    work.mkdir(parents=True, exist_ok=True)
    if work.stat().st_dev != Path(tempfile.gettempdir()).stat().st_dev:
        parser.error("Set TMPDIR to the staging filesystem to budget temporary tiles")
    require_space(work, args.reserve_gib)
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
        name = source_name(feature)
        dest = work / (name + ".rgb.tif")
        if factor > 1 and dest.exists():
            return str(dest)
        require_space(work, args.reserve_gib)
        url = imagery_url(feature)
        # Full-resolution core tiles are downloaded once; overview reads elsewhere
        # use COG ranges. The upstream source sees only a fixed public region.
        if factor == 1:
            source = work / name
            if not source.exists():
                _downloader.download(url, source)
            url = str(source)
        with rasterio.open(url) as src:
            if src.crs.to_epsg() != 3089 or not math.isclose(src.res[0], 0.25):
                raise RuntimeError("Unexpected imagery projection or native resolution")
            if factor == 1:
                print("prepared", i + 1, "/", len(features), flush=True)
                return str(source)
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
    if args.prepare_only:
        print("Source preparation complete; no archive rendered", flush=True)
        return
    mosaic = work / ("mosaic.vrt" if factor == 1 else "mosaic.tif")
    if factor == 1:
        native_mosaic(tiles, bounds, mosaic)
    elif not mosaic.exists():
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
    if factor > 1:
        with rasterio.open(mosaic, "r+") as src:
            if not src.overviews(1):
                src.build_overviews([2, 4, 8, 16, 32, 64, 128, 256], Resampling.average)
    output = args.root / "maps" / (args.profile + ".pmtiles")
    partial = output.with_suffix(".partial")
    indexes = []
    for z in range(7, profile["maxzoom"] + 1):
        indexes.extend((zxy_to_tileid(t.z, t.x, t.y), t) for t in mercantile.tiles(*bounds, z))
    indexes.sort(key=lambda x: x[0])
    dates = sorted({f["properties"]["datetime"] for f in features})
    print("rendering", len(indexes), "tiles", flush=True)
    with partial.open("wb") as out:
        writer = Writer(out)
        for rendered, (tile_id, encoded) in enumerate(
            expanded_tiles(
                mosaic, indexes, args.render_workers, args.reuse_archive, args.profile, dates
            ), 1
        ):
            writer.write_tile(tile_id, encoded)
            if rendered % 1000 == 0:
                # Finalization copies the temporary tile stream into the final archive.
                require_space(work, args.reserve_gib, writer.offset + 64 * 1024**2)
            if rendered % 5000 == 0:
                print("rendered", rendered, "/", len(indexes), flush=True)
        require_space(work, args.reserve_gib, writer.offset + 64 * 1024**2)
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
                dates=dates,
            ),
        )
        out.flush()
        os.fsync(out.fileno())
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
