"""Global pytest fixtures ensuring tests never depend on host-specific station.toml."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _isolate_station_config(monkeypatch, tmp_path):
    monkeypatch.setenv("MESHDECK_STATION_CONFIG", str(tmp_path / "isolated-station.toml"))
