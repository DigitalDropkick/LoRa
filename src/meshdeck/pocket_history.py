"""Read-only private Pocket history for the existing Observatory. The radio daemon is independent."""  # noqa: E501

import contextlib
import datetime as dt
import json
import re
import sqlite3
import zlib
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from . import pocket_fields, pocket_stations, pocket_trend
from .pocket_coverage import (
    capture,
    clue_lines,
    clues,
    coverage_lines,
    field_source,
    receiver_coverage,
)
from .pocket_dwell import attach_dwell, ble_during_wifi, evidence, survey_dwell, verified
from .pocket_environment import (
    ELEMENTS,
    changes,
    environment,
    period_hint,
)
from .pocket_environment import (
    verified as verified_fact,
)
from .pocket_equipment import VIEWS, inventory
from .pocket_evidence import enrich, experiments, receiver_route, stamp
from .pocket_interpretation import attach, recent
from .pocket_preview import preview

ET = ZoneInfo("America/New_York")
CLOCKS = {"recording": "recorded", "event": "event", "journal": "journal"}
PROTOCOL = """CASE r.source WHEN 'Android Wi-Fi' THEN 'wifi' WHEN 'Native Wi-Fi' THEN 'wifi' WHEN 'Bluetooth LE' THEN 'ble' WHEN 'Bluetooth Classic' THEN 'classic' ELSE '' END"""  # noqa: E501
SITES = {"home": "Home", "car": "Car", "brightview": "Brightview", "unassigned": "Unassigned"}
MEASURED = "r.category IN ('advertisement','classic_response','platform_update','beacon')"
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

    def handset_preview(self):
        return preview(self.folder)

    def options(self):
        with self.open() as db:
            db.execute("BEGIN")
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
            valid = {
                "nothing new",
                "verified",
                "catching up",
                "retry pending",
                "awaiting first verified refresh",
            }
            for item in last:
                if item.get("outcome") not in valid:
                    item["outcome"] = "unknown"
            status = {}
            try:
                raw = json.loads(status_file.read_text()) if status_file.is_file() else {}
                if isinstance(raw, dict):
                    if raw.get("outcome") in valid:
                        status["outcome"] = raw["outcome"]
                    for key in ("last_success_ms", "attempt_ms"):
                        if type(raw.get(key)) is int:
                            status[key] = raw[key]
            except (OSError, TypeError, ValueError):
                status = {"outcome": "status unavailable"}
            return {
                "coverage": grouped,
                "latest_measurements": {
                    row[0]: row[1]
                    for row in db.execute(
                        "SELECT r.source,max(CASE WHEN r.source='USB receiving radio' "
                        "THEN r.event ELSE r.journal END) FROM reading r NOT INDEXED WHERE ("
                        + MEASURED
                        + " OR (r.source='USB receiving radio' AND r.category='fresh'"
                        " AND r.event>0)"
                        " OR (r.source='Handset location provider' AND r.category='fix')) "
                        "AND r.journal>0 GROUP BY r.source"
                    )
                },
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
                    "SELECT name,digest,bytes FROM native_file WHERE digest=? LIMIT 1", (digest,)
                ).fetchone()
                if row is None:
                    raise KeyError("Unknown native report")
                body = verified(self.folder, row)
                return {"name": row["name"], "digest": digest, "original": body.decode("utf-8")}
            rows = [
                dict(r)
                for r in db.execute(
                    "SELECT capture,name,digest,bytes FROM native_file ORDER BY capture DESC,name LIMIT 41 OFFSET ?",  # noqa: E501
                    (page * 40,),
                )
            ]
            for report in rows[:40]:
                timing = evidence(self.folder, report)
                if timing:
                    report["dwell"] = timing
            return {"rows": rows[:40], "more": len(rows) > 40}

    def explore(self, p):
        cond, args, col = window(p)
        page = max(0, min(1000000, int(p.get("page", "0"))))
        with self.open() as db:
            db.execute("BEGIN")
            inst = p.get("installation") if p.get("session") else None
            ambiguous = False
            if p.get("session") and not inst:
                # Neither a page nor an address filter establishes which phone
                # recorded a session. Include survey headers still catching up.
                installs = db.execute(
                    "SELECT installation FROM reading WHERE session=? "
                    "UNION SELECT installation FROM survey WHERE session=? LIMIT 2",
                    (p["session"], p["session"]),
                ).fetchall()
                if len(installs) == 1:
                    inst = installs[0][0]
                    # Use the existing installation/session index for every page and
                    # aggregate, but only after checking the whole station for collisions.
                    if inst:
                        cond += " AND r.installation=?"
                        args.append(inst)
                ambiguous = len(installs) > 1
            # Unfiltered activity counts need no site assignment. The page and
            # filtered counts still apply the exact same installation and site joins.
            scope = JOIN if p.get("site") else " FROM reading r "
            counts = [
                dict(x)
                for x in db.execute(
                    "SELECT r.source,r.category,count(*) AS rows,"
                    f"min(r.{col}) AS clock_first,max(r.{col}) AS clock_last,"
                    "min(r.journal) AS first,max(r.journal) AS last"
                    + scope
                    + "WHERE "
                    + cond
                    + " GROUP BY r.source,r.category",
                    args,
                )
            ]
            # A span alone hides long silent periods. Only compare successive
            # measurements within one installation, session, source and category.
            if p.get("session") and not ambiguous:
                timing = db.execute(
                    "WITH samples AS (SELECT r.source,r.category,r.journal AS t,"
                    "lag(r.journal) OVER (PARTITION BY r.installation,r.session,"
                    "r.source,r.category ORDER BY r.journal) AS prev"
                    + scope
                    + "WHERE "
                    + cond
                    + " AND ("
                    + MEASURED
                    + " OR (r.source='Handset location provider' AND r.category='fix')) "
                    "AND r.journal IS NOT NULL) "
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
                    + ",r.installation,r.cursor"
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
            attach(db, rows)
            evidence = clues(db, inst, cond, args, scope, PROTOCOL)
            receipt = capture(db, inst, p.get("session"), p)
            hint = period_hint(db, inst, p.get("session"))
            if hint and receipt and "source" in receipt:
                receipt["status"] = "Original final receipt · period history only"
            timing = []
            if any(c["source"] == "Native Wi-Fi" for c in counts):
                timing = survey_dwell(db, self.folder, inst, p.get("session"))
            isolation = []
            markers = experiments(db, inst, p.get("session"), isolation)
            bins = [
                list(x)
                for x in db.execute(
                    "SELECT r."
                    + col
                    + "/3600000 AS hour,count(*)"
                    + scope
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
                "isolation": isolation,
                "capture": receipt,
                "receiver_lines": receiver_coverage(db, inst, p.get("session"), p),
                "dwell_lines": timing,
                "ble_wifi_lines": ble_during_wifi(db, self.folder, inst, p, receipt),
                "broadcast_counts": evidence,
                "broadcast_lines": clue_lines(evidence),
                "coverage_lines": ([hint] if hint else []) + coverage_lines(receipt),
                "resolved_installation": inst,
                "ambiguous_session": ambiguous,
                "usb_packets": sum(
                    x["rows"] for x in counts if x["source"] == "USB receiving radio"
                ),
                "rows": rows,
                "timeline": bins,
                "page": page,
                "clock": col,
                "zone": "America/New_York",
            }

    def equipment(self, view="cameras"):
        with self.open() as db:
            db.execute("BEGIN")
            return inventory(db, view)

    def record(self, id, signal_window=10):
        with self.open() as db:
            db.execute("BEGIN")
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
            native = None
            if row["source"] == "Native Wi-Fi":
                raw = (original.get("measurement") or {}).get("retained_original")
                if isinstance(raw, dict):
                    native = verified_fact(db, out, raw, ELEMENTS)
            fields = pocket_fields.describe(out, native)
            if fields:
                out["broadcast_fields"] = fields
            enrich(db, [out])
            attach(db, [out])
            attach_dwell(db, self.folder, out)
            out["history_notes"] = changes(db, out)
            note = period_hint(db, out["installation"], out["session"])
            if note:
                out["history_notes"].insert(0, note)
            details = environment(db, out)
            if details:
                out["environment"] = details
            recent(db, out, JOIN, SITE)
            trend = pocket_trend.collect(db, out, int(signal_window), JOIN, SITE)
            if trend:
                out["signal_trend"] = trend
            return out

    def route(self, inst, sid):
        with self.open() as db:
            db.execute("BEGIN")
            return receiver_route(db, inst, sid)

    def review(self, p):
        site = p.get("site", "home")
        if site not in ("home", "car", "brightview"):
            raise ValueError("Choose a baseline")
        page = max(0, min(1000000, int(p.get("page", "0"))))
        cond, args, col = window(dict(p, site=site))
        # Choose evidence inside the filtered selection. Re-selecting by a
        # timestamp alone can attach a different survey's broadcast facts.
        # Only the historical site comparisons intentionally look beyond it.
        sql = f"""
            WITH selection AS (
              SELECT r.installation,r.source,r.address,r.session,r.id,r.{col} t,
                     {PROTOCOL} protocol,
                     row_number() OVER (
                       PARTITION BY r.installation,r.source,r.address
                       ORDER BY r.{col} DESC,r.cursor DESC,r.id DESC
                     ) ranking
              {JOIN}
              WHERE {cond} AND {MEASURED} AND r.address<>''
            ), identities AS (
              SELECT installation,source,address,protocol,min(t) first,max(t) last,
                     count(*) samples,count(DISTINCT nullif(session,'')) sessions,
                     max(CASE WHEN ranking=1 THEN id END) evidence_id
              FROM selection GROUP BY installation,source,address,protocol
            ), result AS (
              SELECT i.*,
                CASE WHEN EXISTS (
                    SELECT 1 FROM expected e WHERE e.installation=i.installation
                    AND e.site=? AND e.protocol=i.protocol AND e.address=i.address
                  ) THEN 'expected'
                  WHEN EXISTS (
                    SELECT 1 {JOIN}
                    WHERE r.installation=i.installation AND r.source=i.source
                    AND r.address=i.address AND {SITE}<>? AND {MEASURED}
                  ) THEN 'known elsewhere'
                  WHEN i.sessions>1 OR EXISTS (
                    SELECT 1 {JOIN}
                    WHERE r.installation=i.installation AND r.source=i.source
                    AND r.address=i.address AND r.{col}<i.first AND {SITE}=? AND {MEASURED}
                  ) THEN 'seen here before'
                  ELSE 'first recorded here' END status
              FROM identities i
            )
            SELECT result.*,
              coalesce((
                SELECT status FROM registry_status rs WHERE rs.installation=result.installation
                AND rs.protocol=result.protocol AND rs.address=result.address
              ),'unclassified') identity_status,
              EXISTS(
                SELECT 1 FROM review_status rs WHERE rs.installation=result.installation
                AND rs.site=? AND rs.protocol=result.protocol AND rs.address=result.address
              ) reviewed
            FROM result WHERE status<>'expected'
            ORDER BY last DESC,address,source,installation LIMIT 41 OFFSET ?
        """
        with self.open() as db:
            db.execute("BEGIN")
            out = [dict(r) for r in db.execute(sql, (*args, site, site, site, site, page * 40))]
            attach(db, out)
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
        if p.get("installation"):
            conds.append("s.installation=?")
            args.append(p["installation"])
        if p.get("receiver"):
            conds.append("s.receiver=?")
            args.append(p["receiver"])
        if p.get("site"):
            conds.append("coalesce(a.site,'unassigned')=?")
            args.append(p["site"])
        where = " WHERE " + " AND ".join(conds) if conds else ""
        page = max(0, min(100000, int(p.get("page", "0"))))
        with self.open() as db:
            db.execute("BEGIN")
            rows = [
                dict(r)
                for r in db.execute(
                    "SELECT s.installation,s.session,s.kind,s.started,s.ended,s.receiver,s.antenna,a.site FROM survey s LEFT JOIN association a ON a.session=s.session AND a.installation=s.installation"  # noqa: E501
                    + where
                    + " ORDER BY s.started DESC,s.session LIMIT 41 OFFSET ?",
                    (*args, page * 40),
                )
            ]
            for r in rows[:40]:
                if hint := period_hint(db, r["installation"], r["session"]):
                    r["coverage_note"] = hint
                if r["kind"] == "receiver_run":
                    lines = receiver_coverage(db, r["installation"], r["session"])
                    if lines:
                        r["gps_summary"] = lines[0]
                elif r["kind"] == "field_run":
                    source = field_source(db, r["installation"], r["session"])
                    if source:
                        r["field_source"] = source
            return {"rows": rows[:40], "more": len(rows) > 40}


def phase_lines(phase, traces=False):
    """Show whole-phase raw statistics separately from the bounded display trace."""
    for key, name in (
        ("planned_at", "Scheduled"),
        ("cue_at", "Cue"),
        ("actual_at", "Actual"),
        ("end_ms", "End (exclusive)"),
    ):
        if phase.get(key) is not None:
            yield f"  {name} {stamp(phase[key])}"
    if phase["receiver_moved"]:
        yield "  Receiver moved"
    if phase["references_incomplete"]:
        yield "  Reference coverage incomplete"
    series = phase["series"]
    for i, item in enumerate(series, 1):
        name, addr = item["label"], item["address"]
        title = addr if not name or name.upper() == addr.upper() else f"{name} · {addr}"
        head = f"  [{i}] {item['role']} {title}"
        if item["missing"]:
            yield head + " · missing · n=0"
            continue
        delta = "unknown" if item["delta"] is None else f"{item['delta']} dB"
        state = (
            " · stale" if item["stale"] else " · limited support" if not item["supported"] else ""
        )
        if item["shifted"]:
            state += " · reference changed"
        yield (
            f"{head} · n={item['n']} · raw median {item['median']} dBm · "
            f"{item['min']}…{item['max']} · Δ {delta} · {item['bins']} occupied 10s bins · "
            f"last lag {item['lag_ms']} ms · largest gap {item['max_gap_ms']} ms{state}"
        )
    if not traces or not series or phase["end_ms"] is None:
        return
    seconds = (phase["end_ms"] - phase["at"] + 999) // 1000
    yield "  One-second means in dBm · elapsed from phase start · [trace] mean (sample count)"
    if seconds > 180:
        yield "  Trace limited to the first 180 seconds. Statistics use all raw readings."
    columns = [{sec: (mean, n) for sec, mean, n in item["points"]} for item in series]
    for tick in range(min(seconds, 180)):
        values = []
        for i, col in enumerate(columns, 1):
            if tick in col:
                mean, n = col[tick]
                # Match the web trace at exact half-tenths, including negative values.
                rounded = Decimal(mean).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
                values.append(f"[{i}] {rounded} ({n})")
            else:
                values.append(f"[{i}] missing")
        yield f"  +{tick:03d}s  " + "  ".join(values)


def print_sync(reader):
    sync = reader.options()
    last = next(iter(sync["refresh"]), {})
    print(
        "Station sync",
        sync["sync"].get("outcome") or last.get("outcome", "unknown"),
        "· last success",
        stamp(sync["sync"].get("last_success_ms") or last.get("last_success")),
    )
    for src, t in sync.get("latest_measurements", {}).items():
        print("  Latest measurement ·", src, stamp(t))


def main():
    """Read the same local history index used by the web service."""
    import argparse

    parser = argparse.ArgumentParser(description="Private Pocket history, Eastern time")
    parser.add_argument("--folder", default="~/.local/share/meshdeck/pocket-history")
    for key in ("start", "end", "installation", "source", "session", "address"):
        parser.add_argument("--" + key)
    parser.add_argument("--clock", choices=tuple(CLOCKS), default="recording")
    parser.add_argument(
        "--surveys", action="store_true", help="List saved surveys by start time and GPS request"
    )
    parser.add_argument("--page", default="0")
    parser.add_argument(
        "--record", type=int, help="Open a station row number with its bounded signal history"
    )
    parser.add_argument(
        "--preview", action="store_true", help="Read an owner-published aggregate once"
    )
    parser.add_argument(
        "--native",
        action="store_true",
        help="List retained native reports with channel timing by file page",
    )
    parser.add_argument(
        "--phase-traces",
        action="store_true",
        help="Show up to 180 elapsed seconds per isolation phase",
    )
    parser.add_argument(
        "--signal-window",
        type=int,
        choices=pocket_trend.WINDOWS,
        help="Rolling median seconds for --record (default 10)",
    )
    parser.add_argument(
        "--equipment", choices=VIEWS, help="Station equipment review from owner-shared evidence"
    )
    parser.add_argument(
        "--fields", action="store_true", help="Show private original broadcast fields for --record"
    )
    parser.add_argument(
        "--stations", action="store_true", help="Show separate recorder receipts and freshness"
    )
    parser.add_argument("--collector", help="Read one managed receiver by name")
    parser.add_argument(
        "--walk",
        nargs=5,
        metavar=("A", "B", "FIRST", "AWAY", "BACK"),
        help="Three 60-second stops. Use receiver names and Eastern YYYY-MM-DDTHH:MM:SS marks",
    )
    parser.add_argument(
        "--b-minus-a-ms", type=int, default=0, help="Measured clock difference for --walk only"
    )
    args = parser.parse_args()
    if args.fields and args.record is None:
        parser.error("--fields requires --record")
    if args.signal_window is not None and args.record is None:
        parser.error("--signal-window requires --record")
    if args.phase_traces and (
        not args.session or args.native or args.preview or args.record is not None
    ):
        parser.error("--phase-traces requires a survey selected with --session")
    reader = PocketHistory(args.folder)
    if args.b_minus_a_ms and not args.walk:
        parser.error("--b-minus-a-ms requires --walk")
    if args.stations or args.walk:
        if args.stations and args.walk or args.collector:
            parser.error("Select a station list, a paired walk or one collector")
        try:
            walk = None
            if args.walk:
                a, b, first, away, back = args.walk
                walk = dict(
                    a=a,
                    b=b,
                    first=first,
                    away=away,
                    back=back,
                    source=args.source or pocket_stations.BLE,
                    b_minus_a_ms=args.b_minus_a_ms,
                )
            pocket_stations.report(reader, walk)
        except (ValueError, OSError, sqlite3.Error):
            parser.error(
                "Choose two receivers and three Eastern stops at least a minute apart"
            )
        return
    if args.collector:
        if args.native or args.equipment or args.preview:
            parser.error("Managed stations contain only their own receiver archives")
        try:
            reader = pocket_stations.select(reader, args.collector)
        except ValueError:
            parser.error("Choose an available receiver from --stations")
    if args.equipment:
        if (
            args.record is not None
            or args.native
            or args.preview
            or args.surveys
            or args.start
            or args.end
            or args.source
            or args.address
            or args.session
            or args.installation
            or args.clock != "recording"
            or args.page != "0"
        ):
            parser.error("--equipment accepts only --folder and one review category")
        report = reader.equipment(args.equipment)
        print("Known equipment ·", args.equipment, "· owner-shared history")
        for entry in report["rows"]:
            print(entry["title"])
            for line in entry["lines"]:
                print("  ", line)
            if entry.get("record"):
                print("  Original observation · --record", entry["record"])
        if not report["rows"]:
            print("No matching shared evidence. A missing report does not imply absence.")
        if report["incomplete"]:
            print(report["incomplete"], "incomplete records withheld")
        return
    if args.surveys:
        if (
            args.source
            or args.session
            or args.address
            or args.preview
            or args.native
            or args.record is not None
            or args.clock != "recording"
        ):
            parser.error("--surveys accepts --start, --end, --installation, --folder and --page")
        listing = reader.surveys(vars(args))
        print_sync(reader)
        print("Saved surveys by start time · GPS counts reflect station history")
        for entry in listing["rows"]:
            label = "Receiver survey" if entry["kind"] == "receiver_run" else "Field survey"
            if entry.get("field_source"):
                label += " · " + entry["field_source"]
            scope = (entry["installation"], entry["session"])
            selection = "Open in the web view"
            if all(
                isinstance(k, str) and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._/-]{0,179}", k)
                for k in scope
            ):
                selection = f"--installation {scope[0]} --session {scope[1]}"
            print(stamp(entry["started"]), entry.get("gps_summary", label), "·", selection)
            if entry.get("coverage_note"):
                print("  ", entry["coverage_note"])
        if listing["more"]:
            print("Next survey page · --surveys --page", max(0, int(args.page)) + 1)
        return
    if args.native:
        listing = reader.native({"page": args.page})
        for report in listing["rows"]:
            print(report["capture"], report["name"], report.get("dwell", {}).get("line", ""))
        if listing["more"]:
            print("Next file page · --native --page", max(0, int(args.page)) + 1)
        return
    if args.preview:
        snap = reader.handset_preview()
        if not snap:
            print("No recent owner-published handset preview")
        else:
            print(
                "Handset preview ·",
                snap["state"],
                "· checked",
                stamp(snap["checked_ms"]),
                "· latency",
                snap["latency_ms"],
                "ms · outside station history totals",
            )
            for g in snap["groups"]:
                print(
                    " ",
                    g["label"],
                    g["records"],
                    "in the last 60 s · age",
                    g["age_ms"],
                    "ms",
                    "stale" if g["stale"] else "",
                    "measurement" if g["measured"] else "context",
                )
        return
    if args.record is not None:
        row = reader.record(args.record, args.signal_window or 10)
        result = {
            "rows": [row],
            "counts": [],
            "markers": [],
            "isolation": [],
            "total": 1,
            "usb_packets": int(row["source"] == "USB receiving radio"),
        }
        print(
            "Station record",
            row["id"],
            "· measured",
            stamp(row["journal"]),
            "· recorded",
            stamp(row["recorded"]),
            "· receiver",
            row["receiver"] or "unspecified",
        )
        for line in row.get("history_notes", []):
            print(line)
        for line in row.get("environment", {}).get("lines", []):
            print(line)
        if args.fields:
            print("Other broadcast fields")
            for line in row.get("broadcast_fields", ["Unavailable for this record"]):
                print(" ", line)
        for line in row.get("signal_trend", {}).get("lines", []):
            print(line)
        samples = row.get("nearby_samples")
        if samples:
            level = str(samples["median"]) + " dBm" if samples["n"] else "unavailable"
            print(
                "Same survey, site and receiver · up to 5 minutes · raw median",
                level,
                "· n",
                samples["n"],
                "· capped at 256" if samples["truncated"] else "",
            )
            for item in samples["formats"]:
                print("  Earlier", stamp(item["measured"]), item["title"], "#" + str(item["id"]))
    else:
        result = reader.explore(vars(args))
    print_sync(reader)
    print(
        "Historical Pocket journal ·",
        result["total"],
        "rows ·",
        result["usb_packets"],
        "USB packet rows",
    )
    for c in result["counts"]:
        print(
            c["source"],
            c["category"],
            c["rows"],
            result["clock"],
            stamp(c["clock_first"]),
            "-",
            stamp(c["clock_last"]),
        )
        if (c["first"], c["last"]) != (c["clock_first"], c["clock_last"]):
            print("  Original journal", stamp(c["first"]), "-", stamp(c["last"]))
        if "minutes" in c:
            gap = c["max_gap_ms"]
            text = "unknown" if gap is None else f"{gap / 1000:.3f} s"
            print("  Journal minutes with measurements", c["minutes"], "· largest gap", text)
    for line in result.get("broadcast_lines", []):
        print(line)
    for line in result.get("dwell_lines", []):
        print(line)
    for line in result.get("ble_wifi_lines", []):
        print(line)
    for line in result.get("receiver_lines", []):
        print(line)
    for line in result.get("coverage_lines", []):
        print(line)
    receipt = result.get("capture")
    if receipt and "source" in receipt:
        print(
            "  Last callback",
            stamp(receipt["last_callback_ms"]),
            "· latest saved measurement",
            stamp(receipt["committed_measurement_ms"]),
            "· last commit",
            stamp(receipt["last_commit_ms"]),
        )
        for i, (start, end, ms) in enumerate(receipt["intervals"]):
            mode = ""
            if "interval_modes" in receipt:
                mode = " · requested mode " + receipt["interval_modes"][i].replace("_", " ")
            print("  Listener", stamp(start), "—", stamp(end), f"· {ms / 1000:.3f} s" + mode)
    for line in result["markers"]:
        print(line)
    for trial in result["isolation"]:
        print(trial["method"])
        for phase in trial["phases"]:
            print(phase["label"], phase["basis"], stamp(phase["at"]), phase["issue"])
            for line in phase_lines(phase, args.phase_traces):
                print(line)
    if args.phase_traces and not result["isolation"]:
        print("No isolation phases for this selection. Check the installation and session.")
    for row in result["rows"]:
        if "interpretation" in row:
            facts = row["interpretation"]
            print(
                "#" + str(row["id"]),
                stamp(facts["measured"]),
                row["source"],
                row["category"],
                row["address"],
                row["rssi"],
                "dBm" if row["rssi"] is not None else "",
                facts["title"],
                "·",
                facts["level"],
                "·",
                facts["v"],
                "·",
                facts["state"],
            )
            for why in facts["why"]:
                print("  ", why)
            print("  Confirm ·", facts["confirm"])
        if "dwell" in row:
            print("  ", row["dwell"]["line"])
        if "evidence" in row:
            print(stamp(row["event"]), row["source"], row["evidence"])


if __name__ == "__main__":
    main()
