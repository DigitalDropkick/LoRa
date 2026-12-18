"""Read-only Kentucky PMTiles proxy. Only the station config can specify a peer."""

import json
import re
from functools import lru_cache
from http.client import HTTPConnection
from http.client import HTTPException as UpstreamError
from ipaddress import IPv4Address
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request, Response

from meshdeck.maps import MAX_RANGE, PUBLIC_FIELDS

LAYERS = json.loads(Path(__file__).with_name("kentucky.json").read_text())


def nas_routes(peer):
    host = str(IPv4Address(peer))
    router = APIRouter()

    def fetch(path, start=None, end=None):
        conn = HTTPConnection(host, 9786, timeout=4)
        try:
            headers = {} if start is None else {"Range": f"bytes={start}-{end}"}
            conn.request("GET", path, headers=headers)
            response = conn.getresponse()
            if start is None:
                if response.status != 200:
                    raise HTTPException(503)
                return json.loads(response.read(16384))
            region = response.getheader("Content-Range", "")
            match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", region)
            if response.status != 206 or not match:
                raise HTTPException(503)
            first, last, size = map(int, match.groups())
            data = response.read(end - start + 1)
            if first != start or last != min(end, size - 1) or len(data) != last - start + 1:
                raise HTTPException(503)
            return data, region, response.getheader("ETag", "")
        except (OSError, UpstreamError, ValueError):
            raise HTTPException(503) from None
        finally:
            conn.close()

    cached = lru_cache(maxsize=128)(fetch)
    versions = {}

    @router.get("/api/maps/kentucky")
    def metadata():
        sizes = fetch("/catalog")
        if not isinstance(sizes, dict) or not sizes.get("kentucky-streets"):
            raise HTTPException(503)
        if sizes != versions:
            cached.cache_clear()
            versions.clear()
            versions.update(sizes)
        return {
            "layers": [
                dict(
                    {k: v for k, v in item.items() if k in PUBLIC_FIELDS},
                    id=name,
                    url=f"/maps/nas/{name}.pmtiles",
                    bytes=sizes[name],
                )
                for name, item in LAYERS.items()
                if type(sizes.get(name)) is int and sizes[name] > 0
            ]
        }

    @router.get("/maps/nas/{name}.pmtiles")
    def archive(name: str, request: Request):
        if name not in LAYERS and not re.fullmatch("aerial-[a-f0-9]{16}", name):
            raise HTTPException(404)
        match = re.fullmatch(r"bytes=([0-9]{1,20})-([0-9]{1,20})", request.headers.get("range", ""))
        if not match or "if-range" in request.headers:
            raise HTTPException(416)
        start, end = map(int, match.groups())
        if not start <= end < start + MAX_RANGE:
            raise HTTPException(416)
        get = cached if end - start < 262144 else fetch
        data, region, etag = get("/" + name, start, end)
        return Response(
            data,
            206,
            media_type="application/vnd.pmtiles",
            headers={"Accept-Ranges": "bytes", "Content-Range": region, "ETag": etag},
        )

    return router
