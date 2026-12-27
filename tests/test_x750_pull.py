import hashlib
import json
import shutil

import pytest

from test_field_evidence import publish, receipt
from meshdeck.field_evidence import FieldEvidenceInbox
from meshdeck.x750_pull import _acknowledge, pull


def config(tmp_path):
    return {
        "inbox": str(tmp_path / "inbox"),
        "staging": str(tmp_path / "staging"),
        "remote": "router:/overlay/ddk-field-console/field-evidence/v1",
    }


def transfer_for(directory):
    def transfer(remote, staging):
        shutil.copytree(directory, staging / directory.name)
    return transfer


def test_pull_imports_before_ack_and_is_idempotent_on_restart(tmp_path):
    record = receipt()
    directory = publish(tmp_path, record)
    acknowledged = []
    cfg = config(tmp_path)

    first = pull(cfg, transfer_for(directory), acknowledged.append)
    second = pull(cfg, transfer_for(directory), acknowledged.append)

    assert first == {"imported": 1, "duplicates": 0, "failed": 0}
    assert second == {"imported": 0, "duplicates": 1, "failed": 0}
    assert acknowledged == [record["envelope_id"], record["envelope_id"]]
    assert FieldEvidenceInbox(cfg["inbox"]).get(record["envelope_id"]) == record


def test_pull_does_not_ack_malformed_or_failed_evidence(tmp_path):
    record = receipt()
    record["summary"] = {"kind": "unexpected", "stdout": "private"}
    directory = publish(tmp_path, record)
    acknowledged = []

    result = pull(config(tmp_path), transfer_for(directory), acknowledged.append)

    assert result == {"imported": 0, "duplicates": 0, "failed": 1}
    assert acknowledged == []
    assert FieldEvidenceInbox(config(tmp_path)["inbox"]).list() == []


def test_x750_pull_has_a_bounded_fifteen_minute_timer():
    from pathlib import Path

    root = Path(__file__).parents[1]
    service = (root / "tools/field/meshdeck-x750-pull.service").read_text()
    timer = (root / "tools/field/meshdeck-x750-pull.timer").read_text()
    assert "meshdeck.x750_pull" in service
    assert "Type=oneshot" in service
    assert "OnUnitInactiveSec=15min" in timer


def test_ack_uses_exact_router_ack_verb(monkeypatch):
    calls = []
    monkeypatch.setattr("subprocess.run", lambda *args, **kwargs: calls.append(args[0]))
    envelope = "a" * 64

    _acknowledge("router", envelope)

    assert calls[0][-2:] == ["ack", envelope]

