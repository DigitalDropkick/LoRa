"""Read-only, versioned broadcast clues. Never trust titles or names from an imported row."""

import json
import statistics

from . import radio_id
from .pocket_evidence import originals


def projection(data):
    """Reconstruct only static catalog keys and safe bounds from the disposable cache."""
    try:
        item = json.loads(data)
        if item["v"] != radio_id.VERSION or len(item["facts"]) > radio_id.MAX_FACTS:
            return None
        d = radio_id.Decoder()
        for key, pos, n in item["facts"]:
            if (
                key not in radio_id.RULES
                or type(pos) is not int
                or type(n) is not int
                or not -1 <= pos <= radio_id.MAX_BYTES
                or not 0 <= n <= radio_id.MAX_BYTES
            ):
                return None
            d.fact(key, pos, n)
        d.issues.update(k for k in item["issues"] if k in radio_id.ISSUES)
        clean = d.result()
        return clean if clean == item else None
    except (ValueError, TypeError, KeyError):
        return None


def attach(db, rows):
    if not rows or not db.execute("SELECT 1 FROM sqlite_master WHERE name='block'").fetchone():
        return
    cache = db.execute("SELECT 1 FROM sqlite_master WHERE name='broadcast_fact'").fetchone()
    original = originals(db, private=True)
    for row in rows:
        ident = row.get("evidence_id") or row.get("id")
        if ident is None:
            continue
        info = row
        if "evidence_id" in row:
            info = db.execute(
                "SELECT id,installation,source,category,journal FROM reading WHERE id=?", (ident,)
            ).fetchone()
            if not info:
                continue
        if not radio_id.eligible(info["source"], info["category"]):
            continue
        facts = None
        if cache and "original" not in row:
            entry = db.execute(
                "SELECT body FROM broadcast_fact WHERE ident=? AND revision=?",
                (ident, radio_id.VERSION),
            ).fetchone()
            if entry:
                facts = projection(entry[0])
        if not facts:
            raw = original(ident, info["installation"])
            facts = radio_id.decode(
                {**raw, "src": info["source"], "class": raw.get("class") or info["category"]}
                if isinstance(raw, dict)
                else None
            )
        row["interpretation"] = dict(
            radio_id.present(facts), measured=info["journal"], source=info["source"], id=ident
        )


def recent(db, row, join, site):
    """Independent, bounded, same role/site/receiver context. Never changes the selected title."""
    if (
        not row.get("interpretation")
        or not row.get("address")
        or not row.get("session")
        or not row.get("journal")
        or not row.get("cursor")
        or (row["source"], row["category"])
        not in {
            ("Bluetooth LE", "advertisement"),
            ("Bluetooth Classic", "classic_response"),
            ("Android Wi-Fi", "platform_update"),
            ("Native Wi-Fi", "beacon"),
            ("USB receiving radio", "fresh"),
        }
    ):
        return
    rows = [
        dict(r)
        for r in db.execute(
            "SELECT r.id,r.installation,r.source,r.category,r.journal,r.rssi"
            + join
            + "WHERE r.installation=? AND r.source=? AND r.category=? AND r.address=? "
            "AND r.receiver=? AND r.session=? AND r.journal BETWEEN ? AND ? "
            "AND (r.journal<? OR r.cursor<=?) AND "
            + site
            + " IS ? ORDER BY r.journal DESC,r.cursor DESC LIMIT 257",
            (
                row["installation"],
                row["source"],
                row["category"],
                row["address"],
                row["receiver"],
                row["session"],
                row["journal"] - 300000,
                row["journal"],
                row["journal"],
                row["cursor"],
                row["site"],
            ),
        )
    ]
    low, high = (-127, 126) if row["source"] in ("Bluetooth LE", "Bluetooth Classic") else (-160, 0)
    values = [
        r["rssi"]
        for r in rows[:256]
        if type(r["rssi"]) in (float, int) and low <= r["rssi"] <= high
    ]
    earlier = rows[1:41]
    attach(db, earlier)
    seen = set()
    formats = []
    for r in earlier:
        if not r.get("interpretation"):
            continue
        title = r["interpretation"]["title"]
        if title not in seen:
            seen.add(title)
            formats.append({"title": title, "measured": r["journal"], "id": r["id"]})
        if len(formats) >= 6:
            break
    row["nearby_samples"] = dict(
        n=len(values),
        median=statistics.median(values) if values else None,
        truncated=len(rows) > 256,
        formats=formats,
        checked=len(earlier),
    )
