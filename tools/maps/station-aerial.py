"""Publish only completed public aerial builds into an existing local map catalog."""

import argparse
import fcntl
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import mercantile
from PIL import Image
from pmtiles.reader import Reader, all_tiles
from pmtiles.tile import TileType

TITLE = {
    "georgetown-aerial": "Georgetown native-detail aerial",
    "lexington-aerial": "Central Lexington native-detail aerial",
    "bluegrass-aerial": "Georgetown–Lexington aerial corridor",
}


def inspect_archive(path, name):
    corridor = name == "bluegrass-aerial"
    zoom = 18 if corridor else 20
    with path.open("rb") as archive:

        def read(offset, length):
            return os.pread(archive.fileno(), length, offset)

        reader = Reader(read)
        header, meta = reader.header(), reader.metadata()
        bounds = meta["bounds"]
        if not (
            header["tile_type"] == TileType.WEBP
            and header["max_zoom"] == zoom
            and header["min_zoom"] == 7
            and meta["tile_size"] == 512
            and meta["name"] == name
            and meta["source"] == "KyFromAbove orthos-phase3"
            and meta["stored_pixel_m"] == 0.0762001524 * (4 if corridor else 1)
            and -89.72 <= bounds[0] < bounds[2] <= -81.95
            and 36.48 <= bounds[1] < bounds[3] <= 39.16
        ):
            raise ValueError("Unexpected regional imagery metadata")
        expected = sum(1 for z in range(7, zoom + 1) for _ in mercantile.tiles(*bounds, z))
        count = 0
        for (_, _, _), raw in all_tiles(read):
            if (
                raw[:4] != b"RIFF"
                or raw[8:12] != b"WEBP"
                or int.from_bytes(raw[4:8], "little") + 8 != len(raw)
            ):
                raise ValueError("Damaged WebP record")
            count += 1
        if count != expected:
            raise ValueError("Incomplete tile set")
        for z in range(7, zoom + 1):
            x, y, _ = mercantile.tile((bounds[0] + bounds[2]) / 2, (bounds[1] + bounds[3]) / 2, z)
            with Image.open(io.BytesIO(reader.get(z, x, y))) as image:
                image.load()
                if image.size != (512, 512) or not image.getbbox():
                    raise ValueError("Missing center imagery")
        archive.seek(0)
        digest = hashlib.file_digest(archive, "sha256").hexdigest()
    return dict(
        title=TITLE[name],
        kind="aerial",
        bounds=bounds,
        minzoom=7,
        maxzoom=zoom,
        tile_size=512,
        source="https://registry.opendata.aws/kyfromabove/",
        attribution="Kentucky Division of Geographic Information / KyFromAbove",
        resolution="1-foot preparation sampling" if corridor else "3-inch input sampling",
        data_date=", ".join(meta["dates"]),
        description="Historical WebP imagery. Sampling does not establish position accuracy.",
        sha256=digest,
        bytes=path.stat().st_size,
    )


def publish(source, directory, profile):
    entry = inspect_archive(source, profile)
    with (directory / ".catalog.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        manifest = directory / "manifest.json"
        catalog = json.loads(manifest.read_text())
        target = directory / source.name
        if target.exists():
            if not target.samefile(source):
                raise FileExistsError("Preserve existing map release")
        else:
            os.link(source, target)
        catalog[profile] = entry
        with tempfile.NamedTemporaryFile("w", dir=directory, delete=False) as tmp:
            json.dump(catalog, tmp, indent=2, allow_nan=False)
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp.name, manifest)
    print("Published", profile, entry["bytes"], entry["sha256"], flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profile", choices=TITLE)
    parser.add_argument("work", type=Path)
    parser.add_argument("maps", type=Path)
    args = parser.parse_args()
    if not (args.maps / "manifest.json").is_file() or not args.work.is_dir():
        parser.error("Existing staging directory and map catalog required")
    if args.profile == "bluegrass-aerial":
        publish(args.work / "maps" / "bluegrass-aerial.pmtiles", args.maps, args.profile)
        return
    # The full native source sets are large. Keep only one temporary set at a time.
    with (args.work / ".native.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if (args.maps / (args.profile + ".pmtiles")).exists():
            raise FileExistsError("Profile already present")
        with tempfile.TemporaryDirectory(dir=args.work.resolve()) as tmp:
            root = Path(tmp)
            (root / "maps").mkdir()
            subprocess.run(
                [
                    sys.executable,
                    str(Path(__file__).with_name("build-aerial.py")),
                    args.profile,
                    tmp,
                    "--reserve-gib",
                    "40",
                    "--workers",
                    "1",
                    "--render-workers",
                    "2",
                ],
                check=True,
                env=dict(os.environ, TMPDIR=tmp),
            )
            publish(root / "maps" / (args.profile + ".pmtiles"), args.maps, args.profile)


if __name__ == "__main__":
    os.umask(0o077)
    main()
