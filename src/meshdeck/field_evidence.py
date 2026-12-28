"""Private local inbox for X750 field-evidence/v1 receipts."""

import fcntl
import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
from contextlib import contextmanager
from pathlib import Path

SCHEMA = "field-evidence/v1"
MAX_RECEIPT = 256 * 1024
MAX_ATTACHMENTS = 64 * 1024 * 1024
MAX_INBOX_ENTRIES = 4096
MAX_INBOX_BYTES = 2 * 1024 * 1024 * 1024
# Oldest receipts are pruned once the inbox passes this mark so the pipe cannot jam.
PRUNE_TARGET_ENTRIES = 3072
PRUNE_TARGET_BYTES = 1536 * 1024 * 1024
REQUIRED = {"schema", "envelope_id", "source", "job", "time", "summary", "artifacts", "privacy"}
OPTIONAL = {"site", "installation", "receiver", "segment"}
JOB_ID = re.compile(r"job-[0-9]+-[0-9]+")
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]+")
DIGEST = re.compile(r"[0-9a-f]{64}")


def _read_bounded(path, limit):
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode) or before.st_size > limit:
            raise ValueError("Invalid or oversized field evidence file")
        data = stream.read(limit + 1)
        after = os.fstat(stream.fileno())
        if (
            len(data) > limit
            or len(data) != before.st_size
            or (before.st_ino, before.st_size, before.st_mtime_ns)
            != (after.st_ino, after.st_size, after.st_mtime_ns)
        ):
            raise ValueError("Field evidence file changed during reading")
    return data


def _read_prefix(path, limit):
    """Read the first `limit` bytes of a file that has grown since it was sealed."""
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode) or before.st_size < limit:
            raise ValueError("Invalid or oversized field evidence file")
        data = stream.read(limit)
    if len(data) != limit:
        raise ValueError("Field evidence file changed during reading")
    return data


def _json_loads(raw):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate field evidence JSON key")
            result[key] = value
        return result

    return json.loads(raw, object_pairs_hook=unique)


