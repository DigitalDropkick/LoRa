"""Fetch public, revision-pinned map fonts/sprites at build time, never in the dashboard."""

import concurrent.futures
import hashlib
import json
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2] / "src/meshdeck/web_assets/vendor/maps"
REV = Path(__file__).with_name("assets-revision.txt").read_text().strip()
BASE = f"https://raw.githubusercontent.com/protomaps/basemaps-assets/{REV}/"
FILES = [
    f"fonts/{font}/{i}-{i + 255}.pbf"
    for font in ("Noto Sans Regular", "Noto Sans Medium", "Noto Sans Italic")
    for i in range(0, 65536, 256)
]
FILES += [
    f"sprites/v4/{theme}{density}.{ext}"
    for theme in ("dark", "light")
    for density in ("", "@2x")
    for ext in ("json", "png")
]


def fetch(name):
    destination = ROOT / name.replace("sprites/v4/", "sprites/")
    destination.parent.mkdir(parents=True, exist_ok=True)
    url = BASE + urllib.request.quote(name)
    if not destination.exists():
        for attempt in range(3):
            try:
                with urllib.request.urlopen(url, timeout=60) as response:
                    destination.write_bytes(response.read())
                break
            except OSError:
                if attempt == 2:
                    raise
    return str(destination.relative_to(ROOT)), hashlib.sha256(destination.read_bytes()).hexdigest()


with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
    hashes = dict(pool.map(fetch, FILES))
(ROOT / "asset-hashes.json").write_text(json.dumps(hashes, indent=2) + "\n")
print(f"Verified {len(hashes)} assets from {REV}")
