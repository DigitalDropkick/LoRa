import copy

import pytest

from meshdeck import bridge


def flat(a, b, **kwargs):
    return {"verdict": "clear", "worst_fresnel_point": {"fresnel_60_margin_m": 1.5}}


def test_pin_and_height_are_scoped_and_never_mutate_history():
    nodes = [
        dict(id="!00000001", position=dict(latitude=40, longitude=-86)),
        dict(id="!00000002", position=dict(latitude=41, longitude=-87)),
    ]
    before = copy.deepcopy(nodes)
    cfg = dict(
        station=dict(local_node_id="!00000001"),
        radio_chat=dict(solar="!00000002"),
        planning=dict(solar_at_home=True, use_station_position=True, solar_height_m=3.048),
    )
    assert bridge.planning_nodes(nodes, "c", cfg) == before
    assert bridge.planning_nodes(nodes, "!00000001", {}) == before
    projected = bridge.planning_nodes(nodes, "!00000001", cfg)
    assert projected[1]["position"] == nodes[0]["position"]
    assert projected[1]["planning_height_m"] == 3.048
    cfg["planning"].update(solar_distance_m=4.2672, solar_bearing=90)
    pos = bridge.planning_nodes(nodes, "!00000001", cfg)[1]["position"]
    assert pos["longitude"] > -86
    assert bridge._great_circle_distance_m((40, -86), tuple(pos.values())) == pytest.approx(4.2672)
    assert nodes == before


def test_direct_fewest_hops_and_missing_terrain(monkeypatch, tmp_path):
    a = (40, -86)
    end = bridge.destination(a, 180, 9)
    screen = bridge.Screen(tmp_path, a, 2, 10, 2, 5, [])
    assert screen.route(end)["legs"] == []
    assert screen.missing > 0
    monkeypatch.setattr(bridge, "line_of_sight", flat)
    screen = bridge.Screen(tmp_path, a, 2, 10, 2, 5, [])
    assert len(screen.route(bridge.destination(a, 0, 2))["legs"]) == 1
    legs = screen.route(end)["legs"]
    assert len(legs) == 2
    assert legs[-1]["point"] == end
    assert all(s["km"] <= 5 for s in legs)
    with pytest.raises(ValueError):
        screen.route(a)


def test_compass_and_gains(monkeypatch, tmp_path):
    a = (40, -86)
    monkeypatch.setattr(bridge, "line_of_sight", flat)
    screen = bridge.Screen(tmp_path, a, 3, 10, 2, 10, [bridge.destination(a, 0, 13)])
    rows = screen.compass()
    assert [r["label"] for r in rows] == ["North", "East", "South", "West"]
    assert rows[0]["site"]["new_radios"] == 1
    assert all(r["site"]["added"] and r["tested"] == 63 for r in rows)
    assert all(r["radios"] == 0 for r in rows[1:])


def test_no_false_bridge_through_marginal_link(monkeypatch, tmp_path):
    a = (40, -86)

    def edge(start, end, **kwargs):
        if start == a:
            return {"verdict": "marginal"}
        return flat(start, end)

    monkeypatch.setattr(bridge, "line_of_sight", edge)
    screen = bridge.Screen(tmp_path, a, 2, 10, 2, 5, [])
    assert not screen.route(bridge.destination(a, 0, 8))["legs"]
    assert all(not r["site"] for r in screen.compass())


def test_manual_chain_retains_first_break_and_uses_previous_site(tmp_path, monkeypatch):
    start = (40, -86)
    points = [bridge.destination(start, 0, km) for km in [2, 4, 11, 13]]
    seen = []

    def track(a, b, **kwargs):
        seen.append((a, b, kwargs["height_a_m"], kwargs["height_b_m"]))
        return flat(a, b)

    monkeypatch.setattr(bridge, "line_of_sight", track)
    screen = bridge.Screen(tmp_path, start, 3, 10, 2, 5, [])
    data = screen.chain(points, finish=True)
    assert data["first_break"] == 3
    assert [leg["reachable"] for leg in data["chain"]] == [True, True, False, False]
    assert [leg["km"] for leg in data["chain"]] == [2, 2, 7, 2]
    assert seen == [
        (start, points[0], 3, 10),
        (points[0], points[1], 10, 10),
        (points[2], points[3], 10, 2),
    ]
    assert screen.chain(points[:2])["chain"][-1]["height"] == 10
    with pytest.raises(ValueError):
        screen.chain([points[0], points[0]])


def test_recorded_location_adds_a_clear_shortcut(tmp_path, monkeypatch):
    start = (40, -86)
    end = bridge.destination(start, 0, 8)
    radio = bridge.destination(start, 1, 4)
    outside = bridge.destination(start, 90, 4)

    def edge(a, b, **kwargs):
        if radio not in (a, b):
            return {"verdict": "marginal"}
        return flat(a, b)

    monkeypatch.setattr(bridge, "line_of_sight", edge)
    screen = bridge.Screen(tmp_path, start, 3, 10, 2, 5, [outside, radio, radio])
    data = screen.route(end)
    assert data["reported_sites"] == 1
    assert [leg["point"] for leg in data["legs"]] == [radio, end]
    assert data["legs"][0]["reported_site"]
    assert not data["legs"][1]["reported_site"]


def test_route_can_pass_destination_and_double_back(monkeypatch, tmp_path):
    start = (40, -86)
    end = bridge.destination(start, 0, 6)
    side = bridge.destination(start, 30, 3)
    beyond = bridge.destination(end, 0, 0.15)
    allowed = [(start, side), (side, beyond), (beyond, end)]

    def edge(a, b, **kwargs):
        if not any(
            bridge._great_circle_distance_m(a, u) < 1 and bridge._great_circle_distance_m(b, v) < 1
            for u, v in allowed
        ):
            return {"verdict": "obstructed"}
        return flat(a, b)

    monkeypatch.setattr(bridge, "line_of_sight", edge)
    screen = bridge.Screen(tmp_path, start, 3, 10, 2, 10, [side])
    # The curve heads east before the last short, southbound approach.
    path = screen.route(end)
    assert [leg["km"] for leg in path["legs"]][-1:] == [0.15]
    assert len(path["legs"]) == 3
    assert path["direct"]["verdict"] == "obstructed"


def test_more_than_ten_relays(tmp_path, monkeypatch):
    monkeypatch.setattr(bridge, "line_of_sight", flat)
    start = (40, -86)
    screen = bridge.Screen(tmp_path, start, 3, 10, 2, 1, [])
    end = bridge.destination(start, 0, 12)
    legs = screen.route(end)["legs"]
    assert len(legs) == 12
    assert legs[-1]["point"] == end
    assert all(leg["km"] <= 1 for leg in legs)


def test_precheck_can_reject_but_cannot_certify(tmp_path, monkeypatch):
    a = (40, -86)
    b = bridge.destination(a, 0, 4)
    monkeypatch.setattr(bridge.terrain, "_read_verified_tile", lambda *_: b"tile")
    monkeypatch.setattr(bridge.terrain, "_tile_sample", lambda *_: 100)
    blocked = bridge.obstacle_check(tmp_path)
    assert blocked((a, 2), (b, 2), 4000)
    assert not blocked((a, 20), (b, 20), 4000)
