"""Small, defensive presentation helpers shared by the cockpit."""

import math
import time


def _coordinates(position):
    if not isinstance(position, dict):
        return None
    try:
        lat = position.get("latitude", position.get("latitudeI", 0) / 1e7)
        lon = position.get("longitude", position.get("longitudeI", 0) / 1e7)
        if not ("latitude" in position or "latitudeI" in position):
            return None
        if not ("longitude" in position or "longitudeI" in position):
            return None
        lat, lon = float(lat), float(lon)
        if not math.isfinite(lat + lon) or not -90 <= lat <= 90 or not -180 <= lon <= 180:
            return None
        return lat, lon
    except (TypeError, ValueError):
        return None


def distance_bearing(base_position, target_position):
    base, target = _coordinates(base_position), _coordinates(target_position)
    if base is None or target is None:
        return "—"
    lat1, lon1, lat2, lon2 = map(math.radians, (*base, *target))
    delta = lon2 - lon1
    a = math.sin((lat2 - lat1) / 2) ** 2 + (
        math.cos(lat1) * math.cos(lat2) * math.sin(delta / 2) ** 2
    )
    miles = 3958.8 * 2 * math.asin(math.sqrt(min(1, max(0, a))))
    bearing = (
        math.degrees(
            math.atan2(
                math.sin(delta) * math.cos(lat2),
                math.cos(lat1) * math.sin(lat2) - math.sin(lat1) * math.cos(lat2) * math.cos(delta),
            )
        )
        % 360
    )
    direction = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")[int((bearing + 22.5) // 45) % 8]
    return f"{miles:.2f}mi {direction}" if miles >= 0.1 else f"{round(miles * 5280)}ft {direction}"


def heard_age(last_heard, now=None):
    try:
        if not last_heard:
            return "—"
        age = max(0, (time.time() if now is None else now) - float(last_heard))
        if not math.isfinite(age):
            return "—"
        return (
            f"{int(age)}s ago"
            if age < 60
            else f"{int(age / 60)}m ago"
            if age < 3600
            else f"{int(age / 3600)}h ago"
            if age < 86400
            else f"{int(age / 86400)}d ago"
        )
    except (TypeError, ValueError):
        return "—"
