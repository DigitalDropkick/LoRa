#!/usr/bin/env python
"""Extract WPA/WPA2 handshake material from a classic radiotap PCAP.

Writes hashcat mode 22000 lines (EAPOL M1+M2 pairs and PMKIDs) to stdout.
Returns exit 0 when at least one line was produced, 3 when the capture has
no usable handshake (more data needed), 2 on usage error.
"""
import struct
import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from dd_wifi_frames import pcap_header, packet_records, radio, frame_body

EAPOL = b"\xaa\xaa\x03\x00\x00\x00\x88\x8e"


def ssid_from(frame, start=36):
    """SSID IE from a beacon/probe response body."""
    pos = start
    while pos + 2 <= len(frame):
        tag, size = frame[pos], frame[pos + 1]
        pos += 2
        if pos + size > len(frame):
            return ""
        if tag == 0 and size <= 32:
            return frame[pos:pos + size].decode("utf-8", "replace")
        pos += size
    return ""


def parse_key(eapol):
    """Return dict for an EAPOL-Key frame, or None."""
    if len(eapol) < 99 or eapol[1] != 3:
        return None
    key_info = struct.unpack_from(">H", eapol, 5)[0]
    replay = eapol[9:17]
    nonce = eapol[17:49]
    mic = eapol[81:97]
    key_data_len = struct.unpack_from(">H", eapol, 97)[0]
    key_data = eapol[99:99 + key_data_len]
    ack = bool(key_info & 0x0080)
    has_mic = bool(key_info & 0x0100)
    install = bool(key_info & 0x0040)
    secure = bool(key_info & 0x0200)
    if ack and not has_mic:
        msg = 1
    elif not ack and has_mic and not secure:
        msg = 2
    elif ack and has_mic and install:
        msg = 3
    elif not ack and has_mic and secure:
        msg = 4
    else:
        msg = 0
    return {"msg": msg, "replay": replay, "nonce": nonce, "mic": mic,
            "key_data": key_data, "eapol": eapol}


def pmkid_from(key_data):
    pos = 0
    while pos + 2 <= len(key_data):
        tag, size = key_data[pos], key_data[pos + 1]
        pos += 2
        if pos + size > len(key_data):
            return None
        if tag == 0xdd and size >= 20 and key_data[pos:pos + 4] == b"\x00\x0f\xac\x04":
            return key_data[pos + 4:pos + 20]
        pos += size
    return None


def extract(path):
    """Yield (ap, sta, ssid, line) for each usable handshake or PMKID."""
    ssids = {}
    m1 = {}
    lines = []
    with open(path, "rb") as raw:
        fmt = pcap_header(raw)
        for head, ts, orig, data in packet_records(raw, fmt):
            try:
                off, rt = radio(data)
            except ValueError:
                continue
            frame, _ = frame_body(data, off, orig, rt.get("flags", 0))
            if len(frame) < 24:
                continue
            fc = frame[0]
            ftype = (fc >> 2) & 3
            subtype = fc >> 4
            if ftype == 0 and subtype in (5, 8) and len(frame) >= 36:
                ap = frame[10:16].hex(":")
                name = ssid_from(frame)
                if name:
                    ssids[ap] = name
                continue
            if ftype != 2:
                continue
            hdr = 24
            if subtype & 8:
                hdr = 26
            if len(frame) < hdr + 8 or frame[hdr:hdr + 8] != EAPOL:
                continue
            a1 = frame[4:10].hex(":")
            a2 = frame[10:16].hex(":")
            a3 = frame[16:22].hex(":")
            eapol = frame[hdr + 8:]
            key = parse_key(eapol)
            if not key:
                continue
            if key["msg"] == 1:
                ap, sta = a2, a1
                m1[(ap, sta)] = key
                pmkid = pmkid_from(key["key_data"])
                if pmkid:
                    lines.append((ap, sta, pmkid.hex(), "pmkid"))
            elif key["msg"] == 2:
                ap, sta = a1, a2
                first = m1.get((ap, sta))
                if first and first["replay"] == key["replay"]:
                    lines.append((ap, sta, (first, key), "eapol"))
    out = []
    for ap, sta, value, kind in lines:
        ssid = ssids.get(ap, "")
        if kind == "pmkid":
            out.append("WPA*01*%s*%s*%s*%s***" % (value, ap.replace(":", ""),
                                                  sta.replace(":", ""), ssid.encode().hex()))
        else:
            first, second = value
            # hashcat expects the EAPOL frame with the MIC field zeroed.
            eapol = bytearray(second["eapol"])
            eapol[81:97] = b"\x00" * 16
            out.append("WPA*02*%s*%s*%s*%s*%s*%s*00" % (
                second["mic"].hex(), ap.replace(":", ""), sta.replace(":", ""),
                ssid.encode().hex(), first["nonce"].hex(), bytes(eapol).hex()))
    return out


def main(argv):
    if len(argv) != 2:
        print("Usage: wpa_hash.py PCAP", file=sys.stderr)
        return 2
    lines = extract(argv[1])
    for line in lines:
        print(line)
    return 0 if lines else 3


if __name__ == "__main__":
    sys.exit(main(sys.argv))
