import json
import runpy
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from meshtastic.protobuf import mesh_pb2 as pb
from starlette.websockets import WebSocketDisconnect

from meshdeck.desktop import register
from meshdeck.desktop_feed import build
from meshdeck.observations import SCHEMA
from meshdeck.web_auth import AccessPolicy, ServeAccess


def test_desktop_snapshot_allowlist():
    local = "!00000001"
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript(SCHEMA)
        db.execute(
            "insert into node_archive values(?,?,?,1)",
            (
                "radio:" + local,
                "!12340005",
                json.dumps(
                    dict(
                        name="Example",
                        private="omit",
                        position=dict(latitude=38.12345, longitude=-84.989),
                    )
                ),
            ),
        )
        payload = build(db, "rook", local)
    frames = []
    assert b"omit" not in payload
    while payload:
        assert payload[:2] == bytes.fromhex("94c3")
        n = int.from_bytes(payload[2:4], "big")
        frames.append(pb.FromRadio.FromString(payload[4 : 4 + n]))
        payload = payload[4 + n :]
    assert frames[0].my_info.my_node_num == 1
    assert len(frames) == 3
    assert frames[-1].node_info.position.latitude_i == 381200000
    assert frames[-1].node_info.user.long_name == "Example"
    handshake = runpy.run_path(str(Path(__file__).parents[1] / "deploy/desktop/mirror.py"))[
        "handshake"
    ]
    request = pb.ToRadio(want_config_id=123456)
    assert (
        pb.FromRadio.FromString(handshake(request.SerializeToString())[4:]).config_complete_id
        == 123456
    )
    assert handshake(pb.ToRadio(packet=pb.MeshPacket(id=5)).SerializeToString()) is None
    assert handshake(b"\x18\x01\x10\x02") is None


def test_desktop_rejects_foreign_origin_and_nonoperators(tmp_path):
    app = FastAPI()
    access = ServeAccess(
        AccessPolicy("station.test", devices=("viewer", "operator")),
        lambda ip: {"Node": {"StableID": "viewer"}},
    )
    register(app, access, ("operator",), tmp_path)
    headers = {
        "x-forwarded-for": "100.100.10.1",
        "x-forwarded-host": "station.test",
        "x-forwarded-proto": "https",
        "origin": "https://station.test",
    }
    with TestClient(app, client=("127.0.0.1", 1)) as c:
        for origin in ("https://station.test", "https://other.test"):
            with (
                pytest.raises(WebSocketDisconnect),
                c.websocket_connect("/api/desktop/display", headers=dict(headers, origin=origin)),
            ):
                pytest.fail("Untrusted display connection")


def test_desktop_two_stage_handshake():
    mirror = runpy.run_path(str(Path(__file__).parents[1] / "deploy/desktop/mirror.py"))
    identity = pb.FromRadio(my_info=pb.MyNodeInfo(my_node_num=1))
    node = pb.FromRadio(node_info=pb.NodeInfo(num=1))
    from meshdeck.desktop_feed import frame

    full = frame(identity) + frame(node)
    for nonce, expected, ready in (
        (69420, frame(identity), False),
        (69421, frame(node), True),
        (42, full, True),
    ):
        data = pb.ToRadio(want_config_id=nonce).SerializeToString()
        assert mirror["stage"](data, full) == (expected, ready)
        reply = mirror["handshake"](data)
        assert pb.FromRadio.FromString(reply[4:]).config_complete_id == nonce