def _validate(record):
    if (
        not isinstance(record, dict)
        or set(record) - REQUIRED - OPTIONAL
        or set(record) != REQUIRED | (set(record) & OPTIONAL)
    ):
        raise ValueError("Invalid field evidence schema")
    if record["schema"] != SCHEMA:
        raise ValueError("Unsupported field evidence schema")
    source, job = record["source"], record["job"]
    if not isinstance(source, dict) or set(source) != {
        "type",
        "id",
        "action_id",
        "collector_version",
    }:
        raise ValueError("Invalid field evidence source")
    if source["type"] != "x750" or source["id"] != "x750":
        raise ValueError("Invalid X750 source identity")
    if any(
        not isinstance(source[key], str) or not 0 < len(source[key]) <= 255
        for key in ("action_id", "collector_version")
    ):
        raise ValueError("Invalid X750 source identity")
    if not isinstance(job, dict) or set(job) != {"id", "state", "partial"}:
        raise ValueError("Invalid field evidence job")
    if not isinstance(job["id"], str) or not JOB_ID.fullmatch(job["id"]):
        raise ValueError("Invalid field evidence job ID")
    if (
        not isinstance(job["state"], str)
        or job["state"] not in {"complete", "stopped", "failed", "running", "stopping"}
        or type(job["partial"]) is not bool
    ):
        raise ValueError("Invalid field evidence job state")
    live = "segment" in record
    if live:
        segment = record["segment"]
        if (
            not isinstance(segment, dict)
            or not {"name", "index", "order"} <= set(segment)
            or set(segment) - {
                "name", "index", "order", "phy", "frequency", "channel", "round",
                "kind", "ap", "client",
            }
            or not isinstance(segment["name"], str)
            or not NAME.fullmatch(segment["name"])
            or any(
                type(segment[key]) is not int or segment[key] < 0
                for key in set(segment) - {"name", "phy", "kind"}
            )
            or "phy" in segment and segment["phy"] not in {"phy0", "phy1", "phy2"}
            or "kind" in segment and segment["kind"] not in {"survey", "ap", "client"}
            or record["summary"] != {"kind": "live_segment_receipt"}
            or job["partial"] is not True
            or not isinstance(record["artifacts"], list)
            or len(record["artifacts"]) != 1
            or not isinstance(record["artifacts"][0], dict)
            or record["artifacts"][0].get("name") != segment["name"]
        ):
            raise ValueError("Invalid live field evidence segment")
    elif (
        record["summary"] != {"kind": "generic_job_receipt"}
        or job["state"] in {"running", "stopping"}
    ):
        raise ValueError("Only generic X750 receipts are supported")
    if not isinstance(record["time"], dict) or set(record["time"]) != {
        "observed_at",
        "started_at",
        "ended_at",
        "clock_quality",
    }:
        raise ValueError("Invalid field evidence timestamps")
    if any(
        type(record["time"][key]) is not int or record["time"][key] < 0
        for key in ("observed_at", "started_at", "ended_at")
    ):
        raise ValueError("Invalid field evidence timestamps")
    if not isinstance(record["time"]["clock_quality"], str):
        raise ValueError("Invalid field evidence clock quality")
    if not isinstance(record["privacy"], dict) or set(record["privacy"]) != {
        "options",
        "stdout",
        "location",
        "payload",
    }:
        raise ValueError("Invalid field evidence privacy flags")
    if any(type(value) is not bool for value in record["privacy"].values()):
        raise ValueError("Invalid field evidence privacy flags")
    if not isinstance(record["artifacts"], list):
        raise ValueError("Invalid field evidence artifacts")
    names = set()
    attached_bytes = 0
    for item in record["artifacts"]:
        if not isinstance(item, dict) or set(item) != {
            "name",
            "kind",
            "content_type",
            "size",
            "sha256",
            "availability",
        }:
            raise ValueError("Invalid field evidence artifact")
        name = item["name"]
        if (
            not isinstance(name, str)
            or len(name) > 255
            or not NAME.fullmatch(name)
            or ".." in name
            or name in names
        ):
            raise ValueError("Invalid or duplicate field evidence artifact name")
        names.add(name)
        if any(
            not isinstance(item[key], str) or not 0 < len(item[key]) <= 255
            for key in ("kind", "content_type")
        ):
            raise ValueError("Invalid field evidence artifact metadata")
        availability = item["availability"]
        if not isinstance(availability, str) or availability not in {
            "attached",
            "remote",
            "expired",
        }:
            raise ValueError("Invalid field evidence artifact availability")
        if availability == "expired":
            if item["size"] is not None or item["sha256"] is not None:
                raise ValueError("Expired field evidence artifact has payload metadata")
            continue
        if type(item["size"]) is not int or not 0 <= item["size"] <= 2**63 - 1:
            raise ValueError("Invalid field evidence artifact size")
        if not isinstance(item["sha256"], str) or not DIGEST.fullmatch(item["sha256"]):
            raise ValueError("Invalid field evidence artifact digest")
        if availability == "attached":
            attached_bytes += item["size"]
            if item["size"] > MAX_ATTACHMENTS or attached_bytes > MAX_ATTACHMENTS:
                raise ValueError("Field evidence attachments exceed per-job limit")
    if live:
        identity = (
            SCHEMA + "\0x750\0" + job["id"] + "\0" + segment["name"] + "\0"
            + record["artifacts"][0]["sha256"]
        )
    else:
        identity = SCHEMA + "\0x750\0" + job["id"]
    expected = hashlib.sha256(identity.encode()).hexdigest()
    if record["envelope_id"] != expected:
        raise ValueError("Field evidence envelope identity mismatch")
    for key in (OPTIONAL - {"segment"}) & set(record):
        if not isinstance(record[key], str):
            raise ValueError("Invalid field evidence label")


