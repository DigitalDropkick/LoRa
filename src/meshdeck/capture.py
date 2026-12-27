"""Readable, read-only capture cards built from existing Pocket evidence."""
from datetime import datetime, timezone
import re

from .pocket_dwell import evidence
from .pocket_history import PocketHistory


def plural(value, word):
    return f"{value} {word}" + ("" if value == 1 else "s")


class Capture:
    def __init__(self, folder):
        self.history = PocketHistory(folder)
        self.folder = self.history.folder

    def index(self, params):
        try:
            page = int(params.get("page", 0))
        except (TypeError, ValueError):
            raise ValueError("Invalid capture page") from None
        if page < 0:
            raise ValueError("Invalid capture page")
        if (params.get("source") or "pocket") != "pocket" or (
            params.get("kind") or "wifi"
        ) != "wifi":
            return {"cards": [], "more": False, "page": page, "bins": []}
        start_value = params.get("start")
        try:
            start_at = (
                int(datetime.fromisoformat(start_value).replace(
                    tzinfo=timezone.utc
                ).timestamp() * 1000)
                if start_value else None
            )
        except (TypeError, ValueError, OverflowError):
            raise ValueError("Invalid capture start date") from None
        cards = []
        with self.history.open() as db:
            groups = db.execute(
                "SELECT installation,capture FROM native_file GROUP BY installation,capture "
                "ORDER BY installation,capture LIMIT 501"
            ).fetchall()
            for group in groups[:500]:
                installation, capture = group
                files = db.execute(
                    "SELECT name,digest,bytes FROM native_file WHERE installation=? AND capture=?",
                    (installation, capture),
                ).fetchall()
                needle = str(params.get("q") or "").casefold()
                if needle and not any(
                    needle in value.casefold()
                    for value in (installation, capture, *(row["name"] for row in files))
                ):
                    continue
                dwell = [evidence(self.folder, row) for row in files]
                dwell = [row for row in dwell if row]
                states = {
                    "complete" if row.get("state") == "complete" else
                    "stopped" if row.get("state") == "cancelled" else
                    "failed" if row.get("state") in {"capture_failed", "low_storage"} else
                    "partial"
                    for row in dwell
                }
                state = states.pop() if len(states) == 1 else "partial" if states else "partial"
                counts = db.execute(
                    "SELECT count(*),count(DISTINCT r.address),min(r.journal),max(r.journal) "
                    "FROM reading r JOIN capture_reading cr ON cr.ident=r.id "
                    "WHERE r.installation=? AND cr.capture=? AND r.source='Native Wi-Fi'",
                    (installation, capture),
                ).fetchone()
                frames, devices, first, last = counts
                collected_at = last or first or max(
                    (row.get("started_ms") or 0 for row in dwell), default=0
                )
                if start_at is not None and collected_at < start_at:
                    continue
                channels = sum(row.get("mhz") is not None for row in dwell)
                summary = " · ".join(
                    (plural(frames, "frame"), plural(devices, "device"),
                     plural(channels, "channel"), state)
                )
                cards.append({
                    "source": "pocket",
                    "installation": installation,
                    "capture": capture,
                    "kind": "wifi",
                    "title": "Wi-Fi survey",
                    "state": state,
                    "collected_at": collected_at,
                    "frames": frames,
                    "devices": devices,
                    "channels": channels,
                    "summary": summary,
                })
        cards.sort(key=lambda card: card["collected_at"], reverse=True)
        start = page * 40
        return {
            "cards": cards[start:start + 40],
            "more": len(cards) > start + 40,
            "page": page,
            "bins": [],
        }

    def original(self, params):
        if params.get("source") != "pocket":
            raise KeyError("Unknown capture")
        installation = params.get("installation")
        capture = params.get("capture")
        digest = params.get("digest")
        with self.history.open() as db:
            row = db.execute(
                "SELECT 1 FROM native_file WHERE installation=? AND capture=? AND digest=?",
                (installation, capture, digest),
            ).fetchone()
        if row is None:
            raise KeyError("Unknown native report")
        return self.history.native({"digest": digest})

    def summary(self, params):
        if params.get("source") != "pocket":
            raise KeyError("Unknown capture")
        installation, capture = params.get("installation"), params.get("capture")
        with self.history.open() as db:
            files = db.execute(
                "SELECT name,digest,bytes FROM native_file WHERE installation=? AND capture=? "
                "ORDER BY name",
                (installation, capture),
            ).fetchall()
            if not files:
                raise KeyError("Unknown capture")
            dwell = [evidence(self.folder, row) for row in files]
            dwell = [row for row in dwell if row]
            frames, devices, first, last = db.execute(
                "SELECT count(*),count(DISTINCT r.address),min(r.journal),max(r.journal) "
                "FROM reading r JOIN capture_reading cr ON cr.ident=r.id "
                "WHERE r.installation=? AND cr.capture=? AND r.source='Native Wi-Fi'",
                (installation, capture),
            ).fetchone()
            frame_sources = []
            for row in db.execute(
                "SELECT DISTINCT f.artifact,f.session,f.name FROM environment_file f "
                "JOIN reading r ON r.installation=f.installation AND r.session=f.session "
                "JOIN capture_reading cr ON cr.ident=r.id AND cr.capture=? "
                "WHERE f.installation=? AND r.source='Native Wi-Fi' ORDER BY f.name",
                (capture, installation),
            ):
                match = re.fullmatch(
                    r"beacons/[0-9a-f]{32}/([0-9]{4})\.beacons\.pcap", row["name"]
                )
                if match:
                    frame_sources.append({
                        "artifact": row["artifact"],
                        "installation": installation,
                        "session": row["session"],
                        "survey": capture,
                        "member": row["name"],
                        "mhz": int(match[1]),
                    })
        artifacts = []
        for row in files:
            path = self.folder / "native" / row["digest"]
            attached = (
                not path.is_symlink() and path.is_file()
                and type(row["bytes"]) is int and path.stat().st_size == row["bytes"]
            )
            artifacts.append({
                "name": row["name"],
                "kind": "native metadata",
                "mime": "application/json" if row["name"].endswith(".json")
                else "text/csv" if row["name"].endswith(".csv") else "application/octet-stream",
                "digest": row["digest"],
                "bytes": row["bytes"],
                "availability": "attached" if attached else "expired",
            })
        states = {
            "complete" if row.get("state") == "complete" else
            "stopped" if row.get("state") == "cancelled" else
            "failed" if row.get("state") in {"capture_failed", "low_storage"} else
            "partial"
            for row in dwell
        }
        state = states.pop() if len(states) == 1 else "partial"
        channels = sum(row.get("mhz") is not None for row in dwell)
        return {
            "source": "pocket",
            "installation": installation,
            "capture": capture,
            "kind": "wifi",
            "title": "Wi-Fi survey",
            "state": state,
            "collected_at": last or first or 0,
            "frames": frames,
            "devices": devices,
            "channels": channels,
            "summary": " · ".join(
                (plural(frames, "frame"), plural(devices, "device"),
                 plural(channels, "channel"), state)
            ),
            "dwell": dwell,
            "frame_sources": frame_sources,
            "artifacts": artifacts,
            "provenance": "Pocket station-native metadata and capture membership",
        }
