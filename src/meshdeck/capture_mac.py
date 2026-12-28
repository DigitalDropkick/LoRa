"""Per-MAC history across every X750 capture, and decrypt across time."""

import json
import re
import struct
from pathlib import Path

from .capture_decrypt import CaptureDecrypt, _hashcat_argv, wpa_hash
from .capture_x750 import CaptureX750

MAC = re.compile(r"^[0-9a-f]{2}(?::[0-9a-f]{2}){5}$")
_MAGIC = {
    b"\xd4\xc3\xb2\xa1": "<",
    b"\x4d\x3c\xb2\xa1": "<",
    b"\xa1\xb2\xc3\xd4": ">",
    b"\xa1\xb2\x3c\x4d": ">",
}
_WORDLIST_SUFFIXES = {".txt", ".lst", ".dic", ".gz", ".wordlist", ".uniq", ".dict"}


def normalize(mac):
    value = str(mac or "").strip().lower().replace("-", ":")
    if not MAC.fullmatch(value):
        raise ValueError("Invalid MAC address")
    return value


def _text(raw):
    return ":".join(f"{byte:02x}" for byte in raw)


def scan_pcap(data):
    """Count frames per MAC in a classic PCAP. Returns (macs, ssids)."""
    if len(data) < 24 or data[:4] not in _MAGIC:
        raise ValueError("Only classic PCAP is supported")
    endian = _MAGIC[data[:4]]
    link = struct.unpack(endian + "I", data[20:24])[0] & 0xFFFF
    macs = {}
    ssids = {}
    offset = 24
    while offset + 16 <= len(data):
        sec, usec, incl, _orig = struct.unpack(
            endian + "IIII", data[offset:offset + 16]
        )
        offset += 16
        packet = data[offset:offset + incl]
        offset += incl
        if len(packet) < 14:
            continue
        at = sec * 1000 + usec // 1000
        eapol = deauth = False
        if link == 1:
            addresses = ((packet[6:12], "tx"), (packet[0:6], "rx"))
            eapol = packet[12:14] == b"\x88\x8e"
        elif link == 127:
            if len(packet) < 4:
                continue
            radio = struct.unpack("<H", packet[2:4])[0]
            frame = packet[radio:]
            if len(frame) < 24:
                continue
            fc = struct.unpack("<H", frame[0:2])[0]
            kind = (fc >> 2) & 3
            subtype = (fc >> 4) & 0xF
            addresses = (
                (frame[10:16], "tx"),
                (frame[4:10], "rx"),
                (frame[16:22], "bssid"),
            )
            if kind == 0 and subtype == 12:
                deauth = True
            if kind == 2:
                header = 24 + (6 if (fc & 0x0300) == 0x0300 else 0)
                if subtype & 0x8:
                    header += 2
                if (
                    len(frame) >= header + 8
                    and frame[header:header + 6] == b"\xaa\xaa\x03\x00\x00\x00"
                    and frame[header + 6:header + 8] == b"\x88\x8e"
                ):
                    eapol = True
            if kind == 0 and subtype in (5, 8) and len(frame) > 36:
                body = frame[36:]
                while len(body) >= 2:
                    element, length = body[0], body[1]
                    value = body[2:2 + length]
                    body = body[2 + length:]
                    if element == 0 and length == len(value):
                        name = value.decode("utf-8", "replace")
                        if name:
                            ssids[_text(frame[16:22])] = name
                        break
        else:
            continue
        for raw, role in addresses:
            if len(raw) != 6 or raw == b"\x00" * 6 or raw[0] & 1:
                continue
            key = _text(raw)
            item = macs.setdefault(
                key,
                {
                    "frames": 0, "tx": 0, "rx": 0, "bssid": 0,
                    "eapol": 0, "deauth": 0, "first_at": at, "last_at": at,
                },
            )
            item["frames"] += 1
            item[role] += 1
            item["first_at"] = min(item["first_at"], at)
            item["last_at"] = max(item["last_at"], at)
            if eapol:
                item["eapol"] += 1
            if deauth:
                item["deauth"] += 1
    return macs, ssids


