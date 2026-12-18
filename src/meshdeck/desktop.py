"""Operator-only access to an isolated local application display."""

import asyncio
import socket
from pathlib import Path

from fastapi import HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, Response
from starlette.concurrency import run_in_threadpool

from meshdeck.native import BROKER, DISPLAY, NAMES


def private_display(name):
    # Only the isolated application gets the radio descriptor, never the browser.
    marker = next(k for k, v in NAMES.items() if v == name)
    gui = socket.socket(socket.AF_UNIX)
    try:
        gui.settimeout(3)
        gui.connect(DISPLAY)
        with socket.socket(socket.AF_UNIX) as channel:
            channel.settimeout(3)
            channel.connect(BROKER)
            channel.sendall(marker)
            socket.send_fds(gui, [b"D"], [channel.fileno()])
        gui.setblocking(False)
        return gui
    except BaseException:
        gui.close()
        raise


def register(app, access, devices, directory):
    root = Path(directory)
    display = Path("/run/meshdeck-desktop/display")
    busy = asyncio.Lock()

    def operator(request):
        device = getattr(request.state, "authorized_device", None)
        return device is not None and device in devices

    @app.get("/api/desktop")
    def available(request: Request):
        if not operator(request) or not display.is_socket():
            return Response(status_code=404)
        return Response(
            status_code=204,
            headers={
                "X-Desktop-Busy": str(int(busy.locked())),
                "X-Desktop-Direct": str(
                    int(Path(DISPLAY).is_socket() and Path(BROKER).is_socket())
                ),
            },
        )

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
    @app.websocket("/api/desktop/direct/{radio}")
    async def session(ws: WebSocket):
        radio = ws.path_params.get("radio")
        if (
            ws.headers.getlist("origin") != ["https://" + access.policy.host]
            or not await run_in_threadpool(access.allowed, ws)
            or not operator(ws)
            or (radio is not None and radio not in NAMES.values())
            or busy.locked()
        ):
            await ws.close(code=1008)
            return
        async with busy:
            try:
                if radio:
                    gui = await run_in_threadpool(private_display, radio)
                    try:
                        reader, writer = await asyncio.open_unix_connection(sock=gui)
                    except BaseException:
                        gui.close()
                        raise
                else:
                    reader, writer = await asyncio.wait_for(
                        asyncio.open_unix_connection(display), 3
                    )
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
