"""Tests for the private, atomic X750 field-evidence inbox."""

import hashlib
import json
import stat
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import os

import pytest

import meshdeck.field_evidence as field_evidence
from meshdeck.field_evidence import FieldEvidenceInbox


def receipt(job_id="job-1789330000-123", state="complete", partial=False):
    envelope_id = hashlib.sha256(("field-evidence/v1\0x750\0" + job_id).encode()).hexdigest()
    return {
        "schema": "field-evidence/v1",
        "envelope_id": envelope_id,
        "source": {
            "type": "x750",
            "id": "x750",
            "action_id": "network.fping",
            "collector_version": "4.2.1",
        },
        "job": {"id": job_id, "state": state, "partial": partial},
        "time": {
            "observed_at": 1789330000,
            "started_at": 1789330000,
            "ended_at": 1789330001,
            "clock_quality": "unknown",
        },
        "summary": {"kind": "generic_job_receipt"},
        "artifacts": [],
        "privacy": {"options": True, "stdout": True, "location": True, "payload": True},
    }


def publish(tmp_path, record):
    directory = tmp_path / "outbox" / record["envelope_id"]
    directory.mkdir(parents=True)
    (directory / "receipt.json").write_text(json.dumps(record))
    return directory


def test_complete_generic_receipt_is_imported_and_readable(tmp_path):
    record = receipt()
    directory = publish(tmp_path, record)
    inbox = FieldEvidenceInbox(tmp_path / "inbox")

    assert inbox.import_receipt(directory) == {
        "envelope_id": record["envelope_id"],
        "imported": True,
    }
    assert inbox.get(record["envelope_id"]) == record
    assert inbox.list() == [record]
    stored = tmp_path / "inbox" / "receipts" / record["envelope_id"] / "receipt.json"
    for path in (tmp_path / "inbox", stored.parent, stored):
        assert stat.S_IMODE(path.stat().st_mode) == (0o600 if path.is_file() else 0o700)


def test_small_attached_artifact_is_imported_and_readable(tmp_path):
    record = receipt()
    payload = b"public small evidence\n"
    record["artifacts"] = [
        {
            "name": "native-output.txt",
            "kind": "text",
            "content_type": "text/plain",
            "size": len(payload),
            "sha256": hashlib.sha256(payload).hexdigest(),
            "availability": "attached",
        }
    ]
    directory = publish(tmp_path, record)
    (directory / "artifacts").mkdir()
    (directory / "artifacts" / "native-output.txt").write_bytes(payload)
    inbox = FieldEvidenceInbox(tmp_path / "inbox")

    inbox.import_receipt(directory)

    assert inbox.artifact(record["envelope_id"], "native-output.txt") == payload
    assert inbox.get(record["envelope_id"])["artifacts"] == record["artifacts"]


def test_attached_artifact_can_be_streamed_with_verification_and_rewind(tmp_path):
    record = receipt()
    payload = b"streamed evidence" * 1000
    record["artifacts"] = [{
        "name": "capture.pcap",
        "kind": "pcap",
        "content_type": "application/vnd.tcpdump.pcap",
        "size": len(payload),
        "sha256": hashlib.sha256(payload).hexdigest(),
        "availability": "attached",
    }]
    directory = publish(tmp_path, record)
    (directory / "artifacts").mkdir()
    (directory / "artifacts" / "capture.pcap").write_bytes(payload)
    inbox = FieldEvidenceInbox(tmp_path / "inbox")
    inbox.import_receipt(directory)

    with inbox.open_artifact(record["envelope_id"], "capture.pcap") as stream:
        assert stream.read(7) == payload[:7]
        assert stream.read() == payload[7:]


def test_streamed_artifact_change_during_read_is_detected(tmp_path):
    record = receipt()
    payload = b"streamed evidence"
    record["artifacts"] = [{
        "name": "capture.pcap",
        "kind": "pcap",
        "content_type": "application/vnd.tcpdump.pcap",
        "size": len(payload),
        "sha256": hashlib.sha256(payload).hexdigest(),
        "availability": "attached",
    }]
    directory = publish(tmp_path, record)
    (directory / "artifacts").mkdir()
    (directory / "artifacts" / "capture.pcap").write_bytes(payload)
    inbox = FieldEvidenceInbox(tmp_path / "inbox")
    inbox.import_receipt(directory)
    stored = (
        tmp_path / "inbox" / "receipts" / record["envelope_id"]
        / "artifacts" / "capture.pcap"
    )

    with pytest.raises(ValueError, match="changed during reading"):
        with inbox.open_artifact(record["envelope_id"], "capture.pcap") as stream:
            assert stream.read(4) == payload[:4]
            stored.write_bytes(b"changed evidence!")


