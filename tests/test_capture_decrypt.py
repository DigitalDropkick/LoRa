"""Standalone WPA crack/decrypt jobs for attached X750 captures."""

import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_capture_x750 import (
    AP,
    JOB,
    artifact,
    attached,
    beacon,
    ethernet,
    pcap,
    publish,
    receipt,
)

from meshdeck.capture_decrypt import AirdecapDecryptor, CaptureDecrypt, HashcatRunner, _hashcat_argv, _tool_environment
from meshdeck.field_evidence import FieldEvidenceInbox

STA = bytes.fromhex("020000000002")


def test_portable_hashcat_environment_includes_opencl_and_linker_paths(tmp_path, monkeypatch):
    root = tmp_path / ".local/opt/capture-tools"
    library = root / "usr/lib/x86_64-linux-gnu"
    gcc = root / "usr/lib/gcc/x86_64-linux-gnu/14"
    vendors = root / "etc/OpenCL/vendors"
    for path in (library, gcc, vendors):
        path.mkdir(parents=True)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.delenv("LD_LIBRARY_PATH", raising=False)
    monkeypatch.delenv("LIBRARY_PATH", raising=False)
    environment = _tool_environment()
    assert environment["LD_LIBRARY_PATH"] == str(library)
    assert environment["LIBRARY_PATH"] == str(library) + ":" + str(gcc)
    assert environment["OCL_ICD_VENDORS"] == str(vendors)


def test_large_wordlist_sets_use_one_ordered_symlink_directory(tmp_path):
    root = tmp_path / "wordlists"
    root.mkdir()
    wordlists = []
    for index in range(33):
        path = root / (str(index) + ".txt")
        path.write_text("password\n")
        wordlists.append(path)
    folder = tmp_path / "job"
    folder.mkdir()
    argv = _hashcat_argv(folder, wordlists)
    assert argv[6] == str(folder / "dictionaries")
    links = sorted((folder / "dictionaries").iterdir())
    assert len(links) == 33
    assert all(path.is_symlink() for path in links)
    assert [path.resolve() for path in links] == wordlists
    assert _hashcat_argv(folder, wordlists[:32])[6:8] == [str(path) for path in wordlists[:2]]


def handshake_capture():
    def eapol(key_info, nonce, mic=b""):
        frame = bytearray(99)
        frame[1] = 3
        frame[5:7] = key_info.to_bytes(2, "big")
        frame[9:17] = b"replay01"
        frame[17:49] = nonce
        if mic:
            frame[81:97] = mic
        return bytes(frame)

    def data(source, destination, key):
        header = bytes((8, 0, 0, 0)) + destination + source + AP + b"\x20\x00"
        return beacon()[:16] + header + b"\xaa\xaa\x03\x00\x00\x00\x88\x8e" + key

    first = data(AP, STA, eapol(0x0080, b"A" * 32))
    second = data(STA, AP, eapol(0x0100, b"B" * 32, b"M" * 16))
    return pcap(beacon(), first, second)


class FakeHashcatRunner:
    def __init__(self, *, password=None, status=3, error=None):
        self.calls = []
        self.password = password
        self.status_code = status
        self.error = error

    def start(self, argv, folder):
        self.calls.append((argv, folder))
        if self.error:
            raise self.error
        if self.password is not None:
            (folder / "out.txt").write_text(self.password + "\n")
        (folder / "status.log").write_text(json.dumps({
            "status": self.status_code, "progress": [2, 10], "speed": [100],
        }) + "\n")


class FakeDecryptor:
    def __init__(self, error=None):
        self.calls = []
        self.error = error

    def decrypt(self, folder, password):
        self.calls.append((folder, password))
        if self.error:
            raise self.error
        output = folder / "decrypted.pcap"
        output.write_bytes(b"decrypted capture")
        return output


