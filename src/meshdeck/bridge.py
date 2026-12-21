"""Bounded terrain screening. All positions are private, unverified planning inputs."""

import math
import time
from functools import lru_cache

from meshdeck import terrain
from meshdeck.terrain import EARTH_RADIUS_M, _great_circle_distance_m, line_of_sight


def destination(origin, bearing, km):
    lat, lon = map(math.radians, origin)
    angle = math.radians(bearing)
    d = km * 1000 / EARTH_RADIUS_M
    y = math.asin(math.sin(lat) * math.cos(d) + math.cos(lat) * math.sin(d) * math.cos(angle))
    x = lon + math.atan2(
        math.sin(angle) * math.sin(d) * math.cos(lat), math.cos(d) - math.sin(lat) * math.sin(y)
    )
    return math.degrees(y), (math.degrees(x) + 180) % 360 - 180


def bearing(a, b):
    y, x = map(math.radians, a)
    v, u = map(math.radians, b)
    return (
        math.degrees(
            math.atan2(
                math.sin(u - x) * math.cos(v),
                math.cos(y) * math.sin(v) - math.sin(y) * math.cos(v) * math.cos(u - x),
            )
        )
        % 360
    )


def obstacle_check(directory):
    """Reject only definite failures at actual profile samples. Never certify a leg here."""

    @lru_cache(maxsize=4)
    def tile(name):
        return terrain._read_verified_tile(directory, name)

    @lru_cache(maxsize=2048)
    def ground(point):
        raw = tile(terrain.tile_name_for(*point))
        return terrain._tile_sample(raw, *point) if raw else None

    def blocked(a, b, distance):
        first, last = ground(a[0]), ground(b[0])
        if first is None or last is None:
            return False
        count = terrain.sample_count_for_distance(distance)
        length = round(distance, 2)
        for frac in (0.5, 0.1, 0.9, 0.25, 0.75, 0.04, 0.96, 0.375, 0.625, 0.015, 0.985):
            t = round(frac * count) / count
            point = terrain._interpolate_point(a[0], b[0], t)
            elevation = ground(point)
            if elevation is None:
                return False
            x = round(distance * t, 2)
            y = length - x
            sight = first + a[1] + (last + b[1] - first - a[1]) * x / length
            bulge = x * y / (2 * terrain.EFFECTIVE_EARTH_RADIUS_M)
            radius = math.sqrt(
                terrain.SPEED_OF_LIGHT * x * y / (terrain.DEFAULT_FREQ_MHZ * 1e6 * length)
            )
            if sight - elevation - bulge - 0.6 * radius < -0.01:
                return True
        return False

    return blocked


