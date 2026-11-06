import json

import pytest

from meshdeck.mqtt_credentials import broker_credentials


def test_private_host_credentials_are_loaded(tmp_path):
    path = tmp_path / "credentials.json"
    path.write_text(json.dumps({"username": "synthetic-user", "password": "synthetic-password"}))
    path.chmod(0o600)
    assert broker_credentials(path) == ("synthetic-user", "synthetic-password")
    path.chmod(0o644)
    with pytest.raises(ValueError, match="private"):
        broker_credentials(path)
    link = tmp_path / "link"
    link.symlink_to(path)
    with pytest.raises(OSError):
        broker_credentials(link)


def test_missing_or_invalid_credentials_fail_closed(tmp_path):
    path = tmp_path / "credentials.json"
    with pytest.raises(OSError):
        broker_credentials(path)
    for content in ("{}", "[]", '{"password":"synthetic"}', "x" * 4097):
        path.write_text(content)
        path.chmod(0o600)
        with pytest.raises(ValueError):
            broker_credentials(path)


def test_proxy_reads_host_file_when_started(tmp_path, monkeypatch):
    from pathlib import Path
    from unittest.mock import Mock

    from meshdeck.demo import DemoRadio
    from meshdeck.model import ConnectionSpec

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    path = tmp_path / ".config/meshdeck/mqtt-proxy.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"username": "synthetic-user", "password": "synthetic-password"}))
    path.chmod(0o600)
    client = Mock()
    monkeypatch.setattr("paho.mqtt.client.Client", Mock(return_value=client))
    radio = DemoRadio(ConnectionSpec("demo"), lambda event: None)
    try:
        radio._start_mqtt_proxy()
        client.username_pw_set.assert_called_once_with("synthetic-user", "synthetic-password")
        client.connect_async.assert_called_once_with("127.0.0.1", 1883, 60)
        client.loop_start.assert_called_once()
    finally:
        radio.close()
