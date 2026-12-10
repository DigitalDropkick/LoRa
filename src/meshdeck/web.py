"""Optional read-only private dashboard. Install with the separate `web` extra."""

from __future__ import annotations

import argparse
import asyncio
import json
from contextlib import asynccontextmanager
from pathlib import Path
from threading import BoundedSemaphore
from typing import Literal

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from starlette.concurrency import run_in_threadpool

from meshdeck import home_signals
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


def create_app(data, access, maps_dir: Path | None = None, pocket_dir: Path | None = None):
    from meshdeck.pocket_history import PocketHistory
    history = PocketHistory(pocket_dir or Path.home()/".local/share/meshdeck/pocket-history")
    @asynccontextmanager
    async def lifespan(app):
        yield
        data.close()

    terrain_slot = BoundedSemaphore(1)

    def terrain_report(fn, *args, **kwargs):
        if not terrain_slot.acquire(blocking=False):
            raise HTTPException(429, "A terrain calculation is running. Try again when it finishes.")
        try:
            return fn(*args, **kwargs)
        finally:
            terrain_slot.release()

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    # Bound concurrent report work across browsers; keep workers available for files and access checks.
    report_slots = asyncio.Semaphore(2)
    app.include_router(map_routes(maps_dir or Path.home() / ".local/share/meshdeck/maps"))

    @app.middleware("http")
    async def boundary(request: Request, call_next):
        if not await run_in_threadpool(access.allowed, request):
            response = Response(
                "This private observatory requires an authorized Tailscale device.", status_code=403
            )
        elif request.method not in {"GET", "HEAD", "POST"} or (request.method == "POST" and request.url.path != "/api/action"):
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
                "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
            }
        )
        return response

    @app.get("/")
    def index():
        return FileResponse(ASSETS / "index.html")

    @app.get("/assets/{name}")
    def asset(name: Literal[
        "app.js", "pocket-history.js", "home-signals.js", "reports.js", "planner.js", "style.css",
        "intelligence.js", "coverage.js", "basemap.js", "icon.svg", "manifest.webmanifest", "sw.js",
    ]):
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

    @app.get("/api/pocket/{kind}")
    def pocket(
        kind: Literal[
            "options", "explore", "record", "route", "review", "surveys", "native",
            "home-signals", "home-trace", "home-roster", "home-recordings",
        ],
        request: Request,
    ):
        import sqlite3

        p = dict(request.query_params)
        try:
            if kind in {"home-signals", "home-trace", "home-roster", "home-recordings"}:
                with history.open() as db:
                    if kind == "home-trace":
                        return home_signals.trace(db, p)
                    if kind == "home-recordings":
                        return home_signals.recordings(db, p)
                    if kind == "home-roster":
                        return home_signals.roster(db)
                    return home_signals.report(db, p)
            if kind == "options":
                return history.options()
            if kind == "record":
                return history.record(p.get("id", ""))
            if kind == "route":
                return history.route(p.get("installation", ""), p.get("session", ""))
            if kind == "surveys":
                return history.surveys(p)
            if kind == "native":
                return history.native(p)
            if kind == "review":
                return history.review(p)
            return history.explore(p)
        except KeyError:
            raise HTTPException(404, "Original observation not found.") from None
        except (ValueError,OverflowError):
            raise HTTPException(400, "Invalid history filter or unreadable record.") from None
        except (OSError,sqlite3.Error):
            raise HTTPException(503, "Pocket history unavailable. Check the station sync.") from None

    @app.get("/api/node-dossier")
    def node_dossier_route(node: str = Query(..., max_length=32), limit: int = Query(100, ge=1, le=500)):
        try:
            return data.node_dossier(node, limit=limit)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/action")
    async def action_route(request: Request):
        try:
            body = await request.json()
            op = str(body.get("operation") or "")
            args = body.get("args") or {}
            if not isinstance(args, dict):
                raise ValueError("args must be an object")
            return await run_in_threadpool(data.daemon_action, op, args)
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
            return terrain_report(data.site_search, south, west, north, east, height=height, step=step)
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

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
    app = create_app(data, ServeAccess(policy), pocket_dir=config.get("pocket_history_directory"))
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