class Screen:
    def __init__(self, directory, start, start_height, mast, end_height, limit, observed):
        self.start, self.mast, self.end_height = (start, start_height), mast, end_height
        self.limit = limit
        self.blocked = obstacle_check(directory)
        self.observed = observed
        self.missing = 0
        self.checked = 0

        @lru_cache(maxsize=4096)
        def leg(a, b):
            distance = _great_circle_distance_m(a[0], b[0]) / 1000
            if distance > limit + 1e-6:
                return dict(verdict="over limit", km=round(distance, 2), margin=None)
            self.checked += 1
            result = line_of_sight(
                a[0], b[0], terrain_dir=directory, height_a_m=a[1], height_b_m=b[1]
            )
            if result["verdict"] == "unknown":
                self.missing += 1
            worst = result.get("worst_fresnel_point") or {}
            return dict(
                verdict=result["verdict"],
                km=round(distance, 2),
                margin=worst.get("fresnel_60_margin_m"),
            )

        self.leg = leg

    def chain(self, points, finish=False):
        """Check each selected leg, retaining the first failure for end-to-end status."""
        previous = self.start
        legs = []
        broken = None
        for index, point in enumerate(points, 1):
            if _great_circle_distance_m(previous[0], point) < 50:
                raise ValueError(f"Site {index} must be at least 50 m from its predecessor.")
            stop = (point, self.end_height if finish and index == len(points) else self.mast)
            link = self.leg(previous, stop)
            if broken is None and link["verdict"] != "clear":
                broken = index
            legs.append(dict(point=point, height=stop[1], reachable=broken is None, **link))
            previous = stop
        return dict(chain=legs, first_break=broken)

    def _connect(self, end, sites):
        """Bidirectional BFS. Complete a whole depth before choosing the best join."""
        deadline = time.monotonic() + 70
        left = (0, {self.start: (math.inf, 0, [self.start])})
        right = (0, {end: (math.inf, 0, [end])})
        unseen = {(point, self.mast) for point in sites}

        def extend(prefix, target, reverse):
            margin, length, path = prefix
            a, b = path[-1], target
            if time.monotonic() > deadline:
                raise ValueError(
                    "Search time limit reached. Try a closer waypoint or a shorter hop limit."
                )
            metres = _great_circle_distance_m(a[0], b[0])
            if metres < 50 or metres > self.limit * 1000 + 0.001:
                return None
            if self.blocked(a, b, metres):
                self.checked += 1
                return None
            link = self.leg(b, a) if reverse else self.leg(a, b)
            if link["verdict"] != "clear" or link["margin"] is None:
                return None
            return min(margin, link["margin"]), length + link["km"], path + [target]

        def score(path):
            return (path[0], -path[1])

        while left[1] and right[1]:
            # Any join here uses exactly left_depth + right_depth + 1 hops.
            best = None
            for prefix in left[1].values():
                for target, (margin, length, suffix) in right[1].items():
                    if best and min(prefix[0], margin) < best[0]:
                        continue
                    join = extend(prefix, target, False)
                    if join:
                        candidate = (
                            min(join[0], margin),
                            join[1] + length,
                            join[2] + suffix[-2::-1],
                        )
                        if best is None or score(candidate) > score(best):
                            best = candidate
            if best:
                return best[2]
            reverse = len(right[1]) < len(left[1]) or (
                len(right[1]) == len(left[1]) and right[0] < left[0]
            )
            depth, front = right if reverse else left
            following = {}
            for target in sorted(unseen):
                for prefix in front.values():
                    old = following.get(target)
                    if old and prefix[0] < old[0]:
                        continue
                    path = extend(prefix, target, reverse)
                    if path and (old is None or score(path) > score(old)):
                        following[target] = path
            unseen.difference_update(following)
            if reverse:
                right = (depth + 1, following)
            else:
                left = (depth + 1, following)
        return []

    def route(self, end):
        """Search sideways and behind either endpoint, without a relay-count cap."""
        origin = self.start[0]
        distance = _great_circle_distance_m(origin, end) / 1000
        if not 0.05 <= distance <= 80 or abs(origin[1] - end[1]) > 180:
            raise ValueError(
                "Choose a destination 50 m to 80 km away on the same side of the date line."
            )
        heading = bearing(origin, end)
        count = min(160, max(4, math.ceil(distance / min(1, self.limit * 0.6))))
        width = min(4, distance * 0.30)
        grid = set()
        for i in range(1, count):
            progress = distance * i / count
            center = destination(origin, heading, progress)
            spread = min(2, distance * 0.12, progress, distance - progress)
            for offset in (0, -spread * 0.5, spread * 0.5, -spread, spread, -width, width):
                grid.add(destination(center, heading + 90, offset))
        # A few short steps can escape a valley even when no kilometre hop can.
        # Include the evenly spaced theoretical minimum on unobstructed terrain.
        minimum = math.ceil((distance - 1e-6) / self.limit)
        for i in range(1, minimum):
            grid.add(destination(origin, heading, i * distance / minimum))
        steps = min(161, math.ceil((distance - 1e-6) / 0.25))
        for i in range(1, steps):
            grid.add(destination(origin, heading, i * distance / steps))
        # Low antennas can be screened by the last few hundred metres. Include
        # short approaches from every direction, even beyond the destination.
        for anchor in (origin, end):
            for radius in (0.15, 0.4, 0.8, 1.5):
                for angle in range(0, 360, 30):
                    grid.add(destination(anchor, heading + angle, radius))
        candidates = []
        for point in sorted(set(self.observed)):
            radius = _great_circle_distance_m(origin, point) / 1000
            delta = math.radians(bearing(origin, point) - heading)
            progress = radius * math.cos(delta)
            offset = abs(radius * math.sin(delta))
            if -width <= progress <= distance + width and offset <= width:
                candidates.append((offset, progress, point))
        recorded = {p for _, _, p in sorted(candidates)[:24]}
        sites = {
            p
            for p in grid | recorded
            if min(_great_circle_distance_m(p, a) for a in (origin, end)) >= 50
        }
        recorded &= sites
        target = (end, self.end_height)
        direct = self.leg(self.start, target)
        path = (
            [self.start, target] if direct["verdict"] == "clear" else self._connect(target, sites)
        )
        legs = [
            dict(point=b[0], reported_site=b[0] in recorded, **self.leg(a, b))
            for a, b in zip(path, path[1:], strict=False)
        ]
        return dict(
            legs=legs,
            km=round(distance, 2),
            candidates=len(sites),
            reported_sites=len(recorded),
            direct=direct,
        )

    def expansion(self, candidates):
        """Compare candidate reach with origin at identical outward probe points."""
        origin = self.start[0]
        result = []
        for label, angle, sites in candidates:
            # Count only known baseline failures, never voids, as new opportunities.
            probes = [
                destination(origin, angle + offset, self.limit * scale)
                for offset in (-24, -12, 0, 12, 24)
                for scale in (0.1, 0.2, 0.3, 0.4, 0.6, 0.8, 1, 1.25, 1.5, 1.75)
            ]
            radios = [
                p
                for p in self.observed
                if abs((bearing(origin, p) - angle + 180) % 360 - 180) <= 45
                and 50 < _great_circle_distance_m(origin, p) <= self.limit * 2000
            ]
            radios = sorted(radios, key=lambda p: _great_circle_distance_m(origin, p))[:20]

            def gains(site, points):
                added = []
                for p in points:
                    if _great_circle_distance_m(p, site[0]) < 50:
                        continue
                    end = (p, self.end_height)
                    if (
                        self.leg(self.start, end)["verdict"] not in ("clear", "unknown")
                        and self.leg(site, end)["verdict"] == "clear"
                    ):
                        added.append(p)
                return added

            choices = []
            for p in sites:
                site = (p, self.mast)
                link = self.leg(self.start, site)
                item = dict(point=p, **link, added=[], new_radios=0)
                if link["verdict"] == "clear":
                    item.update(added=gains(site, probes), new_radios=len(gains(site, radios)))
                choices.append(item)
            if len(sites) > 1:
                choices = [s for s in choices if s["verdict"] == "clear"]
            best = max(
                choices,
                key=lambda s: (s["new_radios"], len(s["added"]), s["margin"] or 0),
                default=None,
            )
            result.append(dict(label=label, site=best, radios=len(radios), tested=len(sites)))
        return result

    def compass(self):
        return self.expansion(
            [
                (
                    label,
                    angle,
                    [
                        destination(self.start[0], angle + offset, self.limit * scale)
                        for scale in (0.05, 0.09, 0.12, 0.17, 0.25, 0.4, 0.6, 0.8, 1)
                        for offset in (0, -12, 12, -24, 24, -36, 36)
                    ],
                )
                for label, angle in zip(
                    ("North", "East", "South", "West"), range(0, 360, 90), strict=True
                )
            ]
        )


