"""Read-only private Pocket history for the existing Observatory. The radio daemon is independent."""  # noqa: E501

import contextlib
import datetime as dt
import hashlib
import json
import sqlite3
import zlib
from pathlib import Path
from zoneinfo import ZoneInfo

from .pocket_evidence import enrich, experiments, stamp

ET = ZoneInfo("America/New_York")
CLOCKS = {"recording": "recorded", "event": "event", "journal": "journal"}
PROTOCOL = """CASE r.source WHEN 'Android Wi-Fi' THEN 'wifi' WHEN 'Native Wi-Fi' THEN 'wifi' WHEN 'Bluetooth LE' THEN 'ble' WHEN 'Bluetooth Classic' THEN 'classic' ELSE '' END"""  # noqa: E501
SITES = {"home": "Home", "car": "Car", "brightview": "Brightview", "unassigned": "Unassigned"}
MEASURED = (
    "r.category IN ('advertisement','classic_response','platform_update','beacon','dwell_summary')"
)
JOIN = """ FROM reading r
 LEFT JOIN capture_reading cr ON cr.ident=r.id
 LEFT JOIN association ca ON ca.installation=r.installation AND ca.session='capture/'||cr.capture
 LEFT JOIN association a ON a.installation=r.installation AND a.session=r.session
 LEFT JOIN segment sg ON sg.installation=r.installation AND sg.session=r.session AND r.journal>=sg.lo AND r.journal<sg.hi """  # noqa: E501
SITE = "coalesce(sg.site,a.site,ca.site)"
FIELDS = (
    "r.id,r.source,r.category,r.session,r.recorded,r.event,r.journal,r.rssi,r.address,r.receiver,"
    + SITE
    + " AS site"
)


def midnight(day):
    return int(dt.datetime.combine(day, dt.time.min, ET).timestamp() * 1000)


def window(params):
    clauses = []
    args = []
    col = CLOCKS.get(params.get("clock", "recording"))
    if not col:
        raise ValueError("Choose recording, event or journal time")
    days = {}
    for k in ("start", "end"):
        if params.get(k):
            days[k] = dt.date.fromisoformat(params[k])
    if "start" in days and "end" in days and days["end"] < days["start"]:
        raise ValueError("End before start")
    if "start" in days:
        clauses.append("r." + col + ">=?")
        args.append(midnight(days["start"]))
    if "end" in days:
        clauses.append("r." + col + "<?")
        args.append(midnight(days["end"] + dt.timedelta(days=1)))
    for key in ("source", "category", "session", "receiver", "address", "installation"):
        value = params.get(key)
        if not value:
            continue
        if len(value) > 180:
            raise ValueError("Filter is too long")
        if key == "receiver":
            clauses.append(
                "(r.receiver=? OR EXISTS(SELECT 1 FROM survey su WHERE su.installation=r.installation AND su.session=r.session AND su.receiver=?))"  # noqa: E501
            )
            args.extend([value, value])
        else:
            clauses.append("r." + key + "=?")
            args.append(value)
    if params.get("site"):
        if params["site"] not in SITES:
            raise ValueError("Unknown site filter")
        clauses.append("coalesce(" + SITE + ",'unassigned')=?")
        args.append(params["site"])
    return " AND ".join(clauses) or "1", args, col


