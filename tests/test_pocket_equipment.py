"""Owner-only synthetic evidence. Never connect to any network or radio."""

import json
import sqlite3
import uuid

import pytest

from meshdeck.pocket_calibration import diagnostics
from meshdeck.pocket_equipment import active, inventory

A = "02:00:5E:00:53:01"
B = "02:00:5E:00:53:02"
T = 1700000000000


def memory():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute("CREATE TABLE context(installation,kind,ident,body)")
    return db


def save(db, x):
    name = "inventory-share/v1/" + x["id"]
    data = json.dumps({"name": name, "row": json.dumps(x)})
    db.execute("INSERT INTO context VALUES('i','receipt',?,?)", (name, data))


def profile(db, topic, **values):
    pid = str(uuid.uuid4())
    p = {
        "id": pid,
        "profile": pid,
        "asset_id": pid[:8],
        "sequence": 1,
        "event": "register",
        "started": T,
        "ended": T,
        "topic": topic,
        "share": True,
        **values,
    }
    save(db, p)
    db.execute(
        "INSERT INTO context VALUES('i','asset',?,?)",
        (pid, json.dumps(dict(id=pid[:8], name="Duplicate"))),
    )
    return p


def step(p, event, **kwargs):
    x = {k: p[k] for k in ("profile", "topic", "share", "asset_id")}
    n = p.get("next", 2)
    p["next"] = n + 1
    return dict(
        dict(
            id=str(uuid.uuid4()), event=event, sequence=n, started=T + n * 10, ended=T + n * 10, **x
        ),
        **kwargs,
    )


def approved(db, p, protocol, address, disputed="0"):
    row = dict(
        asset_id=p["asset_id"],
        protocol=protocol,
        addr=address,
        disputed=disputed,
        confidence="verified",
    )
    db.execute("INSERT INTO context VALUES('i','asset_identity',?,?)", (address, json.dumps(row)))


def test_authorized_camera_only_setup_not_association():
    db = memory()
    assert not inventory(db, "cameras")["rows"]
    p = profile(db, "camera", source="Manufacturer app", model="Cam")
    q = profile(db, "camera", source="Equipment label", model="Spare")
    approved(db, p, "network_client", A)
    approved(db, q, "network_client", B, "1")
    for item, addr in ((p, A), (q, B)):
        link = step(
            item,
            "link",
            protocol="network_client",
            address=addr,
            role="wifi",
            source=item["source"],
        )
        save(db, link)
        save(
            db,
            step(
                item,
                "snapshot",
                link=link["id"],
                address=addr,
                state="dhcp",
                measured=T,
                digest="a" * 64,
            ),
        )
        save(
            db,
            step(
                item,
                "snapshot",
                link=link["id"],
                address=addr,
                state="associated",
                measured=T + 15,
                digest="b" * 64,
                band="5 GHz",
                rssi_dbm=-60,
            ),
        )
    save(db, step(p, "setup_start"))
    save(db, step(p, "link", protocol="ble", address=B, role="setup_ble", source=p["source"]))
    save(db, step(p, "network_joined"))
    end = step(p, "setup_end")
    save(db, end)
    result = inventory(db, "cameras")
    assert len(result["rows"]) == 2 and result["incomplete"] == 0
    assert len({r["title"] for r in result["rows"]}) == 2
    assert [r["verified"] for r in result["rows"]] == [True, False]
    setup = inventory(db, "setup")["rows"]
    assert len(setup) == 1
    lines = " ".join(setup[0]["lines"])
    assert "Setup ended" in lines and "history only" in lines and "DHCP assignment only" in lines
    assert "-60 dBm measured by the AP" in lines
    save(db, step(p, "withdraw", target=end["id"]))
    assert "Setup ended" not in " ".join(inventory(db, "setup")["rows"][0]["lines"])
    assert len(inventory(db, "corrected")["rows"]) == 1
    db.close()


