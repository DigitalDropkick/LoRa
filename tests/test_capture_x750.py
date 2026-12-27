"""Synthetic X750 attached PCAPs for bounded original-frame reads."""

import hashlib
import json
import struct

import pytest

from meshdeck.capture_x750 import CaptureX750
from meshdeck.field_evidence import FieldEvidenceInbox

AP = bytes.fromhex("020000000001")
STAMP = 1700000000
JOB = "job-1789330000-123"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def ie(tag, data):
    return bytes((tag, len(data))) + data


def beacon(*, extra=b"", flags=0, kind=0x80):
    radio = struct.pack("<BBHIBxHHbb", 0, 0, 16, 0x6A, flags, 2412, 0, -47, -96)
    header = bytes((kind, 0, 0, 0)) + b"\xff" * 6 + AP + AP + b"\x20\x01"
    fixed = struct.pack("<QHH", 1234, 100, 17)
    return radio + header + fixed + ie(0, b"Fixture") + extra


def ethernet(*, payload=b"payload"):
    udp = struct.pack("!HHHH", 1234, 53, 8 + len(payload), 0) + payload
    ip = struct.pack(
        "!BBHHHBBH4s4s", 0x45, 0, 20 + len(udp), 0, 0, 64, 17, 0,
        bytes((192, 0, 2, 1)), bytes((198, 51, 100, 2)),
    )
    return bytes.fromhex("0200000000aa0200000000bb0800") + ip + udp


