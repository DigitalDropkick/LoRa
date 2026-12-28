"""Tests for reading the NAS export tree through the router."""
import base64
import json

import pytest

from meshdeck import x750_nas


class Result:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def test_list_entries_returns_relative_paths():
    seen = []

    def runner(host, command, **kwargs):
        seen.append((host, command))
        return Result(stdout=json.dumps(["38-94-ed-eb-59-82/scan-2026-12-28-1850/manifest.json"]))

    entries = x750_nas.list_entries("root@router", "38-94-ed-eb-59-82/", runner=runner)
    assert entries == ["38-94-ed-eb-59-82/scan-2026-12-28-1850/manifest.json"]
    assert seen[0][1] == "/usr/libexec/ddk-nas-export list '38-94-ed-eb-59-82/'"


def test_list_entries_reports_nas_unreachable():
    def runner(host, command, **kwargs):
        return Result(returncode=1, stderr="NT_STATUS_ACCESS_DENIED listing \\*")

    with pytest.raises(x750_nas.NasUnreachable, match="ACCESS_DENIED"):
        x750_nas.list_entries("root@router", "", runner=runner)


def test_list_entries_rejects_traversal():
    with pytest.raises(ValueError):
        x750_nas.list_entries("root@router", "../etc")


def test_fetch_writes_exact_bytes(tmp_path):
    payload = b"\xd4\xc3\xb2\xa1pcap-bytes"

    def runner(host, command, **kwargs):
        return Result(stdout=base64.b64encode(payload).decode())

    target = tmp_path / "capture.pcap"
    assert x750_nas.fetch("root@router", "a/b/capture.pcap", target, runner=runner) == len(payload)
    assert target.read_bytes() == payload


def test_pull_folder_copies_every_file(tmp_path):
    files = {
        "a/scan/manifest.json": b'{"schema":"ddk-nas-export/v1"}',
        "a/scan/artifacts/capture.pcap": b"pcap",
    }

    def runner(host, command, **kwargs):
        if " list " in command:
            return Result(stdout=json.dumps(sorted(files)))
        path = command.split("'")[1]
        return Result(stdout=base64.b64encode(files[path]).decode())

    written = x750_nas.pull_folder("root@router", "a/scan", tmp_path / "local", runner=runner)
    assert written == {"manifest.json": 30, "artifacts/capture.pcap": 4}
    assert (tmp_path / "local" / "artifacts" / "capture.pcap").read_bytes() == b"pcap"


def test_pull_folder_refuses_empty_export(tmp_path):
    def runner(host, command, **kwargs):
        return Result(stdout="[]")

    with pytest.raises(x750_nas.NasUnreachable, match="No files exported"):
        x750_nas.pull_folder("root@router", "a/scan", tmp_path, runner=runner)


def test_upload_sends_base64_to_put_b64():
    from meshdeck import x750_nas

    seen = {}

    class Result:
        returncode = 0
        stdout = '{"stored": true}'
        stderr = ""

    def runner(host, command, input=None):
        seen["host"] = host
        seen["command"] = command
        seen["input"] = input
        return Result()

    size = x750_nas.upload("root@router", "bssid/scan/decrypt/result.json", b"hello", runner=runner)
    assert size == 5
    assert seen["command"] == "/usr/libexec/ddk-nas-export put-b64 'bssid/scan/decrypt/result.json'"
    assert seen["input"] == "aGVsbG8="


def test_upload_raises_when_router_refuses():
    import pytest
    from meshdeck import x750_nas

    class Result:
        returncode = 1
        stdout = ""
        stderr = "NT_STATUS_ACCESS_DENIED"

    def runner(host, command, input=None):
        return Result()

    with pytest.raises(x750_nas.NasUnreachable):
        x750_nas.upload("root@router", "bssid/scan/decrypt/result.json", b"x", runner=runner)
