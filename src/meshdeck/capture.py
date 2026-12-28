"""Readable, read-only capture cards built from existing Pocket evidence."""
import hashlib
import json
import os
import re
from datetime import UTC, datetime

from .field_evidence import FieldEvidenceInbox
from .pocket_dwell import evidence
from .pocket_history import PocketHistory


def plural(value, word):
    return f"{value} {word}" + ("" if value == 1 else "s")


class Capture:
    def __init__(self, folder, decrypt_jobs=None, nas_host=None):
        self.history = PocketHistory(folder)
        self.folder = self.history.folder
        self.x750 = FieldEvidenceInbox(self.folder / "field-evidence", read_only=True)
        self.decrypt_jobs = decrypt_jobs
        if nas_host is None:
            from . import x750_nas

            nas_host = x750_nas.default_host()
        self.nas_host = nas_host

    def index(self, params):
        try:
            page = int(params.get("page", 0))
        except (TypeError, ValueError):
            raise ValueError("Invalid capture page") from None
        if page < 0:
            raise ValueError("Invalid capture page")
        source_filter = params.get("source") or ""
        kind_filter = params.get("kind") or ""
        pocket_allowed = source_filter in {"", "pocket"} and kind_filter in {"", "wifi"}
        x750_allowed = source_filter in {"", "x750"} and kind_filter in {"", "pcap", "other"}
        if not (pocket_allowed or x750_allowed):
            return {"cards": [], "more": False, "page": page, "bins": []}
        start_value = params.get("start")
        try:
            start_at = (
                int(datetime.fromisoformat(start_value).replace(
                    tzinfo=UTC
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
            ).fetchall() if pocket_allowed else []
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
                    "FROM capture_reading cr CROSS JOIN reading r ON r.id=cr.ident "
                    "WHERE cr.capture=? AND r.installation=? AND r.source='Native Wi-Fi'",
                    (capture, installation),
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
                    "description": (
                        "Pocket Wi-Fi survey capture with native dwell metadata and frame readings."
                    ),
                    "state": state,
                    "collected_at": collected_at,
                    "frames": frames,
                    "devices": devices,
                    "channels": channels,
                    "summary": summary,
                })
        if x750_allowed:
            needle = str(params.get("q") or "").casefold()
            for record in self.x750.list():
                action = record["source"]["action_id"]
                kind = (
                    "pcap" if action.startswith(("wireless.", "capture.")) else "other"
                )
                if kind_filter and kind != kind_filter:
                    continue
                job = record["job"]
                if needle and not any(
                    needle in value.casefold()
                    for value in (
                        action, job["id"],
                        *(item["name"] for item in record["artifacts"]),
                    )
                ):
                    continue
                collected_at = record["time"]["ended_at"] * 1000
                if start_at is not None and collected_at < start_at:
                    continue
                state = "partial" if job["partial"] else job["state"]
                segment_name = record.get("segment", {}).get("name")
                decryption = None
                decrypt_job = None
                if self.decrypt_jobs is not None:
                    identity = {
                        "source": "x750",
                        "installation": record["source"]["id"],
                        "capture": job["id"],
                    }
                    decrypt_job = hashlib.sha256(
                        json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()
                    ).hexdigest()
                    result_path = self.decrypt_jobs / decrypt_job / "result.json"
                    if result_path.is_file():
                        try:
                            decryption = json.loads(result_path.read_text()).get("state")
                        except (OSError, ValueError):
                            decryption = None
                cards.append({
                    "source": "x750",
                    "installation": record["source"]["id"],
                    "capture": job["id"],
                    "segment": segment_name,
                    "kind": kind,
                    "title": action + (" · " + segment_name if segment_name else ""),
                    "description": (
                        "X750 continuous-capture segment exported by the field console."
                        if segment_name else
                        "X750 capture job containing all exported segments and artifacts."
                    ),
                    "state": state,
                    "collected_at": collected_at,
                    "decryption": decryption,
                    "decrypted": decryption == "done",
                    "decrypt_job": decrypt_job,
                    "summary": f"{action} · {state} · {len(record['artifacts'])} artifacts",
                })
        nas_error = ""
        if self.nas_host and x750_allowed:
            from . import nas_cards

            nas_list, nas_error = nas_cards.listing(self.nas_host)
            cards.extend(nas_list)
        cards.sort(key=lambda card: (not card.get("decrypted"), -card["collected_at"]))
        start = page * 40
        return {
            "cards": cards[start:start + 40],
            "more": len(cards) > start + 40,
            "page": page,
            "bins": [],
            "nas_error": nas_error,
        }

    def _x750_record(self, params):
        installation = params.get("installation")
        capture = params.get("capture")
        segment = params.get("segment")
        matches = []
        for record in self.x750.list():
            if (
                record["source"]["id"] != installation
                or record["job"]["id"] != capture
            ):
                continue
            recorded = (record.get("segment") or {}).get("name")
            if segment is not None and recorded != segment:
                # Single-segment receipts carry no segment block; accept the
                # artifact name the caller was given instead.
                if recorded is not None or not any(
                    item.get("name") == segment
                    for item in record.get("artifacts", [])
                ):
                    continue
            matches.append(record)
        if len(matches) != 1:
            raise KeyError("Unknown or ambiguous X750 capture")
        return matches[0]

    def _x750_artifact(self, params):
        record = self._x750_record(params)
        digest = params.get("digest")
        matches = [
            item for item in record["artifacts"] if item["sha256"] == digest
        ]
        if len(matches) != 1:
            raise KeyError("Unknown X750 artifact")
        return record, matches[0]

    def download(self, params):
        if params.get("source") != "x750":
            raise KeyError("Unknown capture")
        record, item = self._x750_artifact(params)
        if item["availability"] != "attached":
            raise KeyError("X750 artifact is not attached")
        path = self.x750.receipts / record["envelope_id"] / "artifacts" / item["name"]
        if not path.is_file():
            raise KeyError("X750 artifact is not attached")
        return path

    def original(self, params):
        if params.get("source") == "x750":
            record, item = self._x750_artifact(params)
            digest = params.get("digest")
            result = {
                "name": item["name"],
                "digest": digest,
                "mime": item["content_type"],
                "availability": item["availability"],
            }
            if item["availability"] != "attached":
                return result
            if item["content_type"].startswith("text/") or any(
                token in item["content_type"]
                for token in ("json", "csv", "xml", "javascript")
            ):
                data = self.x750.artifact(record["envelope_id"], item["name"])
                result["original"] = data.decode("utf-8")
            else:
                result["download"] = True
            return result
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
        if params.get("source") == "x750":
            record = self._x750_record(params)
            action = record["source"]["action_id"]
            job = record["job"]
            state = "partial" if job["partial"] else job["state"]
            kind = "pcap" if action.startswith(("wireless.", "capture.")) else "other"
            records = sorted(
                (
                    candidate for candidate in self.x750.list()
                    if candidate["source"]["id"] == record["source"]["id"]
                    and candidate["job"]["id"] == job["id"]
                ),
                key=lambda candidate: (
                    candidate["time"]["ended_at"],
                    candidate.get("segment", {}).get("name", ""),
                ),
            )
            frame_sources = [{
                "source": "x750",
                "installation": candidate["source"]["id"],
                "capture": job["id"],
                "digest": item["sha256"],
                "segment": item["name"],
                "mhz": candidate.get("segment", {}).get("frequency", 0),
            } for candidate in records for item in candidate["artifacts"] if (
                item["availability"] == "attached"
                and (item["content_type"] == "application/vnd.tcpdump.pcap"
                     or item["name"].endswith(".pcap"))
            )]
            artifacts = [{
                "name": item["name"],
                "kind": item["kind"],
                "mime": item["content_type"],
                "digest": item["sha256"],
                "bytes": item["size"],
                "availability": item["availability"],
                "segment": candidate.get("segment", {}).get("name"),
                "collected_at": candidate["time"]["ended_at"] * 1000,
            } for candidate in records for item in candidate["artifacts"]]
            return {
                "source": "x750",
                "installation": record["source"]["id"],
                "capture": job["id"],
                "segment": record.get("segment"),
                "action": action,
                "kind": kind,
                "title": action,
                "description": (
                    "X750 continuous-capture segment exported by the field console."
                    if record.get("segment") else
                    "X750 capture job containing all exported segments and artifacts."
                ),
                "state": state,
                "collected_at": record["time"]["ended_at"] * 1000,
                "time": record["time"],
                "summary": f"{action} · {state} · {len(artifacts)} artifacts",
                "dwell": [],
                "frame_sources": frame_sources,
                "artifacts": artifacts,
                "provenance": "Verified X750 field-evidence/v1 receipt",
            }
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
            "description": (
                "Pocket Wi-Fi survey capture with native dwell metadata and frame readings."
            ),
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
