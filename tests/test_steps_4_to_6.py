import pytest

from meshdeck.coverage import coverage_report
from meshdeck.delivery import delivery_summary
from meshdeck.model import MeshError
from meshdeck.reach import confirmed_reach, frontier_list, lopsided_paths
from meshdeck.storage import Store
from meshdeck.sweeps import preview_targets

SCOPE = "radio:!00000001"
LOCAL = "!00000001"
RELAY = "!00000130"
THREE_HOP = "!00000099"
FRONTIER_NODE = "!00000088"


def test_step4_honest_map_no_edge_without_link_evidence_and_fallback_flag(tmp_path):
    store = Store(tmp_path)
    now = 20000.0

    # Record a 3-hop observation for THREE_HOP (no mesh_links row to LOCAL!)
    store.record(
        SCOPE,
        {
            "kind": "position",
            "event_id": "obs-3hop",
            "sender": THREE_HOP,
            "observed_at": now - 100,
            "transport": "TRANSPORT_LORA",
            "hop_start": 7,
            "hop_limit": 4,
            "snr": 5.0,
            "rssi": -80,
            "data": {"latitude": 38.05, "longitude": -84.50, "time": int(now - 100)},
        },
    )
    # Record a link between LOCAL and RELAY (one-way first, then two-way) with older fallback position (>3600s old)  # noqa: E501
    store.record(
        SCOPE,
        {
            "kind": "position",
            "event_id": "pos-local",
            "sender": LOCAL,
            "observed_at": now - 100,
            "transport": "TRANSPORT_LORA",
            "hop_start": 3,
            "hop_limit": 3,
            "data": {"latitude": 38.2133, "longitude": -84.5499, "time": int(now - 100)},
        },
    )
    store.record(
        SCOPE,
        {
            "kind": "position",
            "event_id": "pos-relay-old",
            "sender": RELAY,
            "observed_at": now - 7200,  # 2 hours before now -> non-contemporaneous fallback!
            "transport": "TRANSPORT_LORA",
            "hop_start": 3,
            "hop_limit": 3,
            "data": {"latitude": 38.2000, "longitude": -84.5400, "time": int(now - 7200)},
        },
    )
    store.record_link(
        SCOPE,
        event_id="lk-1",
        from_node=RELAY,
        to_node=LOCAL,
        source_kind="direct",
        snr=6.5,
        observed=now - 60,
    )

    snapshot = {
        "scope": SCOPE,
        "local_id": LOCAL,
        "nodes": [
            {
                "id": LOCAL,
                "name": "Base",
                "local": True,
                "position": {"latitude": 38.2133, "longitude": -84.5499},
            },
            {
                "id": RELAY,
                "name": "Relay",
                "local": False,
                "position": {"latitude": 38.2000, "longitude": -84.5400},
            },
            {
                "id": THREE_HOP,
                "name": "ThreeHop",
                "local": False,
                "position": {"latitude": 38.05, "longitude": -84.50},
            },
        ],
    }

    cov1 = coverage_report(store, snapshot, now)
    assert "passive_links" not in cov1
    assert cov1["rf_hull_label"] == "outline of nodes heard over radio"
    # THREE_HOP (3-hop node with no link evidence) has NO direct edge to the hub!
    edge_pairs = {(e["node_a"], e["node_b"]): e for e in cov1["link_edges"]}
    assert (LOCAL, THREE_HOP) not in edge_pairs and (THREE_HOP, LOCAL) not in edge_pairs
    assert (LOCAL, RELAY) in edge_pairs
    assert edge_pairs[(LOCAL, RELAY)]["directionality"] == "one-way"
    assert edge_pairs[(LOCAL, RELAY)]["position_not_contemporaneous"] is True

    # Add reverse direction -> becomes two-way
    store.record_link(
        SCOPE,
        event_id="lk-2",
        from_node=LOCAL,
        to_node=RELAY,
        source_kind="traceroute",
        snr=7.0,
        observed=now - 30,
    )
    cov2 = coverage_report(store, snapshot, now)
    edge2 = cov2["link_edges"][0]
    assert edge2["directionality"] == "two-way"
    # reach_by_distance has no predicted_expectation strings
    assert all(
        "predicted_expectation" not in r for r in cov2["reach_by_distance"]["distance_rings"]
    )
    store.close()


