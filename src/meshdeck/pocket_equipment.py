"""Private, operator-approved camera and measured calibration history.

The existing inventory is authoritative for assignments. A historical review,
a brand or a setup mark cannot confer trust on a transmitter.
"""

import json
import re
import time
from collections import defaultdict

from .pocket_calibration import MARKS, diagnostics, score_lines
from .pocket_environment import available, environment
from .pocket_evidence import originals, stamp

PREFIX = "inventory-share/v1/"
VIEWS = ("cameras", "setup", "claims", "range", "corrected")
ROLE = {
    "wifi": "Wi-Fi client",
    "wired": "Wired client",
    "setup_ap": "Temporary setup AP",
    "setup_ble": "Setup BLE",
}
PHASE = {
    "setup_start": "Setup started",
    "network_joined": "Network joined",
    "setup_end": "Setup ended",
}
PROOF = {"Manufacturer app", "Equipment label", "Authorized NVR inventory"}
ADDRESS = re.compile(r"(?:[0-9A-F]{2}:){5}[0-9A-F]{2}")


def require(ok):
    if not ok:
        raise ValueError("Incomplete equipment evidence")


def plain(value):
    require(isinstance(value, str) and value.isprintable() and 0 < len(value) <= 160)
    return value


def date(at):
    require(type(at) is int and 0 < at < 253402214400000)
    return stamp(at)


def active(group):
    """An out-of-order period export can leave a hole. Withhold claims until complete."""
    group = sorted(group, key=lambda x: x["sequence"])
    p = group[0]
    require(p["event"] == "register" and p["profile"] == p["id"])
    stack = []
    for n, x in enumerate(group, 1):
        require(x["share"] is True and x["sequence"] == n and type(x["sequence"]) is int)
        require(
            x["topic"] == p["topic"]
            and x["asset_id"] == p["asset_id"]
            and x["profile"] == p["profile"]
        )
        require(x["started"] <= x["ended"] and date(x["started"]) and date(x["ended"]))
        if x["event"] == "withdraw":
            require(stack and x["target"] == stack[-1]["id"])
            last = stack.pop()
            if last["event"] == "stop":
                require(
                    stack
                    and stack[-1]["event"] == "begin"
                    and x["also"] == stack[-1]["id"] == last["begin"]
                )
                stack.pop()
            else:
                require("also" not in x)
        else:
            require(n == 1 or (stack and x["event"] != "register"))
            stack.append(x)
    return stack