class PocketHistory:
    def __init__(self, folder):
        self.folder = Path(folder).expanduser()

    def open(self):
        db = sqlite3.connect(
            (self.folder / "history.sqlite3").absolute().as_uri() + "?mode=ro", uri=True, timeout=4
        )
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        if db.execute("pragma user_version").fetchone()[0] != 1:
            db.close()
            raise ValueError("Unsupported Pocket history schema")
        return contextlib.closing(db)

    def options(self):
        with self.open() as db:
            grouped = [
                dict(x)
                for x in db.execute(
                    "SELECT source,category,count(*) AS rows FROM reading GROUP BY source,category ORDER BY source,category"  # noqa: E501
                )
            ]
            last = [
                dict(x)
                for x in db.execute(
                    "SELECT last_success,outcome,session FROM refresh ORDER BY last_success DESC"
                )
            ]
            status_file = self.folder / "status.json"
            status = json.loads(status_file.read_text()) if status_file.is_file() else {}
            return {
                "coverage": grouped,
                "sites": SITES,
                "refresh": last,
                "sync": status,
                "receivers": [
                    r[0]
                    for r in db.execute(
                        "SELECT DISTINCT receiver FROM survey WHERE receiver<>'' ORDER BY 1"
                    )
                ],
                "bounds": list(
                    db.execute("SELECT min(recorded),max(recorded) FROM reading").fetchone()
                ),
            }

    def native(self, params):
        page = max(0, min(100000, int(params.get("page", "0"))))
        with self.open() as db:
            if params.get("digest"):
                digest = params["digest"]
                row = db.execute(
                    "SELECT name,bytes FROM native_file WHERE digest=? LIMIT 1", (digest,)
                ).fetchone()
                if row is None:
                    raise KeyError("Unknown native report")
                if len(digest) != 64 or any(ch not in "0123456789abcdef" for ch in digest):
                    raise ValueError("Invalid digest")
                path = self.folder / "native" / digest
                if (
                    path.is_symlink()
                    or path.stat().st_size != row["bytes"]
                    or row["bytes"] > 8388608
                ):
                    raise ValueError("Native metadata changed")
                body = path.read_bytes()
                if hashlib.sha256(body).hexdigest() != digest:
                    raise ValueError("Native metadata failed verification")
                return {"name": row["name"], "digest": digest, "original": body.decode("utf-8")}
            rows = [
                dict(r)
                for r in db.execute(
                    "SELECT capture,name,digest,bytes FROM native_file ORDER BY capture DESC,name LIMIT 41 OFFSET ?",  # noqa: E501
                    (page * 40,),
                )
            ]
            return {"rows": rows[:40], "more": len(rows) > 40}

    def explore(self, p):
        cond, args, col = window(p)
        page = max(0, min(1000000, int(p.get("page", "0"))))
        with self.open() as db:
            counts = [
                dict(x)
                for x in db.execute(
                    "SELECT r.source,r.category,count(*) AS rows,"
                    "min(r.journal) AS first,max(r.journal) AS last"
                    + JOIN
                    + "WHERE "
                    + cond
                    + " GROUP BY r.source,r.category",
                    args,
                )
            ]
            # A span alone hides long silent periods. Only compare successive
            # measurements within one installation, session, source and category.
            if p.get("session"):
                timing = db.execute(
                    "WITH samples AS (SELECT r.source,r.category,r.journal AS t,"
                    "lag(r.journal) OVER (PARTITION BY r.installation,r.session,"
                    "r.source,r.category ORDER BY r.journal) AS prev"
                    + JOIN + "WHERE " + cond + " AND " + MEASURED
                    + " AND r.journal IS NOT NULL) "
                    "SELECT source,category,count(DISTINCT t/60000),max(t-prev) "
                    "FROM samples GROUP BY source,category",
                    args,
                )
                stats = {(src, cat): (minutes, gap) for src, cat, minutes, gap in timing}
                for item in counts:
                    key = item["source"], item["category"]
                    if key in stats:
                        item["minutes"], item["max_gap_ms"] = stats[key]
            rows = [
                dict(x)
                for x in db.execute(
                    "SELECT "
                    + FIELDS
                    + ",r.installation"
                    + JOIN
                    + "WHERE "
                    + cond
                    + " ORDER BY r."
                    + col
                    + " DESC,r.id DESC LIMIT 40 OFFSET ?",
                    (*args, page * 40),
                )
            ]
            enrich(db, rows)
            installations = {row["installation"] for row in rows}
            inst = p.get("installation")
            if p.get("session") and not inst and len(installations) == 1:
                inst = next(iter(installations))
            markers = experiments(db, inst, p.get("session"))
            bins = [
                list(x)
                for x in db.execute(
                    "SELECT r."
                    + col
                    + "/3600000 AS hour,count(*)"
                    + JOIN
                    + "WHERE "
                    + cond
                    + " AND r."
                    + col
                    + " IS NOT NULL GROUP BY hour ORDER BY hour",
                    args,
                )
            ]
            return {
                "total": sum(x["rows"] for x in counts),
                "counts": counts,
                "markers": markers,
                "usb_packets": sum(
                    x["rows"] for x in counts if x["source"] == "USB receiving radio"
                ),
                "rows": rows,
                "timeline": bins,
                "page": page,
                "clock": col,
                "zone": "America/New_York",
            }

    def record(self, id):
        with self.open() as db:
            row = db.execute(
                "SELECT "
                + FIELDS
                + ",r.installation,r.cursor,b.data,r.offset,r.accuracy"
                + JOIN
                + "JOIN block b ON r.block=b.id WHERE r.id=?",
                (int(id),),
            ).fetchone()
            if row is None:
                raise KeyError(id)
            out = dict(row)
            original = json.loads(zlib.decompress(out.pop("data")).splitlines()[out.pop("offset")])
            if original["record_id"] != out["installation"] + "/" + str(out["cursor"]):
                raise ValueError("Original did not match index")
            out["original"] = original
            return out

    def route(self, inst, sid):
        with self.open() as db:
            info = db.execute(
                "SELECT kind,started,ended,receiver,antenna FROM survey WHERE installation=? AND session=?",  # noqa: E501
                (inst, sid),
            ).fetchone()
            rows = db.execute(
                """SELECT id,source,recorded,latitude,longitude,accuracy FROM reading WHERE installation=? AND session=?
                AND latitude IS NOT NULL AND (source='Handset location provider' OR (source='USB receiving radio' AND category='fresh'))
                ORDER BY recorded,id""",  # noqa: E501
                (inst, sid),
            )
            fixes = []
            packets = []
            total = 0
            for row in rows:
                bucket = packets if row["source"] == "USB receiving radio" else fixes
                if len(bucket) < 10000:
                    bucket.append(dict(row))
                total += 1
            return {
                "survey": dict(info) if info else None,
                "fixes": fixes,
                "packets": packets,
                "total": total,
                "truncated": total > len(fixes) + len(packets),
            }

    def review(self, p):
        site = p.get("site", "home")
        if site not in ("home", "car", "brightview"):
            raise ValueError("Choose a baseline")
        page = max(0, min(1000000, int(p.get("page", "0"))))
        cond, args, _ = window(dict(p, site=site))
        # Aggregate the selected interval first. Older exact identities elsewhere remain independently visible.  # noqa: E501
        sql = """WITH selection AS (SELECT r.installation, r.source, r.address, min(r.recorded) first,
                    max(r.recorded) last,count(*) samples,count(DISTINCT nullif(r.session,'')) sessions,"""  # noqa: E501
        sql += (
            PROTOCOL
            + " protocol"
            + JOIN
            + " WHERE "
            + cond
            + " AND "
            + MEASURED
            + " AND r.address<>'' GROUP BY r.installation,r.source,r.address"
        )
        sql += (
            """), identities AS (SELECT installation,source,address,protocol,min(first) first,max(last) last,
            sum(samples) samples,max(sessions) sessions FROM selection GROUP BY installation,source,address,protocol),
            result AS (SELECT i.*, (SELECT r.id FROM reading r JOIN association a ON a.installation=r.installation AND a.session=r.session
            WHERE r.installation=i.installation AND r.source=i.source AND r.address=i.address AND r.recorded=i.last AND a.site=? AND """  # noqa: E501
            + MEASURED
            + """ ORDER BY r.id DESC LIMIT 1) evidence_id,
            CASE WHEN EXISTS(SELECT 1 FROM expected e WHERE e.installation=i.installation AND e.site=? AND e.protocol=i.protocol AND e.address=i.address)
            THEN 'expected' WHEN EXISTS(SELECT 1 FROM reading r JOIN association a ON a.installation=r.installation AND a.session=r.session
            WHERE r.installation=i.installation AND r.source=i.source AND r.address=i.address AND a.site<>? AND """  # noqa: E501
            + MEASURED
            + """)
            THEN 'known elsewhere' WHEN i.sessions>1 OR EXISTS(SELECT 1 FROM reading r JOIN association a ON a.installation=r.installation AND a.session=r.session
            WHERE r.installation=i.installation AND r.source=i.source AND r.address=i.address AND r.recorded<i.first AND a.site=? AND """  # noqa: E501
            + MEASURED
            + """)
            THEN 'seen here before' ELSE 'first recorded here' END status FROM identities i)
            SELECT result.*,
              coalesce((SELECT status FROM registry_status rs WHERE rs.installation=result.installation AND rs.protocol=result.protocol AND rs.address=result.address),'unclassified') identity_status,
              EXISTS(SELECT 1 FROM review_status rs WHERE rs.installation=result.installation AND rs.site=? AND rs.protocol=result.protocol AND rs.address=result.address) reviewed
            FROM result WHERE status<>'expected' ORDER BY last DESC,address,source LIMIT 41 OFFSET ?"""  # noqa: E501
        )
        sql = sql.replace(
            "FROM reading r JOIN association a ON a.installation=r.installation AND a.session=r.session",  # noqa: E501
            JOIN,
        ).replace("AND a.site", "AND " + SITE)
        with self.open() as db:
            out = [
                dict(r) for r in db.execute(sql, (*args, site, site, site, site, site, page * 40))
            ]
            return {"rows": out[:40], "more": len(out) > 40, "page": page, "site": site}

    def surveys(self, p):
        start = p.get("start")
        end = p.get("end")
        conds = []
        args = []
        if start:
            conds.append("s.started>=?")
            args.append(midnight(dt.date.fromisoformat(start)))
        if end:
            conds.append("s.started<?")
            args.append(midnight(dt.date.fromisoformat(end) + dt.timedelta(days=1)))
        if p.get("receiver"):
            conds.append("s.receiver=?")
            args.append(p["receiver"])
        if p.get("site"):
            conds.append("coalesce(a.site,'unassigned')=?")
            args.append(p["site"])
        where = " WHERE " + " AND ".join(conds) if conds else ""
        page = max(0, min(100000, int(p.get("page", "0"))))
        with self.open() as db:
            rows = [
                dict(r)
                for r in db.execute(
                    "SELECT s.installation,s.session,s.kind,s.started,s.ended,s.receiver,s.antenna,a.site FROM survey s LEFT JOIN association a ON a.session=s.session AND a.installation=s.installation"  # noqa: E501
                    + where
                    + " ORDER BY s.started DESC,s.session LIMIT 41 OFFSET ?",
                    (*args, page * 40),
                )
            ]
            for r in rows:
                r.pop("body", None)
            return {"rows": rows[:40], "more": len(rows) > 40}


def main():
    """Read the same local history index used by the web service."""
    import argparse

    parser = argparse.ArgumentParser(description="Private Pocket history, Eastern time")
    parser.add_argument("--folder", default="~/.local/share/meshdeck/pocket-history")
    for key in ("start", "end", "installation", "source", "session", "address"):
        parser.add_argument("--" + key)
    parser.add_argument("--page", default="0")
    args = parser.parse_args()
    result = PocketHistory(args.folder).explore(vars(args))
    print(
        "Historical Pocket journal ·",
        result["total"],
        "rows ·",
        result["usb_packets"],
        "USB packet rows",
    )
    for c in result["counts"]:
        print(c["source"], c["category"], c["rows"], stamp(c["first"]), "-", stamp(c["last"]))
        if "minutes" in c:
            gap = c["max_gap_ms"]
            text = "unknown" if gap is None else f"{gap / 1000:.3f} s"
            print("  Clock minutes with data", c["minutes"], "· longest interval", text)
    for line in result["markers"]:
        print(line)
    for row in result["rows"]:
        if "evidence" in row:
            print(stamp(row["event"]), row["source"], row["evidence"])


if __name__ == "__main__":
    main()
