"""Bounded, verified X750 attached-PCAP frame reads."""

import hashlib
import struct

from .capture_frames import MAGIC, SHA256, CaptureFrames, _integer, _read_exact
from .field_evidence import FieldEvidenceInbox


class CaptureX750(CaptureFrames):
    """Read PCAP frames through an exact X750 job/artifact identity."""

    def __init__(self, folder):
        self.x750 = FieldEvidenceInbox(folder / "field-evidence", read_only=True)

    def _identity(self, params):
        result = {}
        for key in ("source", "installation", "capture", "digest", "segment"):
            value = params.get(key)
            if not isinstance(value, str) or not value:
                raise ValueError(f"Invalid {key}")
            result[key] = value
        if result["source"] != "x750" or result["installation"] != "x750":
            raise ValueError("Invalid X750 source identity")
        if not SHA256.fullmatch(result["digest"]):
            raise ValueError("Invalid artifact digest")
        return result

    def _resolve(self, identity):
        matches = []
        for record in self.x750.list():
            if (
                record["source"]["id"] != identity["installation"]
                or record["job"]["id"] != identity["capture"]
            ):
                continue
            for item in record["artifacts"]:
                if (
                    item["name"] == identity["segment"]
                    and item["sha256"] == identity["digest"]
                ):
                    matches.append((record, item))
        if len(matches) != 1:
            raise KeyError("Unknown or ambiguous X750 artifact")
        record, item = matches[0]
        if item["availability"] != "attached":
            raise KeyError("X750 artifact is not attached")
        return {
            **identity,
            "envelope_id": record["envelope_id"],
            "member": item["name"],
            "pcap_sha256": item["sha256"],
            "size": item["size"],
        }

    def _pcap_header(self, stream):
        magic = _read_exact(stream, 4)
        if magic not in MAGIC:
            raise ValueError("Only classic PCAP is supported (not PCAPNG)")
        endian, scale = MAGIC[magic]
        major, minor, _, _, snaplen, link = struct.unpack(
            endian + "HHIIII", _read_exact(stream, 20)
        )
        if (major, minor) != (2, 4) or (link & 0xFFFF) not in {1, 127}:
            raise ValueError("Expected PCAP v2.4 with Ethernet or radiotap link type")
        if not 1 <= snaplen <= 16 * 1024 * 1024:
            raise ValueError("Unsupported snapshot length")
        return endian, scale, snaplen, link & 0xFFFF

    def _ethernet_row(
        self, source, offset, at, original, packet, *, detail=False, element_start=0
    ):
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
        if len(packet) < 14:
            if detail:
                row["packet_hex"] = packet.hex()
            return {**row, "frame_kind": "undecodable", "decode_error": "Truncated Ethernet frame"}
        ethertype = int.from_bytes(packet[12:14], "big")
        row.update({
            "frame_kind": "ethernet",
            "ethernet": {
                "destination": packet[:6].hex(":"),
                "source": packet[6:12].hex(":"),
                "ethertype": ethertype,
            },
        })
        if ethertype == 0x0800 and len(packet) >= 34 and packet[14] >> 4 == 4:
            header_bytes = (packet[14] & 15) * 4
            if 20 <= header_bytes <= len(packet) - 14:
                row.update({
                    "frame_kind": "ipv4",
                    "network": {
                        "source": ".".join(str(value) for value in packet[26:30]),
                        "destination": ".".join(str(value) for value in packet[30:34]),
                        "protocol": packet[23],
                    },
                })
                transport = 14 + header_bytes
                if detail and packet[23] in {6, 17} and transport + 4 <= len(packet):
                    row["transport"] = {
                        "source_port": int.from_bytes(packet[transport:transport + 2], "big"),
                        "destination_port": int.from_bytes(
                            packet[transport + 2:transport + 4], "big"
                        ),
                    }
        if detail:
            row["packet_hex"] = packet.hex()
        return row

    def _row(self, source, *args, **kwargs):
        if source["link"] == 1:
            row = self._ethernet_row(source, *args, **kwargs)
        else:
            row = super()._row(source, *args, **kwargs)
        return {
            **row,
            "source": source["source"],
            "installation": source["installation"],
            "capture": source["capture"],
            "digest": source["digest"],
            "segment": source["segment"],
        }

    def page(self, params):
        identity = self._identity(params)
        offset = _integer(params, "offset", 0)
        limit = _integer(params, "limit", 100)
        if not 1 <= limit <= 100:
            raise ValueError("Frame pages are limited to 100 rows")
        if offset and not 24 <= offset:
            raise ValueError("Invalid absolute PCAP offset")
        source = self._resolve(identity)
        with self.x750.open_artifact(source["envelope_id"], source["member"]) as stream:
            endian, scale, snaplen, source["link"] = self._pcap_header(stream)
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
                rows.append(self._row(
                    source, record_offset, sec + sub / scale, original, packet
                ))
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
        source = self._resolve(identity)
        if offset >= source["size"] - 15:
            raise ValueError("Invalid absolute PCAP offset")
        with self.x750.open_artifact(source["envelope_id"], source["member"]) as stream:
            endian, scale, snaplen, source["link"] = self._pcap_header(stream)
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