def camera(items, verified):
    p = items[0]
    require(p["source"] in PROOF)
    lines = [f"Operator camera · {plain(p['model'])} · {p['source']} · {date(p['started'])}"]
    phase = "installed"
    links = {}
    snapshots = defaultdict(list)
    confirmed = False
    setup = False
    for x in items[1:]:
        e = x["event"]
        if e in PHASE:
            valid = {
                "setup_start": ("installed", "setup_end"),
                "network_joined": ("setup_start",),
                "setup_end": ("setup_start", "network_joined"),
            }
            require(phase in valid[e])
            phase = e
            setup = True
            lines.append(f"Operator mark · {PHASE[e]} · {date(x['started'])}")
        elif e == "link":
            role = x["role"]
            addr = x["address"]
            require(ADDRESS.fullmatch(addr) and x["source"] in PROOF)
            permanent = role in ("wifi", "wired")
            expected = (
                "network_client"
                if permanent
                else {"setup_ap": "wifi", "setup_ble": "ble"}.get(role)
            )
            require(expected and x["protocol"] == expected)
            require(permanent or phase in ("setup_start", "network_joined"))
            require(all((v["protocol"], v["address"]) != (expected, addr) for v in links.values()))
            links[x["id"]] = x
            if permanent:
                current = verified(p, expected, addr)
                label = (
                    "Verified interface" if current else "Previous confirmation · check inventory"
                )
                confirmed |= current
            else:
                label = "Operator setup history only"
            lines.append(f"{label} · {ROLE[role]} · {addr} · {x['source']} · {date(x['started'])}")
        elif e == "snapshot":
            key = x["link"]
            link = links[key]
            require(x["address"] == link["address"] and link["role"] in ("wifi", "wired"))
            require(0 < x["measured"] <= x["started"] and re.fullmatch("[a-f0-9]{64}", x["digest"]))
            require(
                (x["state"] != "associated" or link["role"] == "wifi")
                and (x["state"] != "wired" or link["role"] == "wired")
            )
            snapshots[key].append(x)
        else:
            raise ValueError("Unsupported camera event")
    if not links:
        lines.append("No confirmed interfaces.")
    if not setup:
        lines.append("No setup marks. Setup broadcasts can be absent.")
    for link, rows in snapshots.items():
        latest = max(x["measured"] for x in rows)
        if (
            len(
                {
                    (x["state"], x.get("rssi_dbm"), x.get("band"))
                    for x in rows
                    if x["measured"] == latest
                }
            )
            > 1
        ):
            lines.append("Conflicting AP evidence at the latest snapshot time. Check originals.")
        for x in sorted(rows, key=lambda v: v["measured"], reverse=True):
            state = {
                "associated": "AP reported Wi-Fi association",
                "dhcp": "DHCP assignment only",
                "wired": "Wired client",
                "offline": "AP listed offline",
                "unknown": "State unknown",
            }[x["state"]]
            age = time.time_ns() // 1000000 - x["measured"]
            elapsed = f"{age // 60000} min ago" if age >= 0 else "check clock"
            text = f"{state} · {links[link]['address']} · as of {date(x['measured'])} · {elapsed}"
            if "rssi_dbm" in x:
                v = x["rssi_dbm"]
                require(type(v) is int and -127 <= v < 0 and x["state"] == "associated")
                text += f" · {v} dBm measured by the AP"
            lines.append(text + " · snapshot " + x["digest"][:12])
    lines.append("Last confirmed only. An AP beacon measures the AP at the phone, not the client.")
    return {"lines": lines, "verified": confirmed, "setup": setup}


def trial(items, verified):
    p = items[0]
    source = p["source"]
    modes = {
        "Bluetooth LE": ("low_power", "balanced"),
        "Android Wi-Fi": ("managed",),
        "Native Wi-Fi": ("native",),
    }
    require(
        p["revision"] == "range/1"
        and p["mode"] in modes[source]
        and ADDRESS.fullmatch(p["address"])
    )
    require(
        p["band"] in ("2.4 GHz", "5 GHz", "6 GHz")
        and p["path"] in ("Line of sight", "Wall obstructed")
    )
    require(source != "Bluetooth LE" or p["band"] == "2.4 GHz")
    pending = None
    stops = []
    for x in items[1:]:
        n = len(stops)
        require(n < len(MARKS) and x["index"] == n and x["metres"] == MARKS[n])
        if x["event"] == "begin":
            require(pending is None)
            pending = x
        else:
            require(
                x["event"] == "stop"
                and pending
                and x["begin"] == pending["id"]
                and x["started"] == pending["started"]
            )
            stops.append(x)
            pending = None
    current = verified(p, "ble" if source == "Bluetooth LE" else "wifi", p["address"])
    scores = diagnostics(stops, p["mode"] == "managed")
    lines = [
        f"{source} · {p['address']} · {p['mode']} · {p['band']} · {p['path']}",
        f"{len(stops)} measured positions · {date(p['started'])}",
    ]
    if not current:
        lines.append("Historical profile only · current assignment missing or disputed.")
    if pending:
        lines.append("Unfinished position excluded")
    lines.extend(score_lines(scores))
    for x in stops:
        lines.append(
            f"#{x['index'] + 1} · {x['metres']} m · {date(x['started'])} · "
            f"{x['n']} samples · {x['occupied']} occupied seconds · median {x['median']} dBm"
        )
    return {"lines": lines, "verified": current, "diagnostics": scores}


