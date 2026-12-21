"""Bounded terrain screening. All positions are private, unverified planning inputs."""

import math
from functools import lru_cache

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


class Screen:
    def __init__(self, directory, start, start_height, mast, end_height, limit, observed):
        self.start, self.mast, self.end_height = (start, start_height), mast, end_height
        self.limit = limit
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

    def route(self, end):
        """Forward corridor graph. Fewest clear legs, then best weakest margin."""
        origin = self.start[0]
        distance = _great_circle_distance_m(origin, end) / 1000
        if not 0.05 <= distance <= 80 or abs(origin[1] - end[1]) > 180:
            raise ValueError(
                "Choose a destination 50 m to 80 km away on the same side of the date line."
            )
        heading = bearing(origin, end)
        count = min(40, max(4, math.ceil(distance / min(1, self.limit * 0.6))))
        width = min(2, distance * 0.12)
        # Keep only the dominant prefix to each point. No same-row lateral jumps.
        reached = [(self.start, [], math.inf)]
        for i in range(1, count + 1):
            center = destination(origin, heading, distance * i / count)
            row = (
                [(end, self.end_height)]
                if i == count
                else [
                    (
                        destination(
                            center,
                            heading + 90,
                            min(width, distance * min(i, count - i) / count) * f,
                        ),
                        self.mast,
                    )
                    for f in (0, -0.5, 0.5, -1, 1)
                ]
            )
            new = []
            for stop in row:
                best = None
                for prev, path, margin in reached:
                    if best and len(path) >= len(best[1]):
                        continue
                    link = self.leg(prev, stop)
                    if link["verdict"] != "clear" or link["margin"] is None:
                        continue
                    weakest = min(margin, link["margin"])
                    if best is None or (len(path) + 1, -weakest) < (len(best[1]), -best[2]):
                        new_path = path + [dict(point=stop[0], **link)]
                        best = (stop, new_path, weakest)
                if best:
                    new.append(best)
            reached.extend(new)
        return dict(
            legs=new[0][1] if new else [],
            km=round(distance, 2),
            candidates=(count - 1) * 5,
            direct=self.leg(self.start, (end, self.end_height)),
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
        or (mode == "sites" and not points)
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
