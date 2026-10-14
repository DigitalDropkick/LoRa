"""Create a synthetic terminal screenshot; never connect to physical hardware."""

import argparse
import asyncio
import tempfile
from pathlib import Path

from textual.widgets import Input

from meshdeck.model import ConnectionSpec
from meshdeck.storage import Store
from meshdeck.ui import MeshDeckApp


async def capture(path):
    with tempfile.TemporaryDirectory(prefix="meshdeck-preview-") as temp:
        store = Store(Path(temp))
        app = MeshDeckApp(store, ConnectionSpec("demo"))
        try:
            async with app.run_test(size=(120, 36)) as pilot:
                for _ in range(120):
                    if app.snap and not app.busy:
                        break
                    await asyncio.sleep(0.05)
                if not app.snap:
                    raise RuntimeError("Demo did not start")
                field = app.query_one("#message", Input)
                field.value = "Frankenstein terminal check. How is the trail node doing?"
                field.focus()
                await pilot.press("enter")
                await pilot.pause(0.5)
                path.parent.mkdir(parents=True, exist_ok=True)
                app.save_screenshot(path.name, path=str(path.parent))
        finally:
            store.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=Path(".local/demo.svg"))
    args = parser.parse_args()
    asyncio.run(capture(args.output))
    print(args.output)
