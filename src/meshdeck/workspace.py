"""Explicit owner workspace, separate from the collector database."""

import json
import math
import os
import re
import shutil
import sqlite3
import tempfile
import threading
from contextlib import closing
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query

from meshdeck import station_history, station_questions
from meshdeck.model import MeshError
from meshdeck.station_config import load_station_config, local_station_id


def station_names():
    cfg = load_station_config()
    ids = {"rook": local_station_id(cfg), "solar": cfg.get("radio_chat", {}).get("solar")}
    for name, nid in cfg.get("receivers", {}).items():
        if re.fullmatch("[a-z][a-z0-9_-]{0,31}", name) and name not in ids:
            ids[name] = nid
    return {k: v for k, v in ids.items() if station_history.NODE.fullmatch(str(v))}


def pref_path():
    return Path.home() / ".local/share/meshdeck/workspace"


def preferences(folder, change=None):
    path = folder / "views.sqlite3"
    if not path.exists() and change is None:
        return {}
    with closing(sqlite3.connect(path, timeout=2)) as db, db:
        if change is not None:
            db.execute("CREATE TABLE IF NOT EXISTS views(name TEXT PRIMARY KEY,value TEXT)")
            key, value = change
            if not re.fullmatch(
                r"(?:profile:![0-9a-f]{8}|hardware:[0-9]{10,15}|"
                r"assignment:[0-9]{10,15}|map:[\w -]{1,40}|layout|alerts|survey:[0-9]{10,15})",
                key,
            ):
                raise ValueError
            if not isinstance(value, dict):
                raise ValueError
            if key.startswith("profile:"):
                if type(value["watch"]) is not bool:
                    raise ValueError
                for field, limit in (("note", 1200), ("tags", 100)):
                    if not isinstance(value[field], str) or len(value[field]) > limit:
                        raise ValueError
            elif key.startswith("assignment:"):
                if set(value) != {"lat", "lon", "label", "state", "at"}:
                    raise ValueError
                if value["state"] not in ("Planned", "In progress", "Done"):
                    raise ValueError
                bounded(value["lat"], -90, 90)
                bounded(value["lon"], -180, 180)
                bounded(value["at"], 1, 1e11)
                if not isinstance(value["label"], str) or not 1 <= len(value["label"]) <= 100:
                    raise ValueError
            elif key.startswith("hardware:"):
                if (
                    set(value) != {"note", "at"}
                    or not isinstance(value["note"], str)
                    or not 1 <= len(value["note"].strip()) <= 180
                ):
                    raise ValueError
                bounded(value["at"], 1, 1e11)
            elif key.startswith("survey:"):
                if not isinstance(value["points"], list) or not 1 <= len(value["points"]) <= 1000:
                    raise ValueError
                bounded(value["started"], 1, 1e15)
                if "node" in value and not station_history.NODE.fullmatch(value["node"]):
                    raise ValueError
                for stamp, lat, lon, error in value["points"]:
                    bounded(stamp, 1, 1e15)
                    bounded(lat, -90, 90)
                    bounded(lon, -180, 180)
                    bounded(error, 0, 1e7)
            elif key.startswith("map:"):
                bounded(value["lat"], -90, 90)
                bounded(value["lng"], -180, 180)
                bounded(value["z"], 0, 25)
            elif key == "layout" and (
                not isinstance(value["order"], list)
                or not all(isinstance(i, str) for i in value["order"])
            ):
                raise ValueError
            elif key == "alerts":
                bounded(value["hours"], 1, 8760)
            db.execute(
                "INSERT OR REPLACE INTO views VALUES(?,?)",
                (key, json.dumps(value, allow_nan=False)),
            )
        return {name: json.loads(v) for name, v in db.execute("SELECT name,value FROM views")}


def bounded(value, lo, hi):
    if type(value) not in (int, float) or not math.isfinite(value) or not lo <= value <= hi:
        raise ValueError
    return value


def estimate(bounds, detail):
    if not isinstance(bounds, list) or len(bounds) != 4 or detail not in ("native", "overview"):
        raise ValueError
    west, south, east, north = bounds
    for v in (west, east):
        bounded(v, -89.72, -81.95)
    for v in (south, north):
        bounded(v, 36.48, 39.16)
    if east <= west or north <= south:
        raise ValueError
    area = round(
        (east - west) * (north - south) * 111**2 * math.cos(math.radians((north + south) / 2)), 3
    )
    size = math.ceil(area * (100 if detail == "native" else 6.25))
    return {
        "area": area,
        "mb": size,
        "work_mb": math.ceil(area * (430 if detail == "native" else 22)) + 5000,
    }