def test_partial_private_and_contradictory_history():
    db = memory()
    p = profile(db, "camera", source="Authorized NVR inventory", model="Already installed")
    assert "No setup marks" in " ".join(inventory(db, "cameras")["rows"][0]["lines"])
    x = step(p, "setup_start")
    with pytest.raises(ValueError):
        active([p, dict(x, share=False)])
    with pytest.raises(ValueError):
        active([p, dict(x, asset_id="unrelated")])
    with pytest.raises(ValueError):
        active([p, dict(x, event="withdraw", target="not-this-profile")])
    save(db, dict(x, sequence=3))
    assert not inventory(db, "cameras")["rows"]
    assert inventory(db, "cameras")["incomplete"] == 1
    with pytest.raises(ValueError):
        inventory(db, "all")
    db.close()


def test_measured_profile_held_out_scores_and_stale_receipts():
    db = memory()
    p = profile(
        db,
        "range",
        receiver="i",
        source="Bluetooth LE",
        address=A,
        mode="balanced",
        band="2.4 GHz",
        path="Line of sight",
        revision="range/1",
    )
    approved(db, p, "ble", A)
    stops = []
    for i, (level, distance) in enumerate(
        zip(
            [-40, -46, -52, -58, -58, -52, -46, -40, -50, -56, -57, -63],
            [1, 2, 4, 8, 8, 4, 2, 1, 3, 6, 3, 6],
            strict=True,
        )
    ):
        t = T + 1000 + 70000 * i
        begin = step(p, "begin", index=i, metres=distance, started=t, ended=t)
        s = step(
            p,
            "stop",
            index=i,
            metres=distance,
            started=t,
            ended=t + 60000,
            begin=begin["id"],
            duration_s=60,
            n=60,
            occupied=60,
            gap_ms=1000,
            median=level,
            q1=level,
            q3=level,
            clean=True,
        )
        stops.append(s)
        save(db, s)
        save(db, begin)
    row = inventory(db, "range")["rows"][0]
    result = row["diagnostics"]
    assert row["verified"] and result["accepted"]
    assert result["empirical"]["covered"] == 6
    assert result["log"]["covered"] == 6
    assert result["empirical"]["median_absolute_error_m"] == 0
    assert result["rotated"]["estimates"] == 1 and result["rotated"]["covered"] == 0
    assert result["rotated"]["median_absolute_error_m"] == 5
    assert "Range unavailable" in " ".join(row["lines"])
    save(db, step(p, "withdraw", target=s["id"], also=begin["id"]))
    assert inventory(db, "range")["rows"][0]["diagnostics"]["stops"] == 11
    assert not diagnostics(stops[:9])["accepted"]
    assert not diagnostics(stops, managed=True)["accepted"]
    stops[0].update(q1=-48)
    assert "Overlapping" in diagnostics(stops)["reason"]
    db.close()


def test_read_only_equipment_web_terminal_parity(tmp_path, monkeypatch, capsys):
    from types import SimpleNamespace

    from fastapi.testclient import TestClient

    from meshdeck import pocket_history
    from meshdeck.web import create_app

    db = memory()
    profile(db, "camera", source="Manufacturer app", model="Fixture 3")
    path = tmp_path / "history.sqlite3"
    db.execute("PRAGMA user_version=1")
    db.commit()
    with sqlite3.connect(path) as sink:
        db.backup(sink)
    sink.close()
    db.close()
    before = path.read_bytes()
    access = SimpleNamespace(allowed=lambda req: False)
    data = SimpleNamespace(close=lambda: None)
    app = create_app(data, access, pocket_dir=tmp_path, maps_dir=tmp_path)
    with TestClient(app) as client:
        route = "/api/pocket/equipment"
        assert client.get(route).status_code == 403
        access.allowed = lambda req: True
        assert client.get(route + "?view=unsupported").status_code == 400
        assert client.get(route + "?target=forbidden").status_code == 400
        assert client.post(route).status_code == 405
        response = client.get(route + "?view=cameras")
        assert response.status_code == 200
        assert "no-store" in response.headers["cache-control"]
        assert client.get(route + "?view=setup").json()["rows"] == []
        row = response.json()["rows"][0]
        assert not row["verified"] and "Fixture 3" in row["lines"][0]
    monkeypatch.setattr(
        "sys.argv", ["pocket_history", "--folder", str(tmp_path), "--equipment", "cameras"]
    )
    pocket_history.main()
    terminal = capsys.readouterr().out
    for line in row["lines"]:
        assert line in terminal
    assert path.read_bytes() == before
