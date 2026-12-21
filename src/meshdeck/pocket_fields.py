"""Presentation of retained public fields for an explicitly opened private record only."""

import re

# Kept aligned with the Pocket public frame inspector. No product or access inference.
ELEMENT_NAMES = {
    0: "Network name (SSID)",
    1: "Supported rates",
    3: "DS primary channel",
    5: "Traffic indication map (TIM)",
    7: "Country",
    11: "BSS load",
    32: "Power constraint",
    35: "Transmit power control report",
    37: "Channel switch announcement",
    42: "ERP information",
    45: "HT capabilities",
    48: "RSN security",
    50: "Extended supported rates",
    51: "AP channel report",
    54: "Mobility domain",
    59: "Supported operating classes",
    60: "Extended channel switch",
    61: "HT operation",
    70: "Radio measurement capabilities",
    71: "Multiple BSSID",
    74: "Overlapping BSS scan parameters",
    107: "Interworking",
    108: "Advertisement protocol",
    111: "Roaming consortium",
    127: "Extended capabilities",
    191: "VHT capabilities",
    192: "VHT operation",
    195: "Transmit power envelope",
    199: "Operating mode notification",
    201: "Reduced neighbor report",
    221: "Vendor-specific",
    240: "Fast initial link setup indication",
    244: "RSN extension",
    255: "Extension",
}
EXTENSION_NAMES = {
    35: "HE capabilities",
    36: "HE operation",
    38: "Multi-user EDCA parameters",
    39: "Spatial reuse parameters",
    106: "EHT operation",
    107: "Multi-link element",
    108: "EHT capabilities",
    110: "Multi-link traffic indication",
}


def _meaning(tag, ext, value):
    if type(tag) is not int:
        return "Unrecognized element"
    if tag == 255:
        return (
            EXTENSION_NAMES.get(ext, "Unrecognized extension")
            if type(ext) is int
            else "Extension unavailable"
        )
    if tag == 51:
        if len(value) < 2:
            return "Incomplete AP channel report"
        channels = ", ".join(map(str, value[1:]))
        return f"AP channel report · class {value[0]} · channels {channels} · advertised only"
    return ELEMENT_NAMES.get(tag, "Unrecognized element")


def _native(info):
    text = info.get("hex")
    start = info.get("offset")
    stored = info.get("stored")
    if (
        not _hex(text)
        or type(start) is not int
        or type(stored) is not int
        or start < 36
        or not start + len(text) // 2 <= stored <= 65535
    ):
        yield "Unverified frame or element length · see the PCAP"
        return
    state = "complete" if info.get("complete") is True else "incomplete"
    yield f"PCAP · {stored} bytes stored · {state} field list · offsets from frame start"
    data = bytes.fromhex(text)
    pos = 0
    while pos < len(data):
        tag = data[pos]
        label = f"Offset {start + pos} · ID {tag}"
        if pos + 1 == len(data):
            yield f"{label} · missing length · {data[pos:].hex()}"
            break
        declared = data[pos + 1]
        value = data[pos + 2 : pos + 2 + declared]
        pos += 2 + len(value)
        if len(value) != declared:
            yield f"{label} · incomplete · {declared} bytes declared · {value.hex()}"
            break
        ext = value[0] if value and tag == 255 else None
        if ext is not None:
            label += f" · ext {ext}"
        title = _meaning(tag, ext, value)
        yield f"{label} · {declared} bytes · {title} · {value.hex()}"


def _hex(value):
    return (
        isinstance(value, str)
        and len(value) % 2 == 0
        and re.fullmatch("[a-fA-F0-9]*", value) is not None
    )


def _id(value):
    return str(value) if type(value) is int and 0 <= value <= 255 else "?"


