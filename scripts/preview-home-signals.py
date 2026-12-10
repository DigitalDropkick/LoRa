#!/usr/bin/env python3
"""Disposable loopback Home signal dashboard using the synthetic regression fixture."""

import runpy
import tempfile
from pathlib import Path

import uvicorn

from meshdeck.web import create_app
from meshdeck.web_data import ObservatoryData

if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    preview = runpy.run_path(str(root / "scripts/observatory-preview.py"))
    fixture = runpy.run_path(str(root / "tests/test_home_signals.py"))
    with tempfile.TemporaryDirectory(prefix="meshdeck-home-signals-") as tmp:
        folder = Path(tmp)
        index = folder / "synthetic-pocket"
        index.mkdir()
        fixture["make_fixture"](index, split_walk=True)
        snapshot = preview["seed"](folder)
        service = ObservatoryData(
            folder / "history.sqlite3", folder / "unused.sock", snapshot_reader=lambda _: snapshot
        )
        uvicorn.run(
            create_app(service, preview["LocalPreview"](), pocket_dir=index),
            host="127.0.0.1",
            port=18876,
            proxy_headers=False,
            access_log=False,
        )
