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


def test_direct_put_batches_mkdirs_and_put_in_one_smbclient_session(tmp_path, monkeypatch):
    calls = []

    def fake_smb(command, timeout=900):
        calls.append(command)
        return Result()

    monkeypatch.setattr(x750_nas, "_smb", fake_smb)
    source = tmp_path / "capture.pcap"
    source.write_bytes(b"pcap")
    size = x750_nas.direct_put("misc/scan-2026-12-28-1850/artifacts/capture.pcap", source)
    assert size == 4
    assert len(calls) == 1, calls
    assert calls[0] == (
        "mkdir misc; mkdir misc/scan-2026-12-28-1850; "
        "mkdir misc/scan-2026-12-28-1850/artifacts; "
        'put "' + str(source) + '" "misc/scan-2026-12-28-1850/artifacts/capture.pcap"'
    ), calls[0]


def test_direct_put_raises_on_smb_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(x750_nas, "_smb", lambda command, timeout=900: Result(returncode=1, stderr="NT_STATUS_ACCESS_DENIED"))
    source = tmp_path / "capture.pcap"
    source.write_bytes(b"pcap")
    with pytest.raises(x750_nas.NasUnreachable, match="ACCESS_DENIED"):
        x750_nas.direct_put("misc/scan/artifacts/capture.pcap", source)


def test_upload_bulk_pulls_from_router_uploads_and_clears_bulk(tmp_path):
    manifest = {
        "schema": "ddk-nas-export/v1",
        "job": "job-2",
        "jobs": ["job-1", "job-2"],
        "files": [{"name": "hop.txt", "size": 4, "sha256": "aa"}],
        "bulk": [{"name": "wireless.pcap", "size": 9}],
    }
    pcap = b"pcapbytes"
    put = {}

    def runner(host, command, **kwargs):
        if "get-b64" in command and "manifest.json" in command:
            return Result(stdout=base64.b64encode(json.dumps(manifest).encode()).decode())
        raise AssertionError("unexpected router call: " + command)

    def fake_bytes(host, command, timeout=1800):
        if command.endswith("/job-2/wireless.pcap"):
            return Result(returncode=1, stdout=b"")
        if command.endswith("/job-1/wireless.pcap"):
            return Result(returncode=0, stdout=pcap)
        raise AssertionError("unexpected artifact read: " + command)

    def putter(relpath, source):
        put[relpath] = source.read_bytes()
        return len(put[relpath])

    import meshdeck.x750_nas as module
    saved = module._ssh_bytes
    module._ssh_bytes = fake_bytes
    try:
        result = x750_nas.upload_bulk("root@router", "misc/scan/", runner=runner, putter=putter)
    finally:
        module._ssh_bytes = saved
    assert result == {"uploaded": 1, "bytes": len(pcap), "folder": "misc/scan"}, result
    assert put["misc/scan/artifacts/wireless.pcap"] == pcap
    written = json.loads(put["misc/scan/manifest.json"])
    assert written["bulk"] == [], written["bulk"]
    names = [entry["name"] for entry in written["files"]]
    assert names == ["hop.txt", "wireless.pcap"], names
    import hashlib
    assert written["files"][1]["sha256"] == hashlib.sha256(pcap).hexdigest()
    assert written["files"][1]["size"] == len(pcap)


def test_upload_bulk_is_a_noop_when_nothing_is_deferred():
    manifest = {"job": "job-1", "jobs": ["job-1"], "files": [], "bulk": []}

    def runner(host, command, **kwargs):
        return Result(stdout=base64.b64encode(json.dumps(manifest).encode()).decode())

    def putter(relpath, source):
        raise AssertionError("no upload expected")

    result = x750_nas.upload_bulk("root@router", "misc/scan", runner=runner, putter=putter)
    assert result == {"uploaded": 0, "bytes": 0, "folder": "misc/scan"}, result


def test_bulk_folders_lists_only_folders_with_pending_bulk():
    manifests = {
        "misc/a/manifest.json": {"bulk": [{"name": "x.pcap", "size": 2}]},
        "misc/b/manifest.json": {"bulk": []},
    }

    def runner(host, command, **kwargs):
        if " list " in command:
            return Result(stdout=json.dumps(sorted(manifests)))
        for name, payload in manifests.items():
            if name in command:
                return Result(stdout=base64.b64encode(json.dumps(payload).encode()).decode())
        raise AssertionError(command)

    assert x750_nas.bulk_folders("root@router", runner=runner) == ["misc/a"]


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