def test_decrypt_failure_is_a_private_persistent_job_error(tmp_path):
    _, identity = attached(tmp_path, handshake_capture())
    root = tmp_path / "wordlists"
    root.mkdir()
    (root / "words.txt").write_text("secret\n")
    runner = FakeHashcatRunner(password="secret")
    decryptor = FakeDecryptor(RuntimeError("secret helper output"))
    service = CaptureDecrypt(tmp_path, root, runner=runner, decryptor=decryptor)
    submitted = service.submit(identity)

    first = service.status(submitted["job"])
    second = service.status(submitted["job"])

    assert first == {"state": "error", "job": submitted["job"], "error": "Decryption failed"}
    assert second == first
    assert len(decryptor.calls) == 1


def test_airdecap_adapter_uses_hash_ssid_and_produces_decrypted_pcap(
    tmp_path, monkeypatch
):
    folder = tmp_path / "job"
    folder.mkdir()
    (folder / "input.pcap").write_bytes(b"encrypted")
    (folder / "hash.txt").write_text(
        "WPA*02*mic*ap*sta*46697874757265*nonce*eapol*00\n"
    )
    calls = []

    def fake_run(argv, **kwargs):
        calls.append((argv, kwargs))
        (folder / "input-dec.pcap").write_bytes(b"decrypted")
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(
        "meshdeck.capture_decrypt.shutil.which", lambda name: "/usr/bin/airdecap-ng"
    )
    monkeypatch.setattr("meshdeck.capture_decrypt.subprocess.run", fake_run)

    output = AirdecapDecryptor().decrypt(folder, "secret")

    assert output == folder / "decrypted.pcap"
    assert output.read_bytes() == b"decrypted"
    argv, kwargs = calls[0]
    assert argv[:5] == ["/usr/bin/airdecap-ng", "-e", "Fixture", "-p", "secret"]
    assert kwargs["cwd"] == folder
    assert kwargs["timeout"] == 300
    assert kwargs["start_new_session"] is True


def test_recovered_password_decrypts_once_and_is_returned_for_display(tmp_path):
    _, identity = attached(tmp_path, handshake_capture())
    root = tmp_path / "wordlists"
    root.mkdir()
    (root / "words.txt").write_text("secret\n")
    runner = FakeHashcatRunner(password="secret")
    decryptor = FakeDecryptor()
    service = CaptureDecrypt(tmp_path, root, runner=runner, decryptor=decryptor)
    submitted = service.submit(identity)

    first = service.status(submitted["job"])
    second = service.status(submitted["job"])

    assert first["state"] == "done"
    assert first["job"] == submitted["job"]
    assert Path(first["decrypted_pcap"]).read_bytes() == b"decrypted capture"
    assert second == first
    assert len(decryptor.calls) == 1
    assert decryptor.calls[0][1] == "secret"
    assert first["password"] == "secret"
    assert second["password"] == "secret"


def test_existing_done_job_backfills_recovered_password_for_display(tmp_path):
    _, identity = attached(tmp_path, handshake_capture())
    root = tmp_path / "wordlists"
    root.mkdir()
    (root / "words.txt").write_text("secret\n")
    service = CaptureDecrypt(tmp_path, root, runner=FakeHashcatRunner())
    job = service._job_id(identity)
    folder = service.jobs / job
    folder.mkdir(parents=True)
    (folder / "result.json").write_text(json.dumps({"state": "done", "job": job}))
    (folder / "out.txt").write_text("secret\n")

    result = service.status(job)

    assert result["state"] == "done"
    assert result["password"] == "secret"


def test_hashcat_start_failure_can_be_retried_after_repair(tmp_path):
    _, identity = attached(tmp_path, handshake_capture())
    root = tmp_path / "wordlists"
    root.mkdir()
    (root / "words.txt").write_text("password\n")
    runner = FakeHashcatRunner(error=OSError("hashcat missing"))
    service = CaptureDecrypt(tmp_path, root, runner=runner, decryptor=FakeDecryptor())

    first = service.submit(identity)
    assert first == {"state": "error", "job": first["job"], "error": "Hashcat unavailable"}

    runner.error = None
    runner.password = "secret"
    second = service.submit(identity)

    assert second["state"] == "running"
    assert len(runner.calls) == 2
    assert service.status(second["job"])["state"] == "done"


