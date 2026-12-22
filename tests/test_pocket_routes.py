"""Run the browser's evidence rules against synthetic Pocket records, without a station."""

import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js is optional for pure JS checks")
def test_pocket_map_evidence():
    source = Path(__file__).parents[1] / "src/meshdeck/web_assets/coverage.js"
    subprocess.run(
        ["node", str(Path(__file__).with_suffix(".cjs")), str(source)],
        check=True,
        timeout=15,
    )