def _buffers(items, *, wifi=False):
    for i, f in enumerate(items, 1):
        if not isinstance(f, dict):
            yield f"#{i} · malformed field"
            continue
        label = f"#{i} · ID {_id(f.get('id'))}"
        if "extension" in f:
            label += " · ext " + _id(f["extension"])
        if "hex" not in f:
            yield label + " · unavailable"
        elif (
            not _hex(f["hex"]) or type(f.get("bytes")) is not int or f["bytes"] * 2 != len(f["hex"])
        ):
            yield label + " · invalid buffer or length · see original"
        else:
            line = f"{label} · {f['bytes']} bytes · {f['hex']}"
            if wifi:
                line += " · " + _meaning(f.get("id"), f.get("extension"), bytes.fromhex(f["hex"]))
            yield line


def _advertisement(m):
    if not isinstance(m, dict) or "raw_hex" not in m:
        yield "No retained Android scan record. Decoded fields cannot recreate it."
        return
    text = m["raw_hex"]
    if not _hex(text):
        yield "Malformed scan record · see original"
        return
    data = bytes.fromhex(text)
    yield f"Android scan record · {len(data)} bytes"
    if m.get("truncated") or m.get("raw_bytes", len(data)) != len(data):
        yield "Incomplete storage"
    if m.get("data_status") == 2:
        yield "Controller reported truncation"
    start = 0
    while start < len(data):
        size = data[start]
        if size == 0:
            yield f"Offset {start} · terminator and remainder · {data[start:].hex()}"
            return
        end = start + 1 + size
        if end > len(data):
            tail = data[start + 1 :].hex()
            yield f"Offset {start} · incomplete · {size} bytes declared including type · {tail}"
            return
        value = data[start + 2 : end].hex()
        yield f"Offset {start} · type 0x{data[start + 1]:02X} · {size - 1} bytes · {value}"
        start = end


def describe(row, native=None):
    """Hex only from the original. Never reconstitute a missing transmission from its labels."""
    original = row.get("original") or {}
    raw = (original.get("measurement") or {}).get("retained_original")
    if not isinstance(raw, dict):
        return []
    source = row.get("source")
    if source == "Android Wi-Fi":
        info = raw.get("wifi_elements")
        if not isinstance(info, dict) or info.get("version") != "android-ie/1":
            return ["No element buffers in this reading. A summary cannot recreate the frame."]
        fields = info.get("fields")
        if not isinstance(fields, list):
            return ["Element list unavailable"]
        state = info.get("state")
        if state not in ("retained", "empty", "partial", "unavailable"):
            state = "unknown"
        lines = list(_buffers(fields, wifi=True))
        if state == "retained" and (
            info.get("supplied") != len(fields)
            or info.get("retained") != len(fields)
            or any("invalid" in v or "malformed" in v or "unavailable" in v for v in lines)
        ):
            state = "inconsistent"
        return [f"Android field list · {state} · platform may omit elements", *lines]
    if source == "Bluetooth LE":
        return list(_advertisement(raw.get("metadata")))
    if source == "Native Wi-Fi":
        if native:
            fields = native.get("elements")
            if isinstance(fields, dict) and fields.get("state") == "conflict":
                return ["Conflicting frame evidence · values withheld"]
            if isinstance(fields, dict):
                return list(_native(fields))
        ad = raw.get("advertisement")
        ids = ad.get("element_ids") if isinstance(ad, dict) else None
        if isinstance(ids, list):
            return [
                "Native element IDs · " + ", ".join(map(_id, ids)),
                "Exact bytes require the retained PCAP and matching frame reference.",
            ]
    if source == "USB receiving radio" and isinstance(raw.get("wire_fields"), list):
        return [
            "Encoded reception metadata only · includes field tags",
            *_buffers(raw["wire_fields"]),
        ]
    if source == "Bluetooth Classic":
        return ["Android discovery result · no raw inquiry frame provided"]
    if original.get("event_type") in ("gnss", "nmea"):
        return ["Receiver source data · see private original. Separate from GPS fixes."]
    return []