@pytest.mark.parametrize("hashcat_state,expected", [(5, "exhausted"), (7, "aborted")])
def test_hashcat_terminal_states_are_persistent(tmp_path, hashcat_state, expected):
    _, identity = attached(tmp_path, handshake_capture())
    root = tmp_path / "wordlists"
    root.mkdir()
    (root / "words.txt").write_text("password\n")
    runner = FakeHashcatRunner(status=hashcat_state)
    service = CaptureDecrypt(tmp_path, root, runner=runner)
    submitted = service.submit(identity)

    first = service.status(submitted["job"])
    second = service.status(submitted["job"])

    assert first == {"state": expected, "job": submitted["job"]}
    assert second == first


def test_default_hashcat_runner_bounds_log_and_retains_latest_status(tmp_path, monkeypatch):
    folder = tmp_path / "job"
    folder.mkdir()
    status = b'{"status": 3, "progress": [2, 10]}\n'

    def fake_popen(argv, **kwargs):
        target = kwargs["stdout"]
        fd = target if isinstance(target, int) else target.fileno()
        os.write(fd, b"x" * (300 * 1024) + status)
        return SimpleNamespace(pid=123)

    monkeypatch.setattr("meshdeck.capture_decrypt.subprocess.Popen", fake_popen)

    HashcatRunner().start(["hashcat", "--status-json"], folder)

    log = folder / "status.log"
    deadline = time.monotonic() + 1
    while time.monotonic() < deadline:
        if log.is_file() and log.stat().st_size == 256 * 1024:
            break
        time.sleep(0.01)
    assert log.stat().st_size <= 256 * 1024
    assert log.read_bytes().endswith(status)


def test_default_hashcat_runner_detaches_from_caller(tmp_path, monkeypatch):
    folder = tmp_path / "job"
    folder.mkdir()
    calls = []

    def fake_popen(argv, **kwargs):
        calls.append((argv, kwargs))
        return SimpleNamespace(pid=123)

    monkeypatch.setattr("meshdeck.capture_decrypt.subprocess.Popen", fake_popen)

    HashcatRunner().start(["hashcat", "--status-json"], folder)

    _, kwargs = calls[0]
    assert kwargs["cwd"] == folder
    assert kwargs["start_new_session"] is True
    assert kwargs["stderr"] is not None


def test_status_streams_hashcat_progress_without_exposing_private_files(tmp_path):
    _, identity = attached(tmp_path, handshake_capture())
    root = tmp_path / "wordlists"
    root.mkdir()
    (root / "words.txt").write_text("password\n")
    runner = FakeHashcatRunner()
    service = CaptureDecrypt(tmp_path, root, runner=runner)
    submitted = service.submit(identity)

    result = service.status(submitted["job"])

    assert result == {
        "state": "running",
        "job": submitted["job"],
        "log": ["20.0% · 2/10 · speed [100]"],
        "progress": 20.0,
        "eta_seconds": None,
        "speed": [100],
        "recovered": None,
        "wordlists_total": 1,
        "wordlists": ["words.txt"],
        "wordlists_left": 1,
    }
    assert "password" not in result


def test_status_includes_bounded_eta_when_hashcat_provides_it(tmp_path):
    _, identity = attached(tmp_path, handshake_capture())
    root = tmp_path / "wordlists"
    root.mkdir()
    (root / "words.txt").write_text("password\n")
    runner = FakeHashcatRunner()
    service = CaptureDecrypt(tmp_path, root, runner=runner)
    submitted = service.submit(identity)
    folder = runner.calls[0][1]
    (folder / "status.log").write_text(json.dumps({
        "status": 3,
        "progress": [2, 10],
        "estimated_stop": time.time() + 30,
    }) + "\n")

    result = service.status(submitted["job"])

    assert result["state"] == "running"
    assert result["progress"] == 20.0
    assert 0 <= result["eta_seconds"] <= 30


