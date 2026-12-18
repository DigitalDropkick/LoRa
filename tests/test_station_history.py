import json
import time

import pytest

from meshdeck.station_history import read
from meshdeck.station_questions import context
from meshdeck.storage import Store
from meshdeck.workspace import estimate, preferences


def test_station_profile(tmp_path):
    store = Store(tmp_path)
    ids = {"rook": "!00000001", "solar": "!00000002"}
    node = "!abcd1234"
    now = time.time()
    try:
        for i in range(102):
            store.record(
                "radio:" + ids["rook" if i % 2 else "solar"],
                dict(
                    event_id=str(i),
                    sender=node,
                    observed_at=now - 1000 - i,
                    packet_id=1 + i // 2,
                    kind="packet",
                    snr=i % 2,
                    hop_start=3,
                    hop_limit=3,
                    transport=1,
                ),
            )
        path = tmp_path / "history.sqlite3"
        report = read(path, ids, node=node, hours=0)
        assert report["shared"] == 1 and report["matched"] == 51
        assert report["more"] and len(report["events"]) == 100
        assert report["events"][0]["snr"] == 0
        report["latest"]["deviceMetrics"] = dict(at=now, value={"batteryLevel": 0, node: 42})
        assert context(report)["metrics"]["deviceMetrics"]["value"] == {"batteryLevel": 0}
        assert node not in json.dumps(context(report))
        rest = read(path, ids, node=node, hours=0, page=1, end=report["end"])
        assert len(rest["events"]) == 2 and not rest["more"]
        assert not read(path, ids, end=now - 1200)["count"]
    finally:
        store.close()


def test_station_settings(tmp_path):
    key = "profile:!deadbeef"
    value = dict(watch=True, tags="test", note="shared")
    assert preferences(tmp_path, (key, value))[key] == value
    with pytest.raises(ValueError):
        preferences(tmp_path, (key, dict(value, watch=1)))
    with pytest.raises(ValueError):
        preferences(tmp_path, ("survey:1234567890000", dict(started=1, points=[[1, 91, 0, 0]])))
    assert preferences(tmp_path) == {key: value}
    assert estimate([-85, 38, -84.99, 38.01], "native")["mb"] > 0
    with pytest.raises(ValueError):
        estimate([-85, 38, -86, 39], "overview")
