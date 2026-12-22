"""Recompute range/1 diagnostics from owner-shared stop summaries.

An archived RSSI cannot establish matching site, path and orientation. Do not
apply the resulting model to unrelated history or return a location.
"""

import math
import statistics

MARKS = (1, 2, 4, 8, 8, 4, 2, 1, 3, 6, 3, 6)


def valid_stop(s, start, managed):
    duration = s.get("duration_s")
    for k in ("duration_s", "started", "ended", "occupied", "n", "gap_ms", "metres", "index"):
        if type(s.get(k)) is not int:
            return False
    for k in ("q1", "median", "q3"):
        if type(s.get(k)) not in (int, float) or not -127 <= s[k] < 0:
            return False
    return (
        s.get("clean") is True
        and s["started"] >= start
        and (duration == 480 if managed else 45 <= duration <= 60)
        and s["ended"] - s["started"] == duration * 1000
        and 6 <= s["occupied"] <= min(duration + 1, s["n"])
        and s["n"] <= 4096
        and 0 <= s["gap_ms"] <= (90000 if managed else 20000)
        and s["q1"] <= s["median"] <= s["q3"]
        and s["q3"] - s["q1"] <= 8
    )


def diagnostics(stops, managed=False):
    result = {"stops": len(stops), "accepted": False}
    last = 1
    for i, s in enumerate(stops):
        if (
            i >= len(MARKS)
            or s.get("index") != i
            or s.get("metres") != MARKS[i]
            or not valid_stop(s, last, managed)
        ):
            return dict(result, reason="Incomplete or overlapping stops")
        last = s["ended"]
    if len(stops) < 4:
        return dict(result, reason="Need four measured training stops")
    y = [s["median"] for s in stops[:4]]
    for i in range(1, 4):
        if max(y[i] + 1, stops[i]["q3"]) >= min(y[i - 1] - 1, stops[i - 1]["q1"]):
            return dict(result, reason="Overlapping or reversed training bands")
    narrow = min(y[i] - y[i + 1] for i in range(3))
    slope = (-1.5 * y[0] - 0.5 * y[1] + 0.5 * y[2] + 1.5 * y[3]) / 5
    intercept = sum(y) / 4 - 1.5 * slope

    def score(items, log):
        errors = []
        covered = 0
        for s in items:
            r = s["median"]
            if not stops[3]["q1"] <= r <= stops[0]["q3"] or s["q3"] - s["q1"] >= narrow:
                continue
            if log:
                v = 2 ** ((r - intercept) / slope)
                left, right = v / math.sqrt(2), v * math.sqrt(2)
            else:
                k = 0
                while k < 3 and r < (y[k] + y[k + 1]) / 2:
                    k += 1
                v = MARKS[k]
                left, right = v * 0.75, v * 1.5
            if not 1 <= v <= 8:
                continue
            errors.append(abs(v - s["metres"]))
            covered += max(1, left) <= s["metres"] <= min(8, right)
        err = statistics.median(errors) if errors else None
        return dict(
            tests=len(items),
            estimates=len(errors),
            median_absolute_error_m=err,
            covered=covered,
            passed=len(errors) == 6 and covered >= 5 and err <= 1,
        )

    empirical = score(stops[4:10], False)
    log = score(stops[4:10], True)
    picked = "Empirical bands" if empirical["passed"] else "Log fit" if log["passed"] else ""
    why = (
        picked + " passed for original orientation"
        if picked
        else "Need the separate return and 3/6 m checks"
        if len(stops) < 10
        else "Independent checks did not pass"
    )
    return dict(
        result,
        reason=why,
        accepted=bool(picked),
        empirical=empirical,
        log=log,
        rotated=score(stops[10:], picked == "Log fit"),
        measured=stops[9]["ended"] if len(stops) >= 10 else None,
    )


def score_lines(result):
    for key, name in (
        ("empirical", "Empirical bands"),
        ("log", "Log-distance fit"),
        ("rotated", "Changed orientation only"),
    ):
        if key not in result:
            continue
        s = result[key]
        error = s["median_absolute_error_m"]
        text = "unavailable" if error is None else f"{error:.1f} m"
        yield (
            f"{name} · n={s['tests']} · {s['estimates']} estimates · median absolute error "
            f"{text} · covered {s['covered']}/{s['tests']}"
        )
    yield result["reason"] + ". Coverage describes these tests only."
    yield "Range unavailable for archived signals. Confirm placement in Pocket."