def test_concurrent_submit_starts_only_one_deterministic_job(tmp_path, monkeypatch):
    _, identity = attached(tmp_path, handshake_capture())
    root = tmp_path / "wordlists"
    root.mkdir()
    (root / "words.txt").write_text("password\n")
    runner = FakeHashcatRunner()
    services = [CaptureDecrypt(tmp_path, root, runner=runner) for _ in range(2)]
    barrier = threading.Barrier(2)
    from meshdeck import capture_decrypt

    original = capture_decrypt.wpa_hash.extract

    def synchronized_extract(path):
        try:
            barrier.wait(timeout=0.2)
        except threading.BrokenBarrierError:
            pass
        return original(path)

    monkeypatch.setattr(capture_decrypt.wpa_hash, "extract", synchronized_extract)

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda service: service.submit(identity), services))

    assert results[0]["job"] == results[1]["job"]
    assert len(runner.calls) == 1


def test_handshake_runs_hashcat_once_with_all_wordlists_smallest_first(tmp_path):
    _, identity = attached(tmp_path, handshake_capture())
    root = tmp_path / "wordlists"
    (root / "nested").mkdir(parents=True)
    candidates = []
    sizes = (5, 1, 4, 2, 3)
    for index, suffix in enumerate((".txt", ".lst", ".dic", ".gz", ".wordlist")):
        path = root / "nested" / f"list-{index}{suffix}"
        path.write_bytes(bytes(sizes[index]))
        candidates.append(path)
    expected = sorted(candidates, key=lambda path: path.stat().st_size)
    (root / "ignored.md").write_text("not a wordlist")
    runner = FakeHashcatRunner()
    service = CaptureDecrypt(tmp_path, root, runner=runner)

    first = service.submit(identity)
    second = service.submit(identity)

    assert first == {
        "state": "running",
        "job": first["job"],
        "wordlists_total": 5,
        "wordlists": ["list-1.lst", "list-3.gz", "list-4.wordlist", "list-2.dic", "list-0.txt"],
    }
    assert second == first
    assert len(runner.calls) == 1
    argv, folder = runner.calls[0]
    assert argv[argv.index("-m") + 1] == "22000"
    assert (folder / "hash.txt").read_text().startswith("WPA*02*")
    positions = [argv.index(str(path)) for path in expected]
    assert positions == sorted(positions)
    assert str(root / "ignored.md") not in argv


def test_remote_and_expired_artifacts_fail_without_artifact_reads(tmp_path, monkeypatch):
    remote = artifact(b"remote capture", name="remote.pcap", availability="remote")
    expired = artifact(b"", name="expired.pcap", availability="expired")
    record = receipt(remote, expired)
    inbox = publish(tmp_path, record, {})
    calls = []
    original = FieldEvidenceInbox.open_artifact

    def tracked(self, envelope_id, name):
        calls.append((envelope_id, name))
        return original(self, envelope_id, name)

    monkeypatch.setattr(FieldEvidenceInbox, "open_artifact", tracked)
    service = CaptureDecrypt(tmp_path, tmp_path / "wordlists")
    base = {"source": "x750", "installation": "x750", "capture": JOB}

    for name, value in (("remote.pcap", remote["sha256"]), ("expired.pcap", "0" * 64)):
        with pytest.raises((KeyError, ValueError)):
            service.submit({**base, "digest": value, "segment": name})

    assert calls == []
    assert inbox.get(record["envelope_id"]) == record
    assert list((tmp_path / "capture-decrypt" / "jobs").iterdir()) == []


def test_non_radiotap_capture_is_need_more_data(tmp_path):
    _, identity = attached(tmp_path, pcap(ethernet(), link=1))
    service = CaptureDecrypt(tmp_path, tmp_path / "wordlists")

    result = service.submit(identity)

    assert result["state"] == "need_more_data"


def test_capture_without_handshake_is_idempotently_need_more_data(tmp_path):
    _, identity = attached(tmp_path, pcap(beacon()))
    service = CaptureDecrypt(tmp_path, tmp_path / "wordlists")

    first = service.submit(identity)
    second = service.submit(identity)

    assert first["state"] == "need_more_data"
    assert first["job"]
    assert "handshake" in first["need"].lower()
    assert second == first
    assert service.status(first["job"]) == first