def planning_nodes(nodes, local_id, config):
    """Apply station-only overrides to copies. Never edit the original snapshot."""
    from meshdeck.station_config import base_coordinates, local_station_id

    settings = config.get("planning", {})
    if not settings or not local_id or local_station_id(config) != local_id:
        return nodes
    solar = config.get("radio_chat", {}).get("solar")
    home = base_coordinates(config)
    if not home and settings.get("use_station_position") is True:
        from meshdeck.presentation import _coordinates

        home = next((_coordinates(n.get("position")) for n in nodes if n["id"] == local_id), None)
    if not home:
        return nodes
    result = []
    for n in nodes:
        role = "station" if n["id"] == local_id else "solar" if n["id"] == solar else None
        if not role or (role == "solar" and settings.get("solar_at_home") is not True):
            result.append(n)
            continue
        point = home
        if role == "solar" and "solar_bearing" in settings:
            point = destination(
                home,
                float(settings["solar_bearing"]),
                float(settings.get("solar_distance_m", 0)) / 1000,
            )
        result.append(
            dict(
                n,
                position=dict(latitude=point[0], longitude=point[1]),
                planning_source="Home approximation"
                if role == "solar" and point == home
                else "Station plan",
                planning_height_m=float(settings.get(role + "_height_m", 2)),
            )
        )
    return result