@pytest.mark.parametrize(
    "changes",
    [
        {"schema": "field-evidence/v2"},
        {"envelope_id": "0" * 64},
        {"stdout": "secret output"},
        {"options": {"token": "secret"}},
    ],
)
def test_malformed_schema_or_non_generic_payload_is_not_visible(tmp_path, changes):
    record = receipt()
    record.update(changes)
    directory = publish(tmp_path, record)
    inbox = FieldEvidenceInbox(tmp_path / "inbox")

    with pytest.raises(ValueError):
        inbox.import_receipt(directory)

    assert inbox.list() == []


def test_duplicate_restart_is_byte_for_byte_idempotent(tmp_path):
    record = receipt()
    directory = publish(tmp_path, record)
    inbox = FieldEvidenceInbox(tmp_path / "inbox")
    inbox.import_receipt(directory)
    stored = tmp_path / "inbox" / "receipts" / record["envelope_id"] / "receipt.json"
    before = (stored.read_bytes(), stored.stat().st_mtime_ns)

    assert inbox.import_receipt(directory) == {
        "envelope_id": record["envelope_id"],
        "imported": False,
    }

    assert (stored.read_bytes(), stored.stat().st_mtime_ns) == before
    assert inbox.list() == [record]


def test_oversize_receipt_is_rejected_without_becoming_visible(tmp_path):
    record = receipt()
    directory = publish(tmp_path, record)
    with (directory / "receipt.json").open("a") as stream:
        stream.write(" " * (256 * 1024))
    inbox = FieldEvidenceInbox(tmp_path / "inbox")
    with pytest.raises(ValueError):
        inbox.import_receipt(directory)

    assert inbox.list() == []


@pytest.mark.parametrize("actual", [b"", b"tampered evidence!!"])
def test_attached_size_or_hash_mismatch_degrades_to_partial_receipt(tmp_path, actual):
    record = receipt()
    payload = b"expected evidence"
    record["artifacts"] = [
        {
            "name": "native-output.txt",
            "kind": "text",
            "content_type": "text/plain",
            "size": len(payload),
            "sha256": hashlib.sha256(payload).hexdigest(),
            "availability": "attached",
        }
    ]
    directory = publish(tmp_path, record)
    (directory / "artifacts").mkdir()
    (directory / "artifacts" / "native-output.txt").write_bytes(actual)
    inbox = FieldEvidenceInbox(tmp_path / "inbox")

    with pytest.raises(ValueError):
        inbox.import_receipt(directory)

    assert inbox.list() == []
    assert list((tmp_path / "inbox" / "receipts").iterdir()) == []


def test_failed_attachment_retains_partial_generic_receipt(tmp_path):
    record = receipt()
    payload = b"expected evidence"
    record["artifacts"] = [{
        "name": "native-output.txt",
        "kind": "text",
        "content_type": "text/plain",
        "size": len(payload),
        "sha256": hashlib.sha256(payload).hexdigest(),
        "availability": "attached",
    }]
    directory = publish(tmp_path, record)
    (directory / "artifacts").mkdir()
    (directory / "artifacts" / "native-output.txt").write_bytes(b"tampered")
    inbox = FieldEvidenceInbox(tmp_path / "inbox")

    result = inbox.import_receipt(directory)

    assert result["imported"] is True
    stored = inbox.get(record["envelope_id"])
    assert stored["job"]["partial"] is True
    assert stored["summary"] == {"kind": "generic_job_receipt"}
    assert stored["artifacts"][0]["availability"] == "expired"


def test_failed_attachment_write_cleans_atomic_staging(tmp_path, monkeypatch):
    record = receipt()
    payload = b"public small evidence\n"
    record["artifacts"] = [
        {
            "name": "native-output.txt",
            "kind": "text",
            "content_type": "text/plain",
            "size": len(payload),
            "sha256": hashlib.sha256(payload).hexdigest(),
            "availability": "attached",
        }
    ]
    directory = publish(tmp_path, record)
    (directory / "artifacts").mkdir()
    (directory / "artifacts" / "native-output.txt").write_bytes(payload)
    inbox = FieldEvidenceInbox(tmp_path / "inbox")
    original = Path.write_bytes

    def fail_during_import(path, data):
        if tmp_path / "inbox" in path.parents and path.name == "native-output.txt":
            raise OSError("simulated full disk")
        return original(path, data)

    monkeypatch.setattr(Path, "write_bytes", fail_during_import)
    with pytest.raises(OSError, match="simulated full disk"):
        inbox.import_receipt(directory)

    assert inbox.list() == []
    assert list((tmp_path / "inbox" / "receipts").iterdir()) == []
    assert list((tmp_path / "inbox").glob(".staging/*")) == []


