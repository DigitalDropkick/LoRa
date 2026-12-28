"""Per-MAC history across X750 captures and decrypt across time."""

import struct

from test_capture_x750 import AP, JOB, STAMP, artifact, beacon, pcap, publish, receipt

from meshdeck.capture_mac import MacHistory, normalize, scan_pcap

CLIENT = bytes.fromhex("0200000000cc")


def data_eapol():
    radio = struct.pack("<BBHIBxHHbb", 0, 0, 16, 0x6A, 0, 2412, 0, -47, -96)
    header = struct.pack("<H", 0x0188) + b"\x00\x00" + AP + CLIENT + AP + b"\x20\x01"
    qos = b"\x00\x00"
    llc = b"\xaa\xaa\x03\x00\x00\x00\x88\x8e"
    return radio + header + qos + llc + b"\x02\x03\x00\x5f\x02\x00\x8a\x00"


def deauth():
    radio = struct.pack("<BBHIBxHHbb", 0, 0, 16, 0x6A, 0, 2412, 0, -47, -96)
    header = struct.pack("<H", 0x00C0) + b"\x00\x00" + CLIENT + AP + AP + b"\x20\x01"
    return radio + header + struct.pack("<H", 7)


def test_scan_pcap_counts_macs_eapol_and_deauth():
    macs, ssids = scan_pcap(pcap(beacon(), data_eapol(), deauth()))

    assert ssids[AP.hex(":")] == "Fixture"
    client = macs[CLIENT.hex(":")]
    assert client["frames"] == 2
    assert client["rx"] == 1
    assert client["tx"] == 1
    assert client["eapol"] == 1
    assert client["deauth"] == 1
    assert client["first_at"] == STAMP * 1000 + 123
    assert client["last_at"] == STAMP * 1000 + 123
    assert macs[AP.hex(":")]["bssid"] == 3


def test_history_merges_every_capture_for_a_mac(tmp_path):
    capture = pcap(beacon(), data_eapol(), deauth())
    publish(tmp_path, receipt(artifact(capture)), {"capture.pcap": capture})

    result = MacHistory(tmp_path, tmp_path / "wordlists").history(CLIENT.hex(":"))

    assert result["mac"] == CLIENT.hex(":")
    row, = result["captures"]
    assert row["capture"] == JOB
    assert row["action"] == "wireless.capture"
    assert row["frames"] == 2
    assert row["eapol"] == 1
    assert row["deauth"] == 1
    assert row["networks"] == ["Fixture"]
    assert row["decrypt"]["job"]
    assert result["totals"]["captures"] == 1
    assert result["totals"]["frames"] == 2
    assert result["totals"]["networks"] == ["Fixture"]


def test_history_rejects_bad_mac_and_unknown_mac(tmp_path):
    capture = pcap(beacon())
    publish(tmp_path, receipt(artifact(capture)), {"capture.pcap": capture})
    service = MacHistory(tmp_path, tmp_path / "wordlists")

    assert service.history("AA-BB-CC-DD-EE-FF")["captures"] == []
    try:
        normalize("not-a-mac")
    except ValueError:
        pass
    else:
        raise AssertionError("bad MAC accepted")


def test_decrypt_mac_combines_captures_and_is_idempotent(tmp_path):
    capture = pcap(beacon(), data_eapol())
    publish(tmp_path, receipt(artifact(capture)), {"capture.pcap": capture})
    service = MacHistory(tmp_path, tmp_path / "wordlists")

    first = service.decrypt_mac(CLIENT.hex(":"))
    second = service.decrypt_mac(CLIENT.hex(":"))

    assert first["job"] == second["job"]
    assert first["state"] in {"need_more_data", "running", "error"}
    combined = service.decrypt.jobs / first["job"] / "input.pcap"
    assert combined.is_file()
    assert combined.read_bytes()[24:] == capture[24:]