def test_capture_without_segment_combines_all_attached_pcaps(tmp_path):
    data = handshake_capture()
    record = receipt(
        artifact(data, name="seg-a.pcap"),
        artifact(data, name="seg-b.pcap"),
    )
    publish(tmp_path, record, {"seg-a.pcap": data, "seg-b.pcap": data})
    root = tmp_path / "wordlists"
    root.mkdir()
    (root / "words.txt").write_text("secret\n")
    runner = FakeHashcatRunner()
    service = CaptureDecrypt(tmp_path, root, runner=runner)

    result = service.submit({"source": "x750", "installation": "x750", "capture": JOB})

    assert result["state"] == "running"
    assert len(runner.calls) == 1
    folder = service.jobs / result["job"]
    assert (folder / "input.pcap").stat().st_size > len(data)
    assert len((folder / "hash.txt").read_text().splitlines()) >= 1


def test_nas_capture_pulls_folder_then_cracks(tmp_path, monkeypatch):
    from meshdeck import x750_nas

    data = handshake_capture()
    root = tmp_path / "wordlists"
    root.mkdir()
    (root / "words.txt").write_text("secret\n")
    runner = FakeHashcatRunner()
    monkeypatch.setenv("MESHDECK_NAS_SSH", "root@router")
    pulled = {}

    def fake_pull(host, folder, destination, runner=None):
        pulled["host"] = host
        pulled["folder"] = folder
        target = Path(destination) / "artifacts" / "capture.pcap"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        return {"artifacts/capture.pcap": len(data)}

    monkeypatch.setattr(x750_nas, "pull_folder", fake_pull)
    service = CaptureDecrypt(tmp_path, root, runner=runner)
    result = service.submit({
        "source": "x750", "installation": "nas",
        "capture": "38-94-ed-eb-59-82/wireless.target_capture-2026-12-28-1850",
    })
    assert result["state"] == "running"
    assert pulled == {
        "host": "root@router",
        "folder": "38-94-ed-eb-59-82/wireless.target_capture-2026-12-28-1850",
    }


def test_nas_capture_reports_unreachable_nas(tmp_path, monkeypatch):
    from meshdeck import x750_nas

    root = tmp_path / "wordlists"
    root.mkdir()
    (root / "words.txt").write_text("secret\n")
    monkeypatch.setenv("MESHDECK_NAS_SSH", "root@router")

    def fake_pull(host, folder, destination, runner=None):
        raise x750_nas.NasUnreachable("NT_STATUS_ACCESS_DENIED")

    monkeypatch.setattr(x750_nas, "pull_folder", fake_pull)
    service = CaptureDecrypt(tmp_path, root, runner=FakeHashcatRunner())
    result = service.submit({
        "source": "x750", "installation": "nas",
        "capture": "38-94-ed-eb-59-82/wireless.target_capture-2026-12-28-1850",
    })
    assert result["state"] == "error"
    assert "NAS unreachable" in result["error"]


def test_nas_capture_publishes_decrypt_result_back_to_nas(tmp_path, monkeypatch):
    from meshdeck import x750_nas

    data = handshake_capture()
    root = tmp_path / "wordlists"
    root.mkdir()
    (root / "words.txt").write_text("secret\n")
    monkeypatch.setenv("MESHDECK_NAS_SSH", "root@router")
    uploaded = {}

    def fake_pull(host, folder, destination, runner=None):
        target = Path(destination) / "artifacts" / "capture.pcap"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        return {"artifacts/capture.pcap": len(data)}

    def fake_upload(host, relpath, payload, runner=None):
        uploaded[relpath] = payload
        return len(payload)

    monkeypatch.setattr(x750_nas, "pull_folder", fake_pull)
    monkeypatch.setattr(x750_nas, "upload", fake_upload)
    service = CaptureDecrypt(tmp_path, root, runner=FakeHashcatRunner(password="secret"), decryptor=FakeDecryptor())
    capture = "38-94-ed-eb-59-82/wireless.target_capture-2026-12-28-1850"
    started = service.submit({"source": "x750", "installation": "nas", "capture": capture})
    assert started["state"] == "running"
    result = service.status(started["job"])
    assert result["state"] == "done", result
    assert result.get("nas_written") is True, result
    assert capture + "/decrypt/result.json" in uploaded
    assert capture + "/decrypt/decrypted.pcap" in uploaded
    assert b"secret" in uploaded[capture + "/decrypt/result.json"]