def test_inbox_entry_ceiling_rejects_new_envelope_atomically(tmp_path, monkeypatch):
    monkeypatch.setattr(field_evidence, "MAX_INBOX_ENTRIES", 1, raising=False)
    first = receipt()
    second = receipt(job_id="job-1789330001-123")
    first_directory = publish(tmp_path, first)
    second_directory = publish(tmp_path, second)
    inbox = FieldEvidenceInbox(tmp_path / "inbox")
    inbox.import_receipt(first_directory)

    with pytest.raises(ValueError):
        inbox.import_receipt(second_directory)

    assert inbox.list() == [first]
    assert list((tmp_path / "inbox").glob(".staging/*")) == []


def test_artifact_that_grew_after_sealing_imports_its_sealed_prefix(tmp_path):
    record = receipt(state="running", partial=True)
    payload = b"sealed pcap bytes\n" * 8
    record["summary"] = {"kind": "live_segment_receipt"}
    record["segment"] = {
        "name": "cycle-r1-client1-ch11.pcap",
        "index": 1,
        "order": 1789330000000000000,
        "channel": 11,
        "round": 1,
        "kind": "client",
    }
    record["artifacts"] = [{
        "name": "cycle-r1-client1-ch11.pcap",
        "kind": "pcap",
        "content_type": "application/vnd.tcpdump.pcap",
        "availability": "attached",
        "size": len(payload),
        "sha256": hashlib.sha256(payload).hexdigest(),
    }]
    record["envelope_id"] = hashlib.sha256(
        ("field-evidence/v1\0x750\0" + record["job"]["id"] + "\0"
         + record["segment"]["name"] + "\0" + record["artifacts"][0]["sha256"]).encode()
    ).hexdigest()
    directory = publish(tmp_path, record)
    (directory / "artifacts").mkdir()
    (directory / "artifacts" / "cycle-r1-client1-ch11.pcap").write_bytes(payload + b"late growth")
    inbox = FieldEvidenceInbox(tmp_path / "inbox")

    assert inbox.import_receipt(directory)["imported"] is True
    assert inbox.artifact(record["envelope_id"], "cycle-r1-client1-ch11.pcap") == payload


def test_inbox_prunes_oldest_receipts_when_it_reaches_the_ceiling(tmp_path, monkeypatch):
    monkeypatch.setattr(field_evidence, "MAX_INBOX_ENTRIES", 3, raising=False)
    monkeypatch.setattr(field_evidence, "PRUNE_TARGET_ENTRIES", 2, raising=False)
    inbox = FieldEvidenceInbox(tmp_path / "inbox")
    records = []
    for index in range(3):
        record = receipt(job_id=f"job-178933000{index}-123")
        records.append(record)
        inbox.import_receipt(publish(tmp_path, record))
    oldest = tmp_path / "inbox" / "receipts" / records[0]["envelope_id"]
    for index, record in enumerate(records):
        path = tmp_path / "inbox" / "receipts" / record["envelope_id"]
        os.utime(path, (1_700_000_000 + index, 1_700_000_000 + index))

    newest = receipt(job_id="job-1789330009-123")
    inbox.import_receipt(publish(tmp_path, newest))

    stored = {path.name for path in (tmp_path / "inbox" / "receipts").iterdir()}
    assert newest["envelope_id"] in stored
    assert records[0]["envelope_id"] not in stored
    assert oldest.name not in stored
    assert len(stored) == 3


def test_inbox_byte_ceiling_rejects_new_envelope(tmp_path, monkeypatch):
    first = receipt()
    second = receipt(job_id="job-1789330001-123")
    first_directory = publish(tmp_path, first)
    second_directory = publish(tmp_path, second)
    inbox = FieldEvidenceInbox(tmp_path / "inbox")
    inbox.import_receipt(first_directory)
    stored = tmp_path / "inbox" / "receipts" / first["envelope_id"] / "receipt.json"
    monkeypatch.setattr(field_evidence, "MAX_INBOX_BYTES", stored.stat().st_size)

    with pytest.raises(ValueError):
        inbox.import_receipt(second_directory)

    assert inbox.list() == [first]