def test_step5_frontier_confirmed_reach_and_lopsided_paths(tmp_path):
    now = 50000.0
    base_pos = {"latitude": 38.2133, "longitude": -84.5499}
    nodes = [
        {"id": LOCAL, "name": "Base", "local": True, "position": base_pos},
        {
            "id": RELAY,
            "name": "NorthNode",
            "local": False,
            "position": {"latitude": 38.3133, "longitude": -84.5499},
        },
        {
            "id": FRONTIER_NODE,
            "name": "SouthFrontier",
            "local": False,
            "position": {"latitude": 38.0133, "longitude": -84.5499},
        },
        {
            "id": "!00000077",
            "name": "MqttOnlyFar",
            "local": False,
            "position": {"latitude": 37.5000, "longitude": -84.5499},
        },
    ]
    diag_obs = {
        RELAY: {
            "transport": "TRANSPORT_LORA",
            "hop_start": 3,
            "hop_limit": 3,
            "observed_at": now - 100,
        },
        FRONTIER_NODE: {
            "transport": "TRANSPORT_LORA",
            "hop_start": 5,
            "hop_limit": 3,
            "observed_at": now - 200,
        },
        "!00000077": {
            "transport": "TRANSPORT_MQTT",
            "via_mqtt": True,
            "hop_start": 3,
            "hop_limit": 3,
            "observed_at": now - 50,
        },
    }
    history = [
        # Responded LoRa test to RELAY -> leaves frontier, counts toward N sector reach
        {
            "ident": "h1",
            "source": LOCAL,
            "destination": RELAY,
            "requested": now - 300,
            "response_time": now - 295,
            "state": "responded",
            "transport": "LoRa reception; full path Unknown",
            "rf_evidence": {"mqtt_assisted": False, "rf_class": "direct_rf"},
            "forward": {"nodes": [LOCAL, RELAY], "snr_db": [-12.0], "hops": 1, "complete": True},
            "back": {"nodes": [RELAY, LOCAL], "snr_db": [6.0], "hops": 1, "complete": True},
        },
        # MQTT-assisted response to !00000077 -> NEVER counts toward confirmed reach!
        {
            "ident": "h-mqtt",
            "source": LOCAL,
            "destination": "!00000077",
            "requested": now - 250,
            "response_time": now - 245,
            "state": "responded",
            "transport": "MQTT-assisted",
            "rf_evidence": {"mqtt_assisted": True, "rf_class": "mqtt_assisted"},
            "forward": {
                "nodes": [LOCAL, "!00000077"],
                "snr_db": [8.0],
                "hops": 1,
                "complete": True,
            },
            "back": {"nodes": ["!00000077", LOCAL], "snr_db": [8.0], "hops": 1, "complete": True},
        },
    ]

    # 1. Frontier: RELAY has 1 responded test so it leaves frontier; !00000077 is MQTT so excluded; FRONTIER_NODE is in frontier  # noqa: E501
    front = frontier_list(nodes, history, [], diag_obs, now=now)
    assert [f["node"] for f in front] == [FRONTIER_NODE]
    assert front[0]["hops_when_heard"] == 2 and front[0]["sector"] == "S"

    # 2. Confirmed reach: MQTT response excluded; RELAY is N sector once
    cr = confirmed_reach(nodes, history, now=now)
    assert cr["overall_farthest"]["node"] == RELAY
    assert cr["overall_farthest"]["repeatability"] == "once"
    n_sec = next(s for s in cr["sectors"] if s["sector"] == "N")
    assert n_sec["farthest"]["node"] == RELAY

    # 3. Fewer than 3 tests yields no lopsided verdict; 3 tests with >=6 dB difference flags lopsided  # noqa: E501
    assert lopsided_paths(history) == []
    history_3 = [
        dict(
            history[0],
            ident=f"h-{i}",
            requested=now - 100 * (i + 1),
            response_time=now - 100 * (i + 1) + 5,
        )
        for i in range(3)
    ]
    lop = lopsided_paths(history_3)
    assert len(lop) == 1 and lop[0]["destination"] == RELAY
    assert lop[0]["weak_direction"] == "forward" and lop[0]["difference_db"] == 18.0
    assert lop[0]["weak_hop"] == f"{LOCAL}->{RELAY}"

    # 4. Sweep preview with --frontier N
    _, targets = preview_targets(
        {"nodes": nodes}, diag_obs, {"frontier": 5}, now=now, history=history, raw_observations=[]
    )
    assert [t["node"] for t in targets] == [FRONTIER_NODE]


