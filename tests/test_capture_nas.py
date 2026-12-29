import json
from pathlib import Path

import pytest

from meshdeck import x750_nas
from meshdeck.capture import Capture
from meshdeck.capture_decrypt import CaptureDecrypt

MANIFEST = {
    "folder": "misc/wireless.handshake-2026-12-28-2311",
    "action": "wireless.handshake",
    "files": [
        {"name": "handshake.txt", "size": 225, "sha256": "a" * 64},
        {"name": "wireless.pcap", "size": 4649684, "sha256": "b" * 64},
    ],
    "bulk": [{"name": "hop-r1-phy1.pcap", "size": 2360623}],
}


def fake_fetch(host, relpath, destination, runner=None):
    destination = Path(destination)
    if relpath.endswith("manifest.json"):
        destination.write_text(json.dumps(MANIFEST))
        return
    if relpath.endswith("handshake.txt"):
        destination.write_text("handshake (M1+M2) captured\n")
        return
    raise x750_nas.NasUnreachable("missing " + relpath)


def test_nas_summary_reads_manifest_files_and_bulk(tmp_path, monkeypatch):
    monkeypatch.setattr(x750_nas, "fetch", fake_fetch)
    capture = Capture(tmp_path, nas_host="root@router")
    summary = capture.summary({
        "source": "x750",
        "installation": "nas",
        "capture": "misc/wireless.handshake-2026-12-28-2311",
    })
    names = {item["name"]: item for item in summary["artifacts"]}
    assert names["wireless.pcap"]["availability"] == "attached"
    assert names["wireless.pcap"]["digest"] == "b" * 64
    assert names["hop-r1-phy1.pcap"]["availability"] == "remote"
    assert summary["installation"] == "nas"
    assert summary["collected_at"] > 0


def test_nas_original_inlines_text_and_flags_binary(tmp_path, monkeypatch):
    monkeypatch.setattr(x750_nas, "fetch", fake_fetch)
    capture = Capture(tmp_path, nas_host="root@router")
    base = {"source": "x750", "installation": "nas",
            "capture": "misc/wireless.handshake-2026-12-28-2311"}
    text = capture.original({**base, "name": "handshake.txt"})
    assert "M1+M2" in text["original"]
    binary = capture.original({**base, "name": "wireless.pcap"})
    assert binary["download"] is True


def test_nas_download_resolves_by_digest_and_uses_direct_get(tmp_path, monkeypatch):
    monkeypatch.setattr(x750_nas, "fetch", fake_fetch)
    calls = []

    def fake_get(relpath, destination, timeout=900):
        calls.append(relpath)
        Path(destination).write_bytes(b"pcap-bytes")
        return 10

    monkeypatch.setattr(x750_nas, "direct_get", fake_get)
    monkeypatch.setattr("tempfile.gettempdir", lambda: str(tmp_path))
    capture = Capture(tmp_path, nas_host="root@router")
    path = capture.download({
        "source": "x750",
        "installation": "nas",
        "capture": "misc/wireless.handshake-2026-12-28-2311",
        "digest": "b" * 64,
    })
    assert calls == ["misc/wireless.handshake-2026-12-28-2311/artifacts/wireless.pcap"]
    assert Path(path).read_bytes() == b"pcap-bytes"


def test_publish_prunes_local_working_copies(tmp_path, monkeypatch):
    uploads = {}

    def fake_upload(host, relpath, data, runner=None):
        uploads[relpath] = data
        return len(data)

    monkeypatch.setattr(x750_nas, "upload", fake_upload)
    service = CaptureDecrypt(tmp_path, tmp_path / "wordlists", jobs_root=tmp_path)
    service.nas_host = "root@router"
    job = "c" * 64
    folder = tmp_path / "jobs" / job
    (folder / "nas" / "artifacts").mkdir(parents=True)
    (folder / "dictionaries").mkdir()
    (folder / "dictionaries" / "0.txt").symlink_to(tmp_path / "w.txt")
    (folder / "nas" / "artifacts" / "wireless.pcap").write_bytes(b"x")
    (folder / "input.pcap").write_bytes(b"x")
    (folder / "decrypted.pcap").write_bytes(b"x")
    (folder / "result.json").write_text(json.dumps({"state": "done", "job": job}))
    result = {"state": "done", "job": job, "password": "pw",
              "capture": "misc/wireless.handshake-2026-12-28-2311",
              "decrypted_pcap": str(folder / "decrypted.pcap")}
    service._publish_nas(result)
    assert result["nas_written"] is True
    assert not (folder / "nas").exists()
    assert not (folder / "dictionaries").exists()
    assert not (folder / "input.pcap").exists()
    assert not (folder / "decrypted.pcap").exists()
    assert (folder / "result.json").is_file()
    assert "misc/wireless.handshake-2026-12-28-2311/decrypt/decrypted.pcap" in uploads
    assert json.loads(uploads["misc/wireless.handshake-2026-12-28-2311/decrypt/result.json"])["nas_written"] is True


def test_decrypted_falls_back_to_nas_after_prune(tmp_path, monkeypatch):
    fetched = []

    def fake_get(relpath, destination, timeout=900):
        fetched.append(relpath)
        Path(destination).write_bytes(b"decrypted-bytes")
        return 15

    monkeypatch.setattr(x750_nas, "direct_get", fake_get)
    monkeypatch.setattr("tempfile.gettempdir", lambda: str(tmp_path))
    service = CaptureDecrypt(tmp_path, tmp_path / "wordlists", jobs_root=tmp_path)
    service.nas_host = "root@router"
    job = "d" * 64
    folder = tmp_path / "jobs" / job
    folder.mkdir(parents=True)
    (folder / "result.json").write_text(json.dumps({
        "state": "done", "job": job, "nas_written": True,
        "capture": "misc/wireless.handshake-2026-12-28-2311",
        "decrypted_pcap": str(folder / "decrypted.pcap"),
    }))
    path = service.decrypted(job)
    assert fetched == ["misc/wireless.handshake-2026-12-28-2311/decrypt/decrypted.pcap"]
    assert Path(path).read_bytes() == b"decrypted-bytes"