def claims(db, approved, names):
    get = originals(db, private=True)
    rows = []
    for (inst, protocol, addr), asset in approved.items():
        if protocol != "wifi" or (inst, asset) not in names:
            continue
        for source, kind in (("Native Wi-Fi", "beacon"), ("Android Wi-Fi", "platform_update")):
            found = []
            for row in db.execute(
                "SELECT id,source,category,session,installation,journal FROM reading "
                "WHERE installation=? AND address=? AND source=? AND category=? "
                "ORDER BY recorded DESC,id DESC LIMIT 128",
                (inst, addr, source, kind),
            ):
                r = dict(row)
                raw = get(r["id"], inst)
                if (
                    not raw
                    or raw.get("addr", "").upper() != addr
                    or raw.get("role") not in (None, "", "advertising_wifi")
                ):
                    continue
                if raw.get("address_role") not in (None, "", "access point BSSID"):
                    continue
                r["original"] = {"measurement": {"retained_original": raw}}
                evidence = environment(db, r)["product"]
                if evidence["state"] in ("reported", "summary", "conflict"):
                    found.append((evidence, r))
            candidates = [(e, r) for e, r in found if e.get("category") == 4]
            if not candidates:
                continue
            e, r = candidates[0]
            lines = [
                f"Self-report only · {e['label']} · {source} · {addr} · {date(r['journal'])}",
                "Up to 128 samples per source. No ownership or recording inferred.",
            ]
            if any(other.get("label") != e["label"] for other, _ in found):
                lines.append("Conflicting type evidence · inspect original frames")
            rows.append({"title": names[inst, asset], "lines": lines, "record": r["id"]})
    return rows


def inventory(db, view):
    if view not in VIEWS:
        raise ValueError("Choose an equipment view")
    result = {"view": view, "rows": [], "incomplete": 0}
    if not available(db, "context"):
        return result
    groups = defaultdict(list)
    names = {}
    approved = {}
    for i, (inst, kind, ident, body) in enumerate(
        db.execute(
            "SELECT installation,kind,ident,body FROM context "
            "WHERE kind IN ('asset','asset_identity') "
            "OR (kind='receipt' AND ident GLOB 'inventory-share/v1/*') LIMIT 10001"
        )
    ):
        if i == 10000:
            return dict(result, incomplete=1)
        try:
            data = json.loads(body)
            if kind == "asset":
                names[inst, data["id"]] = plain(data["name"])
            elif kind == "asset_identity":
                if data["confidence"] == "verified" and str(data.get("disputed", "1")) == "0":
                    key = (inst, plain(data["protocol"]), plain(data["addr"]).upper())
                    approved[key] = data["asset_id"] if key not in approved else None
            else:
                x = json.loads(data["row"])
                require(data["name"] == ident == PREFIX + plain(x["id"]))
                groups[inst, plain(x["profile"])].append(x)
        except (KeyError, ValueError, TypeError, AttributeError):
            result["incomplete"] += 1
    if view == "claims":
        result["rows"] = claims(db, approved, names)
        return result
    for (inst, _), group in groups.items():
        try:
            items = active(group)
            p = items[0] if items else group[0]
            title = (
                names.get((inst, p["asset_id"]), "Shared review") + " · " + plain(p["profile"])[:8]
            )

            def verified(x, protocol, address, owner=inst):
                return (
                    approved.get((owner, protocol, address)) == x["asset_id"]
                    and (owner, x["asset_id"]) in names
                )

            if view == "corrected":
                edits = [v for v in group if v["event"] == "withdraw"]
                if not edits:
                    continue
                row = dict(lines=[f"Operator withdrawal · {date(v['started'])}" for v in edits])
            elif not items:
                continue
            elif p["topic"] == "camera" and view in ("cameras", "setup"):
                row = camera(items, verified)
                if view == "setup" and not row["setup"]:
                    continue
            elif p["topic"] == "range" and view == "range":
                require(p.get("receiver") == inst)
                row = trial(items, verified)
            else:
                continue
            result["rows"].append(dict(row, title=title))
        except (KeyError, ValueError, TypeError, AttributeError, OverflowError):
            result["incomplete"] += 1
    return result
