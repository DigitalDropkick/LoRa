from pathlib import Path

from meshdeck.advisor import EMPTY_MESSAGE, next_actions
from meshdeck.links import tester_summary
from meshdeck.storage import Store

SCOPE = "radio:!00000001"
LOCAL = "!00000001"
RELAY = "!00000130"
TESTER_A = "!000000aa"
TESTER_B = "!000000bb"


def test_b1_ci_workflow_exists_and_runs_validate_sh():
    wf = Path(__file__).resolve().parents[1] / ".github/workflows/validate.yml"
    assert wf.is_file()
    txt = wf.read_text(encoding="utf-8")
    assert "./scripts/validate.sh" in txt
    assert "3.11" in txt and "3.13" in txt


def test_b2_tester_summary_ranking_followup_and_generalized_privacy(tmp_path):
    store = Store(tmp_path)
    now = 10000.0

    store.record_tester_report(
        SCOPE,
        sender=TESTER_A,
        observed=now - 200,
        channel=0,
        transport_str="MQTT-assisted",
        hop_start=7,
        hop_limit=7,
        snr=None,
        rssi=None,
        relay_evidence={},
        position={"latitude": 38.12345, "longitude": -84.54321},
        position_age=10,
        outcome="replied",
    )
    store.record_tester_report(
        SCOPE,
        sender=TESTER_A,
        observed=now - 100,
        channel=0,
        transport_str="LoRa reception; full path Unknown",
        hop_start=5,
        hop_limit=3,
        snr=5.5,
        rssi=-75,
        relay_evidence={},
        position={"latitude": 38.12345, "longitude": -84.54321},
        position_age=5,
        outcome="replied",
    )
    store.record_tester_report(
        SCOPE,
        sender=TESTER_B,
        observed=now - 50,
        channel=0,
        transport_str="LoRa reception; full path Unknown",
        hop_start=3,
        hop_limit=3,
        snr=7.25,
        rssi=-65,
        relay_evidence={},
        position={"latitude": 38.22345, "longitude": -84.51234},
        position_age=2,
        outcome="replied",
    )

    history = [
        {
            "destination": TESTER_A,
            "label": "Tester follow-up",
            "state": "responded",
            "transport": "LoRa reception; full path Unknown",
            "rf_evidence": {"mqtt_assisted": False},
        }
    ]
    nodes = [
        {
            "id": LOCAL,
            "name": "Base",
            "local": True,
            "position": {"latitude": 38.2133, "longitude": -84.5499},
        },
        {"id": TESTER_A, "name": "Alice"},
        {"id": TESTER_B, "name": "Bob"},
    ]

    rows = tester_summary(
        store.tester_reports(SCOPE), history, nodes, now=now, days=7.0, privacy="generalized"
    )
    by_id = {r["sender"]: r for r in rows}
    assert by_id[TESTER_A]["test_count"] == 2
    assert by_id[TESTER_A]["best_arrival_class"] == "RF relayed"
    assert by_id[TESTER_A]["best_snr_db"] == 5.5
    assert by_id[TESTER_A]["followup_responded"] is True
    assert by_id[TESTER_A]["position"]["latitude"] == 38.12

    assert by_id[TESTER_B]["best_arrival_class"] == "RF direct"
    assert by_id[TESTER_B]["followup_responded"] is False
    store.close()


def test_b3_do_next_card_actions_and_empty_state():
    now = 50000.0
    base_pos = {"latitude": 38.2133, "longitude": -84.5499}
    nodes = [
        {"id": LOCAL, "name": "Base", "local": True, "position": base_pos},
        {
            "id": RELAY,
            "name": "RelayHub",
            "local": False,
            "position": {"latitude": 38.2000, "longitude": -84.5400},
        },
        {
            "id": TESTER_A,
            "name": "FarFrontier",
            "local": False,
            "position": {"latitude": 38.0100, "longitude": -84.5000},
        },
    ]

    empty_res = next_actions([nodes[0]], [], [], {}, [], [], scope=SCOPE, now=now)
    assert empty_res["action_count"] == 0
    assert empty_res["lines"] == [EMPTY_MESSAGE]

    diag_obs = {
        TESTER_A: {
            "transport": "TRANSPORT_LORA",
            "hop_start": 5,
            "hop_limit": 3,
            "observed_at": now - 100,
        },
    }
    link_rows = [
        {
            "event_id": f"e{i}",
            "from_node": LOCAL,
            "to_node": RELAY,
            "source_kind": "traceroute",
            "snr": 4.0,
            "observed": now - 50,
        }
        for i in range(3)
    ] + [
        {
            "event_id": f"f{i}",
            "from_node": RELAY,
            "to_node": TESTER_B,
            "source_kind": "traceroute",
            "snr": -9.5,
            "observed": now - 40,
        }
        for i in range(3)
    ]
    history = [
        {
            "source": LOCAL,
            "destination": RELAY,
            "requested": now - 100 * (i + 1),
            "response_time": now - 100 * (i + 1) + 5,
            "state": "responded",
            "transport": "LoRa reception; full path Unknown",
            "rf_evidence": {"mqtt_assisted": False},
            "forward": {"nodes": [LOCAL, RELAY], "snr_db": [-11.0], "hops": 1, "complete": True},
            "back": {"nodes": [RELAY, LOCAL], "snr_db": [5.0], "hops": 1, "complete": True},
        }
        for i in range(3)
    ]
    delivery_rows = [
        {
            "target": RELAY,
            "state": "delivered" if i == 0 else "timed-out",
            "hop_limit": 3,
            "requested": now - 300,
            "rtt_seconds": 3.0,
        }
        for i in range(5)
    ]

    res = next_actions(nodes, history, [], diag_obs, link_rows, delivery_rows, scope=SCOPE, now=now)
    assert 1 <= res["action_count"] <= 6
    assert len(res["lines"]) <= 6
    cats = {a["category"] for a in res["actions"]}
    assert {"frontier", "weak_backbone", "critical_node", "lopsided_path", "low_delivery"} <= cats
    assert all("meshdeck " in a["command"] for a in res["actions"])


def test_tester_hop_fields_need_radio_evidence():
    from meshdeck.links import tester_arrival_class

    for transport in ("Unknown", "Simulated", ""):
        assert tester_arrival_class(transport, 3, 3)[1] == "Unknown"
    assert tester_arrival_class("MQTT-assisted", 3, 3)[1] == "MQTT only"
    assert tester_arrival_class("LoRa reception; full path Unknown", 9, 3)[1] == "RF unknown hops"