def test_step6_delivery_probes_destination_vs_relay_ack_race_and_cooldown(tmp_path):
    store = Store(tmp_path)
    now = 80000.0

    # 1. Unenrolled target is refused
    with pytest.raises(MeshError, match="not enrolled"):
        store.create_delivery_probe(SCOPE, RELAY, now=now)

    # 2. Enroll RELAY and THREE_HOP
    store.enroll_probe_target(SCOPE, RELAY, label="Porch")
    store.enroll_probe_target(SCOPE, THREE_HOP, label="Remote")

    # 3. Cooldown respected (30s radio-wide cooldown)
    p1 = store.create_delivery_probe(SCOPE, RELAY, label="Test1", hop_limit=3, now=now)
    with pytest.raises(MeshError, match="cooldown"):
        store.create_delivery_probe(SCOPE, THREE_HOP, label="TooSoon", hop_limit=3, now=now + 5)

    # 4. ACK arriving BEFORE bind_delivery_probe_packet (race condition) is reconciled to delivered
    store.record(
        SCOPE,
        {
            "kind": "ack",
            "event_id": "ack-early",
            "request_id": 777,
            "sender": RELAY,  # sender == target -> delivered!
            "target": LOCAL,
            "observed_at": now + 2.5,
            "snr": 6.5,
            "rssi": -70,
            "error": "NONE",
        },
    )
    bound1 = store.bind_delivery_probe_packet(SCOPE, p1["ident"], 777, now=now + 3.0)
    assert bound1["state"] == "delivered" and bound1["rtt_seconds"] == 2.5

    # 5. Relay ACK (sender != destination) is recorded as relay-ack and does NOT count as delivered
    p2 = store.create_delivery_probe(
        SCOPE, THREE_HOP, label="Test2", hop_limit=3, packet_id=888, now=now + 40.0
    )
    store.record(
        SCOPE,
        {
            "kind": "ack",
            "event_id": "ack-relay",
            "request_id": 888,
            "sender": LOCAL,  # local/intermediate ACK -> relay-ack!
            "target": LOCAL,
            "observed_at": now + 41.0,
            "error": "NONE",
        },
    )
    row2 = store.delivery_tests(SCOPE, ident=p2["ident"])[0]
    assert row2["state"] == "relay-ack"

    # 6. Timeout stays timed-out (unconfirmed)
    p3 = store.create_delivery_probe(
        SCOPE, THREE_HOP, label="Test3", hop_limit=3, packet_id=999, now=now + 80.0, timeout=30.0
    )
    store.reconcile_delivery_probes(SCOPE, now=now + 120.0)
    row3 = store.delivery_tests(SCOPE, ident=p3["ident"])[0]
    assert row3["state"] == "timed-out"

    summary = delivery_summary(store.delivery_tests(SCOPE))
    assert summary["settled"] == 3
    assert summary["delivered"] == 1
    assert summary["relay_ack"] == 1
    assert summary["timed_out"] == 1
    assert summary["delivered_fraction"] == round(1 / 3, 4)
    store.close()
