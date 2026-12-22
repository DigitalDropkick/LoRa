"""Local SRTM path screening. Coordinates are latitude then longitude."""

import math
import mmap
import struct
from functools import lru_cache


def offset(origin, p):
    return (
        (p[1] - origin[1]) * 111.2 * math.cos(math.radians(origin[0])),
        (p[0] - origin[0]) * 111.2,
    )


def distance(origin, p):
    return math.hypot(*offset(origin, p))


def bearing(origin, p):
    return math.degrees(math.atan2(*offset(origin, p))) % 360


def project(origin, az, km):
    r = math.radians(az)
    return (
        origin[0] + km * math.cos(r) / 111.2,
        origin[1] + km * math.sin(r) / (111.2 * math.cos(math.radians(origin[0]))),
    )


class Terrain:
    def __init__(self, folder):
        self.folder = folder

        self.tile = lru_cache(maxsize=8)(self.tile)

    def tile(self, y, x):
        path = self.folder / f"N{y:02d}W{-x:03d}.hgt"
        try:
            with path.open("rb") as f:
                if path.stat().st_size == 3601**2 * 2:
                    return mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
        except OSError:
            return None

    def height(self, p):
        y, x = map(math.floor, p)
        tile = self.tile(y, x)
        if tile is None:
            return None
        i = round((y + 1 - p[0]) * 3600) * 3601 + round((p[1] - x) * 3600)
        z = struct.unpack_from(">h", tile, 2 * i)[0]
        return None if z == -32768 else z

    def clearance(self, a, b, ha=8, hb=8):
        za, zb = self.height(a), self.height(b)
        if za is None or zb is None:
            return None
        d = distance(a, b) * 1000
        steps = max(2, math.ceil(d / 30))
        margin = math.inf
        for i in range(1, steps):
            t = i / steps
            z = self.height((a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])))
            if z is None:
                return None
            bulge = d * d * t * (1 - t) / (2 * 6371000 * 4 / 3)
            fresnel = 0.6 * math.sqrt(0.328 * d * t * (1 - t))
            margin = min(margin, (za + ha) * (1 - t) + (zb + hb) * t - z - bulge - fresnel)
            if margin < 0:
                return margin
        return margin


def sites(terrain, origin, anchors, lex=(38.04, -84.50)):
    """Prefer distant clear paths with clear onward paths to observed nodes."""
    for label, az in [("South", bearing(origin, lex)), ("North", 0), ("East", 90), ("West", 270)]:
        choices = []
        for mast in (8, 15, 24):
            for delta in range(-20, 21, 2):
                for step in range(2, 73):
                    p = project(origin, az + delta, step / 4)
                    m = terrain.clearance(origin, p, 8, mast)
                    if m is None or m < 0:
                        continue
                    # One outward link per independently located cluster.
                    onward = set()
                    for other in anchors:
                        if distance(other, p) < 0.75 or distance(other, p) > 18:
                            continue
                        if distance(origin, other) < step / 4 + 0.5:
                            continue
                        if abs((bearing(origin, other) - az + 180) % 360 - 180) > 45:
                            continue
                        if (terrain.clearance(p, other, mast, 4) or -1) > 0:
                            onward.add(tuple(round(x, 2) for x in other))
                    score = (
                        step / 4 * math.cos(math.radians(delta))
                        + min(3, len(onward)) * 1.25
                        + min(m, 4) * 0.25
                    )
                    choices.append((score, step / 4, p, len(onward), m, mast))
            if choices and any(c[3] and c[4] >= 2 for c in choices):
                break
        preferred = max(choices, key=lambda c: (c[4] >= 2, bool(c[3]), c[0], -c[-1]), default=None)
        edge = max(choices, key=lambda c: (bool(c[3]), c[0], -c[-1]), default=None)
        yield label, preferred, edge
