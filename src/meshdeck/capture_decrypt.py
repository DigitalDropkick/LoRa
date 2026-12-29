"""Private WPA crack/decrypt jobs for attached X750 PCAP artifacts."""

import fcntl
import hashlib
import importlib.util
import json
import os
import shutil
import struct
import subprocess
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from . import x750_nas
from .capture_x750 import CaptureX750

_HELPER = Path(__file__).resolve().parents[2] / "tools" / "field" / "wpa_hash.py"
_SPEC = importlib.util.spec_from_file_location("_meshdeck_wpa_hash", _HELPER)
wpa_hash = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(wpa_hash)


def _tool(name):
    executable = shutil.which(name)
    if executable:
        return executable
    portable = Path.home() / ".local/opt/capture-tools/usr/bin" / name
    return str(portable) if portable.is_file() else name


def _tool_environment():
    environment = os.environ.copy()
    root = Path.home() / ".local/opt/capture-tools"
    library = root / "usr/lib/x86_64-linux-gnu"
    vendors = root / "etc/OpenCL/vendors"
    if library.is_dir():
        current = environment.get("LD_LIBRARY_PATH")
        environment["LD_LIBRARY_PATH"] = str(library) + (f":{current}" if current else "")
        linker_paths = [str(library)]
        gcc_root = root / "usr/lib/gcc/x86_64-linux-gnu"
        if gcc_root.is_dir():
            linker_paths.extend(str(path) for path in sorted(gcc_root.iterdir()) if path.is_dir())
        current_linker = environment.get("LIBRARY_PATH")
        environment["LIBRARY_PATH"] = ":".join(linker_paths) + (f":{current_linker}" if current_linker else "")
    if vendors.is_dir():
        environment["OCL_ICD_VENDORS"] = str(vendors)
    return environment


def _hashcat_argv(folder, wordlists):
    dictionaries = [str(path) for path in wordlists]
    if len(dictionaries) > 32:
        directory = folder / "dictionaries"
        if directory.exists():
            shutil.rmtree(directory)
        directory.mkdir(mode=0o700)
        for index, path in enumerate(wordlists):
            (directory / (str(index).zfill(8) + path.suffix)).symlink_to(path)
        dictionaries = [str(directory)]
    return [
        _tool("hashcat"), "-m", "22000", "-a", "0", str(folder / "hash.txt"),
        *dictionaries,
        "--potfile-path", str(folder / "pot"),
        "--outfile", str(folder / "out.txt"), "--outfile-format", "2",
        "--status", "--status-timer", "2", "--status-json", "--quiet", "--force",
    ]


class HashcatRunner:
    """Start one detached hashcat process with bounded private status output."""

    @staticmethod
    def _pump_log(read_fd, folder):
        path = folder / "status.log"
        temporary = folder / ".status.log.tmp"
        retained = bytearray()
        with os.fdopen(read_fd, "rb") as stream:
            while chunk := stream.read(64 * 1024):
                retained.extend(chunk)
                if len(retained) > 256 * 1024:
                    del retained[:-256 * 1024]
                temporary.write_bytes(retained)
                temporary.chmod(0o600)
                temporary.replace(path)

    def start(self, argv, folder):
        (folder / "status.log").write_bytes(b"")
        read_fd, write_fd = os.pipe()
        thread = threading.Thread(
            target=self._pump_log, args=(read_fd, folder), daemon=True
        )
        thread.start()
        try:
            process = subprocess.Popen(
                argv,
                stdout=write_fd,
                stderr=subprocess.STDOUT,
                cwd=folder,
                start_new_session=True,
                env=_tool_environment(),
            )
        finally:
            os.close(write_fd)
        return process.pid


