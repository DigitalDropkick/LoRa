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
