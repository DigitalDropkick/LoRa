"""Operator-only access to an isolated local application display."""

import asyncio
from pathlib import Path

from fastapi import HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, Response
from starlette.concurrency import run_in_threadpool


def register(app, access, devices, directory):
    root = Path(directory)
    display = Path("/run/meshdeck-desktop/display")
    busy = asyncio.Lock()

    def operator(request):
        device = getattr(request.state, "authorized_device", None)
        return device is not None and device in devices

    @app.get("/api/desktop")
    def available(request: Request):
        return Response(status_code=204 if operator(request) and display.is_socket() else 404)

    @app.get("/desktop/{name:path}")
    def asset(request: Request, name: str):
        if not operator(request):
            raise HTTPException(403)
        path = (root / name).resolve()
        if not (
            name.startswith(("core/", "vendor/"))
            and path.is_relative_to(root.resolve())
            and path.suffix == ".js"
            and path.is_file()
        ):
            raise HTTPException(404)
        return FileResponse(path, media_type="text/javascript")

    @app.websocket("/api/desktop/display")
    async def session(ws: WebSocket):
        if (
            ws.headers.getlist("origin") != ["https://" + access.policy.host]
            or not await run_in_threadpool(access.allowed, ws)
            or not operator(ws)
            or busy.locked()
        ):
            await ws.close(code=1008)
            return
        async with busy:
            try:
                reader, writer = await asyncio.wait_for(asyncio.open_unix_connection(display), 3)
            except OSError:
                await ws.close(code=1011)
                return

            async def send_display():
                while data := await reader.read(65536):
                    await ws.send_bytes(data)

            async def send_input():
                while True:
                    data = await ws.receive_bytes()
                    if len(data) > 65536:
                        return
                    writer.write(data)
                    await writer.drain()

            async def check_access():
                for _ in range(60):
                    await asyncio.sleep(30)
                    if not await run_in_threadpool(access.allowed, ws) or not operator(ws):
                        return

            tasks = []
            try:
                await ws.accept()
                tasks = [
                    asyncio.create_task(fn()) for fn in (send_display, send_input, check_access)
                ]
                done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    task.result()
            except (WebSocketDisconnect, OSError, KeyError):
                return
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                writer.close()
                if ws.application_state.name == "CONNECTED":
                    await ws.close()