def test_nas_publish_failure_is_recorded_not_raised(tmp_path, monkeypatch):
    from meshdeck import x750_nas

    data = handshake_capture()
    root = tmp_path / "wordlists"
    root.mkdir()
    (root / "words.txt").write_text("secret\n")
    monkeypatch.setenv("MESHDECK_NAS_SSH", "root@router")

    def fake_pull(host, folder, destination, runner=None):
        target = Path(destination) / "artifacts" / "capture.pcap"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        return {"artifacts/capture.pcap": len(data)}

    def fake_upload(host, relpath, payload, runner=None):
        raise x750_nas.NasUnreachable("NT_STATUS_ACCESS_DENIED")

    monkeypatch.setattr(x750_nas, "pull_folder", fake_pull)
    monkeypatch.setattr(x750_nas, "upload", fake_upload)
    service = CaptureDecrypt(tmp_path, root, runner=FakeHashcatRunner(password="secret"), decryptor=FakeDecryptor())
    started = service.submit({
        "source": "x750", "installation": "nas",
        "capture": "38-94-ed-eb-59-82/wireless.target_capture-2026-12-28-1850",
    })
    result = service.status(started["job"])
    assert result["state"] == "done", result
    assert "NT_STATUS_ACCESS_DENIED" in result.get("nas_write_error", ""), result


def test_exhausted_job_is_resubmitted_instead_of_returning_the_cached_result(tmp_path):
    _, identity = attached(tmp_path, handshake_capture())
    root = tmp_path / "wordlists"
    root.mkdir()
    (root / "words.txt").write_text("password\n")
    runner = FakeHashcatRunner(status=5)
    service = CaptureDecrypt(tmp_path, root, runner=runner, decryptor=FakeDecryptor())

    first = service.submit(identity)
    assert service.status(first["job"])["state"] == "exhausted"

    (root / "0-known.txt").write_text("secret\n")
    runner.password = "secret"
    second = service.submit(identity)

    assert second["state"] == "running"
    assert len(runner.calls) == 2
    assert service.status(second["job"])["state"] == "done"


def test_force_resubmits_a_done_job(tmp_path):
    _, identity = attached(tmp_path, handshake_capture())
    root = tmp_path / "wordlists"
    root.mkdir()
    (root / "words.txt").write_text("secret\n")
    runner = FakeHashcatRunner(password="secret")
    service = CaptureDecrypt(tmp_path, root, runner=runner, decryptor=FakeDecryptor())

    first = service.submit(identity)
    assert service.status(first["job"])["state"] == "done"
    assert service.submit(identity)["state"] == "done"
    assert len(runner.calls) == 1

    forced = service.submit({**identity, "force": True})
    assert len(runner.calls) == 2
    assert forced["state"] == "running"


class DeadPidRunner:
    def __init__(self, pid):
        self.pid = pid

    def start(self, argv, folder):
        return self.pid


def test_dead_hashcat_child_flips_running_to_error(tmp_path):
    import subprocess

    _, identity = attached(tmp_path, handshake_capture())
    root = tmp_path / "wordlists"
    root.mkdir()
    (root / "words.txt").write_text("password\n")
    gone = subprocess.Popen(["true"])
    gone.wait()
    service = CaptureDecrypt(tmp_path, root, runner=DeadPidRunner(gone.pid), decryptor=FakeDecryptor())

    started = service.submit(identity)
    result = service.status(started["job"])

    assert result["state"] == "error"
    assert "Hashcat exited without a result" in result["error"]