class MacHistory:
    """Index every attached X750 PCAP by MAC and decrypt across captures."""

    def __init__(self, folder, wordlist_root, jobs_root=None, cache_root=None):
        self.folder = Path(folder)
        self.x750 = CaptureX750(self.folder)
        self.decrypt = CaptureDecrypt(self.folder, wordlist_root, jobs_root=jobs_root)
        self.cache = Path(cache_root or folder) / "capture-mac" / "index.json"

    def _load(self):
        try:
            return json.loads(self.cache.read_text())
        except (OSError, ValueError):
            return {"entries": {}}

    def _save(self, index):
        """Cache is an optimisation; a read-only home must not fail the request."""
        try:
            self.cache.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            temporary = self.cache.with_suffix(".tmp")
            temporary.write_text(json.dumps(index, sort_keys=True))
            temporary.chmod(0o600)
            temporary.replace(self.cache)
        except OSError:
            pass

    def index(self):
        index = self._load()
        entries = index.setdefault("entries", {})
        live = set()
        changed = False
        for record in self.x750.x750.list():
            for item in record["artifacts"]:
                if item["availability"] != "attached":
                    continue
                if not item["name"].lower().endswith(".pcap"):
                    continue
                key = f"{record['envelope_id']}:{item['name']}:{item['sha256']}"
                live.add(key)
                if key in entries:
                    continue
                try:
                    with self.x750.x750.open_artifact(
                        record["envelope_id"], item["name"]
                    ) as stream:
                        macs, ssids = scan_pcap(stream.read())
                except (OSError, ValueError, KeyError):
                    continue
                entries[key] = {
                    "envelope_id": record["envelope_id"],
                    "capture": record["job"]["id"],
                    "action": record["source"]["action_id"],
                    "state": record["job"]["state"],
                    "segment": item["name"],
                    "digest": item["sha256"],
                    "size": item["size"],
                    "at": record["time"].get("observed_at") or 0,
                    "macs": macs,
                    "ssids": ssids,
                }
                changed = True
        for key in list(entries):
            if key not in live:
                del entries[key]
                changed = True
        if changed:
            self._save(index)
        return entries

    def _result(self, job):
        path = self.decrypt.jobs / job / "result.json"
        if not path.is_file():
            return None
        try:
            return json.loads(path.read_text())
        except (OSError, ValueError):
            return None

    def history(self, mac):
        mac = normalize(mac)
        captures = []
        for entry in self.index().values():
            item = entry["macs"].get(mac)
            if not item:
                continue
            identity = {
                "source": "x750",
                "installation": "x750",
                "capture": entry["capture"],
                "segment": entry["segment"],
                "digest": entry["digest"],
            }
            job = CaptureDecrypt._job_id(identity)
            result = self._result(job) or {}
            networks = sorted(
                {
                    entry["ssids"][bssid]
                    for bssid in entry["macs"]
                    if bssid in entry["ssids"]
                }
            )
            captures.append(
                {
                    "capture": entry["capture"],
                    "action": entry["action"],
                    "state": entry["state"],
                    "segment": entry["segment"],
                    "digest": entry["digest"],
                    "at": entry["at"],
                    "frames": item["frames"],
                    "tx": item["tx"],
                    "rx": item["rx"],
                    "bssid": item["bssid"],
                    "eapol": item["eapol"],
                    "deauth": item["deauth"],
                    "first_at": item["first_at"],
                    "last_at": item["last_at"],
                    "networks": networks,
                    "decrypt": {
                        "job": job,
                        "state": result.get("state"),
                        "password": result.get("password"),
                    },
                }
            )
        captures.sort(key=lambda row: (row["at"], row["capture"]))
        totals = {
            "captures": len(captures),
            "frames": sum(row["frames"] for row in captures),
            "eapol": sum(row["eapol"] for row in captures),
            "deauth": sum(row["deauth"] for row in captures),
            "first_at": min((row["first_at"] for row in captures), default=0),
            "last_at": max((row["last_at"] for row in captures), default=0),
            "networks": sorted({name for row in captures for name in row["networks"]}),
        }
        return {"mac": mac, "captures": captures, "totals": totals}

    def decrypt_mac(self, mac):
        mac = normalize(mac)
        entries = [
            entry for entry in self.index().values() if mac in entry["macs"]
        ]
        if not entries:
            raise KeyError("No capture contains this MAC")
        identity = {"source": "x750", "installation": "x750", "capture": "mac:" + mac}
        job = CaptureDecrypt._job_id(identity)
        folder = self.decrypt.jobs / job
        result_path = folder / "result.json"
        if result_path.is_file():
            saved = json.loads(result_path.read_text())
            if saved.get("state") != "error" or saved.get("error") != "Hashcat unavailable":
                return saved
            result_path.unlink()
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        combined = folder / "input.pcap"
        ordered = sorted(entries, key=lambda entry: (entry["at"], entry["capture"]))
        with combined.open("wb") as output:
            output.write(struct.pack("<IHHIIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 127))
            for entry in ordered:
                with self.x750.x750.open_artifact(
                    entry["envelope_id"], entry["segment"]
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
        try:
            lines = wpa_hash.extract(combined)
        except ValueError:
            lines = []
        if not lines:
            result = {
                "state": "need_more_data",
                "job": job,
                "need": (
                    "No WPA handshake in the captures for this MAC. "
                    "More wireless data is required."
                ),
            }
            self.decrypt._save(folder, result)
            return result
        (folder / "hash.txt").write_text("\n".join(lines) + "\n")
        wordlists = sorted(
            (
                path
                for path in self.decrypt.wordlist_root.rglob("*")
                if path.is_file() and path.suffix in _WORDLIST_SUFFIXES
            ),
            key=lambda path: (path.stat().st_size, str(path)),
        )
        if not wordlists:
            result = {"state": "error", "job": job, "error": "No wordlists configured"}
            self.decrypt._save(folder, result)
            return result
        result = {
            "state": "running",
            "job": job,
            "wordlists_total": len(wordlists),
            "captures": len(ordered),
        }
        self.decrypt._save(folder, result)
        try:
            self.decrypt.runner.start(_hashcat_argv(folder, wordlists), folder)
        except Exception:
            result = {"state": "error", "job": job, "error": "Hashcat unavailable"}
            self.decrypt._save(folder, result)
            return result
        return result

    def status(self, job):
        return self.decrypt.status(job)