def pcap(*packets, link=127):
    header = struct.pack("<IHHIIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, link)
    records = [
        struct.pack("<IIII", STAMP, 123456, len(packet), len(packet)) + packet
        for packet in packets
    ]
    return header + b"".join(records)


def pcap_variant(packet, endian, magic, scale, *, link=127):
    header = struct.pack(endian + "IHHIIII", magic, 2, 4, 0, 0, 65535, link)
    return header + struct.pack(
        endian + "IIII", STAMP, scale // 4, len(packet), len(packet)
    ) + packet


def receipt(*artifacts):
    envelope_id = hashlib.sha256(("field-evidence/v1\0x750\0" + JOB).encode()).hexdigest()
    return {
        "schema": "field-evidence/v1",
        "envelope_id": envelope_id,
        "source": {
            "type": "x750",
            "id": "x750",
            "action_id": "wireless.capture",
            "collector_version": "4.2.1",
        },
        "job": {"id": JOB, "state": "complete", "partial": False},
        "time": {
            "observed_at": 1789330000,
            "started_at": 1789330000,
            "ended_at": 1789330001,
            "clock_quality": "unknown",
        },
        "summary": {"kind": "generic_job_receipt"},
        "artifacts": list(artifacts),
        "privacy": {"options": True, "stdout": True, "location": True, "payload": True},
    }


def artifact(data, *, name="capture.pcap", availability="attached"):
    return {
        "name": name,
        "kind": "pcap",
        "content_type": "application/vnd.tcpdump.pcap",
        "size": len(data) if availability != "expired" else None,
        "sha256": digest(data) if availability != "expired" else None,
        "availability": availability,
    }


def publish(tmp_path, record, attachments):
    directory = tmp_path / "outbox" / record["envelope_id"]
    directory.mkdir(parents=True)
    (directory / "receipt.json").write_text(json.dumps(record))
    if attachments:
        (directory / "artifacts").mkdir()
        for name, data in attachments.items():
            (directory / "artifacts" / name).write_bytes(data)
    inbox = FieldEvidenceInbox(tmp_path / "field-evidence")
    inbox.import_receipt(directory)
    return inbox


def attached(tmp_path, data, *, name="capture.pcap"):
    record = receipt(artifact(data, name=name))
    inbox = publish(tmp_path, record, {name: data})
    return inbox, {
        "source": "x750",
        "installation": "x750",
        "capture": JOB,
        "digest": digest(data),
        "segment": name,
    }


def test_page_reads_radiotap_with_exact_x750_identity(tmp_path):
    packet = beacon()
    capture = pcap(packet)
    inbox, params = attached(tmp_path, capture)

    result = CaptureX750(tmp_path).page(params)

    assert "next_offset" not in result
    row, = result["frames"]
    assert row["offset"] == 24
    assert row["source"] == "x750"
    assert row["installation"] == "x750"
    assert row["capture"] == JOB
    assert row["digest"] == digest(capture)
    assert row["segment"] == "capture.pcap"
    assert row["pcap_sha256"] == digest(capture)
    assert row["member"] == "capture.pcap"
    assert row["sha256"] == digest(packet)
    assert row["at"] == STAMP + 0.123456
    assert row["frame_kind"] == "beacon"
    assert row["transmitter"] == AP.hex(":")
    assert row["bssid"] == AP.hex(":")
    assert row["receiver"] == {"flags": 0, "freq": 2412, "signal": -47, "noise": -96}
    assert inbox.get(inbox.list()[0]["envelope_id"])["job"]["id"] == JOB


def test_frame_decodes_receiver_header_and_ordered_known_unknown_elements(tmp_path):
    packet = beacon(extra=ie(3, b"\x06") + ie(250, b"\x01\xac\x77") + ie(250, b""))
    capture = pcap(packet)
    _, params = attached(tmp_path, capture)

    result = CaptureX750(tmp_path).frame({
        **params, "offset": 24, "sha256": digest(packet),
    })

    assert result["source"] == "x750"
    assert result["capture"] == JOB
    assert result["segment"] == "capture.pcap"
    assert result["receiver"] == {"flags": 0, "freq": 2412, "signal": -47, "noise": -96}
    assert result["initial_radiotap_fields"] == [1, 3, 5, 6]
    assert result["transmitter_clock_us"] == 1234
    assert result["sequence"] == 18
    assert result["fragment"] == 0
    assert result["interval_tu"] == 100
    assert result["capability_bits"] == "1100"
    assert result["element_list_complete"] is True
    assert [field["id"] for field in result["fields"]] == [0, 3, 250, 250]
    assert [field["value_hex"] for field in result["fields"][-2:]] == ["01ac77", ""]
    original = bytes.fromhex(result["radiotap_hex"] + result["header_hex"])
    for field in result["fields"]:
        original += (
            bytes((field["id"], field["declared_bytes"]))
            + bytes.fromhex(field["value_hex"])
        )
    original += bytes.fromhex(result["trailer_hex"])
    assert original == packet


def test_ethernet_page_exposes_bounded_ip_headers_without_fake_wifi_fields(tmp_path):
    packet = ethernet()
    capture = pcap(packet, link=1)
    _, params = attached(tmp_path, capture)

    row, = CaptureX750(tmp_path).page(params)["frames"]

    assert row["offset"] == 24
    assert row["sha256"] == digest(packet)
    assert row["frame_kind"] == "ipv4"
    assert row["ethernet"] == {
        "destination": "02:00:00:00:00:aa",
        "source": "02:00:00:00:00:bb",
        "ethertype": 2048,
    }
    assert row["network"] == {
        "source": "192.0.2.1",
        "destination": "198.51.100.2",
        "protocol": 17,
    }
    assert "receiver" not in row
    assert "frame_type" not in row
    assert "transmitter" not in row


def test_ethernet_frame_returns_original_hex_and_bounded_transport_fields(tmp_path):
    packet = ethernet(payload=b"application bytes are not decoded")
    capture = pcap(packet, link=1)
    _, params = attached(tmp_path, capture)

    result = CaptureX750(tmp_path).frame({
        **params, "offset": 24, "sha256": digest(packet),
    })

    assert result["source"] == "x750"
    assert result["capture"] == JOB
    assert result["segment"] == "capture.pcap"
    assert result["frame_kind"] == "ipv4"
    assert result["packet_hex"] == packet.hex()
    assert result["transport"] == {"source_port": 1234, "destination_port": 53}
    assert "fields" not in result
    assert "radiotap_hex" not in result


@pytest.mark.parametrize("link,packet,kind", [
    (127, beacon(), "beacon"),
    (1, ethernet(), "ipv4"),
])
@pytest.mark.parametrize("endian,magic,scale", [
    ("<", 0xA1B2C3D4, 10**6),
    (">", 0xA1B2C3D4, 10**6),
    ("<", 0xA1B23C4D, 10**9),
    (">", 0xA1B23C4D, 10**9),
])
def test_page_supports_all_classic_pcap_encodings_for_both_links(
    tmp_path, link, packet, kind, endian, magic, scale
):
    capture = pcap_variant(packet, endian, magic, scale, link=link)
    _, params = attached(tmp_path, capture)

    row, = CaptureX750(tmp_path).page(params)["frames"]

    assert row["at"] == STAMP + 0.25
    assert row["frame_kind"] == kind


def test_frame_pages_are_bounded_to_one_hundred_rows_with_continuation(tmp_path):
    capture = pcap(*(beacon(extra=ie(250, bytes((index,)))) for index in range(101)))
    _, params = attached(tmp_path, capture)
    reader = CaptureX750(tmp_path)

    first = reader.page(params)

    assert len(first["frames"]) == 100
    assert first["next_offset"] > first["frames"][-1]["offset"]

    second = reader.page({**params, "offset": first["next_offset"]})

    assert len(second["frames"]) == 1
    assert second["frames"][0]["offset"] == first["next_offset"]
    assert "next_offset" not in second


def test_frame_information_elements_are_bounded_with_ordered_continuation(tmp_path):
    packet = beacon(extra=b"".join(ie(250, bytes((index,))) for index in range(40)))
    capture = pcap(packet)
    _, params = attached(tmp_path, capture)
    request = {**params, "offset": 24, "sha256": digest(packet)}
    reader = CaptureX750(tmp_path)

    first = reader.frame(request)

    assert len(first["fields"]) == 32
    assert first["next_element_start"] == 32

    second = reader.frame({**request, "element_start": first["next_element_start"]})

    assert len(second["fields"]) == 9
    assert "next_element_start" not in second
    assert [field["value_hex"] for field in second["fields"]] == [
        bytes((index,)).hex() for index in range(31, 40)
    ]


@pytest.mark.parametrize("key,value", [
    ("source", "pocket"),
    ("installation", "another-x750"),
    ("capture", "job-1789330001-123"),
    ("digest", "1" * 64),
    ("segment", "other.pcap"),
])
def test_page_requires_exact_x750_source_job_artifact_and_segment(tmp_path, key, value):
    capture = pcap(beacon())
    _, params = attached(tmp_path, capture)

    with pytest.raises((KeyError, ValueError)):
        CaptureX750(tmp_path).page({**params, key: value})


def test_frame_requires_expected_packet_digest(tmp_path):
    packet = beacon()
    capture = pcap(packet)
    _, params = attached(tmp_path, capture)

    with pytest.raises(ValueError, match="Frame SHA-256 mismatch"):
        CaptureX750(tmp_path).frame({**params, "offset": 24, "sha256": "1" * 64})


@pytest.mark.parametrize("capture", [
    b"\x0a\x0d\x0d\x0a" + bytes(20),
    struct.pack("<IHHIIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 101),
    struct.pack("<IHHIIII", 0xA1B2C3D4, 2, 4, 0, 0, 16 * 1024 * 1024 + 1, 127),
    struct.pack("<IHHIIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 127) + b"\x00",
    pcap(beacon())[:-1],
    pcap() + struct.pack("<IIII", STAMP, 0, 65536, 65536),
    pcap() + struct.pack("<IIII", STAMP, 0, 10, 9) + bytes(10),
])
def test_page_rejects_pcapng_unsupported_oversized_and_truncated_inputs(tmp_path, capture):
    _, params = attached(tmp_path, capture)

    with pytest.raises(ValueError):
        CaptureX750(tmp_path).page(params)


def test_remote_and_expired_artifacts_remain_receipts_without_artifact_reads(
    tmp_path, monkeypatch
):
    remote = artifact(b"remote capture", name="remote.pcap", availability="remote")
    remote["size"] = 64 * 1024 * 1024 + 1
    expired = artifact(b"", name="expired.pcap", availability="expired")
    record = receipt(remote, expired)
    inbox = publish(tmp_path, record, {})
    calls = []
    original = FieldEvidenceInbox.open_artifact

    def tracked(self, envelope_id, name):
        calls.append((envelope_id, name))
        return original(self, envelope_id, name)

    monkeypatch.setattr(FieldEvidenceInbox, "open_artifact", tracked)
    base = {"source": "x750", "installation": "x750", "capture": JOB}
    for name, value in (("remote.pcap", remote["sha256"]), ("expired.pcap", "0" * 64)):
        with pytest.raises((KeyError, ValueError)):
            CaptureX750(tmp_path).page({
                **base, "digest": value, "segment": name,
            })

    assert calls == []
    assert inbox.get(record["envelope_id"]) == record
    assert inbox.list() == [record]


def test_short_ethernet_frame_preserves_digest_offset_and_original_hex(tmp_path):
    packet = b"\x02\x00"
    capture = pcap(packet, link=1)
    _, params = attached(tmp_path, capture)
    reader = CaptureX750(tmp_path)

    row, = reader.page(params)["frames"]
    assert row["offset"] == 24
    assert row["sha256"] == digest(packet)
    assert row["frame_kind"] == "undecodable"

    detail = reader.frame({**params, "offset": 24, "sha256": digest(packet)})
    assert detail["packet_hex"] == packet.hex()
    assert detail["decode_error"] == "Truncated Ethernet frame"


def test_changed_stored_pcap_fails_streaming_verification(tmp_path):
    capture = pcap(beacon())
    inbox, params = attached(tmp_path, capture)
    stored = (
        tmp_path / "field-evidence" / "receipts" / inbox.list()[0]["envelope_id"]
        / "artifacts" / "capture.pcap"
    )
    changed = bytearray(capture)
    changed[-1] ^= 1
    stored.write_bytes(changed)

    with pytest.raises(ValueError, match="failed verification"):
        CaptureX750(tmp_path).page(params)


def test_segment_and_digest_resolve_within_multiple_receipts_for_same_job(tmp_path):
    first_packet = beacon(extra=ie(250, b"first"))
    first_capture = pcap(first_packet)
    _, first_params = attached(tmp_path, first_capture, name="one.pcap")
    second_packet = beacon(extra=ie(250, b"second"))
    second_capture = pcap(second_packet)
    second_record = receipt(artifact(second_capture, name="two.pcap"))
    second_record["envelope_id"] = "1" * 64
    stored = (
        tmp_path / "field-evidence" / "receipts" / second_record["envelope_id"]
    )
    (stored / "artifacts").mkdir(parents=True)
    (stored / "receipt.json").write_text(json.dumps(second_record))
    (stored / "artifacts" / "two.pcap").write_bytes(second_capture)
    second_params = {
        **first_params, "digest": digest(second_capture), "segment": "two.pcap",
    }

    first_row, = CaptureX750(tmp_path).page(first_params)["frames"]
    second_row, = CaptureX750(tmp_path).page(second_params)["frames"]

    assert first_row["sha256"] == digest(first_packet)
    assert first_row["segment"] == "one.pcap"
    assert second_row["sha256"] == digest(second_packet)
    assert second_row["segment"] == "two.pcap"