def test_duplicate_with_changed_stored_attachment_is_not_idempotent(tmp_path):
    record = receipt()
    payload = b"public small evidence\n"
    record["artifacts"] = [
        {
            "name": "native-output.txt",
            "kind": "text",
            "content_type": "text/plain",
            "size": len(payload),
            "sha256": hashlib.sha256(payload).hexdigest(),
            "availability": "attached",
        }
    ]
    directory = publish(tmp_path, record)
    (directory / "artifacts").mkdir()
    (directory / "artifacts" / "native-output.txt").write_bytes(payload)
    inbox = FieldEvidenceInbox(tmp_path / "inbox")
    inbox.import_receipt(directory)
    stored = (
        tmp_path / "inbox" / "receipts" / record["envelope_id"] / "artifacts" / "native-output.txt"
    )
    stored.write_bytes(b"locally corrupted")

    with pytest.raises(ValueError):
        inbox.import_receipt(directory)

    assert stored.read_bytes() == b"locally corrupted"


@pytest.mark.parametrize(
    "state,partial",
    [("complete", True), ("stopped", True), ("failed", True)],
)
def test_states_unknown_action_and_remote_or_expired_artifacts_are_preserved(
    tmp_path, state, partial
):
    record = receipt(state=state, partial=partial)
    record["source"]["action_id"] = "future.collector_v99"
    record["artifacts"] = [
        {
            "name": "large.pcap",
            "kind": "pcap",
            "content_type": "application/vnd.tcpdump.pcap",
            "size": 16777217,
            "sha256": hashlib.sha256(b"remote").hexdigest(),
            "availability": "remote",
        },
        {
            "name": "missing.pcap",
            "kind": "pcap",
            "content_type": "application/vnd.tcpdump.pcap",
            "size": None,
            "sha256": None,
            "availability": "expired",
        },
    ]
    directory = publish(tmp_path, record)
    inbox = FieldEvidenceInbox(tmp_path / "inbox")

    inbox.import_receipt(directory)

    assert inbox.get(record["envelope_id"]) == record
    assert inbox.artifact(record["envelope_id"], "large.pcap") is None
    assert inbox.artifact(record["envelope_id"], "missing.pcap") is None


def test_symlinked_artifact_directory_is_rejected(tmp_path):
    record = receipt()
    payload = b"public small evidence\n"
    record["artifacts"] = [
        {
            "name": "native-output.txt",
            "kind": "text",
            "content_type": "text/plain",
            "size": len(payload),
            "sha256": hashlib.sha256(payload).hexdigest(),
            "availability": "attached",
        }
    ]
    directory = publish(tmp_path, record)
    external = tmp_path / "external"
    external.mkdir()
    (external / "native-output.txt").write_bytes(payload)
    (directory / "artifacts").symlink_to(external, target_is_directory=True)
    inbox = FieldEvidenceInbox(tmp_path / "inbox")
    with pytest.raises(ValueError):
        inbox.import_receipt(directory)

    assert inbox.list() == []


def test_symlinked_inbox_root_is_rejected(tmp_path):
    external = tmp_path / "external-inbox"
    external.mkdir()
    link = tmp_path / "inbox-link"
    link.symlink_to(external, target_is_directory=True)

    with pytest.raises(ValueError):
        FieldEvidenceInbox(link)

    assert list(external.iterdir()) == []


def test_reading_changed_stored_attachment_fails_verification(tmp_path):
    record = receipt()
    payload = b"public small evidence\n"
    record["artifacts"] = [
        {
            "name": "native-output.txt",
            "kind": "text",
            "content_type": "text/plain",
            "size": len(payload),
            "sha256": hashlib.sha256(payload).hexdigest(),
            "availability": "attached",
        }
    ]
    directory = publish(tmp_path, record)
    (directory / "artifacts").mkdir()
    (directory / "artifacts" / "native-output.txt").write_bytes(payload)
    inbox = FieldEvidenceInbox(tmp_path / "inbox")
    inbox.import_receipt(directory)
    stored = (
        tmp_path / "inbox" / "receipts" / record["envelope_id"] / "artifacts" / "native-output.txt"
    )
    stored.write_bytes(b"locally corrupted")

    with pytest.raises(ValueError):
        inbox.artifact(record["envelope_id"], "native-output.txt")


def test_duplicate_json_keys_are_rejected(tmp_path):
    record = receipt()
    directory = publish(tmp_path, record)
    raw = (directory / "receipt.json").read_text()
    (directory / "receipt.json").write_text(
        raw.replace('"schema":', '"schema":"field-evidence/v2","schema":', 1)
    )
    inbox = FieldEvidenceInbox(tmp_path / "inbox")
    with pytest.raises(ValueError):
        inbox.import_receipt(directory)

    assert inbox.list() == []


