import subprocess
import sys

import pytest

from meshdeck import host_status, shell_runner, shell_scripts, starter_scripts
from meshdeck.shell_bridge import chunks, format_result


def test_installer_preserves_hello_and_existing_custom_word(tmp_path):
    library = tmp_path / "scripts"
    hello = shell_scripts.create("hello", directory=library)
    before = hello.read_bytes()
    first = starter_scripts.install(library)
    assert set(first["installed"]) == set(starter_scripts.SOURCES)
    assert hello.read_bytes() == before
    custom = library / "vitals.py"
    custom.write_text("print('custom')\n")
    second = starter_scripts.install(library)
    assert second["installed"] == [] and len(second["kept"]) == len(starter_scripts.SOURCES)
    assert custom.read_text() == "print('custom')\n"
    assert all(
        (library / (name + ".py")).stat().st_mode & 0o777 == 0o600 for name in first["installed"]
    )
    for item in shell_scripts.discover(library):
        shell_scripts._check(shell_scripts.load(item["name"], [], library))


@pytest.mark.parametrize("name", list(starter_scripts.SOURCES))
def test_starters_missing_snapshot_are_short_and_graceful(name):
    result = subprocess.run(
        [sys.executable, "-I", "-c", starter_scripts.SOURCES[name]],
        env={"PATH": "/usr/bin:/bin"},
        capture_output=True,
        check=False,
        timeout=2,
    )
    assert result.returncode == 0, result.stderr
    assert 0 < len(result.stdout) <= 144
    assert b"Traceback" not in result.stdout + result.stderr


def test_starters_receive_host_snapshot_and_fit_one_chunk():
    ready, reason = shell_runner.probe()
    if not ready:
        pytest.skip(reason)
    snapshot = host_status.sanitize(
        {
            "vitals": {
                "uptime_seconds": 90000,
                "load_1m": 0.5,
                "cpu_temp_c": 52,
                "ram_total_bytes": 16 * 2**30,
                "ram_used_bytes": 5 * 2**30,
                "swap_used_bytes": 0,
                "root_total_bytes": 500 * 2**30,
                "root_used_bytes": 50 * 2**30,
            },
            "power": {
                "status": "ON_BATTERY",
                "battery_percent": 55,
                "load_percent": 25,
                "runtime_seconds": 600,
            },
            "network": {
                "interface": "eth0",
                "gateway_ipv4": "192.0.2.1",
                "tailscale_state": "UP",
                "tailscale_ipv4": "100.64.0.1",
                "mqtt_1883": True,
                "wan": "UP",
            },
            "services": {
                "meshdeck": "active",
                "mosquitto": "active",
                "tailscaled": "active",
                "ssh": "active",
                "failed_count": 0,
            },
            "mesh": {
                "local_id": "!10000077",
                "connected": True,
                "node_count": 12,
                "heard_1h": 5,
                "pinned": {
                    "age_seconds": 24,
                    "snr": 5,
                    "rssi": -70,
                    "hops": 0,
                    "distance_km": 0.4,
                    "bearing": "NE",
                },
            },
        }
    )
    expected = {
        "vitals": "UP:1d",
        "pwr": "PWR:ON_BATTERY",
        "net": "GW:192.0.2.1",
        "mesh": "DDM1:-70dBm/5.0dB",
        "svcs": "meshdeck:UP",
        "reach": "REACH:",
        "frontier": "FRONTIER",
        "relays": "RELAYS",
        "next": "NEXT:",
        "path": "PATHS:",
    }
    for name, source in starter_scripts.SOURCES.items():
        result = shell_runner.run_script(
            {"name": name, "source": source, "language": "python", "args": []}, host_status=snapshot
        )
        assert result["exit_code"] == 0, result
        output = result["output"]
        assert expected[name] in output
        assert len(output.encode()) <= 144
        # Completed status and label overhead included, not merely stdout length.
        assert len(chunks(format_result(result), "localtst")) == 1
