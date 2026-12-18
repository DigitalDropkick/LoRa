"""Read-only local map catalog. No radio access, downloads, or arbitrary file serving."""

from __future__ import annotations

import json
import re
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, Response

MAP_NAMES = (
    "kentucky-streets",
    "kentucky-terrain-low",
    "kentucky-terrain-west",
    "kentucky-terrain-east",
    "kentucky-terrain-southwest",
    "kentucky-terrain-southeast",
    "bluegrass-aerial",
    "georgetown-aerial",
    "lexington-aerial",
)
PUBLIC_FIELDS = {
    "title",
    "description",
    "attribution",
    "source",
    "downloaded",
    "data_date",
    "bounds",
    "minzoom",
    "maxzoom",
    "resolution",
    "kind",
    "sha256",
    "tile_size",
}
MAX_RANGE = 8 * 1024 * 1024


class MapCatalog:
    def __init__(self, root: Path):
        self.root = root.resolve()

    def archive(self, name: str) -> Path | None:
        if name not in MAP_NAMES and not re.fullmatch("aerial-[a-f0-9]{16}", name):
            return None
        path = self.root / f"{name}.pmtiles"
        # Symlinks must not turn a map endpoint into a private file reader.
        if path.is_symlink() or not path.is_file() or path.resolve().parent != self.root:
            return None
        return path

    def manifest(self) -> dict:
        path = self.root / "manifest.json"
        try:
            if path.is_symlink() or path.stat().st_size > 128 * 1024:
                return {}
            result = json.loads(path.read_text())
            return result if isinstance(result, dict) else {}
        except (OSError, ValueError):
            return {}

    def public(self) -> dict:
        manifest = self.manifest()
        layers = []
        for name in (*MAP_NAMES, *(n for n in manifest if re.fullmatch("aerial-[a-f0-9]{16}", n))):
            entry = manifest.get(name)
            if not isinstance(entry, dict):
                continue
            if entry.get("nas") and name.startswith("aerial-"):
                layers.append(
                    dict(
                        {k: v for k, v in entry.items() if k in PUBLIC_FIELDS},
                        id=name,
                        url=f"/maps/nas/{name}.pmtiles",
                        bytes=entry.get("bytes", 0),
                    )
                )
                continue
            path = self.archive(name)
            if path is None:
                continue
            layers.append(
                dict(
                    {k: v for k, v in entry.items() if k in PUBLIC_FIELDS},
                    id=name,
                    url=f"/maps/{name}.pmtiles",
                    bytes=path.stat().st_size,
                )
            )
        return {"layers": layers, "local_only": True}


def map_routes(root: Path) -> APIRouter:
    catalog = MapCatalog(root)
    router = APIRouter()

    @router.get("/api/maps")
    def metadata():
        return catalog.public()

    @router.api_route("/maps/{name}.pmtiles", methods=["GET", "HEAD"])
    def archive(name: str, request: Request):
        path = catalog.archive(name)
        # Only completed archives explicitly published in the manifest are served.
        if path is None or name not in catalog.manifest():
            raise HTTPException(404)
        size = path.stat().st_size
        if request.method == "HEAD":
            return Response(headers={"Content-Length": str(size), "Accept-Ranges": "bytes"})
        # Starlette otherwise falls back to the entire file when If-Range mismatches.
        # PMTiles requests explicit ranges and compares response ETags itself.
        if "if-range" in request.headers:
            raise HTTPException(412, "Request an explicit range without If-Range")
        value = request.headers.get("range", "")
        match = re.fullmatch(r"bytes=(\d{1,20})-(\d{1,20})", value)
        if not match:
            raise HTTPException(416, "A single bounded byte range is required")
        start, end = map(int, match.groups())
        if start > end or start >= size or end - start + 1 > MAX_RANGE:
            raise HTTPException(416, headers={"Content-Range": f"bytes */{size}"})
        # FileResponse streams bounded chunks and implements normal HTTP range semantics.
        return FileResponse(path, media_type="application/vnd.pmtiles")

    return router
