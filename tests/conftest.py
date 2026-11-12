"""Global pytest fixtures redirecting HOME and XDG directories to tmp_path."""

from __future__ import annotations

import os
import pwd

import pytest


@pytest.fixture(autouse=True)
def _isolate_station_config(monkeypatch, tmp_path):
    real_home = pwd.getpwuid(os.getuid()).pw_dir
    monkeypatch.setenv("MESHDECK_REAL_USER_HOME", real_home)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / ".config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / ".local" / "share"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / ".local" / "state"))
