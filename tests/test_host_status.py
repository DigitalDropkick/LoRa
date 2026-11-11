import json
import os
import sys
import time
from pathlib import Path

import pytest

from meshdeck import host_status


def test_whitelist_discards_secrets_nonfinite_values_and_arbitrary_strings():
    result = json.loads(
        host_status.encode(
            {
                "secret": "never-export",
                "environment": {"TOKEN": "never-export"},
                "timestamp": {"utc": "never-export", "epoch": float("nan")},
                "vitals": {"cpu_temp_c": 54, "ram_used_bytes": 123, "secret": "never-export"},
                "power": {"status": "never-export", "battery_percent": 101},
                "network": {
                    "gateway_ipv4": "1.2.3.4",
                    "interface": "eth0\nnever-export",
                    "tailscale_state": "never-export",
                    "wan": "UP",
                },
                "services": {
                    "meshdeck": "active",
                    "openclaw": "never-export",
                    "credentials": "never-export",
                },
                "mesh": {
                    "local_id": "!cba00f77",
                    "connected": True,
                    "public_key": "never-export",
                    "pinned": {
                        "node_id": "!12345678",
                        "snr": 3.5,
                        "rssi": -80,
                        "public_key": "never-export",
                        "bearing": "never-export",
                    },
                },
            }
        )
    )
    text = json.dumps(result)
    assert "never-export" not in text and "secret" not in text and "public_key" not in text
    assert result["timestamp"]["epoch"] is None
    assert result["network"]["gateway_ipv4"] == "1.2.3.4"
    assert result["network"]["interface"] is None
    assert result["vitals"]["cpu_temp_c"] == 54
    assert result["mesh"]["pinned"]["node_id"] == "!bd63d91c"
    assert len(text.encode()) < 8192


def test_mesh_counts_signal_and_haversine_bearing(monkeypatch):
    monkeypatch.setattr(time, "time", lambda: 10000)
    snap = {
        "local_id": "!cba00f77",
        "connected": True,
        "mqtt_proxy": "connected",
        "nodes": [
            {"id": "!cba00f77", "last_heard": 9990, "position": {"latitude": 0, "longitude": 0}},
            {
                "id": "!bd63d91c",
                "last_heard": 9900,
                "snr": 5,
                "rssi": -70,
                "hops": 0,
                "position": {"latitudeI": 0, "longitudeI": 10000000},
            },
            {"id": "!12345678", "last_heard": 7000},
            {"id": "!12345679", "last_heard": 1},
        ],
    }
    result = host_status.mesh_summary(snap)
    assert (result["node_count"], result["heard_15m"], result["heard_1h"]) == (4, 2, 3)
    assert result["pinned"]["age_seconds"] == 100
    assert result["pinned"]["hops"] == 0 and result["pinned"]["rssi"] == -70
    assert 111 < result["pinned"]["distance_km"] < 112
    assert result["pinned"]["bearing"] == "E"


def test_collect_caches_probes_but_refreshes_timestamp_and_mesh(monkeypatch):
    monkeypatch.setattr(host_status, "_CACHE", None)
    monkeypatch.setattr(host_status, "_CACHE_TIME", 0)
    calls = []
    monkeypatch.setattr(
        host_status, "_power", lambda deadline: calls.append("power") or {"status": "ONLINE"}
    )
    monkeypatch.setattr(
        host_status, "_network", lambda deadline: calls.append("network") or {"wan": "UP"}
    )
    monkeypatch.setattr(
        host_status,
        "_services",
        lambda deadline: calls.append("services") or {"meshdeck": "active"},
    )
    monkeypatch.setattr(host_status, "_vitals", lambda: {"uptime_seconds": 12})
    result = host_status.collect({"local_id": "!cba00f77", "connected": True})
    again = host_status.collect({"connected": False})
    assert calls == ["power", "services", "network"]
    assert result["timestamp"]["utc"].endswith("+00:00")
    assert result["timestamp"]["local"] and result["timestamp"]["epoch"] > 0
    assert result["mesh"]["connected"] and not again["mesh"]["connected"]
    assert len(host_status.encode(result)) < 8192


def test_probe_stalled_or_flooded_child_is_bounded():
    start = time.monotonic()
    assert (
        host_status._probe(
            [sys.executable, "-c", "import time;time.sleep(5)"], time.monotonic() + 1, timeout=0.1
        )
        == ""
    )
    assert time.monotonic() - start < 1
    assert (
        host_status._probe(
            [sys.executable, "-c", "print('x'*100000)"], time.monotonic() + 1, limit=64
        )
        == ""
    )


def test_vitals_allowlisted_proc_and_cpu_sensor_only(monkeypatch):
    values = {
        "/proc/uptime": "42.25 100\n",
        "/proc/meminfo": (
            "MemTotal: 1000 kB\nMemAvailable: 400 kB\nSwapTotal: 100 kB\nSwapFree: 60 kB\n"
        ),
        "/sys/class/hwmon/hwmon0/name": "coretemp\n",
        "/sys/class/hwmon/hwmon0/temp1_input": "52000\n",
        "/sys/class/hwmon/hwmon1/name": "nvme\n",
        "/sys/class/hwmon/hwmon1/temp1_input": "99000\n",
    }
    monkeypatch.setattr(host_status, "_read", lambda p, limit=16384: values.get(str(p), ""))
    monkeypatch.setattr(
        host_status,
        "_paths",
        lambda pattern, count=64: (
            []
            if "thermal" in pattern
            else [
                Path("/sys/class/hwmon/hwmon0/temp1_input"),
                Path("/sys/class/hwmon/hwmon1/temp1_input"),
            ]
        ),
    )
    monkeypatch.setattr(os, "getloadavg", lambda: (1, 2, 3))
    result = host_status._vitals()
    assert result["cpu_temp_c"] == 52 and result["uptime_seconds"] == 42.25
    assert result["ram_used_bytes"] == 600 * 1024
    assert result["swap_used_bytes"] == 40 * 1024


def test_power_parses_numeric_ups_fields_without_identifiers(monkeypatch):
    monkeypatch.setattr(host_status, "_paths", lambda *a: [])

    def probe(args, *a, **kw):
        if args[0].endswith("upower"):
            return ""
        if "-l" in args:
            return "ups\n"
        return (
            "ups.status: OB\nbattery.charge: 55\nbattery.runtime: 300\n"
            "ups.load: 25\nups.serial: SECRET\n"
        )

    monkeypatch.setattr(host_status, "_probe", probe)
    result = host_status._power(time.monotonic() + 1)
    assert result["status"] == "ON_BATTERY" and result["battery_percent"] == 55
    assert result["runtime_seconds"] == 300 and result["load_percent"] == 25
    assert "SECRET" not in json.dumps(result)


@pytest.fixture(autouse=True)
def fixture_station_toml(tmp_path, monkeypatch):
    st_toml = tmp_path / "station.toml"
    st_toml.write_text('[station]\nlocal_node_id = "!cba00f77"\npinned_node_id = "!bd63d91c"\n')
    st_toml.chmod(0o600)
    monkeypatch.setattr(
        "meshdeck.station_config.station_config_path", lambda config_dir=None: st_toml
    )
