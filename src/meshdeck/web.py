"""Private dashboard with optional owner controls. Install with the separate `web` extra."""

from __future__ import annotations

import argparse
import asyncio
import json
from contextlib import asynccontextmanager
from pathlib import Path
from threading import BoundedSemaphore
from typing import Annotated, Literal

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from starlette.concurrency import run_in_threadpool

from meshdeck import home_signals, pocket_stations
from meshdeck.maps import map_routes
from meshdeck.web_auth import AccessPolicy, ServeAccess
from meshdeck.web_data import (
    ObservatoryData,
    csv_export,
    etag,
    export_report,
    monitoring_csv,
    monitoring_export,
)

ASSETS = Path(__file__).with_name("web_assets")


def create_app(
    data,
    access,
    maps_dir: Path | None = None,
    pocket_dir: Path | None = None,
    *,
    controls=None,
    control_devices=(),
    nas_peer=None,
    google_key=None,
    workspace=None,
    capture_work=None,
):
    from meshdeck.pocket_history import PocketHistory

    history = PocketHistory(pocket_dir or Path.home() / ".local/share/meshdeck/pocket-history")

    @asynccontextmanager
    async def lifespan(app):
        yield
        data.close()

    terrain_slot = BoundedSemaphore(1)

    def terrain_report(fn, *args, **kwargs):
        if not terrain_slot.acquire(blocking=False):
            raise HTTPException(
                429, "A terrain calculation is running. Try again when it finishes."
            )
        try:
            return fn(*args, **kwargs)
        finally:
            terrain_slot.release()

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    # Bound concurrent report work across browsers; keep workers available for files and access checks.  # noqa: E501
    report_slots = asyncio.Semaphore(2)
    app.include_router(map_routes(maps_dir or Path.home() / ".local/share/meshdeck/maps"))

    from meshdeck.workspace import Desk

    desk = None
    if getattr(data, "history", None) is not None:
        desk = Desk(data.history, workspace)
        app.include_router(desk.router)

        @app.get("/api/station/plan")
        def plan(
            hours: int = Query(168, ge=1, le=720),
            precise: bool = False,
            removed: str = Query("", max_length=639),
            offline: bool = False,
            area: str = Query("", max_length=120),
            height: float = Query(12, ge=1, le=500),
            peer: float = Query(2, ge=1, le=500),
            freq: float = Query(915, ge=100, le=2500),
            power: float = Query(20, ge=-30, le=50),
            gain: float = Query(3, ge=-30, le=40),
            loss: float = Query(1, ge=0, le=60),
            sensitivity: float = Query(-130, ge=-160, le=-50),
        ):
            import sqlite3

            from meshdeck import relay_plan, terrain
            from meshdeck.model import MeshError
            from meshdeck.station_history import NODE
            from meshdeck.workspace import station_names

            exclude = removed.split(",") if removed else []
            if any(not NODE.fullmatch(n) for n in exclude):
                raise HTTPException(400, "Invalid node")
            if not desk.slot.acquire(timeout=5):
                raise HTTPException(429, "Station busy")
            try:
                d = relay_plan.read(
                    desk.path, station_names(), hours, exclude, offline, precise, history.folder
                )
            except (sqlite3.Error, OSError, ValueError):
                raise HTTPException(503, "Planning records unavailable") from None
            finally:
                desk.slot.release()
            if area:
                try:
                    south, west, north, east = map(float, area.split(","))
                    if not (-90 <= south <= north <= 90 and -180 <= west <= east <= 180):
                        raise ValueError
                    d["ranking"] = terrain_report(
                        relay_plan.rank,
                        d,
                        (south, west, north, east),
                        terrain.default_terrain_dir(Path(desk.path).parent),
                        height,
                        peer,
                        freq,
                        power,
                        gain,
                        loss,
                        sensitivity,
                    )
                except ValueError:
                    raise HTTPException(400, "Choose an area at most one degree across.") from None
                except (OSError, MeshError):
                    raise HTTPException(503, "Check the local terrain tiles.") from None
            return d

        @app.get("/api/station/field")
        def field_report(hours: int = Query(0, ge=0, le=87600), precise: bool = False):
            import sqlite3

            from meshdeck.field import read
            from meshdeck.workspace import station_names

            if not desk.slot.acquire(timeout=5):
                raise HTTPException(429, "Station is reading history. Retry shortly.")
            try:
                return read(desk.path, station_names(), history.folder, hours, precise)
            except (sqlite3.Error, OSError, ValueError):
                raise HTTPException(503, "Field history unavailable") from None
            finally:
                desk.slot.release()

    if google_key:
        from meshdeck.google_tiles import google_routes

        google = google_routes(google_key)
        app.include_router(google)
        if desk:
            desk.google = google.usage

    if nas_peer:
        from meshdeck.nas_maps import nas_routes

        app.include_router(nas_routes(nas_peer))

    @app.middleware("http")
    async def boundary(request: Request, call_next):
        if not await run_in_threadpool(access.allowed, request):
            response = Response(
                "This private observatory requires an authorized Tailscale device.", status_code=403
            )
        elif (
            request.url.path
            in {
                "/api/radio/status",
                "/api/radio/review",
                "/api/radio/apply",
                "/api/radio/workspace",
            }
            and controls
        ):
            device = getattr(request.state, "authorized_device", None)
            if device is None or device not in control_devices:
                response = Response(status_code=403)
            elif request.method == "GET" and request.url.path == "/api/radio/status":
                response = await call_next(request)
            elif (
                request.method == "POST"
                and request.url.path != "/api/radio/status"
                and request.headers.getlist("origin") == ["https://" + access.policy.host]
                and request.headers.getlist("x-meshdeck-control") == ["1"]
                and request.headers.getlist("content-type") == ["application/json"]
                and request.headers.get("sec-fetch-site", "same-origin") == "same-origin"
            ):
                response = await call_next(request)
            else:
                response = Response(status_code=403)
        elif request.method not in {"GET", "HEAD"}:
            response = Response(
                "Read-only interface", status_code=405, headers={"Allow": "GET, HEAD"}
            )
        elif request.method == "GET" and request.url.path.startswith("/api/"):
            async with report_slots:
                response = await call_next(request)
        else:
            response = await call_next(request)
        response.headers.update(
            {
                "Cache-Control": "private, no-store",
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer",
                "X-Frame-Options": "DENY",
                "Content-Security-Policy": "default-src 'self'; script-src 'self'; "
                "style-src 'self'; "
                "img-src 'self' data:; connect-src 'self'; "
                "object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
                "Permissions-Policy": "camera=(), microphone=(), geolocation=(self)",
            }
        )
        return response

    @app.get("/api/radio/access")
    def radio_access(request: Request):
        permitted = (
            controls and getattr(request.state, "authorized_device", None) in control_devices
        )
        return Response(status_code=204 if permitted else 200)

    if controls:
        import os

        from meshdeck.web_controls import Rejected

        if directory := os.environ.get("MESHDECK_DESKTOP_ASSETS"):
            from meshdeck.desktop import register

            register(app, access, control_devices, directory)

        @app.get("/api/radio/status")
        @app.post("/api/radio/review")
        @app.post("/api/radio/apply")
        @app.post("/api/radio/workspace")
        async def operate(request: Request):
            phase = request.url.path.rsplit("/", 1)[-1]
            try:
                body = {}
                if request.method == "POST":
                    raw = bytearray()
                    async for chunk in request.stream():
                        if len(raw) + len(chunk) > (131072 if phase == "workspace" else 4096):
                            return Response(status_code=413)
                        raw.extend(chunk)
                    body = json.loads(raw)
                if phase == "workspace":
                    if not desk:
                        raise HTTPException(503)
                    return await run_in_threadpool(desk.owner, body)
                return await run_in_threadpool(
                    controls.handle, request.state.authorized_device, phase, body
                )
            except (ValueError, RecursionError):
                return Response(status_code=400)
            except Rejected as exc:
                return JSONResponse({"error": str(exc)}, status_code=409)

    @app.get("/")
    def index():
        return FileResponse(ASSETS / "index.html")

    @app.get("/assets/{name}")
    def asset(
        name: Literal[
            "bridge.js",
            "bridge.css",
            "capture.js",
            "capture.css",
            "app.js",
            "controls.js",
            "station.js",
            "station.css",
            "controls.css",
            "pocket-history.js",
            "pocket-stations.js",
            "home-signals.js",
            "reports.js",
            "planner.js",
            "style.css",
            "intelligence.js",
            "coverage.js",
            "basemap.js",
            "icon.svg",
            "manifest.webmanifest",
            "sw.js",
        ],
    ):
        return FileResponse(ASSETS / name)

    @app.get("/assets/vendor/maps/{name:path}")
    def map_asset(name: str):
        # Bundled, reviewed files only; no map-provider proxies or runtime downloads.
        root = ASSETS / "vendor" / "maps"
        path = (root / name).resolve()
        if not path.is_relative_to(root.resolve()) or not path.is_file():
            raise HTTPException(404)
        return FileResponse(path)

    @app.get("/assets/vendor/leaflet/{name:path}")
    def leaflet(name: str):
        if name not in {
            "leaflet.js",
            "leaflet.css",
            "LICENSE",
            "images/layers.png",
            "images/layers-2x.png",
            "images/marker-icon.png",
            "images/marker-icon-2x.png",
            "images/marker-shadow.png",
        }:
            raise HTTPException(404)
        return FileResponse(ASSETS / "vendor" / "leaflet" / name)

    @app.get("/manifest.webmanifest")
    def pwa_manifest():
        return FileResponse(ASSETS / "manifest.webmanifest", media_type="application/manifest+json")

    @app.get("/sw.js")
    def pwa_sw():
        return FileResponse(ASSETS / "sw.js", media_type="application/javascript")

    from meshdeck import signal_export

    signal_export.add_routes(app, history)

    @app.get("/api/capture/{kind}")
    def capture_route(
        kind: Literal[
            "index", "summary", "original", "download", "frames", "frame",
            "decrypt", "decrypted", "mac", "macdecrypt",
        ],
        request: Request,
    ):
        import sqlite3

        from meshdeck.capture import Capture

        try:
            if kind in {"mac", "macdecrypt"}:
                from meshdeck.capture_mac import MacHistory

                service = MacHistory(
                    history.folder,
                    history.folder / "wordlists",
                    jobs_root=capture_work or history.folder / "capture-decrypt",
                    cache_root=capture_work or history.folder,
                )
                if kind == "mac":
                    if request.query_params.get("job"):
                        return service.status(request.query_params["job"])
                    return service.history(request.query_params.get("mac", ""))
                return service.decrypt_mac(request.query_params.get("mac", ""))
            if kind in {"decrypt", "decrypted"}:
                from meshdeck.capture_decrypt import CaptureDecrypt

                service = CaptureDecrypt(
                    history.folder,
                    history.folder / "wordlists",
                    jobs_root=capture_work or history.folder / "capture-decrypt",
                    cache_root=capture_work or history.folder,
                )
                if kind == "decrypted":
                    return FileResponse(
                        service.decrypted(request.query_params.get("job", "")),
                        media_type="application/vnd.tcpdump.pcap",
                        filename="decrypted.pcap",
                    )
                if request.query_params.get("job"):
                    return service.status(request.query_params["job"])
                return service.submit(dict(request.query_params))
            if kind in {"frames", "frame"}:
                if request.query_params.get("source") == "x750":
                    from meshdeck.capture_x750 import CaptureX750

                    reader = CaptureX750(history.folder)
                else:
                    from meshdeck.capture_frames import CaptureFrames

                    reader = CaptureFrames(history.folder)
                return (
                    reader.page(dict(request.query_params))
                    if kind == "frames"
                    else reader.frame(dict(request.query_params))
                )
            reader = Capture(
                history.folder,
                decrypt_jobs=(
                    capture_work / "jobs" if capture_work is not None else None
                ),
            )
            if kind == "index":
                return reader.index(dict(request.query_params))
            if kind == "download":
                path = reader.download(dict(request.query_params))
                return FileResponse(path, filename=path.name)
            return getattr(reader, kind)(dict(request.query_params))
        except KeyError:
            raise HTTPException(404, "Capture not found.") from None
        except (ValueError, OverflowError):
            raise HTTPException(400, "Invalid capture filter or identity.") from None
        except (OSError, sqlite3.Error):
            raise HTTPException(503, "Capture history unavailable.") from None

    @app.get("/api/pocket/{kind}")
    def pocket(
        kind: Literal[
            "options",
            "preview",
            "equipment",
            "explore",
            "record",
            "route",
            "review",
            "surveys",
            "native",
            "home-signals",
            "home-trace",
            "home-roster",
            "home-recordings",
            "stations",
            "walk",
        ],
        request: Request,
    ):
        import sqlite3

        p = dict(request.query_params)
        try:
            selected = history
            if kind in ("stations", "walk"):
                return JSONResponse(
                    pocket_stations.inventory(history)
                    if kind == "stations"
                    else pocket_stations.compare(history, p),
                    headers={"Cache-Control": "no-store"},
                )
            if "collector" in p:
                if kind not in {"options", "explore", "record", "surveys"}:
                    raise ValueError("Receiver archives are separate from Home and equipment")
                selected = pocket_stations.select(history, p.pop("collector"))
            if kind in {"home-signals", "home-trace", "home-roster", "home-recordings"}:
                with selected.open() as db:
                    if kind == "home-trace":
                        return home_signals.trace(db, p)
                    if kind == "home-recordings":
                        return home_signals.recordings(db, p)
                    if kind == "home-roster":
                        return home_signals.roster(db)
                    return home_signals.report(db, p)
            if kind == "equipment":
                if p.keys() - {"view"}:
                    raise ValueError("Invalid equipment filter")
                return JSONResponse(
                    selected.equipment(p.get("view", "cameras")),
                    headers={"Cache-Control": "no-store"},
                )
            if kind == "preview":
                if p:
                    raise ValueError("Handset preview takes no arguments")
                return JSONResponse(
                    selected.handset_preview(), headers={"Cache-Control": "no-store"}
                )
            if kind == "options":
                return selected.options()
            if kind == "record":
                return selected.record(p.get("id", ""), p.get("signal_window", 10))
            if kind == "route":
                return selected.route(p.get("installation", ""), p.get("session", ""))
            if kind == "surveys":
                return selected.surveys(p)
            if kind == "native":
                return selected.native(p)
            if kind == "review":
                return selected.review(p)
            return selected.explore(p)
        except KeyError:
            raise HTTPException(404, "Original observation not found.") from None
        except (ValueError, OverflowError):
            raise HTTPException(400, "Invalid history filter or unreadable record.") from None
        except (OSError, sqlite3.Error):
            raise HTTPException(
                503, "Pocket history unavailable. Check the station sync."
            ) from None

    @app.get("/api/node-dossier")
    def node_dossier_route(
        node: str = Query(..., max_length=32), limit: int = Query(100, ge=1, le=500)
    ):
        try:
            return data.node_dossier(node, limit=limit)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/intelligence")
    def intelligence(days: int = Query(7, ge=1, le=90)):
        if days not in {1, 7, 30, 90}:
            raise HTTPException(422, "Choose 1, 7, 30 or 90 days")
        return data.analysis(days)

    @app.get("/api/links")
    def links(
        days: int = Query(7, ge=1, le=90),
        destination: str | None = Query(None, max_length=32),
        include_gateway_reports: bool = False,
    ):
        return data.links(
            days,
            destination=destination,
            include_gateway_reports=include_gateway_reports,
        )

    @app.get("/api/gateways")
    def gateways_route(days: int = Query(7, ge=1, le=90)):
        return data.gateways(days=days)

    @app.get("/api/stations")
    def stations_route():
        return data.stations()

    @app.get("/api/sites")
    def sites_route(status: str | None = Query(None, max_length=32)):
        try:
            return data.sites(status=status)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/sites/what-if")
    def sites_what_if_route(names: str = Query(..., max_length=256)):
        name_list = [x.strip() for x in names.split(",") if x.strip()]
        try:
            return terrain_report(data.what_if, name_list)
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/gaps")
    def gaps_route(suggest: bool = False, precise: bool = False):
        if suggest:
            return terrain_report(data.gaps, suggest=True, precise=precise)
        return data.gaps(suggest=False, precise=precise)

    @app.get("/api/census")
    def census_route(days: int = Query(30, ge=1, le=90)):
        return data.census(days=days)

    @app.get("/api/reach")
    def reach():
        return data.reach()

    @app.get("/api/hours")
    def hours_route(days: int = Query(7, ge=1, le=90)):
        return data.hours(days=days)

    @app.get("/api/testers")
    def testers(days: int = Query(7, ge=1, le=90), precise: bool = False):
        return data.testers(days=days, precise=precise)

    @app.get("/api/next")
    def next_actions_route():
        return data.next()

    @app.get("/api/survey")
    def survey(
        node: str | None = Query(None, max_length=32),
        label: str | None = Query(None, max_length=80),
        precise: bool = False,
    ):
        return data.survey(node=node, label=label, precise=precise)

    @app.get("/api/site-search")
    def site_search_route(
        south: float = Query(..., ge=-90, le=90),
        west: float = Query(..., ge=-180, le=180),
        north: float = Query(..., ge=-90, le=90),
        east: float = Query(..., ge=-180, le=180),
        height: float = Query(10.0, ge=0, le=500),
        step: float = Query(500.0, ge=30, le=10000),
    ):
        try:
            return terrain_report(
                data.site_search, south, west, north, east, height=height, step=step
            )
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/bridge")
    def bridge(
        mode: Literal["route", "sites", "compass", "chain", "finish"],
        origin: str = Query(..., pattern=r"^![0-9a-f]{8}$"),
        point: Annotated[list[str] | None, Query(max_length=10)] = None,
        start_height: float = Query(2, ge=0.1, le=100),
        mast: float = Query(10, ge=0.1, le=100),
        end_height: float = Query(2, ge=0.1, le=100),
        limit: float = Query(10, ge=1, le=20),
    ):
        from meshdeck.bridge import plan

        try:
            return terrain_report(
                plan, data, mode, origin, point or [], start_height, mast, end_height, limit
            )
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.get("/api/site")
    def site(
        lat: float = Query(..., ge=-90.0, le=90.0),
        lon: float = Query(..., ge=-180.0, le=180.0),
        height_m: float = Query(2.0, ge=0.0, le=500.0),
        target: str | None = Query(None, pattern=r"^![0-9a-f]{8}$"),
    ):
        try:
            if target:
                return terrain_report(data.site, lat, lon, height_m, target=target)
            return terrain_report(data.site, lat, lon, height_m)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.get("/api/intelligence/export.{format}")
    def intelligence_export(
        format: Literal["json", "csv"],
        days: int = Query(7, ge=1, le=90),
        identities: bool = False,
        coordinates: Literal["omit", "coarse"] = "omit",
        session: str | None = Query(None, max_length=80),
    ):
        if days not in {1, 7, 30, 90}:
            raise HTTPException(422, "Choose 1, 7, 30 or 90 days")
        report = monitoring_export(
            data.analysis(days), identities=identities, coordinates=coordinates, session=session
        )
        return Response(
            json.dumps(report, indent=2, allow_nan=False)
            if format == "json"
            else monitoring_csv(report),
            media_type="application/json" if format == "json" else "text/csv",
            headers={
                "Content-Disposition": f'attachment; filename="meshdeck-power-report.{format}"'
            },
        )

    @app.get("/api/state")
    def state(request: Request, window_minutes: int = Query(60, ge=1, le=10080)):
        value = data.state(window_minutes)
        tag = etag(value)
        if request.headers.get("if-none-match") == tag:
            return Response(status_code=304, headers={"ETag": tag})
        return JSONResponse(value, headers={"ETag": tag})

    @app.get("/api/evidence/{ident}")
    def evidence(ident: str):
        if len(ident) > 64:
            raise HTTPException(404)
        result = data.evidence(ident)
        if not result:
            raise HTTPException(404)
        return result

    @app.get("/api/export.{format}")
    def export(
        format: Literal["json", "csv"],
        identities: bool = False,
        coordinates: Literal["omit", "coarse", "precise"] = "omit",
        session: str | None = Query(None, max_length=80),
    ):
        report = export_report(
            data.state(), identities=identities, coordinates=coordinates, session=session
        )
        content = (
            json.dumps(report, indent=2, allow_nan=False)
            if format == "json"
            else csv_export(report)
        )
        return Response(
            content,
            media_type="application/json" if format == "json" else "text/csv",
            headers={"Content-Disposition": f'attachment; filename="meshdeck-report.{format}"'},
        )

    return app