def test_concurrent_duplicate_imports_are_serialized(tmp_path):
    record = receipt()
    directory = publish(tmp_path, record)
    inboxes = [FieldEvidenceInbox(tmp_path / "inbox") for _ in range(2)]

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda inbox: inbox.import_receipt(directory), inboxes))

    assert sorted(result["imported"] for result in results) == [False, True]
    assert inboxes[0].list() == [record]


@pytest.mark.parametrize(
    "section,key,value",
    [
        ("source", "type", "pocket"),
        ("source", "id", "another-x750"),
        ("source", "action_id", ""),
        ("source", "collector_version", None),
        ("job", "id", "job-other"),
        ("job", "state", "running"),
        ("job", "state", []),
        ("job", "partial", 1),
        ("time", "observed_at", "1789330000"),
        ("summary", "kind", "stdout"),
        ("privacy", "stdout", "yes"),
    ],
)
def test_malformed_source_job_time_summary_or_privacy_is_rejected(tmp_path, section, key, value):
    record = receipt()
    record[section][key] = value
    directory = publish(tmp_path, record)
    inbox = FieldEvidenceInbox(tmp_path / "inbox")

    with pytest.raises(ValueError):
        inbox.import_receipt(directory)

    assert inbox.list() == []


@pytest.mark.parametrize("name", ["../secret", "/tmp/secret", "folder/file", "a..b"])
def test_artifact_path_traversal_is_rejected(tmp_path, name):
    record = receipt()
    record["artifacts"] = [
        {
            "name": name,
            "kind": "text",
            "content_type": "text/plain",
            "size": 0,
            "sha256": hashlib.sha256(b"").hexdigest(),
            "availability": "attached",
        }
    ]
    directory = publish(tmp_path, record)
    inbox = FieldEvidenceInbox(tmp_path / "inbox")

    with pytest.raises(ValueError):
        inbox.import_receipt(directory)

    assert inbox.list() == []


def cycle_receipt(name, segment, payload=b"pcap segment"):
    record = receipt(job_id="job-1798425910-32042", state="running", partial=True)
    record["source"]["action_id"] = "wireless.cycle_scan"
    record["summary"] = {"kind": "live_segment_receipt"}
    record["segment"] = {"name": name, "index": 1, "order": 1798425926318010454, **segment}
    record["artifacts"] = [{
        "name": name,
        "kind": "pcap",
        "content_type": "application/vnd.tcpdump.pcap",
        "size": len(payload),
        "sha256": hashlib.sha256(payload).hexdigest(),
        "availability": "attached",
    }]
    record["envelope_id"] = hashlib.sha256(
        ("field-evidence/v1\0x750\0" + record["job"]["id"] + "\0" + name + "\0"
         + record["artifacts"][0]["sha256"]).encode()
    ).hexdigest()
    return record


@pytest.mark.parametrize(
    "name,segment",
    [
        ("cycle-r1-survey-phy0-ch40.pcap",
         {"kind": "survey", "phy": "phy0", "channel": 40, "round": 1}),
        ("cycle-r1-ap4-ch153.pcap", {"kind": "ap", "ap": 4, "channel": 153, "round": 1}),
        ("cycle-r1-client2-ch153.pcap",
         {"kind": "client", "client": 2, "channel": 153, "round": 1}),
    ],
)
def test_cycle_scan_segment_receipt_is_imported(tmp_path, name, segment):
    record = cycle_receipt(name, segment)
    directory = publish(tmp_path, record)
    (directory / "artifacts").mkdir()
    (directory / "artifacts" / name).write_bytes(b"pcap segment")
    inbox = FieldEvidenceInbox(tmp_path / "inbox")

    assert inbox.import_receipt(directory) == {
        "envelope_id": record["envelope_id"],
        "imported": True,
    }
    assert inbox.get(record["envelope_id"]) == record


def test_cycle_scan_segment_with_unknown_kind_is_rejected(tmp_path):
    record = cycle_receipt(
        "cycle-r1-ap4-ch153.pcap",
        {"kind": "probe", "ap": 4, "channel": 153, "round": 1},
    )
    directory = publish(tmp_path, record)
    inbox = FieldEvidenceInbox(tmp_path / "inbox")

    with pytest.raises(ValueError):
        inbox.import_receipt(directory)

    assert inbox.list() == []
