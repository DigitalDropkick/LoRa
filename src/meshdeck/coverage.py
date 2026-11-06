"""Geographic evidence, not predicted coverage. No tiles or external geolocation services."""

from __future__ import annotations

from meshdeck.diagnostics import SUCCESS


def coverage_report(store, snapshot, now, label=None):
    scope = snapshot.get("scope")
    history = store.diagnostic_history(scope, now=now, limit=5000) if scope else []
    if label is not None:
        history = [r for r in history if r["label"] == label]
    observations = store.observation_history(scope, limit=10000) if scope else []
    positions = {}
    for row in observations:
        pos = row["measurements"].get("position")
        if pos:
            positions.setdefault(row["node"], []).append(row)

    def position_at(node, at):
        # Never substitute a current cached location for a historical test position.
        eligible = [r for r in positions.get(node, []) if 0 <= at - r["observed"] <= 3600]
        if not eligible:
            return None
        row = max(eligible, key=lambda r: r["observed"])
        stamp = row.get("measurement_time") or row["observed"]
        if not 0 <= at - stamp <= 3600:
            return None
        return dict(row["measurements"]["position"], observed=row["observed"], source_time=stamp)

    links = []
    omitted = 0
    for trace in history:
        if trace["state"] not in SUCCESS:
            continue
        for direction in ("forward", "back"):
            route = trace.get(direction) or {}
            if not route.get("reported"):
                continue
            nodes = route["nodes"]
            for i, (source, destination) in enumerate(zip(nodes, nodes[1:], strict=False)):
                a, b = (
                    position_at(source, trace["requested"]),
                    position_at(destination, trace["requested"]),
                )
                if not source or not destination or not a or not b:
                    omitted += 1
                    continue
                links.append(
                    dict(
                        trace=trace["ident"],
                        source=source,
                        destination=destination,
                        start=a,
                        end=b,
                        direction=direction,
                        tested=trace["requested"],
                        snr_db=route["snr_db"][i] if i < len(route["snr_db"]) else None,
                        transport=trace["transport"],
                        rf_verified=trace["rf_verified"],
                        label=trace["label"],
                        evidence="reported traceroute segment",
                    )
                )
    fields = []
    all_history = {r["ident"]: r for r in history}
    for field in store.field_tests(scope) if scope else []:
        if label is not None and field["label"] != label:
            continue
        trace = all_history.get(field["diagnostic_ident"])
        fields.append(
            dict(
                field,
                trace=trace,
                transport=trace["transport"] if trace else "Unknown",
                rf_verified=bool(trace and trace["rf_verified"]),
                outcome=trace["state"] if trace else field["result"],
            )
        )
    gaps = []
    for destination in sorted({f["destination"] for f in fields}):
        samples = [f for f in fields if f["destination"] == destination]
        unconfirmed = [f for f in samples if f["outcome"] in {"timed-out", "failed", "unconfirmed"}]
        if len(unconfirmed) >= 3:
            gaps.append(
                dict(
                    destination=destination,
                    tests=len(samples),
                    unconfirmed=len(unconfirmed),
                    locations=[f["ident"] for f in unconfirmed],
                    conclusion="Repeated unconfirmed field tests: investigate this "
                    "measurement gap. "
                    "No repeater location or coverage prediction is established.",
                )
            )
    return dict(
        links=links,
        field_tests=fields,
        measurement_gaps=gaps,
        omitted_segments=omitted,
        position_max_age_seconds=3600,
        limits=dict(tests=5000, observations=10000, fields=5000),
        explanation="Lines connect reported hop endpoints with recorded positions within one hour "
        "before the test. They do not establish coverage between points or RF-only transport. "
        "Missing intermediate positions leave gaps. Operator outcomes remain self-reported.",
    )