def plan(data, mode, origin, points, start_height, mast, end_height, limit):
    from meshdeck.presentation import _coordinates
    from meshdeck.terrain import default_terrain_dir

    state = data.state()
    coords = {n["id"]: _coordinates(n.get("position")) for n in state["nodes"]}
    start = coords.get(origin)
    if not start:
        raise ValueError("Select a positioned origin.")
    if (
        len(points) > 10
        or (mode == "route" and len(points) != 1)
        or (mode in ("sites", "chain", "finish") and not points)
        or (mode == "compass" and points)
    ):
        raise ValueError("Select one destination, up to ten sites or no points for compass.")
    parsed = []
    for raw in points:
        try:
            y, x = map(float, raw.split(","))
        except ValueError:
            raise ValueError("Invalid map point.") from None
        if (
            not (-90 <= y <= 90 and -180 <= x <= 180)
            or not 50 <= _great_circle_distance_m(start, (y, x)) <= 80000
        ):
            raise ValueError("Choose points 50 m to 80 km from the origin.")
        parsed.append((y, x))
    if mode in ("chain", "finish"):
        screen = Screen(
            default_terrain_dir(data.history.root), start, start_height, mast, end_height, limit, []
        )
        return dict(
            origin=start,
            **screen.chain(parsed, finish=mode == "finish"),
            checked=screen.checked,
            unknown=screen.missing,
        )
    with data.history.lock:
        rows = data.history.db.execute(
            """SELECT DISTINCT node FROM network_observations
            WHERE scope IN (SELECT scope FROM monitor_stations)
            AND ingested BETWEEN ? AND ? AND json_valid(evidence)
            AND json_extract(evidence,'$.transport')='TRANSPORT_LORA'
            AND NOT coalesce(json_extract(evidence,'$.via_mqtt'),0)
            AND 'radio:'||node NOT IN (SELECT scope FROM monitor_stations)""",
            (state["generated_at"] - 604800, state["generated_at"]),
        ).fetchall()
    observed = [coords[r[0]] for r in rows if coords.get(r[0]) and r[0] != origin]
    screen = Screen(
        default_terrain_dir(data.history.root),
        start,
        start_height,
        mast,
        end_height,
        limit,
        observed,
    )
    result = dict(origin=start, observed=len(observed))
    if mode == "route":
        result.update(screen.route(parsed[0]))
    elif mode == "compass":
        result["rows"] = screen.compass()
    else:
        result["rows"] = screen.expansion(
            [(str(i + 1), bearing(start, p), [p]) for i, p in enumerate(parsed)]
        )
    return dict(result, unknown=screen.missing, checked=screen.checked)
