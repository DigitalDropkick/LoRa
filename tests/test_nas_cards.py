"""Tests for NAS export cards on the capture screen."""
from meshdeck import nas_cards


def test_cards_group_by_scan_folder_and_parse_stamp():
    entries = [
        "38-94-ed-eb-59-82/wireless.target_capture-2026-12-28-1850/manifest.json",
        "38-94-ed-eb-59-82/wireless.target_capture-2026-12-28-1850/receipt.json",
        "38-94-ed-eb-59-82/wireless.target_capture-2026-12-28-1850/artifacts/capture.pcap",
        "misc/wireless.hop_capture-2026-12-28-1850/artifacts/hop.txt",
    ]
    cards = nas_cards.cards_from_listing(entries)
    assert len(cards) == 2
    first = next(card for card in cards if card["capture"].startswith("38-94"))
    assert first["kind"] == "pcap"
    assert first["state"] == "complete"
    assert first["title"] == "wireless.target_capture-2026-12-28-1850"
    assert first["collected_at"] > 0
    assert first["nas"] == "38-94-ed-eb-59-82/wireless.target_capture-2026-12-28-1850"
    second = next(card for card in cards if card["capture"].startswith("misc"))
    assert second["state"] == "partial"
    assert "manifest missing" in second["description"]


def test_listing_reports_nas_error_when_router_cannot_reach_share():
    class Result:
        returncode = 1
        stdout = ""
        stderr = "NT_STATUS_ACCESS_DENIED listing \\*"

    cards, error = nas_cards.listing("root@router", runner=lambda host, command: Result())
    assert cards == []
    assert "ACCESS_DENIED" in error


def test_listing_returns_cards_when_share_answers():
    class Result:
        returncode = 0
        stderr = ""
        stdout = '["38-94-ed-eb-59-82/scan-2026-12-28-1850/manifest.json"]'

    cards, error = nas_cards.listing("root@router", runner=lambda host, command: Result())
    assert error == ""
    assert len(cards) == 1
