"""Public product statements and admission notices. Never implies client membership."""

import re
import time

PRODUCT = "wps-type/1"
POLICY = "ap-association/1"
CLASSES = (
    "",
    "Computer",
    "Input device",
    "Printer",
    "Camera",
    "Storage",
    "Network infrastructure",
    "Display",
    "Multimedia",
    "Gaming",
    "Telephone",
    "Audio",
)
NAMES = {
    3: ("Printer or print server", "Scanner", "Fax", "Copier", "All-in-one printer"),
    4: ("Digital still camera", "Video camera", "Web camera", "Security camera"),
    6: ("Access point", "Router", "Switch", "Gateway", "Bridge"),
    7: ("Television", "Picture frame", "Projector", "Monitor"),
}
DISALLOWED = (
    "",
    "reason unspecified",
    "station limit",
    "air interference",
    "authentication server load",
    "low received signal",
)


def product_name(c, sub):
    if (
        type(c) is not int
        or not 0 < c < len(CLASSES)
        or type(sub) is not int
        or not 0 <= sub <= 65535
    ):
        return ""
    specific = NAMES.get(c, ())
    return specific[sub - 1] if 0 < sub <= len(specific) else CLASSES[c]


def select(field, name, revision, fact):
    original = field.get(name)
    if fact:
        newer = fact.get(name)
        if original is not None and original != newer:
            return {"state": "conflict"}
        original = newer
    if original is None:
        return {}
    if not isinstance(original, dict) or original.get("revision") != revision:
        return {"state": "unknown"}
    return original


def product(field, fact, managed=False):
    raw = field.get("wps_product")
    old = raw.get("device_type", "") if isinstance(raw, dict) else ""
    if not isinstance(old, str) or len(old) > 128 or not old.isprintable():
        return {"state": "malformed"}
    current = select(field, "wps_type", PRODUCT, fact)
    state = current.get("state")
    original = {"original": old} if old else {}
    if not managed and field.get("information_elements_complete") is False:
        return dict(original, state="incomplete")
    if not managed and not fact and field.get("information_elements_complete") is not True:
        return dict(original, state="missing")
    legacy = re.fullmatch(r"([^()]+) \(([0-9]{1,5})/([0-9]{1,5})\)", old)
    if old and not legacy:
        return dict(original, state="malformed")
    if legacy:
        pair = (int(legacy[2]), int(legacy[3]))
        label = product_name(*pair)
        if not label:
            return dict(original, state="unknown")
        if legacy[1] not in (label, CLASSES[pair[0]]):
            return dict(original, state="conflict")
        if not current:
            return dict(original, state="summary", category=pair[0], subtype=pair[1], label=label)
        if state == "absent" or (
            state == "reported" and pair != (current.get("category"), current.get("subtype"))
        ):
            return dict(original, state="conflict")
    if not current:
        return {"state": "absent" if isinstance(raw, dict) and not managed else "missing"}
    if state == "reported":
        c, sub = current.get("category"), current.get("subtype")
        label = product_name(c, sub)
        if not label or label != current.get("label"):
            return dict(original, state="malformed")
        return dict(original, state="reported", category=c, subtype=sub, label=label)
    if state not in ("absent", "incomplete", "unknown", "malformed", "conflict", "unavailable"):
        state = "unknown"
    return dict(original, state=state)


def policy(field, fact):
    value = select(field, "association_policy", POLICY, fact)
    state = value.get("state", "unavailable")
    code = value.get("reason")
    if field.get("information_elements_complete") is False:
        state = "incomplete"
    if state == "disallowed":
        if type(code) is int and 1 <= code < len(DISALLOWED):
            return {
                "state": state,
                "reason": code,
            }, "New clients · AP advertised a restriction (" + DISALLOWED[
                code
            ] + f", MBO {code}). Applies at the observation time."
        state = "malformed"
    if state not in (
        "absent",
        "incomplete",
        "unknown",
        "malformed",
        "conflict",
        "unavailable",
        "unspecified",
    ):
        state = "unknown"
    why = (
        "no restriction notice in these elements"
        if state in ("absent", "unspecified")
        else "notice " + state
    )
    return {"state": state}, "New clients · unknown (" + why + "). Joining was not tested."


def explain(field, raw, product_link, policy_link, native):
    claim = product(field, product_link, not native)
    admission, notice = policy(field, policy_link)
    state = claim["state"]
    message = {
        "missing": "Type unknown · original product evidence unavailable",
        "absent": "Type unknown · complete frame without a usable type",
        "conflict": "Conflicting type claims · review originals",
        "malformed": "Malformed WPS field · type withheld",
        "incomplete": "Incomplete frame · type withheld",
    }.get(state, "Type unknown · unsupported or missing field")
    if "label" in claim:
        message = f"Self-reported type · {claim['label']} ({claim['category']}/{claim['subtype']})."
        if claim["category"] == 4:
            message += " Camera class does not establish recording, purpose or ownership."
    if claim.get("original"):
        message += " Saved description · " + claim["original"]
    at = raw.get("advertisement_at_ms", raw.get("at"))
    now = time.time_ns() // 1000000
    claim["measured_ms"] = at if type(at) is int and at > 0 else None
    claim["source"] = "Native Wi-Fi beacon" if native else "Android supplied elements"
    rev = (
        PRODUCT
        if product_link
        or (
            isinstance(field.get("wps_type"), dict) and field["wps_type"].get("revision") == PRODUCT
        )
        else "saved summary · revision unavailable"
    )
    claim["revision"] = rev
    age = (
        "unknown measurement time"
        if not claim["measured_ms"]
        else "check clock"
        if at > now
        else "historical"
        if now - at > 300000
        else "recent"
    )
    lines = [message, f"{claim['source']} · {age} · {rev}", notice]
    if isinstance(raw.get("raw_ref"), str) and re.fullmatch(r"[^\r\n]{1,250}", raw["raw_ref"]):
        lines.append("Original frame · " + raw["raw_ref"])
    for link, name in ((product_link, PRODUCT), (policy_link, POLICY)):
        if link and "offset" in link:
            lines.append(
                f"{name} · PCAP SHA-256 {link['pcap_sha256']} · offset {link['offset']} bytes"
            )
    return claim, admission, lines
