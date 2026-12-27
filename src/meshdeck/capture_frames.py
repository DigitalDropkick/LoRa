"""Bounded, verified Pocket retained-PCAP frame reads.

The Pocket history database supplies an exact archive/member identity.  Both the
retained parent ZIP and selected PCAP member are hash-checked with streaming
reads before any frame is returned.
"""

import contextlib
import hashlib
import json
import re
import shutil
import struct
import tempfile
import zipfile
from pathlib import Path

from .pocket_history import PocketHistory

MAGIC = {
    b"\xd4\xc3\xb2\xa1": ("<", 1_000_000),
    b"\xa1\xb2\xc3\xd4": (">", 1_000_000),
    b"\x4d\x3c\xb2\xa1": ("<", 1_000_000_000),
    b"\xa1\xb2\x3c\x4d": (">", 1_000_000_000),
}
MEMBER = re.compile(r"beacons/([0-9a-f]{32})/([0-9]{4})\.beacons\.pcap")
SHA256 = re.compile(r"[0-9a-f]{64}")
SMALL = 4 * 1024 * 1024
CHUNK = 1024 * 1024
ELEMENT_NAMES = {
    0: "Network name (SSID)", 1: "Supported rates", 3: "DS primary channel",
    5: "Traffic indication map (TIM)", 7: "Country", 11: "BSS load",
    32: "Power constraint", 35: "Transmit power control report",
    37: "Channel switch announcement", 42: "ERP information", 45: "HT capabilities",
    48: "RSN security", 50: "Extended supported rates", 51: "AP channel report",
    54: "Mobility domain", 59: "Supported operating classes",
    60: "Extended channel switch", 61: "HT operation",
    70: "Radio measurement capabilities", 71: "Multiple BSSID",
    74: "Overlapping BSS scan parameters", 107: "Interworking",
    108: "Advertisement protocol", 111: "Roaming consortium",
    127: "Extended capabilities", 191: "VHT capabilities", 192: "VHT operation",
    195: "Transmit power envelope", 199: "Operating mode notification",
    201: "Reduced neighbor report", 221: "Vendor-specific",
    240: "Fast initial link setup indication", 244: "RSN extension", 255: "Extension",
}


def _read_exact(stream, size):
    data = stream.read(size)
    if len(data) != size:
        raise ValueError("Truncated PCAP record")
    return data


def _hash(stream):
    value = hashlib.sha256()
    for chunk in iter(lambda: stream.read(CHUNK), b""):
        value.update(chunk)
    return value.hexdigest()


def _small(stream):
    data = stream.read(SMALL + 1)
    if len(data) > SMALL:
        raise ValueError("Oversize native metadata")
    return data


def _integer(params, key, default=None):
    value = params.get(key, default)
    if type(value) is int:
        return value
    if isinstance(value, str) and re.fullmatch(r"0|[1-9][0-9]*", value):
        return int(value)
    raise ValueError(f"Invalid {key}")