def main():
    parser = argparse.ArgumentParser(description="Private read-only MeshDeck web dashboard")
    parser.add_argument("--config", type=Path, required=True)
    args = parser.parse_args()
    config = json.loads(args.config.read_text())
    policy = AccessPolicy(
        config["serve_host"],
        tuple(config.get("allowed_logins", [])),
        tuple(config.get("allowed_devices", [])),
    )
    data = ObservatoryData(config["database"], config["socket"])
    devices = tuple(config.get("control_devices", []))
    controls = None
    if devices:
        from meshdeck.station_config import local_station_id
        from meshdeck.web_controls import RadioControls

        if not set(devices).issubset(policy.devices):
            raise ValueError("Controllers must be individually authorized viewers.")
        controls = RadioControls(config["socket"], local_station_id())
    app = create_app(
        data,
        ServeAccess(policy),
        pocket_dir=config.get("pocket_history_directory"),
        controls=controls,
        control_devices=devices,
        nas_peer=config.get("nas_peer"),
        workspace=Path.home() / ".local/share/meshdeck/workspace" if devices else None,
        capture_work=Path.home() / ".local/share/meshdeck/workspace/capture-decrypt",
        google_key=args.config.parent / "google-tiles.key",
    )
    import uvicorn

    # Deliberately no bind-address flag: Serve is the only remote entry point.
    uvicorn.run(
        app,
        host="127.0.0.1",
        port=int(config.get("port", 8765)),
        proxy_headers=False,
        access_log=False,
    )


if __name__ == "__main__":
    main()
