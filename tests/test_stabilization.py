"""Part 3 Stabilization tests: 3.1 swallowed errors, 3.2 thread bounds, 3.4 DB backup, 3.5 transmitter register, 3.6 off-switches, 3.7 synthetic demo coords."""  # noqa: E501

from __future__ import annotations

import ast
import sqlite3
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

from meshdeck.daemon import RadioDaemon
from meshdeck.demo import DemoRadio
from meshdeck.model import ConnectionSpec
from meshdeck.shell_bridge import ShellBridge
from meshdeck.storage import Store
from meshdeck.telemetry_collection import collect_once


def test_3_1_no_broad_swallowed_exceptions_outside_ai_dm():
    src_dir = Path(__file__).resolve().parents[1] / "src" / "meshdeck"
    violations = []
    for py_file in sorted(src_dir.glob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name == "_handle_ai_dm":
                continue
            if isinstance(node, ast.With):
                for item in node.items:
                    ctx = item.context_expr
                    if (
                        isinstance(ctx, ast.Call)
                        and isinstance(ctx.func, ast.Attribute)
                        and ctx.func.attr == "suppress"
                        and len(ctx.args) == 1
                        and isinstance(ctx.args[0], ast.Name)
                        and ctx.args[0].id == "Exception"
                    ):
                        violations.append(
                            f"{py_file.name}:{node.lineno}: contextlib.suppress(Exception)"
                        )
    assert violations == []


def test_3_2_500_inbound_events_keep_threads_bounded(tmp_path, monkeypatch):
    cfg_file = tmp_path / "station.toml"
    cfg_file.write_text("responder_enabled = false\n", encoding="utf-8")
    cfg_file.chmod(0o600)
    monkeypatch.setenv("MESHDECK_STATION_CONFIG", str(cfg_file))

    st = Store(tmp_path)
    daemon = RadioDaemon.__new__(RadioDaemon)
    daemon.store = st
    daemon.session_lock = threading.Lock()
    daemon.shell_stop = threading.Event()
    daemon.fanout = SimpleNamespace(broadcast=lambda ev: None)
    daemon.shell_bridge = SimpleNamespace(consume=lambda ev, lid: False)
    daemon.session = SimpleNamespace(
        connected=True,
        snapshot={"scope": "radio:!10000077", "local_id": "!10000077", "nodes": []},
        call=MagicMock(return_value={"packet_id": 1}),
    )
    daemon._last_opp_probe = 0.0
    daemon._last_nodeinfo_req = 0.0
    daemon._nodeinfo_cooldowns = {}
    daemon._opp_probe_lock = threading.Lock()
    daemon._fleet_cache_mtime = -1
    daemon._fleet_cache_ids = set()
    daemon._own_sent_packet_ids = set()
    daemon._responder_sender_cooldowns = {}
    daemon._followup_cooldowns = {}
    daemon._roundtrip_dm_cooldowns = {}
    daemon._last_public_reply = 0.0
    import queue

    daemon._swh_queue = queue.Queue(maxsize=256)
    daemon._responder_queue = queue.Queue(maxsize=256)
    t1 = threading.Thread(target=daemon._swh_worker_loop, daemon=True, name="test-swh-worker")
    t2 = threading.Thread(
        target=daemon._responder_worker_loop, daemon=True, name="test-resp-worker"
    )
    t1.start()
    t2.start()

    before_threads = threading.active_count()
    now = 1794440000.0
    for i in range(500):
        kind = ("message", "traceroute", "telemetry", "position", "neighborinfo")[i % 5]
        ev = {
            "kind": kind,
            "event_id": f"ev-{i}",
            "packet_id": i + 1,
            "sender": f"!2000{i % 50:04x}",
            "target": "^all",
            "direction": "in",
            "text": "ping" if kind == "message" else "",
            "observed_at": now + i * 0.01,
            "transport": "TRANSPORT_LORA",
            "via_mqtt": False,
            "hop_start": 3,
            "hop_limit": 3,
            "snr": 5.0,
        }
        daemon._on_session_event(ev)
    after_threads = threading.active_count()
    daemon.shell_stop.set()
    t1.join(timeout=2.0)
    t2.join(timeout=2.0)
    st.close()
    assert (after_threads - before_threads) <= 2


def test_3_4_concurrent_writes_sqlite_backup_and_idempotent_migrations(tmp_path):
    live_dir = tmp_path / "live"
    bak_dir = tmp_path / "backup"
    bak_dir.mkdir(parents=True, exist_ok=True)
    bak_dir.chmod(0o700)
    st = Store(live_dir)
    scope = "radio:!10000077"
    stop_wr = threading.Event()
    write_count = [0]

    def _writer():
        idx = 0
        while not stop_wr.is_set() and idx < 200:
            idx += 1
            st.record_link(
                scope,
                event_id=f"concurrent-{idx}",
                from_node="!1000001c",
                to_node="!10000077",
                source_kind="direct",
                snr=6.0,
                observed=1794440000.0 + idx,
            )
            write_count[0] = idx
            time.sleep(0.002)

    wt = threading.Thread(target=_writer, daemon=True)
    wt.start()
    time.sleep(0.05)
    pre_count = write_count[0]

    bak_file = bak_dir / "history.sqlite3"
    src_conn = sqlite3.connect(str(live_dir / "history.sqlite3"))
    dst_conn = sqlite3.connect(str(bak_file))
    src_conn.backup(dst_conn)
    dst_conn.close()
    src_conn.close()
    bak_file.chmod(0o600)

    stop_wr.set()
    wt.join(timeout=3.0)
    post_count = write_count[0]
    st.close()

    chk_conn = sqlite3.connect(str(bak_file))
    integ = chk_conn.execute("PRAGMA integrity_check").fetchone()[0]
    fks = chk_conn.execute("PRAGMA foreign_key_check").fetchall()
    bak_rows = chk_conn.execute(
        "SELECT count(*) FROM mesh_links WHERE scope=?", (scope,)
    ).fetchone()[0]
    chk_conn.close()
    assert integ == "ok"
    assert fks == []
    assert pre_count <= bak_rows <= post_count

    # Confirm idempotent migrations by running Store startup twice on the backup copy
    s1 = Store(bak_dir)
    cnt1 = len(s1.link_rows(scope))
    s1.close()
    s2 = Store(bak_dir)
    cnt2 = len(s2.link_rows(scope))
    s2.close()
    assert cnt1 == cnt2 == bak_rows


def test_3_5_all_transmitter_call_sites_registered_in_docs():
    repo_root = Path(__file__).resolve().parents[1]
    src_dir = repo_root / "src" / "meshdeck"
    doc_text = (repo_root / "docs" / "transmitters.md").read_text(encoding="utf-8")
    tx_ops = {
        "send",
        "traceroute",
        "request_nodeinfo",
        "request_position",
        "request_telemetry",
        "shell_send",
        "config_set",
        "channel_rename",
        "owner",
        "favorite",
        "ignore",
        "position_set",
        "waypoint",
        "reboot",
        "shutdown",
    }
    unregistered = []
    for py_file in sorted(src_dir.glob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if (
                    node.func.attr == "call"
                    and node.args
                    and isinstance(node.args[0], ast.Constant)
                ):
                    op = node.args[0].value
                    if op in tx_ops and py_file.name not in doc_text:
                        unregistered.append(f"{py_file.name}:{node.lineno}:{op}")
                elif node.func.attr in {"sendText", "sendData"} and py_file.name not in {
                    "radio.py",
                    "demo.py",
                    "shell_transport.py",
                }:
                    if py_file.name not in doc_text:
                        unregistered.append(f"{py_file.name}:{node.lineno}:{node.func.attr}")
    assert unregistered == []


def test_3_6_every_transmitter_off_switch_prevents_send(tmp_path, monkeypatch):
    cfg_file = tmp_path / "station.toml"
    cfg_file.write_text(
        'local_node_id = "!10000077"\n'
        "responder_enabled = false\n"
        "responder_followup_enabled = false\n"
        "responder_roundtrip_dm_enabled = false\n"
        "auto_probe_enabled = false\n"
        "auto_nodeinfo_enabled = false\n",
        encoding="utf-8",
    )
    cfg_file.chmod(0o600)
    monkeypatch.setenv("MESHDECK_STATION_CONFIG", str(cfg_file))

    st = Store(tmp_path)
    daemon = RadioDaemon.__new__(RadioDaemon)
    daemon.store = st
    daemon.session_lock = threading.Lock()
    daemon.shell_stop = threading.Event()
    daemon.fanout = SimpleNamespace(broadcast=lambda ev: None)
    daemon.session = SimpleNamespace(
        connected=True,
        snapshot={"scope": "radio:!10000077", "local_id": "!10000077", "nodes": []},
        call=MagicMock(return_value={"packet_id": 1}),
    )
    daemon._last_opp_probe = 0.0
    daemon._last_nodeinfo_req = 0.0
    daemon._nodeinfo_cooldowns = {}
    daemon._opp_probe_lock = threading.Lock()
    daemon._fleet_cache_mtime = -1
    daemon._fleet_cache_ids = set()
    daemon._own_sent_packet_ids = set()
    daemon._responder_sender_cooldowns = {}
    daemon._followup_cooldowns = {}
    daemon._roundtrip_dm_cooldowns = {}
    daemon._last_public_reply = 0.0

    now = 1794440000.0
    ping_ev = {
        "kind": "message",
        "packet_id": 10,
        "sender": "!1000001c",
        "target": "!10000077",
        "direction": "in",
        "text": "ping",
        "observed_at": now,
        "transport": "TRANSPORT_LORA",
        "via_mqtt": False,
        "hop_start": 3,
        "hop_limit": 3,
        "snr": 7.0,
    }
    daemon._handle_ping(ping_ev)
    daemon._maybe_opportunistic_probe(ping_ev)
    tr_ev = {
        "kind": "traceroute",
        "packet_id": 11,
        "request_id": 10,
        "sender": "!1000001c",
        "target": "!10000077",
        "direction": "in",
        "observed_at": now + 2,
        "transport": "TRANSPORT_LORA",
        "via_mqtt": False,
        "data": {"snrTowards": [24], "snrBack": [20]},
    }
    daemon._handle_traceroute_roundtrip_reply(tr_ev)
    assert daemon.session.call.call_count == 0

    # Verify telemetry collector off-switch (collect_enabled=False by default)
    col_res = collect_once(
        st, "radio:!10000077", tmp_path / "nonexistent.sock", allow_transmit=True
    )
    assert col_res.get("submitted", 0) == 0

    # Verify shell bridge off-switch (enabled=False by default)
    sb_sends = []
    sb = ShellBridge(
        lambda *a: sb_sends.append(a), config_dir=tmp_path / "sb_cfg", state_dir=tmp_path / "sb_st"
    )
    sb.consume({**ping_ev, "text": "!sh .vitals", "pki_encrypted": True}, "!10000077")
    assert sb_sends == []
    st.close()


def test_3_7_demo_coordinates_are_synthetic():
    demo = DemoRadio(ConnectionSpec("demo"), lambda ev: None)
    snap = demo.snapshot()
    for n in snap["nodes"]:
        pos = n.get("position") or {}
        lat, lon = pos.get("latitude"), pos.get("longitude")
        if lat is not None and lon is not None:
            assert abs(float(lat)) < 1.0 and abs(float(lon)) < 1.0