class CaptureFrames:
    """Read original frames through Pocket's exact retained-archive identity."""

    def __init__(self, folder):
        self.history = PocketHistory(folder)

    def _identity(self, params):
        result = {}
        for key in ("artifact", "installation", "session", "survey", "member"):
            value = params.get(key)
            if not isinstance(value, str) or not value:
                raise ValueError(f"Invalid {key}")
            result[key] = value
        if not SHA256.fullmatch(result["artifact"]):
            raise ValueError("Invalid artifact")
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,96}", result["survey"]):
            raise ValueError("Invalid survey")
        match = MEMBER.fullmatch(result["member"])
        result["mhz"] = _integer(params, "mhz")
        if not match or result["mhz"] != int(match[2]):
            raise ValueError("Capture member and MHz disagree")
        return result

    def _resolve(self, db, identity):
        rows = db.execute(
            "SELECT f.digest,f.bytes,a.path FROM environment_file f "
            "JOIN artifact a ON a.digest=f.artifact "
            "WHERE f.artifact=? AND f.installation=? AND f.session=? AND f.name=?",
            (identity["artifact"], identity["installation"], identity["session"],
             identity["member"]),
        ).fetchall()
        if len(rows) != 1:
            raise KeyError("Unknown or ambiguous retained capture")
        row = rows[0]
        if (
            not SHA256.fullmatch(row["digest"] or "")
            or type(row["bytes"]) is not int
            or row["bytes"] < 24
            or not isinstance(row["path"], str)
        ):
            raise ValueError("Invalid retained capture metadata")
        return {**identity, "pcap_sha256": row["digest"], "size": row["bytes"],
                "path": Path(row["path"])}

    def _check_manifest(self, bundle, source):
        if "manifest.json" not in bundle.namelist():
            metadata = json.loads(_small(bundle.open("session.json")))
            if (
                source["session"] != source["member"].split("/")[1]
                or metadata.get("id") != source["session"]
                or metadata.get("survey") != source["survey"]
            ):
                raise ValueError("Inconsistent native session reference")
            return
        manifest = json.loads(_small(bundle.open("manifest.json")))
        entries = manifest.get("entries") if isinstance(manifest, dict) else None
        if (
            manifest.get("schema") != "dd-pocket-retained-results-v1"
            or not isinstance(entries, list)
        ):
            raise ValueError("Unexpected native bundle schema")
        matches = [entry for entry in entries if isinstance(entry, dict) and (
            entry.get("kind") == "beacons"
            and entry.get("session_id") == source["session"]
            and entry.get("title") == source["survey"]
            and entry.get("id") == source["member"].split("/")[1]
            and source["member"].rsplit("/", 1)[1] in entry.get("files", [])
        )]
        if len(matches) != 1:
            raise ValueError("Capture survey, session and member disagree")

    def _check_member(self, bundle, source):
        names = bundle.namelist()
        if names.count(source["member"]) != 1 or names.count("SHA256SUMS") != 1:
            raise ValueError("Missing or duplicate native member")
        info = bundle.getinfo(source["member"])
        if info.file_size != source["size"]:
            raise ValueError("Retained capture size mismatch")
        checks = {}
        for line in _small(bundle.open("SHA256SUMS")).decode().splitlines():
            try:
                value, name = line.split(None, 1)
            except ValueError:
                raise ValueError("Invalid checksum index") from None
            name = name.strip()
            if name in checks or not SHA256.fullmatch(value):
                raise ValueError("Invalid checksum index")
            checks[name] = value
        if checks.get(source["member"]) != source["pcap_sha256"]:
            raise ValueError("Retained capture is not in the checksum manifest")
        self._check_manifest(bundle, source)
        with bundle.open(source["member"]) as stream:
            if _hash(stream) != source["pcap_sha256"]:
                raise ValueError("Retained capture SHA-256 mismatch")

    @contextlib.contextmanager
    def _bundle(self, source):
        path = source["path"]
        if path.is_symlink() or not path.is_file():
            raise KeyError("Retained parent archive unavailable")
        with path.open("rb") as raw:
            if _hash(raw) != source["artifact"]:
                raise ValueError("Retained parent ZIP SHA-256 mismatch")
            raw.seek(0)
            with zipfile.ZipFile(raw) as outer:
                names = outer.namelist()
                candidates = [
                    name for name in (
                        "termux/results.zip",
                        "native/" + source["member"].split("/")[1] + ".zip",
                    ) if name in names
                ]
                if len(candidates) != 1 or names.count(candidates[0]) != 1:
                    raise KeyError("Retained native bundle unavailable")
                nested = candidates[0]
                if outer.getinfo(nested).file_size > 512 * 1024 * 1024:
                    raise ValueError("Excessive native bundle")
                with tempfile.TemporaryFile() as temporary:
                    with outer.open(nested) as stream:
                        shutil.copyfileobj(stream, temporary, CHUNK)
                    temporary.seek(0)
                    with zipfile.ZipFile(temporary) as bundle:
                        self._check_member(bundle, source)
                        yield bundle

    def _pcap_header(self, stream):
        magic = _read_exact(stream, 4)
        if magic not in MAGIC:
            raise ValueError("Only classic PCAP is supported (not PCAPNG)")
        endian, scale = MAGIC[magic]
        major, minor, _, _, snaplen, link = struct.unpack(
            endian + "HHIIII", _read_exact(stream, 20)
        )
        if (major, minor) != (2, 4) or (link & 0xFFFF) != 127:
            raise ValueError("Expected PCAP v2.4 with IEEE802_11_RADIO link type 127")
        if not 1 <= snaplen <= 16 * 1024 * 1024:
            raise ValueError("Unsupported snapshot length")
        return endian, scale, snaplen

    def _radio(self, packet):
        if len(packet) < 8 or packet[0] != 0:
            raise ValueError("Invalid radiotap")
        length = struct.unpack_from("<H", packet, 2)[0]
        if not 8 <= length <= len(packet):
            raise ValueError("Truncated radiotap")
        word = first = struct.unpack_from("<I", packet, 4)[0]
        offset = 8
        while word & (1 << 31):
            if offset + 4 > length:
                raise ValueError("Truncated radiotap bitmap")
            word = struct.unpack_from("<I", packet, offset)[0]
            offset += 4
        meta = {}
        fields = (
            (8, 8, "tsft", "<Q"), (1, 1, "flags", "B"),
            (1, 1, "rate", "B"), (2, 4, "freq", "<H"),
            (2, 2, "fhss", None), (1, 1, "signal", "b"),
            (1, 1, "noise", "b"),
        )
        for bit, (align, size, key, fmt) in enumerate(fields):
            if not first & (1 << bit):
                continue
            offset = (offset + align - 1) // align * align
            if offset + size > length:
                raise ValueError("Truncated radiotap field")
            if fmt:
                meta[key] = struct.unpack_from(fmt, packet, offset)[0]
            offset += size
        return length, meta

    def _row(self, source, offset, at, original, packet, *, detail=False, element_start=0):
        row = {
            "offset": offset,
            "at": at,
            "member": source["member"],
            "pcap_sha256": source["pcap_sha256"],
            "sha256": hashlib.sha256(packet).hexdigest(),
            "stored_bytes": len(packet),
            "original_bytes": original,
            "missing_bytes": max(0, original - len(packet)),
            "truncated": len(packet) != original,
        }
        try:
            start, radio = self._radio(packet)
        except ValueError as exc:
            return {**row, "frame_kind": "undecodable", "decode_error": str(exc)}
        flags = radio.get("flags", 0)
        end = min(len(packet), max(start, original - 4)) if flags & 0x10 else len(packet)
        complete = end == (original - 4 if flags & 0x10 else original)
        frame = packet[start:end]
        if len(frame) < 2:
            return {
                **row, "frame_kind": "undecodable", "decode_error": "Truncated 802.11 frame"
            }
        receiver = {key: radio[key] for key in ("flags", "tsft", "freq", "signal", "noise")
                    if key in radio}
        if "rate" in radio:
            receiver["legacy_rate_mbps"] = radio["rate"] / 2
        kind = {0: "management", 1: "control", 2: "data", 3: "extension"}.get(
            frame[0] >> 2 & 3, "unknown"
        )
        if kind == "management" and frame[0] >> 4 & 15 in (5, 8):
            kind = "probe_response" if frame[0] >> 4 & 15 == 5 else "beacon"
        row.update({
            "receiver": receiver,
            "frame_kind": kind,
            "frame_type": frame[0] >> 2 & 3,
            "frame_subtype": frame[0] >> 4 & 15,
        })
        if len(frame) >= 16:
            row["transmitter"] = frame[10:16].hex(":")
        if kind in ("management", "beacon", "probe_response") and len(frame) >= 22:
            row["bssid"] = frame[16:22].hex(":")
        if detail:
            words = []
            pointer = 4
            while pointer + 4 <= start:
                bits = int.from_bytes(packet[pointer:pointer + 4], "little")
                words.append(f"{bits:08x}")
                pointer += 4
                if not bits & 0x80000000:
                    break
            first = int(words[0], 16)
            fields = []
            total_fields = 0
            all_elements_complete = True
            if kind in ("beacon", "probe_response"):
                position = 36
                while position < len(frame):
                    element_offset = position
                    tag = frame[position]
                    declared = frame[position + 1] if position + 1 < len(frame) else None
                    position = min(len(frame), position + 2)
                    data = frame[position:position + (declared or 0)]
                    position += len(data)
                    field_complete = declared is not None and len(data) == declared
                    all_elements_complete &= field_complete
                    if element_start <= total_fields < element_start + 32:
                        fields.append({
                            "id": tag,
                            "label": ELEMENT_NAMES.get(tag, "Unrecognized element"),
                            "offset": start + element_offset,
                            "declared_bytes": declared,
                            "value_hex": data.hex(),
                            "complete": field_complete,
                        })
                    total_fields += 1
            row.update(
                radiotap_words=words,
                initial_radiotap_fields=[bit for bit in range(31) if first & (1 << bit)],
                radiotap_hex=packet[:start].hex(),
                header_hex=frame[:36].hex(),
                transmitter_clock_us=int.from_bytes(frame[24:32], "little"),
                sequence=int.from_bytes(frame[22:24], "little") >> 4,
                fragment=int.from_bytes(frame[22:24], "little") & 15,
                interval_tu=int.from_bytes(frame[32:34], "little"),
                capability_bits=frame[34:36].hex(),
                element_list_complete=complete and all_elements_complete,
                fields=fields,
                trailer_hex=packet[start + len(frame):].hex(),
            )
            if total_fields > element_start + len(fields):
                row["next_element_start"] = element_start + len(fields)
        return row

    def page(self, params):
        identity = self._identity(params)
        offset = _integer(params, "offset", 0)
        limit = _integer(params, "limit", 100)
        if not 1 <= limit <= 100:
            raise ValueError("Frame pages are limited to 100 rows")
        if offset and not 24 <= offset:
            raise ValueError("Invalid absolute PCAP offset")
        with self.history.open() as db:
            source = self._resolve(db, identity)
        with self._bundle(source) as bundle, bundle.open(source["member"]) as stream:
            endian, scale, snaplen = self._pcap_header(stream)
            if offset:
                if offset >= source["size"] - 15:
                    raise ValueError("Invalid absolute PCAP offset")
                stream.seek(offset)
            rows = []
            while len(rows) < limit:
                record_offset = stream.tell()
                head = stream.read(16)
                if not head:
                    break
                if len(head) != 16:
                    raise ValueError("Truncated packet header")
                sec, sub, included, original = struct.unpack(endian + "IIII", head)
                if sub >= scale or included > snaplen or included > original:
                    raise ValueError("Invalid packet header")
                packet = _read_exact(stream, included)
                rows.append(self._row(source, record_offset, sec + sub / scale, original, packet))
            result = {"frames": rows}
            if stream.tell() < source["size"]:
                result["next_offset"] = stream.tell()
            return result

    def frame(self, params):
        identity = self._identity(params)
        offset = _integer(params, "offset")
        element_start = _integer(params, "element_start", 0)
        expected = params.get("sha256")
        if not isinstance(expected, str) or not SHA256.fullmatch(expected):
            raise ValueError("Invalid frame SHA-256")
        if not 24 <= offset:
            raise ValueError("Invalid absolute PCAP offset")
        with self.history.open() as db:
            source = self._resolve(db, identity)
        if offset >= source["size"] - 15:
            raise ValueError("Invalid absolute PCAP offset")
        with self._bundle(source) as bundle, bundle.open(source["member"]) as stream:
            endian, scale, snaplen = self._pcap_header(stream)
            stream.seek(offset)
            head = _read_exact(stream, 16)
            sec, sub, included, original = struct.unpack(endian + "IIII", head)
            if sub >= scale or included > snaplen or included > original:
                raise ValueError("Invalid packet header")
            packet = _read_exact(stream, included)
            if hashlib.sha256(packet).hexdigest() != expected:
                raise ValueError("Frame SHA-256 mismatch")
            return self._row(
                source, offset, sec + sub / scale, original, packet,
                detail=True, element_start=element_start,
            )
