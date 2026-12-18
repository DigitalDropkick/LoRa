"""Synthetic operator boundary, release and radio tests."""

import hashlib
import importlib.util
import os
import time
from pathlib import Path
from types import SimpleNamespace as NS

import pytest
from meshtastic.protobuf import admin_pb2, mesh_pb2, portnums_pb2

import meshdeck.operator_radio as rf
from meshdeck.model import MeshError


@pytest.fixture
def ops(tmp_path):
    path = Path(__file__).parents[1] / "packaging/operator/mesh_ops.py"
    spec = importlib.util.spec_from_file_location("mesh_ops", path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    m.OPS = tmp_path
    for sub in ("inbox", "approved", "backups"):
        (tmp_path / sub).mkdir()
    return m


@pytest.mark.parametrize(
    "args",
    [
        ["set", "lora.hop_limit", "8", "--apply"],
        ["set", "lora.hop_limit", "-1"],
        ["set", "security.private_key", "0"],
        ["set", "device.serial_enabled", "false"],
        ["set", "lora.region", "US"],
        ["set", "lora.hop_limit", "3", "--force"],
        ["restart"],
        ["restart", "--apply", "extra"],
        ["exec", "true"],
        ["reboot"],
        ["flash"],
        ["activate", "../test", "--apply"],
        ["approve", "a" * 64],
        ["metrics", "200"],
        ["solar-hops", "0", "--apply"],
        ["solar-hops", "3"],
        ["factory-reset"],
    ],
)
def test_bad_requests_never_reach_daemon(ops, args):
    ops.rpc = lambda *a, **kw: pytest.fail("reached daemon")
    with pytest.raises(ops.Hold):
        ops.execute("gateway", args)


def test_set_readback(ops):
    requests = []
    ops.rpc = lambda op, **kw: requests.append(op) or {"before": 7, "after": 4}
    ops.status = lambda: {"ready": True}
    ops.preflight = lambda **kw: requests.append("guard")
    ops.restart = lambda: requests.append("restart")
    ops.settings = lambda: {"settings": {"lora.hop_limit": 4}}
    ops.time = NS(sleep=lambda _: None, time=time.time)
    args = ["set", "lora.hop_limit", "4"]
    ops.execute("gateway", args)
    assert requests == ["config_preview"]
    ops.execute("gateway", args + ["--apply"])
    assert requests[1:] == ["config_preview", "guard", "config_set", "guard", "restart"]


def test_ship_and_rollback(ops):
    f = {name: "" for name in ("__init__.py", "__main__.py", "radio.py", "daemon.py")}
    a = ops.store(f, True)
    ops.package = lambda: ops.OPS / "live"
    ops.link(a)
    b = ops.execute("gateway", ["submit"], {**f, "radio.py": "# new"})["pending"]
    with pytest.raises(ops.Hold):
        ops.execute("gateway", ["activate", b, "--apply"])
    with pytest.raises(ops.Hold):
        ops.execute("gateway", ["approve", b])
    ops.execute("owner", ["approve", b])
    ops.preflight = lambda **kw: None
    ops.restart = lambda: {"ready": True}
    assert ops.execute("gateway", ["activate", b, "--apply"])["active"] == b
    assert ops.execute("gateway", ["rollback", "--apply"])["active"] == a
    calls = iter([False, True])

    def restart():
        if not next(calls):
            raise ops.Hold("bad release")

    ops.restart = restart
    with pytest.raises(ops.Hold, match="restored"):
        ops.activate(b)
    assert ops.package().resolve() == ops.reviewed(a)
    file = ops.reviewed(b) / "radio.py"
    file.chmod(0o600)
    file.write_text("# tampered")
    with pytest.raises(ops.Hold):
        ops.activate(b)
    with pytest.raises(ops.Hold):
        ops.store({**f, "../p.py": ""})


def test_peer(ops, monkeypatch):
    import socket
    import struct

    uid = os.getuid() + 1
    conn = NS(getsockopt=lambda *a: struct.pack("3i", os.getpid(), uid, 0))
    ops.PRIVATE = ops.OPS
    p = ops.PRIVATE / "operator.json"
    import json

    def policy(path):
        p.write_text(json.dumps({"uid": uid, "gateway": path}))

    policy("0::/operator.service")
    with pytest.raises(ops.Hold):
        ops.peer(conn)
    assert socket.SO_PEERCRED
    policy(Path("/proc/self/cgroup").read_text().strip())
    assert ops.peer(conn) == "gateway"


@pytest.mark.parametrize(
    "bad", ["", "pin", "mqtt", "wrong_sender", "unencrypted", "request", "stale"]
)
def test_solar_only_pinned_lora(monkeypatch, bad):
    public = bytes(range(32))
    key = hashlib.sha256(public).hexdigest()
    monkeypatch.setattr(rf, "policy", lambda: {"local": key, "solar": key if bad != "pin" else ""})
    monkeypatch.setattr(
        rf,
        "load_station_config",
        lambda: {"station": {"local_node_id": "!000000aa"}, "radio_chat": {"solar": "!000000bb"}},
    )
    monkeypatch.setattr(rf, "reply_policy_safe", lambda _: True)
    sent = []

    def send(msg, **kwargs):
        assert kwargs["pkiEncrypted"] and kwargs["destinationId"] == 187
        assert kwargs["publicKey"] == public and kwargs["hopLimit"] == 3
        assert kwargs["portNum"] == portnums_pb2.ADMIN_APP
        sent.append(msg.WhichOneof("payload_variant"))
        raw = mesh_pb2.MeshPacket(
            to=170,
            rx_time=int(time.time()) - (200 if bad == "stale" else 0),
            pki_encrypted=bad != "unencrypted",
            public_key=public,
            via_mqtt=bad == "mqtt",
            transport_mechanism=1,
        )
        setattr(raw, "from", 187 if bad != "wrong_sender" else 188)
        raw.decoded.request_id = 9 if bad != "request" else 10
        if kwargs["wantResponse"]:
            assert msg.get_config_request == admin_pb2.AdminMessage.ConfigType.LORA_CONFIG
            data = admin_pb2.AdminMessage(session_passkey=b"a" * 8)
            lora = data.get_config_response.lora
            lora.hop_limit = 4
            lora.region = 1
            lora.tx_enabled = True
            lora.tx_power = 14
            raw.decoded.portnum = portnums_pb2.ADMIN_APP
            raw.decoded.payload = data.SerializeToString()
        else:
            assert msg.set_config.lora.hop_limit == 7
            assert msg.set_config.lora.tx_power == 14
            assert msg.session_passkey == b"a" * 8
            raw.decoded.portnum = portnums_pb2.ROUTING_APP
            raw.decoded.payload = mesh_pb2.Routing(error_reason=0).SerializeToString()
        kwargs["onResponse"]({"raw": raw})
        return NS(id=9)

    iface = NS(
        isConnected=NS(is_set=lambda: True),
        sendData=send,
        myInfo=NS(my_node_num=170),
        localNode=NS(
            nodeNum=170, localConfig=NS(security=NS(public_key=public), lora=NS(region=1))
        ),
        nodesByNum={187: {"user": {"id": "!000000bb", "publicKey": public}}},
    )
    radio = NS(spec=NS(kind="serial"), iface=iface)
    if bad:
        with pytest.raises(MeshError):
            rf.solar_hops(radio, 7)
        assert "set_config" not in sent
    else:
        assert rf.solar_hops(radio, 4)["hop_limit"] == 4
        assert rf.solar_hops(radio, 7)["submitted"] == 7
        assert sent == ["get_config_request", "get_config_request", "set_config"]


def test_clock_limited_to_confirmed_base(monkeypatch):
    calls = []
    key = bytes(range(32))
    monkeypatch.setattr(rf, "policy", lambda: {"local": hashlib.sha256(key).hexdigest()})
    monkeypatch.setattr(
        rf, "load_station_config", lambda: {"station": {"local_node_id": "!000000aa"}}
    )
    iface = NS(
        isConnected=NS(is_set=lambda: True),
        myInfo=NS(my_node_num=170),
        localNode=NS(
            nodeNum=170, localConfig=NS(security=NS(public_key=key)), setTime=calls.append
        ),
    )
    radio = NS(spec=NS(kind="serial"), iface=iface)
    with pytest.raises(MeshError):
        rf.sync_local_clock(radio)
    rf.sync_local_clock(radio, confirm=True)
    iface.myInfo.my_node_num += 1
    with pytest.raises(MeshError):
        rf.sync_local_clock(radio, confirm=True)
    assert len(calls) == 1 and abs(calls[0] - time.time()) < 2


def test_survey_operator(ops):
    ops.rpc = lambda op, **kw: (op, kw)
    assert ops.execute("gateway", ["scan", "both", "start", "7", "--apply"]) == (
        "fleet",
        dict(action="start", radio="both", hops=7),
    )
    assert ops.execute("gateway", ["history", "solar", "traces", "72", "!00000001", "2"])[
        1
    ] == dict(action="traces", radio="solar", hours=72, node="!00000001", page=2)
    for args in (
        "scan both start",
        "scan rook start 8 --apply",
        "scan solar cancel",
        "scan solar status --apply",
        "scan guest start --apply",
        "history both sql",
        "history solar coverage 0",
        "history rook traces 1 bad",
        "history both jobs 1 !00000001",
    ):
        with pytest.raises(ops.Hold):
            ops.execute("gateway", args.split())
