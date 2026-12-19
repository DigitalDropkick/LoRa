"""Read-only views of measured Pocket identities at the operator-assigned Home site."""

import datetime as dt
import json

from meshdeck.pocket_history import ET, JOIN, SITE
from meshdeck.pocket_interpretation import attach

PROTOCOLS = ("wifi", "ble", "classic")
SOURCES = {
    "Android Wi-Fi": "platform_update",
    "Native Wi-Fi": "beacon",
    "Bluetooth LE": "advertisement",
    "Bluetooth Classic": "classic_response",
}
PAGE_SIZE = 30


def _site_context(db):
    assets, links, relations = {}, {}, {}
    for row in db.execute(
        "SELECT installation,kind,body FROM context WHERE kind IN "
        "('asset','asset_identity','familiar_identity')"
    ):
        item = json.loads(row["body"])
        inst = row["installation"]
        if row["kind"] == "asset":
            assets[inst, item["id"]] = item["name"]
        elif row["kind"] == "asset_identity":
            links[inst, item["protocol"], item["addr"].upper()] = item.get("asset_id")
        else:
            relations[inst, item["protocol"], item["addr"].upper()] = item["relationship"]
    status = {
        (inst, proto, addr.upper()): label
        for inst, proto, addr, label in db.execute(
            "SELECT installation,protocol,address,status FROM registry_status"
        )
    }
    expected = {
        (inst, proto, addr.upper())
        for inst, proto, addr in db.execute(
            "SELECT installation,protocol,address FROM expected WHERE site='home'"
        )
    }
    # Pocket replays local classification edits in receipt-name order, including undo records.
    local = {}
    for inst, body in db.execute(
        "SELECT installation,body FROM context WHERE kind='receipt' "
        "AND ident GLOB 'inventory-location/v1/*' AND instr(body,'classification')>0 "
        "ORDER BY installation,ident"
    ):
        for edit in json.loads(json.loads(body)["row"])["changes"]:
            if edit["kind"] == "classification" and edit["key"].startswith("home\n"):
                proto, sep, addr = edit["key"][5:].partition("|")
                if sep and addr:
                    local[inst, proto, addr.upper()] = edit["after"]
    return assets, links, relations, status, expected, local


