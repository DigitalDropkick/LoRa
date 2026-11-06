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