class Desk:
    def __init__(self, history, folder=None, google=None):
        self.path = history.path
        self.folder = folder
        self.google = google
        self.slot = threading.BoundedSemaphore(1)
        self.agent_slot = threading.BoundedSemaphore(1)
        self.router = APIRouter()
        self.router.add_api_route("/api/station", self.report, methods=["GET"])
        self.router.add_api_route("/api/station/storage", self.storage, methods=["GET"])

        self.router.add_api_route("/api/station/lab", self.lab, methods=["GET"])

    def lab(self, a: int, b: int, hours: int, precise: bool = False):
        from meshdeck.lab import compare

        if not self.slot.acquire(timeout=5):
            raise HTTPException(429, "Station busy. Retry shortly.")
        try:
            return compare(self.path, station_names(), a, b, hours, precise)
        except ValueError:
            raise HTTPException(
                400, "Choose increasing historical dates and 1–720 hours."
            ) from None
        except (sqlite3.Error, OSError):
            raise HTTPException(503, "History unavailable") from None
        finally:
            self.slot.release()

    def report(
        self,
        node: str | None = None,
        hours: int = Query(24, ge=0, le=87600),
        end: int | None = Query(None, ge=1),
        page: int = Query(0, ge=0, le=1000000),
        kind: str | None = Query(None, max_length=48),
        precise: bool = False,
    ):
        try:
            with self.slot:
                return station_history.read(
                    self.path,
                    station_names(),
                    node=node,
                    hours=hours,
                    end=end,
                    page=page,
                    kind=kind or None,
                    precise=precise,
                )
        except MeshError:
            raise HTTPException(400, "Invalid node") from None
        except (OSError, sqlite3.Error, ValueError):
            raise HTTPException(503, "Station records unavailable") from None

    def storage(self):
        disk = shutil.disk_usage(self.path.parent)
        out = dict(
            free=disk.free,
            total=disk.total,
            database=self.path.stat().st_size,
            google_requests=self.google.used if self.google else None,
            google_limit=self.google.limit if self.google else None,
        )
        if self.folder:
            for key in ["backup", "imagery", "sdr"]:
                p = self.folder / (key + ".json")
                if p.is_file() and not p.is_symlink() and p.stat().st_size < 65536:
                    try:
                        out[key] = json.loads(p.read_text())
                    except (ValueError, OSError):
                        out[key] = None
        return out

    def owner(self, body):
        if not isinstance(body, dict):
            raise HTTPException(400)
        try:
            action = body.get("action")
            if action == "ask":
                q = body["question"]
                if not isinstance(q, str) or not 1 <= len(q.strip()) <= 600:
                    raise ValueError
                uid = load_station_config().get("radio_chat", {}).get("agent_uid")
                if not self.agent_slot.acquire(False):
                    raise HTTPException(429, "Kestrel is busy")
                try:
                    if "lab" in body:
                        params = body["lab"]
                        report = {
                            "analytics": self.lab(params["a"], params["b"], params["hours"])[
                                "analytics"
                            ]
                        }
                    else:
                        report = self.report(
                            body.get("node"),
                            int(bounded(body.get("hours", 24), 0, 87600)),
                            None,
                            0,
                            None,
                            False,
                        )
                    try:
                        return {"answer": station_questions.ask(uid, q, report)}
                    except (OSError, ValueError, KeyError, TypeError):
                        raise HTTPException(
                            503,
                            "Kestrel worker unavailable. Your station report is still available.",
                        ) from None
                finally:
                    self.agent_slot.release()
            if action == "estimate":
                return estimate(body["bounds"], body["detail"])
            if not self.folder:
                raise HTTPException(503, "Shared workspace disabled")
            if action == "settings":
                return preferences(self.folder)
            if action == "save":
                return preferences(self.folder, (body["key"], body["value"]))
            if action == "imagery":
                area = estimate(body["bounds"], body["detail"])
                if area["area"] > 400 or body["storage"] not in ("ssd", "nas"):
                    raise ValueError
                if body.get("confirm") is not True:
                    raise ValueError
                job = dict(
                    bounds=body["bounds"], detail=body["detail"], storage=body["storage"], **area
                )
                with tempfile.NamedTemporaryFile(dir=self.folder, mode="w") as f:
                    json.dump(job, f)
                    f.flush()
                    os.link(f.name, self.folder / "request.json")
                return {"queued": True}
        except FileExistsError:
            raise HTTPException(409, "One imagery request is already queued.") from None
        except (KeyError, ValueError, TypeError, MeshError):
            raise HTTPException(400, "Invalid workspace request.") from None
        except (sqlite3.Error, OSError):
            raise HTTPException(503, "Workspace unavailable.") from None
        raise HTTPException(400)