def report(db, params):
    days = int(params.get("days", 7))
    if days not in (7, 14, 30):
        raise ValueError("Choose 7, 14 or 30 days")
    db.execute("BEGIN")
    if not db.execute("SELECT 1 FROM home_signal_checkpoint LIMIT 1").fetchone():
        return {"ready": False}
    until = (
        dt.date.fromisoformat(params["end"]) if params.get("end") else dt.datetime.now(ET).date()
    )
    start = until - dt.timedelta(days=days - 1)
    calendar = [(start + dt.timedelta(days=i)).isoformat() for i in range(days)]
    series = {protocol: [None] * days for protocol in PROTOCOLS}
    # Earliest sightings come from every Home day, even when the displayed range is narrower.
    measured = db.execute(
        """
        WITH first_seen AS (SELECT protocol,address,min(day) first
                            FROM home_signal_day GROUP BY 1,2),
        daily AS (SELECT protocol,address,day,sum(samples) samples FROM home_signal_day
                  WHERE day BETWEEN ? AND ? GROUP BY 1,2,3)
        SELECT d.day,d.protocol,sum(f.first=d.day) arrivals,count(*) total,sum(d.samples) samples
        FROM daily d JOIN first_seen f USING(protocol,address) GROUP BY d.day,d.protocol
        """,
        (calendar[0], calendar[-1]),
    )
    for row in measured:
        series[row["protocol"]][calendar.index(row["day"])] = {
            "first": row["arrivals"],
            "returning": row["total"] - row["arrivals"],
            "rows": row["samples"],
        }
    selected = params.get("day") or next(
        (calendar[i] for i in reversed(range(days)) if any(r[i] for r in series.values())),
        calendar[-1],
    )
    if selected not in calendar:
        raise ValueError("Selected date is outside the chart")
    proto = params.get("protocol", "all")
    cohort = params.get("group", "all")
    if proto not in (*PROTOCOLS, "all") or cohort not in (
        "all",
        "first",
        "returning",
        "expected",
        "verified",
        "mine",
        "review",
    ):
        raise ValueError("Unknown Home filter")
    assets, links, relations, statuses, expected, local = _site_context(db)
    sql = """
        WITH ranked AS (
          SELECT *,row_number() OVER (
            PARTITION BY installation,protocol,address ORDER BY last_ms DESC,evidence_id DESC
          ) ranking FROM home_signal_day WHERE day=?
        )
        SELECT d.installation,d.protocol,d.address,sum(d.samples) samples,min(d.first_ms) first_ms,
               max(d.last_ms) last_ms,max(CASE WHEN d.ranking=1 THEN d.evidence_id END) evidence_id,
               min((SELECT min(h.day) FROM home_signal_day h
                    WHERE h.protocol=d.protocol AND h.address=d.address)) first_day
        FROM ranked d GROUP BY d.installation,d.protocol,d.address
        """
    combined = {}
    for row in db.execute(sql, (selected,)):
        key = (row["installation"], row["protocol"], row["address"])
        ident = key[1:]
        if proto != "all" and proto != ident[0]:
            continue
        # Count an address only once per radio role per day. Labels come only from the installation
        # that actually heard it. Divergent assignments across installations remain disputed.
        rec = combined.setdefault(
            ident,
            dict(
                protocol=ident[0],
                address=ident[1],
                samples=0,
                first_day=row["first_day"],
                last_ms=0,
                first_ms=row["first_ms"],
                evidence_id=0,
                expected=False,
                confirmed_personal=False,
                local_labels=set(),
                statuses=set(),
                assets=set(),
                names=set(),
            ),
        )
        rec["samples"] += row["samples"]
        rec["first_ms"] = min(rec["first_ms"], row["first_ms"])
        if (row["last_ms"], row["evidence_id"]) > (rec["last_ms"], rec["evidence_id"]):
            rec["last_ms"] = row["last_ms"]
            rec["evidence_id"] = row["evidence_id"]
        rec["expected"] |= key in expected
        if key in statuses:
            rec["statuses"].add(statuses[key])
        if local.get(key):
            rec["local_labels"].add(local[key])
        if statuses.get(key) == "verified equipment association":
            rec["confirmed_personal"] |= (
                relations.get(key) == "My device" or local.get(key) == "Verified owned"
            )
        if links.get(key):
            asset = (key[0], links[key])
            rec["assets"].add(asset)
            if asset in assets:
                rec["names"].add(assets[asset])
    counts = dict.fromkeys(
        ("all", "first", "returning", "expected", "verified", "mine", "review"), 0
    )
    rows = []
    for rec in combined.values():
        labels, names, assignments = rec.pop("statuses"), rec.pop("names"), rec.pop("assets")
        conflict = "disputed equipment assignment" in labels or len(assignments) > 1
        verified = "verified equipment association" in labels and not conflict
        rec["name"] = next(iter(names)) if len(names) == 1 and not conflict else ""
        rec["status"] = (
            "disputed equipment assignment"
            if conflict
            else "verified equipment association"
            if verified
            else "probable equipment association"
            if "probable equipment association" in labels
            else "operator familiarity"
            if "operator familiarity" in labels
            else "unclassified"
        )
        local_labels = rec.pop("local_labels")
        rec["site_label"] = ", ".join(sorted(local_labels))
        rec["mine"] = rec.pop("confirmed_personal") and verified
        rec["new"] = rec["first_day"] == selected
        flags = {
            "all": True,
            "first": rec["new"],
            "returning": not rec["new"],
            "expected": rec["expected"],
            "verified": verified,
            "mine": rec["mine"],
            "review": conflict
            or not (
                verified
                or rec["expected"]
                or rec["status"] == "operator familiarity"
                or "Familiar environmental" in local_labels
            ),
        }
        for k, yes in flags.items():
            counts[k] += int(yes)
        if flags[cohort]:
            rows.append(rec)
    rows.sort(key=lambda r: (not r["new"], -r["last_ms"], r["protocol"], r["address"]))
    page = max(0, min(int(params.get("page", 0)), max(0, (len(rows) - 1) // PAGE_SIZE)))
    selected_rows = rows[page * PAGE_SIZE : (page + 1) * PAGE_SIZE]
    attach(db, selected_rows)
    sync = db.execute("SELECT max(last_success) FROM refresh").fetchone()[0]
    return {
        "ready": True,
        "calendar": calendar,
        "series": series,
        "selected": selected,
        "counts": counts,
        "rows": selected_rows,
        "page": page,
        "more": (page + 1) * PAGE_SIZE < len(rows),
        "sync": sync,
    }


def _cycle_sessions(db, installation, session, source):
    claims = {}
    for key, body in db.execute(
        "SELECT ident,body FROM context WHERE installation=? AND kind='receipt' "
        "AND ident GLOB 'coverage-owner/*'",
        (installation,),
    ):
        parts = key.split("/")
        if len(parts) != 3 or not parts[1] or not parts[2]:
            continue
        try:
            record = json.loads(body)
            observed_source = json.loads(record["row"])["source"]
            if record["name"] != key or not isinstance(observed_source, str):
                observed_source = None
        except (TypeError, ValueError, KeyError):
            observed_source = None
        claims.setdefault(parts[2], set()).add((parts[1], observed_source))
    selected = claims.get(session, set())
    if len(selected) != 1 or next(iter(selected))[1] != source:
        return []
    return sorted(sid for sid, owners in claims.items() if owners == selected)


def trace(db, params):
    """One exact identity and receiver, optionally across explicitly linked cycle segments."""
    ident = int(params.get("id", ""))
    scope = params.get("scope", "session")
    if scope not in ("session", "cycle"):
        raise ValueError("Unknown recording scope")
    db.execute("BEGIN")
    row = db.execute(
        "SELECT r.id,r.installation,r.session,r.source,r.address,r.receiver,r.journal,"
        "r.recorded,r.category" + JOIN + "WHERE r.id=? AND " + SITE + "='home'",
        (ident,),
    ).fetchone()
    if not row or SOURCES.get(row["source"]) != row["category"] or not row["address"]:
        raise KeyError("Home measurement unavailable")
    if not row["session"] or row["journal"] is None:
        return {
            "source": row["source"],
            "bins": [],
            "first_ms": None,
            "last_ms": None,
            "reason": "This record has no timed survey for a controlled comparison.",
        }
    linked = _cycle_sessions(db, row["installation"], row["session"], row["source"])
    if scope == "cycle" and not linked:
        raise ValueError("No unambiguous collection-cycle receipt for this recording")
    sessions = linked if scope == "cycle" else [row["session"]]
    cond = (
        "r.installation=? AND r.session IN (SELECT value FROM json_each(?)) "
        "AND r.source=? AND r.address=? AND r.receiver=? AND r.category=? "
        "AND r.journal IS NOT NULL AND " + SITE + "='home'"
    )
    args = (
        row["installation"],
        json.dumps(sessions),
        row["source"],
        row["address"],
        row["receiver"],
        row["category"],
    )
    segments = [
        dict(v)
        for v in db.execute(
            "SELECT r.session,min(r.journal) first_ms,max(r.journal) last_ms"
            + JOIN
            + "WHERE "
            + cond
            + " GROUP BY r.session ORDER BY first_ms,r.session",
            args,
        )
    ]
    # At most 15 minutes at a time. The operator can page through the original survey.
    requested = int(params.get("at", row["journal"]))
    span = 900_000
    if not segments:
        raise KeyError("Timed readings unavailable")
    first = segments[0]["first_ms"]
    last = max(s["last_ms"] for s in segments)
    start = first + max(0, min(requested, last) - first) // span * span
    end = min(last + 1, start + span)
    low, high = (-127, 126) if row["source"].startswith("Bluetooth") else (-160, 0)
    points = list(
        db.execute(
            "SELECT r.journal/1000 second,avg(r.rssi) level,count(*) samples"
            + JOIN
            + "WHERE "
            + cond
            + " AND r.journal>=? AND r.journal<? AND r.rssi BETWEEN ? AND ?"
            + " GROUP BY second ORDER BY second",
            (*args, start, end, low, high),
        )
    )
    return {
        "source": row["source"],
        "scope": scope,
        "has_cycle_segments": len(linked) > 1,
        "segments": segments,
        "first_ms": first,
        "last_ms": last,
        "start": start,
        "end": end,
        "previous": start - 1 if start > first else None,
        "next": end if end <= last else None,
        "bins": [[s * 1000, round(value, 1), count] for s, value, count in points],
    }


def roster(db):
    """Return the reviewed roster even for interfaces with no Wi-Fi/Bluetooth measurements."""
    db.execute("BEGIN")
    assets, links, relations, statuses, expected, local = _site_context(db)
    membership = set(expected) | set(links) | {k for k, v in local.items() if v}
    activity = {
        (inst, proto, addr): (days, last)
        for inst, proto, addr, days, last in db.execute(
            "SELECT installation,protocol,address,count(DISTINCT day),max(last_ms) "
            "FROM home_signal_day GROUP BY installation,protocol,address"
        )
    }
    by_asset = {}
    for key in sorted(membership):
        inst, proto, address = key
        asset_id = links.get(key)
        status = statuses.get(key, "unclassified")
        days, last = activity.get(key, (0, None))
        group_key = (inst, asset_id) if asset_id else (inst, proto, address)
        group = by_asset.setdefault(
            group_key, {"name": assets.get((inst, asset_id), ""), "interfaces": []}
        )
        group["interfaces"].append(
            {
                "protocol": proto,
                "address": address,
                "status": status,
                "expected": key in expected,
                "days": days,
                "last_ms": last,
                "site_label": local.get(key, ""),
                "mine": status == "verified equipment association"
                and (relations.get(key) == "My device" or local.get(key) == "Verified owned"),
            }
        )
    for key, name in assets.items():
        by_asset.setdefault(key, {"name": name, "interfaces": []})
    rows = sorted(by_asset.values(), key=lambda r: (not bool(r["name"]), r["name"].casefold()))
    return {"rows": rows, "expected": len(expected)}


def recordings(db, params):
    """Choose a timed Home survey for exactly the role and address behind this daily row."""
    ident = int(params.get("id", ""))
    page = max(0, min(int(params.get("page", 0)), 100000))
    db.execute("BEGIN")
    selected = db.execute(
        "SELECT installation,protocol,address FROM home_signal_day WHERE evidence_id=? LIMIT 1",
        (ident,),
    ).fetchone()
    if selected is None:
        raise KeyError("Select a measured daily identity")
    protocol, address = selected["protocol"], selected["address"]
    eligible = {
        "wifi": ("Android Wi-Fi", "Native Wi-Fi"),
        "ble": ("Bluetooth LE",),
        "classic": ("Bluetooth Classic",),
    }[protocol]
    where = " OR ".join("(r.source=? AND r.category=?)" for _ in eligible)
    args = [v for src in eligible for v in (src, SOURCES[src])]
    rows = db.execute(
        "SELECT r.source,r.installation,r.session,r.receiver,min(r.journal) first_ms,"
        "max(r.journal) last_ms,count(*) samples,max(r.id) id"
        + JOIN
        + "WHERE r.installation=? AND r.address=? AND r.session<>'' AND r.journal IS NOT NULL AND "
        + SITE
        + "='home' AND ("
        + where
        + ") GROUP BY r.source,r.installation,r.session,r.receiver "
        "ORDER BY last_ms DESC,id DESC LIMIT 21 OFFSET ?",
        (selected["installation"], address, *args, page * 20),
    ).fetchall()
    return {"rows": [dict(r) for r in rows[:20]], "more": len(rows) > 20, "page": page}
