"""Opt-in Google basemaps. Only map coordinates leave the station."""

import json
import os
import re
import threading
import time
from http.client import HTTPException as ProtocolError
from http.client import HTTPSConnection
from typing import Literal
from urllib.parse import urlencode

from fastapi import APIRouter, HTTPException, Query, Request, Response
from fastapi.responses import RedirectResponse

Mode = Literal["roadmap", "satellite", "hybrid"]


class GoogleTiles:
    def __init__(self, key_path, limit=500):
        self.path = key_path
        self.lock = threading.Lock()
        self.session_lock = threading.Lock()
        self.sessions = {}
        self.limit = limit
        self.day = self.used = 0

    def key(self):
        info = self.path.lstat()
        if info.st_uid != os.getuid() or info.st_mode & 0o077 or not self.path.is_file():
            raise ValueError
        key = self.path.read_text().strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{30,128}", key):
            raise ValueError
        return key

    def request(self, path, query, payload=None):
        key = self.key()
        with self.lock:
            day = int(time.time() // 86400)
            if self.day != day:
                self.day, self.used = day, 0
            if self.used >= self.limit:
                raise HTTPException(429, "Station Google request limit reached")
            self.used += 1
        conn = HTTPSConnection("tile.googleapis.com", timeout=5)
        try:
            conn.request(
                "POST" if payload else "GET",
                path + "?" + urlencode(dict(query, key=key)),
                json.dumps(payload) if payload else None,
                {"Content-Type": "application/json"},
            )
            response = conn.getresponse()
            if response.status != 200:
                raise HTTPException(502, "Google Maps unavailable")
            data = response.read(2097153)
            if len(data) > 2097152:
                raise ValueError
            return data
        finally:
            conn.close()

    def session(self, mode):
        with self.session_lock:
            token, expiry = self.sessions.get(mode, (None, 0))
            if expiry < time.time() + 120:
                payload = dict(
                    mapType="roadmap" if mode == "roadmap" else "satellite",
                    language="en-US",
                    region="US",
                )
                if mode == "hybrid":
                    payload.update(layerTypes=["layerRoadmap"], overlay=False)
                result = json.loads(self.request("/v1/createSession", {}, payload))
                token = result["session"]
                if not isinstance(token, str) or not token:
                    raise ValueError
                self.sessions[mode] = token, int(result["expiry"])
            return token

    def get(self, mode, path, **params):
        try:
            token = self.session(mode)
            data = self.request(path, dict(params, session=token))
            if path == "/tile/v1/viewport":
                credit = json.loads(data)["copyright"]
                if not isinstance(credit, str) or not credit.strip():
                    raise ValueError
                return {"credit": credit}
            if data.startswith(b"\xff\xd8\xff"):
                kind = "jpeg"
            elif data.startswith(b"\x89PNG\r\n\x1a\n"):
                kind = "png"
            elif data[:4] == b"RIFF" and data[8:12] == b"WEBP":
                kind = "webp"
            else:
                raise ValueError
            return Response(
                data, media_type="image/" + kind, headers={"Cache-Control": "private, no-store"}
            )
        except (OSError, ProtocolError, ValueError, KeyError, TypeError, OverflowError):
            raise HTTPException(503, "Online maps unavailable") from None


def google_routes(key_path):
    google = GoogleTiles(key_path)
    router = APIRouter()

    def check(request):
        # Prevent cross-site embedding or accidental scans from spending quota.
        if (
            request.headers.get("x-meshdeck-map") != "1"
            or request.headers.get("sec-fetch-site", "same-origin") != "same-origin"
        ):
            raise HTTPException(403)

    @router.get("/google/legal/{page}")
    def legal(page: Literal["terms", "privacy"]):
        # Explicit user navigation only. No third-party resources load on page view.
        return RedirectResponse(
            "https://policies.google.com/privacy"
            if page == "privacy"
            else "https://maps.google.com/help/terms_maps/"
        )

    @router.get("/api/google/available")
    def available():
        try:
            google.key()
            return {"enabled": True}
        except (OSError, ValueError):
            return {"enabled": False}

    @router.get("/google/{mode}/viewport")
    def viewport(
        mode: Mode,
        request: Request,
        zoom: int = Query(ge=0, le=22),
        north: float = Query(gt=-90, lt=90),
        south: float = Query(gt=-90, lt=90),
        west: float = Query(gt=-180, lt=180),
        east: float = Query(gt=-180, lt=180),
    ):
        check(request)
        if north <= south:
            raise HTTPException(400)
        return google.get(
            mode, "/tile/v1/viewport", zoom=zoom, north=north, south=south, east=east, west=west
        )

    @router.get("/google/{mode}/{z}/{x}/{y}")
    def tile(mode: Mode, z: int, x: int, y: int, request: Request):
        check(request)
        if not (0 <= z <= 22 and 0 <= x < 2**z and 0 <= y < 2**z):
            raise HTTPException(404)
        return google.get(mode, f"/v1/2dtiles/{z}/{x}/{y}")

    router.usage = google
    return router