class AirdecapDecryptor:
    """Decrypt a WPA capture with the locally installed airdecap-ng helper."""

    def decrypt(self, folder, password):
        output = folder / "decrypted.pcap"
        if output.is_file():
            return output
        with (folder / "hash.txt").open("rb") as stream:
            line = stream.read(64 * 1024).decode("ascii", "replace").splitlines()[0]
        fields = line.split("*")
        if len(fields) < 6 or fields[0] != "WPA" or fields[1] not in {"01", "02"}:
            raise ValueError("WPA hash has no SSID")
        ssid = bytes.fromhex(fields[5]).decode("utf-8")
        executable = _tool("airdecap-ng")
        if not Path(executable).is_file() and not shutil.which(executable):
            raise FileNotFoundError("airdecap-ng is not installed")
        completed = subprocess.run(
            [executable, "-e", ssid, "-p", password, str(folder / "input.pcap")],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            cwd=folder,
            timeout=300,
            start_new_session=True,
        )
        created = folder / "input-dec.pcap"
        if completed.returncode != 0 or not created.is_file():
            raise ValueError("airdecap-ng did not produce a decrypted capture")
        created.replace(output)
        return output


class CaptureDecrypt:
    """Resolve exact attached captures and run deterministic local decrypt jobs."""

    def __init__(self, folder, wordlist_root, *, runner=None, decryptor=None, jobs_root=None):
        self.x750 = CaptureX750(Path(folder))
        self.nas_host = x750_nas.default_host()
        self.wordlist_root = Path(wordlist_root)
        self.runner = runner or HashcatRunner()
        self.decryptor = decryptor or AirdecapDecryptor()
        self.jobs = (
            Path(jobs_root) / "jobs"
            if jobs_root
            else Path(folder) / "capture-decrypt" / "jobs"
        )
        self.jobs.mkdir(mode=0o700, parents=True, exist_ok=True)

    @staticmethod
    def _job_id(identity):
        encoded = json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()
        return hashlib.sha256(encoded).hexdigest()

    @staticmethod
    def _save(folder, result):
        temporary = folder / ".result.json.tmp"
        temporary.write_text(json.dumps(result, sort_keys=True))
        temporary.chmod(0o600)
        temporary.replace(folder / "result.json")

    @staticmethod
    def _recovered_password(folder):
        path = folder / "out.txt"
        if not path.is_file():
            return None
        with path.open("rb") as stream:
            raw = stream.read(4097)
        lines = raw.decode("utf-8", "replace").splitlines()
        return lines[0] if lines and lines[0] else None

    @contextmanager
    def _locked(self):
        fd = os.open(self.jobs / ".lock", os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)

    @staticmethod
    def _reusable(saved, force):
        """A saved result is final unless the caller forces a retry or it failed."""
        if force:
            return False
        if saved.get("state") == "error":
            return saved.get("error") != "Hashcat unavailable"
        return saved.get("state") not in {"exhausted", "aborted"}

    def submit(self, params):
        force = bool(params.get("force"))
        if params.get("installation") == "nas":
            return self._submit_nas(params.get("capture") or "", force=force)
        if not params.get("segment"):
            return self._submit_capture(params, force=force)
        identity = self.x750._identity(params)
        source = self.x750._resolve(identity)
        job = self._job_id(identity)
        with self._locked():
            return self._submit_resolved(identity, source, job, force=force)

    def _submit_capture(self, params, force=False):
        installation = params.get("installation")
        capture = params.get("capture")
        if installation == "nas":
            return self._submit_nas(capture, force=force)
        records = [
            record for record in self.x750.x750.list()
            if record["source"]["id"] == installation and record["job"]["id"] == capture
        ]
        if not records:
            raise KeyError("Unknown X750 capture")
        artifacts = [
            (record, item)
            for record in records
            for item in record["artifacts"]
            if item["availability"] == "attached" and item["name"].lower().endswith(".pcap")
        ]
        if not artifacts:
            raise ValueError("No attached PCAP segments")
        identity = {"source": "x750", "installation": installation, "capture": capture}
        job = self._job_id(identity)
        with self._locked():
            folder = self.jobs / job
            result_path = folder / "result.json"
            if result_path.is_file():
                saved = json.loads(result_path.read_text())
                if self._reusable(saved, force):
                    return saved
                result_path.unlink()
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            combined = folder / "input.pcap"
            with combined.open("wb") as output:
                output.write(struct.pack("<IHHIIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 127))
                for record, item in artifacts:
                    with self.x750.x750.open_artifact(
                        record["envelope_id"], item["name"]
                    ) as stream:
                        try:
                            fmt = wpa_hash.pcap_header(stream)
                            for head, _ts, _orig, data in wpa_hash.packet_records(
                                stream, fmt, growing=True
                            ):
                                sec, sub, incl, original = struct.unpack(
                                    fmt[0] + "IIII", head
                                )
                                output.write(
                                    struct.pack("<IIII", sec, sub, incl, original) + data
                                )
                        except ValueError:
                            continue
            return self._crack(folder, job, combined)

    def _crack(self, folder, job, combined):
        try:
            lines = wpa_hash.extract(combined)
        except ValueError:
            lines = []
        if not lines:
            result = {
                "state": "need_more_data",
                "job": job,
                "need": "No WPA handshake in these segments. More wireless data is required.",
            }
            self._save(folder, result)
            return result
        (folder / "hash.txt").write_text("\n".join(lines) + "\n")
        wordlists = sorted(
            (
                path for path in self.wordlist_root.rglob("*")
                if path.is_file()
                and path.suffix in {".txt", ".lst", ".dic", ".gz", ".wordlist", ".uniq", ".dict"}
            ),
            key=lambda path: (path.stat().st_size, str(path)),
        )
        if not wordlists:
            result = {"state": "error", "job": job, "error": "No wordlists configured"}
            self._save(folder, result)
            return result
        result = {"state": "running", "job": job, "wordlists_total": len(wordlists), "wordlists": [path.name for path in wordlists]}
        self._save(folder, result)
        argv = _hashcat_argv(folder, wordlists)
        try:
            pid = self.runner.start(argv, folder)
        except Exception:
            result = {"state": "error", "job": job, "error": "Hashcat unavailable"}
            self._save(folder, result)
            return result
        if isinstance(pid, int):
            result["pid"] = pid
            self._save(folder, result)
        return result

    def _submit_nas(self, capture, force=False):
        if not self.nas_host:
            raise ValueError("NAS is not configured on this station")
        identity = {"source": "x750", "installation": "nas", "capture": capture}
        job = self._job_id(identity)
        with self._locked():
            folder = self.jobs / job
            result_path = folder / "result.json"
            if result_path.is_file():
                saved = json.loads(result_path.read_text())
                if self._reusable(saved, force):
                    return saved
                result_path.unlink()
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            pulled = folder / "nas"
            try:
                x750_nas.pull_folder(self.nas_host, capture, pulled)
            except x750_nas.NasUnreachable as error:
                result = {"state": "error", "job": job, "error": "NAS unreachable: " + str(error)}
                self._save(folder, result)
                return result
            pcaps = sorted(
                path for path in pulled.rglob("*")
                if path.is_file() and path.suffix.lower() in {".pcap", ".pcapng"}
            )
            if not pcaps:
                result = {"state": "need_more_data", "job": job, "need": "No PCAP in this NAS export."}
                self._save(folder, result)
                return result
            combined = folder / "input.pcap"
            with combined.open("wb") as output:
                output.write(struct.pack("<IHHIIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 127))
                for path in pcaps:
                    with path.open("rb") as stream:
                        try:
                            fmt = wpa_hash.pcap_header(stream)
                            for head, _ts, _orig, data in wpa_hash.packet_records(stream, fmt, growing=True):
                                sec, sub, incl, original = struct.unpack(fmt[0] + "IIII", head)
                                output.write(struct.pack("<IIII", sec, sub, incl, original) + data)
                        except ValueError:
                            continue
            result = self._crack(folder, job, combined)
            result["installation"] = "nas"
            result["capture"] = capture
            self._save(folder, result)
            return result

    def _submit_resolved(self, identity, source, job, force=False):
        folder = self.jobs / job
        result_path = folder / "result.json"
        if result_path.is_file():
            saved = json.loads(result_path.read_text())
            if self._reusable(saved, force):
                return saved
            result_path.unlink()
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        with self.x750.x750.open_artifact(source["envelope_id"], source["member"]) as stream:
            with (folder / "input.pcap").open("wb") as output:
                shutil.copyfileobj(stream, output, 1024 * 1024)
        try:
            lines = wpa_hash.extract(folder / "input.pcap")
        except ValueError:
            lines = []
        if not lines:
            result = {
                "state": "need_more_data",
                "job": job,
                "need": "No WPA handshake in this capture. More wireless data is required.",
            }
            self._save(folder, result)
            return result
        (folder / "hash.txt").write_text("\n".join(lines) + "\n")
        wordlists = sorted(
            (
                path for path in self.wordlist_root.rglob("*")
                if path.is_file() and path.suffix in {".txt", ".lst", ".dic", ".gz", ".wordlist", ".uniq", ".dict"}
            ),
            key=lambda path: (path.stat().st_size, str(path)),
        )
        if not wordlists:
            result = {"state": "error", "job": job, "error": "No wordlists configured"}
            self._save(folder, result)
            return result
        result = {"state": "running", "job": job, "wordlists_total": len(wordlists), "wordlists": [path.name for path in wordlists]}
        self._save(folder, result)
        argv = _hashcat_argv(folder, wordlists)
        try:
            pid = self.runner.start(argv, folder)
        except Exception:
            result = {"state": "error", "job": job, "error": "Hashcat unavailable"}
            self._save(folder, result)
            return result
        if isinstance(pid, int):
            result["pid"] = pid
            self._save(folder, result)
        return result

    def decrypted(self, job):
        result = self.status(job)
        if result.get("state") != "done":
            raise KeyError("Decrypted capture is not available")
        path = Path(result["decrypted_pcap"]).resolve()
        expected = (self.jobs / job).resolve() / "decrypted.pcap"
        if path == expected and path.is_file():
            return path
        # Pruned after the NAS publish: serve it back from the NAS on demand.
        capture = (result.get("capture") or "").rstrip("/")
        if self.nas_host and capture and result.get("nas_written"):
            import tempfile

            cache = Path(tempfile.gettempdir()) / "meshdeck-nas-download"
            cache.mkdir(parents=True, exist_ok=True)
            local = cache / (job[:16] + "-decrypted.pcap")
            if not local.is_file():
                x750_nas.direct_get(capture + "/decrypt/decrypted.pcap", local)
            return local
        raise KeyError("Decrypted capture is not available")

    @staticmethod
    def _log_lines(folder, limit=40):
        """Readable tail of the cracker's own status stream."""
        path = folder / "status.log"
        try:
            raw = path.read_text(errors="replace")
        except OSError:
            return []
        lines = []
        for chunk in raw.splitlines():
            chunk = chunk.strip()
            if not chunk:
                continue
            try:
                record = json.loads(chunk)
            except ValueError:
                lines.append(chunk[:200])
                continue
            if not isinstance(record, dict):
                continue
            progress = record.get("progress") or [0, 0]
            done = progress[0] if progress else 0
            total = progress[1] if len(progress) > 1 else 0
            percent = round(100.0 * done / total, 1) if total else 0.0
            parts = [f"{percent}%", f"{done}/{total}"]
            if record.get("speed"):
                parts.append(f"speed {record['speed']}")
            if record.get("recovered") is not None:
                parts.append(f"recovered {record['recovered']}")
            if record.get("time"):
                parts.append(f"elapsed {record['time']}s")
            lines.append(" · ".join(parts))
        return lines[-limit:]

    def status(self, job):
        if (
            not isinstance(job, str) or len(job) != 64
            or any(character not in "0123456789abcdef" for character in job)
        ):
            return {"state": "unknown", "job": job}
        with self._locked():
            return self._status(job)

    def _publish_nas(self, result):
        """Write the decrypt result back beside its capture on the NAS (705 owns decrypt/)."""
        capture = (result.get("capture") or "").rstrip("/")
        if not capture or not self.nas_host:
            return
        try:
            summary = json.dumps(
                {key: result[key] for key in ("state", "job", "password") if key in result}
                | {"nas_written": True},
                sort_keys=True,
            ).encode()
            x750_nas.upload(self.nas_host, capture + "/decrypt/result.json", summary)
            pcap = result.get("decrypted_pcap")
            if pcap and Path(pcap).is_file():
                x750_nas.upload(self.nas_host, capture + "/decrypt/decrypted.pcap", Path(pcap).read_bytes())
            result["nas_written"] = True
            self._prune_local(result.get("job") or "")
        except Exception as error:
            result["nas_write_error"] = str(error)[:200]

    def _prune_local(self, job):
        """The NAS is the store: drop the working copies once the result is published."""
        if not job:
            return
        folder = self.jobs / job
        for name in ("input.pcap", "decrypted.pcap", "hash.txt", "out.txt", "status.log"):
            try:
                (folder / name).unlink()
            except OSError:
                pass
        for name in ("nas", "dictionaries"):
            pulled = folder / name
            if pulled.is_dir():
                import shutil

                shutil.rmtree(pulled, ignore_errors=True)

    @staticmethod
    def _alive(pid):
        """True only when pid is still a running hashcat (guards against pid reuse)."""
        if not isinstance(pid, int) or pid <= 0:
            return True
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        try:
            cmdline = Path("/proc", str(pid), "cmdline").read_bytes()
        except OSError:
            return True
        return b"hashcat" in cmdline

    def _status(self, job):
        folder = self.jobs / job
        result_path = folder / "result.json"
        if not result_path.is_file():
            return {"state": "unknown", "job": job}
        saved = json.loads(result_path.read_text())
        if saved["state"] != "running":
            if saved["state"] == "done" and "password" not in saved:
                password = self._recovered_password(folder)
                if password is not None:
                    saved["password"] = password
                    self._save(folder, saved)
            return saved
        out = folder / "out.txt"
        if out.is_file():
            with out.open("rb") as stream:
                raw = stream.read(4097)
            lines = raw.decode("utf-8", "replace").splitlines()
            if lines and lines[0]:
                if self.decryptor is None:
                    result = {"state": "error", "job": job, "error": "Decryptor unavailable"}
                    self._save(folder, result)
                    return result
                try:
                    output = self.decryptor.decrypt(folder, lines[0])
                    if not Path(output).is_file():
                        raise ValueError("No decrypted capture")
                except Exception:
                    result = {"state": "error", "job": job, "error": "Decryption failed"}
                    self._save(folder, result)
                    return result
                result = {
                    "state": "done",
                    "job": job,
                    "decrypted_pcap": str(output),
                    "password": lines[0],
                }
                if saved.get("installation") == "nas":
                    result["installation"] = "nas"
                    result["capture"] = saved.get("capture")
                self._save(folder, result)
                if result.get("installation") == "nas":
                    self._publish_nas(result)
                    self._save(folder, result)
                return result
        log = folder / "status.log"
        last = None
        if log.is_file():
            with log.open("rb") as stream:
                stream.seek(0, 2)
                size = stream.tell()
                stream.seek(max(0, size - 64 * 1024))
                lines = stream.read(64 * 1024).decode("utf-8", "replace").splitlines()
            for line in lines:
                try:
                    value = json.loads(line)
                except ValueError:
                    continue
                if isinstance(value, dict):
                    last = value
        if last is None:
            if not self._alive(saved.get("pid")):
                tail = self._log_lines(folder, limit=3)
                result = {
                    "state": "error",
                    "job": job,
                    "error": "Hashcat exited without a result"
                             + (": " + tail[-1][:160] if tail else ""),
                }
                self._save(folder, result)
                return result
            return saved
        if last.get("status") in {5, 7}:
            result = {
                "state": "exhausted" if last["status"] == 5 else "aborted",
                "job": job,
            }
            self._save(folder, result)
            return result
        progress = last.get("progress") or [0, 0]
        total = progress[1] if len(progress) > 1 else 0
        done = progress[0] if progress else 0
        percent = round(100.0 * done / total, 1) if total else 0.0
        estimated_stop = last.get("estimated_stop")
        eta = (
            max(0, int(estimated_stop - time.time()))
            if isinstance(estimated_stop, (int, float)) else None
        )
        total_wordlists = saved.get("wordlists_total")
        wordlists_left = (
            max(0, round(total_wordlists * (1 - percent / 100.0)))
            if isinstance(total_wordlists, int) else None
        )
        return {
            "state": "running",
            "job": job,
            "log": self._log_lines(folder),
            "progress": percent,
            "eta_seconds": eta,
            "speed": last.get("speed"),
            "recovered": last.get("recovered"),
            "wordlists_total": total_wordlists,
            "wordlists": saved.get("wordlists") or [],
            "wordlists_left": wordlists_left,
        }
