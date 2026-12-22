from meshdeck.pocket_trend import WINDOWS, compute, marker, scope, stats


def test_station_trend_and_evidence_boundaries():
    src = "Bluetooth LE"
    t = 1700000000000
    data = {t + i * 1000: (-65 if i <= 10 else -52) for i in range(1, 21)}
    result = compute(src, data, [], t + 20000, 10)
    assert result["change"] == 13 and result["recent"]["occupied"] == 10
    assert result["points"][1][2] is None and result["points"][2][2] == -65
    assert not result["interrupted"]
    result = compute(src, data, [(t + 15500, "Classic", True)], t + 20000, 10)
    assert result["change"] is None and result["breaks"] == 1
    assert result["recent"]["occupied"] == 5
    result = compute(src, data, [], t + 45000, 10)
    assert result["interrupted"] and result["recent"]["n"] == 0
    assert scope(src, {}) != scope(src, {"ble_request": "balanced"})
    assert scope(src, {}) != scope(src, {"receiver_id": "second"})
    assert scope("Android Wi-Fi", {"mhz": 2427}) != scope("Android Wi-Fi", {"mhz": 5200})
    assert marker(src, dict(state="coverage", detail="BLE paused for Classic"))[1]
    assert marker(src, dict(receiver_context={"motion": "variation"}))[1]
    assert marker("Android Wi-Fi", dict(native_reserved=True))[1]
    assert stats([(t, -80), (t + 1, -81)])["occupied"] == 1
    assert stats([(t, -80), (t + 1, -81)])["median"] == -80.5


def test_supported_slow_and_missing_samples():
    start = 1700000000000
    for w in WINDOWS:
        step = w * 1000 // 4
        points = {start + i * step: (-40 if i < 5 else -52) for i in range(1, 9)}
        result = compute("Android Wi-Fi", points, [], start + w * 2000, w)
        assert result["change"] == -12 and result["recent"]["occupied"] == 4
        result = compute(
            "Android Wi-Fi", points, [(start + step * 5, "pause", True)], start + w * 2000, w
        )
        assert result["change"] is None
