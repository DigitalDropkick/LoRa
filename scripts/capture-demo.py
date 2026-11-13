"""Render synthetic terminal screenshots in demo mode across all screens and 4 device sizes; never connect to hardware."""  # noqa: E501

from __future__ import annotations

import argparse
import asyncio
import tempfile
from pathlib import Path

from textual.widgets import Input, TabbedContent

from meshdeck.demo import seed_demo_store
from meshdeck.model import ConnectionSpec
from meshdeck.storage import Store
from meshdeck.ui import MeshDeckApp

DEVICE_SIZES: dict[str, tuple[int, int]] = {
    "iphone": (50, 40),
    "ipad_portrait": (100, 68),
    "ipad_landscape": (136, 50),
    "desktop": (160, 45),
}

SCREENS: tuple[tuple[str, str], ...] = (
    ("home", "home-tab"),
    ("messages", "messages-tab"),
    ("nodes", "nodes-tab"),
    ("channels", "channels-tab"),
    ("map", "map-tab"),
    ("settings", "settings-tab"),
    ("device", "device-tab"),
    ("shell", "shell-tab"),
    ("diagnostics", "diagnostics-tab"),
    ("activity", "activity-tab"),
)


def _svg_to_png_if_available(svg_path: Path, png_path: Path) -> bool:
    try:
        import cairosvg

        cairosvg.svg2png(url=str(svg_path), write_to=str(png_path))
        return True
    except Exception:
        return False


async def capture(path: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="meshdeck-preview-") as temp:
        store = Store(Path(temp))
        seed_demo_store(store)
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
                if path.suffix.lower() == ".svg":
                    _svg_to_png_if_available(path, path.with_suffix(".png"))
        finally:
            store.close()


async def capture_matrix(
    out_dir: Path,
    *,
    sizes: dict[str, tuple[int, int]] | None = None,
    screens: tuple[tuple[str, str], ...] = SCREENS,
    convert_png: bool = True,
) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    used_sizes = sizes or DEVICE_SIZES
    written: list[Path] = []
    for size_name, (cols, rows) in used_sizes.items():
        with tempfile.TemporaryDirectory(prefix=f"meshdeck-snap-{size_name}-") as temp:
            store = Store(Path(temp))
            seed_demo_store(store, now=1794440000.0)
            app = MeshDeckApp(store, ConnectionSpec("demo"))
            try:
                async with app.run_test(size=(cols, rows)) as pilot:
                    for _ in range(120):
                        if app.snap and not app.busy:
                            break
                        await asyncio.sleep(0.05)
                    if not app.snap:
                        raise RuntimeError("Demo did not start")
                    app.render_messages()
                    await pilot.pause(0.2)
                    tabs = app.query_one("#tabs", TabbedContent)
                    for screen_name, tab_id in screens:
                        tabs.active = tab_id
                        await pilot.pause(0.25)
                        svg_name = f"{screen_name}-{size_name}.svg"
                        svg_path = out_dir / svg_name
                        app.save_screenshot(svg_name, path=str(out_dir))
                        written.append(svg_path)
                        if convert_png:
                            png_path = out_dir / f"{screen_name}-{size_name}.png"
                            if _svg_to_png_if_available(svg_path, png_path):
                                written.append(png_path)
            finally:
                store.close()
    return written


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path(".local/demo.svg"))
    parser.add_argument(
        "--all-dir",
        type=Path,
        default=None,
        help="Render all screens across all 4 device sizes into DIR",
    )
    parser.add_argument("--no-png", action="store_true", help="Skip PNG conversion")
    args = parser.parse_args()
    if args.all_dir:
        paths = asyncio.run(capture_matrix(args.all_dir, convert_png=not args.no_png))
        for p in paths:
            print(p)
    else:
        asyncio.run(capture(args.output))
        print(args.output)