class FieldEvidenceInbox:
    """Import and read generic X750 job receipts."""

    def __init__(self, root, *, read_only=False):
        self.root = Path(root)
        if self.root.is_symlink():
            raise ValueError("Field evidence inbox root must not be a symlink")
        self.receipts = self.root / "receipts"
        self.staging = self.root / ".staging"
        self.lock_path = self.root / ".lock"
        if read_only:
            return
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.root.chmod(0o700)
        self.receipts.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.receipts.chmod(0o700)
        self.staging.mkdir(mode=0o700, exist_ok=True)
        self.staging.chmod(0o700)
        fd = os.open(
            self.lock_path,
            os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0),
            0o600,
        )
        os.close(fd)
        self.lock_path.chmod(0o600)

    @contextmanager
    def _locked(self):
        fd = os.open(self.lock_path, os.O_RDWR | getattr(os, "O_NOFOLLOW", 0))
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)

    def _usage(self):
        entries, total = 0, 0
        for path in self.receipts.iterdir():
            if path.is_dir():
                entries += 1
                for child in path.rglob("*"):
                    if child.is_file():
                        total += child.stat().st_size
        return entries, total

    def _prune(self, entries, used, incoming):
        """Drop the oldest receipts until the inbox is back under its targets."""
        candidates = []
        for path in self.receipts.iterdir():
            if not path.is_dir():
                continue
            try:
                size = sum(child.stat().st_size for child in path.rglob("*") if child.is_file())
                candidates.append((path.stat().st_mtime_ns, path, size))
            except OSError:
                continue
        candidates.sort()
        for _, path, size in candidates:
            if entries <= PRUNE_TARGET_ENTRIES and used + incoming <= PRUNE_TARGET_BYTES:
                break
            shutil.rmtree(path, ignore_errors=True)
            entries -= 1
            used -= size

    def import_receipt(self, directory):
        with self._locked():
            return self._import_receipt(directory)

    def _import_receipt(self, directory):
        directory = Path(directory)
        if not stat.S_ISDIR(directory.lstat().st_mode):
            raise ValueError("Field evidence receipt directory must not be a symlink")
        raw = _read_bounded(directory / "receipt.json", MAX_RECEIPT)
        record = _json_loads(raw)
        _validate(record)
        attachments = {}
        attached = [item for item in record["artifacts"] if item["availability"] == "attached"]
        broken_directory = attached and not stat.S_ISDIR((directory / "artifacts").lstat().st_mode)
        if broken_directory:
            raise ValueError("Field evidence artifact directory must not be a symlink")
        degraded = False
        for item in attached:
            data = None
            try:
                path = directory / "artifacts" / item["name"]
                try:
                    data = _read_bounded(path, item["size"])
                except ValueError as exc:
                    if "oversized" not in str(exc):
                        raise
                    # The capture kept growing after the receipt was sealed; the
                    # sealed prefix still verifies against the recorded digest.
                    data = _read_prefix(path, item["size"])
                if len(data) != item["size"] or hashlib.sha256(data).hexdigest() != item["sha256"]:
                    raise ValueError("Attached field evidence failed verification")
            except (OSError, ValueError) as exc:
                if isinstance(exc, ValueError) and (
                    data is None or not data or len(data) >= item["size"]
                ):
                    raise
                item.update(availability="expired", size=None, sha256=None)
                record["job"]["partial"] = True
                degraded = True
                continue
            attachments[item["name"]] = data
        if degraded:
            raw = json.dumps(record, sort_keys=True, separators=(",", ":")).encode()
        envelope_id = record["envelope_id"]
        destination = self.receipts / envelope_id
        if destination.exists():
            if (destination / "receipt.json").read_bytes() == raw:
                for name, data in attachments.items():
                    if _read_bounded(destination / "artifacts" / name, len(data)) != data:
                        raise ValueError("Stored field evidence attachment changed")
                return {"envelope_id": envelope_id, "imported": False}
            previous = _json_loads((destination / "receipt.json").read_bytes())
            if (
                previous.get("envelope_id") == envelope_id
                and previous.get("source") == record.get("source")
                and previous.get("job", {}).get("id") == record.get("job", {}).get("id")
                and previous.get("segment") == record.get("segment")
                and previous.get("artifacts") == record.get("artifacts")
            ):
                for name, data in attachments.items():
                    if _read_bounded(destination / "artifacts" / name, len(data)) != data:
                        raise ValueError("Stored field evidence attachment changed")
                temporary = destination / ".receipt.json.tmp"
                temporary.write_bytes(raw)
                temporary.chmod(0o600)
                temporary.replace(destination / "receipt.json")
                return {"envelope_id": envelope_id, "imported": False}
            raise ValueError("Conflicting field evidence envelope")
        entries, used = self._usage()
        incoming = len(raw) + sum(map(len, attachments.values()))
        if entries >= MAX_INBOX_ENTRIES or used + incoming > MAX_INBOX_BYTES:
            self._prune(entries, used, incoming)
            entries, used = self._usage()
        if entries >= MAX_INBOX_ENTRIES or used + incoming > MAX_INBOX_BYTES:
            raise ValueError("Field evidence inbox capacity reached")
        staging = Path(tempfile.mkdtemp(prefix=".import-", dir=self.staging))
        try:
            (staging / "receipt.json").write_bytes(raw)
            (staging / "receipt.json").chmod(0o600)
            for name, data in attachments.items():
                target = staging / "artifacts" / name
                target.parent.mkdir(mode=0o700, exist_ok=True)
                target.write_bytes(data)
                target.chmod(0o600)
            staging.rename(destination)
        finally:
            if staging.exists():
                shutil.rmtree(staging)
        return {"envelope_id": envelope_id, "imported": True}

    @contextmanager
    def open_artifact(self, envelope_id, name):
        """Verify an attached artifact with streaming reads, then rewind it."""
        record = self.get(envelope_id)
        item = next(item for item in record["artifacts"] if item["name"] == name)
        if item["availability"] != "attached":
            yield None
            return
        path = self.receipts / envelope_id / "artifacts" / name
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, "rb") as stream:
            before = os.fstat(stream.fileno())
            if not stat.S_ISREG(before.st_mode) or before.st_size != item["size"]:
                raise ValueError("Stored field evidence attachment failed verification")
            digest = hashlib.sha256()
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
            after = os.fstat(stream.fileno())
            if (
                digest.hexdigest() != item["sha256"]
                or (before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns)
                != (after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns)
            ):
                raise ValueError("Stored field evidence attachment failed verification")
            stream.seek(0)
            try:
                yield stream
            finally:
                final = os.fstat(stream.fileno())
                final_digest = hashlib.sha256()
                offset = 0
                while chunk := os.pread(stream.fileno(), 1024 * 1024, offset):
                    final_digest.update(chunk)
                    offset += len(chunk)
                if (
                    final_digest.hexdigest() != item["sha256"]
                    or (before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns)
                    != (final.st_ino, final.st_size, final.st_mtime_ns, final.st_ctime_ns)
                ):
                    raise ValueError("Field evidence file changed during reading")

    def artifact(self, envelope_id, name):
        record = self.get(envelope_id)
        item = next(item for item in record["artifacts"] if item["name"] == name)
        if item["availability"] != "attached":
            return None
        data = _read_bounded(self.receipts / envelope_id / "artifacts" / name, item["size"])
        if hashlib.sha256(data).hexdigest() != item["sha256"]:
            raise ValueError("Stored field evidence attachment failed verification")
        return data

    def get(self, envelope_id):
        return _json_loads((self.receipts / envelope_id / "receipt.json").read_bytes())

    def list(self):
        return [
            _json_loads(path.read_bytes()) for path in sorted(self.receipts.glob("*/receipt.json"))
        ]
