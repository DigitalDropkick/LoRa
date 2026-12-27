"""Synthetic retained Pocket archives for bounded original-frame reads."""

import hashlib
import io
import json
import sqlite3
import struct
import zipfile

import pytest

from meshdeck.capture_frames import CaptureFrames

AP = bytes.fromhex("020000000001")
MEMBER = "beacons/" + "0" * 32 + "/2412.beacons.pcap"
STAMP = 1700000000


def digest(data):
    return hashlib.sha256(data).hexdigest()


def ie(tag, data):
    return bytes((tag, len(data))) + data


def beacon(*, extra=b"", flags=0, kind=0x80):
    radio = struct.pack("<BBHIBxHHbb", 0, 0, 16, 0x6A, flags, 2412, 0, -47, -96)
    header = bytes((kind, 0, 0, 0)) + b"\xff" * 6 + AP + AP + b"\x20\x01"
    fixed = struct.pack("<QHH", 1234, 100, 17)
    return radio + header + fixed + ie(0, b"Fixture") + extra


def record(packet, *, sub=123456, original=None):
    return struct.pack(
        "<IIII", STAMP, sub, len(packet), len(packet) if original is None else original
    ) + packet


def pcap(*packets):
    header = struct.pack("<IHHIIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 127)
    return header + b"".join(record(packet) for packet in packets)


def pcap_variant(packet, endian, magic, scale):
    header = struct.pack(endian + "IHHIIII", magic, 2, 4, 0, 0, 65535, 127)
    return header + struct.pack(
        endian + "IIII", STAMP, scale // 4, len(packet), len(packet)
    ) + packet


def archive(folder, data, *, survey="capture", session="survey", member=MEMBER):
    native = folder / "native.zip"
    with zipfile.ZipFile(native, "w") as out:
        manifest = {
            "schema": "dd-pocket-retained-results-v1",
            "entries": [{
                "kind": "beacons",
                "session_id": session,
                "title": survey,
                "id": member.split("/")[1],
                "files": [member.rsplit("/", 1)[1]],
            }],
        }
        out.writestr("manifest.json", json.dumps(manifest))
        out.writestr(member, data)
        out.writestr(
            "SHA256SUMS",
            digest(json.dumps(manifest).encode()) + "  manifest.json\n"
            + digest(data) + "  " + member,
        )
    parent = folder / "parent.zip"
    with zipfile.ZipFile(parent, "w") as out:
        out.write(native, "termux/results.zip")
    return parent


def sweep_archive(folder, data, *, survey="capture"):
    session = MEMBER.split("/")[1]
    native = folder / "sweep-native.zip"
    metadata = json.dumps({"id": session, "survey": survey}).encode()
    with zipfile.ZipFile(native, "w") as out:
        out.writestr("session.json", metadata)
        out.writestr(MEMBER, data)
        out.writestr(
            "SHA256SUMS",
            digest(metadata) + "  session.json\n" + digest(data) + "  " + MEMBER,
        )
    parent = folder / "sweep-parent.zip"
    with zipfile.ZipFile(parent, "w") as out:
        out.write(native, "native/" + session + ".zip")
    return parent


def identity(folder, parent, data, *, session="survey", **changes):
    db = sqlite3.connect(folder / "history.sqlite3")
    db.executescript(
        """PRAGMA user_version=1;
        CREATE TABLE artifact(digest PRIMARY KEY,path,kind,rows,t);
        CREATE TABLE environment_file(artifact,installation,session,name,digest,bytes);
        """
    )
    parent_digest = digest(parent.read_bytes())
    db.execute(
        "INSERT INTO artifact VALUES(?,?,'analysis export',0,0)",
        (parent_digest, str(parent)),
    )
    db.execute(
        "INSERT INTO environment_file VALUES(?,'fixture',?,?,?,?)",
        (parent_digest, session, MEMBER, digest(data), len(data)),
    )
    db.commit()
    db.close()
    return {
        "artifact": parent_digest,
        "installation": "fixture",
        "session": session,
        "survey": "capture",
        "mhz": 2412,
        "member": MEMBER,
        **changes,
    }


def test_page_reads_first_verified_beacon_from_retained_parent_zip(tmp_path):
    packet = beacon()
    capture = pcap(packet)
    parent = archive(tmp_path, capture)
    params = identity(tmp_path, parent, capture)

    result = CaptureFrames(tmp_path).page(params)

    assert "next_offset" not in result
    row, = result["frames"]
    assert row["offset"] == 24
    assert row["pcap_sha256"] == digest(capture)
    assert row["member"] == MEMBER
    assert row["sha256"] == digest(packet)
    assert row["at"] == STAMP + 0.123456
    assert row["frame_kind"] == "beacon"
    assert row["transmitter"] == AP.hex(":")
    assert row["bssid"] == AP.hex(":")
    assert row["receiver"] == {"flags": 0, "freq": 2412, "signal": -47, "noise": -96}
    assert row["stored_bytes"] == len(packet)
    assert row["original_bytes"] == len(packet)
    assert row["truncated"] is False


def test_frame_decodes_receiver_header_and_ordered_known_unknown_elements(tmp_path):
    packet = beacon(extra=ie(3, b"\x06") + ie(250, b"\x01\xac\x77") + ie(250, b""))
    capture = pcap(packet)
    parent = archive(tmp_path, capture)
    params = identity(tmp_path, parent, capture)

    result = CaptureFrames(tmp_path).frame({
        **params, "offset": 24, "sha256": digest(packet),
    })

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
    assert result["fields"][1]["label"] == "DS primary channel"
    assert result["fields"][2]["label"] == "Unrecognized element"
    original = bytes.fromhex(result["radiotap_hex"] + result["header_hex"])
    for field in result["fields"]:
        assert field["offset"] == len(original)
        original += (
            bytes((field["id"], field["declared_bytes"]))
            + bytes.fromhex(field["value_hex"])
        )
    original += bytes.fromhex(result["trailer_hex"])
    assert original == packet
    assert digest(original) == result["sha256"]


def test_frame_information_elements_are_bounded_with_ordered_continuation(tmp_path):
    packet = beacon(extra=b"".join(ie(250, bytes((index,))) for index in range(40)))
    capture = pcap(packet)
    parent = archive(tmp_path, capture)
    params = identity(tmp_path, parent, capture)
    request = {**params, "offset": 24, "sha256": digest(packet)}
    reader = CaptureFrames(tmp_path)

    first = reader.frame(request)

    assert len(first["fields"]) == 32
    assert first["next_element_start"] == 32
    assert [field["id"] for field in first["fields"]] == [0] + [250] * 31

    second = reader.frame({**request, "element_start": first["next_element_start"]})

    assert len(second["fields"]) == 9
    assert "next_element_start" not in second
    assert [field["value_hex"] for field in second["fields"]] == [
        bytes((index,)).hex() for index in range(31, 40)
    ]


def test_frame_pages_are_bounded_to_one_hundred_rows_with_absolute_continuation(tmp_path):
    capture = pcap(*(beacon(extra=ie(250, bytes((index,)))) for index in range(101)))
    parent = archive(tmp_path, capture)
    params = identity(tmp_path, parent, capture)
    reader = CaptureFrames(tmp_path)

    first = reader.page(params)

    assert len(first["frames"]) == 100
    assert first["frames"][0]["offset"] == 24
    assert first["next_offset"] > first["frames"][-1]["offset"]

    second = reader.page({**params, "offset": first["next_offset"]})

    assert len(second["frames"]) == 1
    assert second["frames"][0]["offset"] == first["next_offset"]
    assert "next_offset" not in second


def test_truncated_information_element_retains_declared_length_and_original_hex(tmp_path):
    packet = beacon(extra=b"\xdd\x09\x02")
    capture = pcap(packet)
    parent = archive(tmp_path, capture)
    params = identity(tmp_path, parent, capture)

    result = CaptureFrames(tmp_path).frame({
        **params, "offset": 24, "sha256": digest(packet),
    })

    field = result["fields"][-1]
    assert field["id"] == 221
    assert field["declared_bytes"] == 9
    assert field["value_hex"] == "02"
    assert field["complete"] is False
    assert result["element_list_complete"] is False


@pytest.mark.parametrize("key,value", [
    ("survey", "other"),
    ("mhz", 5200),
    ("member", "beacons/" + "1" * 32 + "/2412.beacons.pcap"),
    ("session", "other"),
    ("installation", "other"),
    ("artifact", "1" * 64),
])
def test_frame_page_requires_exact_capture_identity(tmp_path, key, value):
    capture = pcap(beacon())
    parent = archive(tmp_path, capture)
    params = identity(tmp_path, parent, capture, **{key: value})

    with pytest.raises((KeyError, ValueError)):
        CaptureFrames(tmp_path).page(params)


def test_frame_requires_expected_packet_digest(tmp_path):
    packet = beacon()
    capture = pcap(packet)
    parent = archive(tmp_path, capture)
    params = identity(tmp_path, parent, capture)

    with pytest.raises(ValueError, match="Frame SHA-256 mismatch"):
        CaptureFrames(tmp_path).frame({**params, "offset": 24, "sha256": "1" * 64})


@pytest.mark.parametrize("capture", [
    b"\x0a\x0d\x0d\x0a" + bytes(20),
    struct.pack("<IHHIIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 1),
    struct.pack("<IHHIIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 127) + b"\x00",
    pcap(beacon())[:-1],
])
def test_frame_page_rejects_pcapng_unsupported_and_truncated_inputs(tmp_path, capture):
    parent = archive(tmp_path, capture)
    params = identity(tmp_path, parent, capture)

    with pytest.raises(ValueError):
        CaptureFrames(tmp_path).page(params)


def test_frame_page_rejects_changed_parent_archive(tmp_path):
    capture = pcap(beacon())
    parent = archive(tmp_path, capture)
    params = identity(tmp_path, parent, capture)
    with parent.open("ab") as out:
        out.write(b"changed")

    with pytest.raises(ValueError, match="parent ZIP SHA-256 mismatch"):
        CaptureFrames(tmp_path).page(params)


def test_page_reads_verified_sweep_native_member(tmp_path):
    capture = pcap(beacon())
    parent = sweep_archive(tmp_path, capture)
    session = MEMBER.split("/")[1]
    params = identity(tmp_path, parent, capture, session=session)

    result = CaptureFrames(tmp_path).page(params)

    assert [row["offset"] for row in result["frames"]] == [24]


def test_probe_response_retains_ordered_information_elements(tmp_path):
    packet = beacon(kind=0x50, extra=ie(250, b"\x01") + ie(250, b"\x02"))
    capture = pcap(packet)
    parent = archive(tmp_path, capture)
    params = identity(tmp_path, parent, capture)

    result = CaptureFrames(tmp_path).frame({
        **params, "offset": 24, "sha256": digest(packet),
    })

    assert result["frame_kind"] == "probe_response"
    assert [field["value_hex"] for field in result["fields"][-2:]] == ["01", "02"]


@pytest.mark.parametrize("endian,magic,scale", [
    ("<", 0xA1B2C3D4, 10**6),
    (">", 0xA1B2C3D4, 10**6),
    ("<", 0xA1B23C4D, 10**9),
    (">", 0xA1B23C4D, 10**9),
])
def test_page_supports_all_classic_pcap_timestamp_encodings(tmp_path, endian, magic, scale):
    capture = pcap_variant(beacon(), endian, magic, scale)
    parent = archive(tmp_path, capture)
    params = identity(tmp_path, parent, capture)

    row, = CaptureFrames(tmp_path).page(params)["frames"]

    assert row["at"] == STAMP + 0.25


def test_page_rejects_changed_member_even_with_updated_parent_digest(tmp_path):
    original = pcap(beacon(extra=ie(250, b"a")))
    changed = pcap(beacon(extra=ie(250, b"b")))
    assert len(original) == len(changed)
    parent = archive(tmp_path, original)
    params = identity(tmp_path, parent, original)
    with zipfile.ZipFile(parent) as outer:
        nested = outer.read("termux/results.zip")
    changed_native = tmp_path / "changed-native.zip"
    with zipfile.ZipFile(io.BytesIO(nested)) as source, zipfile.ZipFile(changed_native, "w") as out:
        for info in source.infolist():
            out.writestr(info, changed if info.filename == MEMBER else source.read(info))
    with zipfile.ZipFile(parent, "w") as out:
        out.write(changed_native, "termux/results.zip")
    changed_parent = digest(parent.read_bytes())
    db = sqlite3.connect(tmp_path / "history.sqlite3")
    db.execute("UPDATE artifact SET digest=? WHERE digest=?", (changed_parent, params["artifact"]))
    db.execute(
        "UPDATE environment_file SET artifact=? WHERE artifact=?",
        (changed_parent, params["artifact"]),
    )
    db.commit()
    db.close()

    with pytest.raises(ValueError, match="capture SHA-256 mismatch"):
        CaptureFrames(tmp_path).page({**params, "artifact": changed_parent})


def test_page_preserves_undecodable_packet_offset_and_digest(tmp_path):
    empty_radiotap = struct.pack("<BBHI", 0, 0, 8, 0)
    capture = pcap(beacon(), b"\x00", empty_radiotap)
    parent = archive(tmp_path, capture)
    params = identity(tmp_path, parent, capture)

    result = CaptureFrames(tmp_path).page(params)

    assert len(result["frames"]) == 3
    row = result["frames"][1]
    assert row["offset"] == 24 + len(record(beacon()))
    assert row["sha256"] == digest(b"\x00")
    assert row["frame_kind"] == "undecodable"
    assert row["decode_error"] == "Invalid radiotap"
    assert "receiver" not in row
    empty = result["frames"][2]
    assert empty["sha256"] == digest(empty_radiotap)
    assert empty["frame_kind"] == "undecodable"
    assert empty["decode_error"] == "Truncated 802.11 frame"
