"""Global pytest fixtures redirecting all ~/.config/meshdeck and ~/.local paths to tmp_path."""

from __future__ import annotations

import os
import pwd

import pytest


@pytest.fixture(autouse=True)
def _isolate_station_config(monkeypatch, tmp_path):
    real_home = pwd.getpwuid(os.getuid()).pw_dir
    monkeypatch.setenv("MESHDECK_REAL_USER_HOME", real_home)
    iso_home = tmp_path / "isolated-home"
    iso_cfg = iso_home / ".config" / "meshdeck"
    iso_data = iso_home / ".local" / "share" / "meshdeck"
    iso_state = iso_home / ".local" / "state" / "meshdeck"
    iso_cfg.mkdir(parents=True, exist_ok=True)
    iso_data.mkdir(parents=True, exist_ok=True)
    iso_state.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HOME", str(iso_home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(iso_home / ".config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(iso_home / ".local" / "share"))
    monkeypatch.setenv("XDG_STATE_HOME", str(iso_home / ".local" / "state"))
    monkeypatch.setenv("MESHDECK_STATION_CONFIG", str(iso_cfg / "station.toml"))
    monkeypatch.setenv("MESHDECK_CONFIG_DIR", str(iso_cfg))
    monkeypatch.setenv("MESHDECK_STATE_DIR", str(iso_state / "shell-bridge"))
    monkeypatch.setenv("MESHDECK_SCRIPTS_DIR", str(iso_data / "scripts"))
    monkeypatch.setenv("MESHDECK_MQTT_CONFIG", str(iso_cfg / "mqtt-proxy.json"))
