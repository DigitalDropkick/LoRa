"""Exercise the offline payload and SDK with a private PTY. No access to a physical radio."""

import json
import os
import pty
import select
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import termios
import time
import tty
from pathlib import Path

from meshtastic.protobuf import mesh_pb2, portnums_pb2

BASE = 0x12340001
PEER = BASE + 1
SYNC = b"\x94\xc3"


class SerialFixture:
    def __init__(self):
        self.master, self.slave = pty.openpty()
        tty.setraw(self.slave)
        self.pending = bytearray()

    def send(self, **fields):
        data = mesh_pb2.FromRadio(**fields).SerializeToString()
        os.write(self.master, SYNC + len(data).to_bytes(2, "big") + data)

    def read(self, field):
        deadline = time.monotonic() + (22 if field == "want_config_id" else 8)
        while time.monotonic() < deadline:
            start = self.pending.find(SYNC)
            if start != -1 and len(self.pending) >= start + 4:
                end = start + 4 + int.from_bytes(self.pending[start + 2 : start + 4], "big")
                if len(self.pending) >= end:
                    msg = mesh_pb2.ToRadio.FromString(bytes(self.pending[start + 4 : end]))
                    del self.pending[:end]
                    if msg.HasField(field):
                        return getattr(msg, field)
                    continue
            if select.select([self.master], [], [], 0.2)[0]:
                self.pending.extend(os.read(self.master, 4096))
        raise AssertionError(f"Missing simulated serial frame {field}")

    def handshake(self):
        config_id = self.read("want_config_id")
        self.send(my_info={"my_node_num": BASE})
        self.send(config={"lora": {"region": 1, "hop_limit": 3}})
        for n in (BASE, PEER):
            self.send(
                node_info={
                    "num": n,
                    "user": {"id": f"!{n:08x}", "long_name": "Lab"},
                    "position": {
                        "latitude_i": 1000000 + (n - BASE) * 100000,
                        "longitude_i": 1000000,
                    },
                }
            )
        for index in range(2):
            self.send(
                channel={"index": index, "role": index + 1, "settings": {"name": f"Lab{index}"}}
            )
        self.send(config_complete_id=config_id)

    def incoming(self, ident, **decoded):
        self.send(
            packet={
                "from": PEER,
                "to": BASE,
                "channel": 1,
                "id": ident,
                "hop_start": 3,
                "hop_limit": 3,
                "rx_snr": 4.5,
                "rx_rssi": -80,
                "transport_mechanism": 1,
                "decoded": decoded,
            }
        )

    def close(self):
        os.close(self.master)
        os.close(self.slave)


def open_terminal(command, env):
    master, slave = pty.openpty()
    termios.tcsetwinsize(slave, (40, 130))
    proc = subprocess.Popen([command], env=env, stdin=slave, stdout=slave, stderr=slave)
    try:
        output = bytearray()
        deadline = time.monotonic() + 12
        sent = False
        while time.monotonic() < deadline and proc.poll() is None:
            if select.select([master], [], [], 0.2)[0]:
                output.extend(os.read(master, 65536))
            if not sent and b"Home" in output and b"Messages" in output:
                os.write(master, b"\x11")
                sent = True
        assert sent and proc.poll() == 0, "Terminal did not render and quit cleanly"
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=5)
        os.close(master)
        os.close(slave)


def exercise(bundle, home):
    app = home / ".local/opt/meshdeck"
    app.parent.mkdir(parents=True)
    shutil.copytree(bundle / "runtime", app, symlinks=True)
    command = home / ".local/bin/mesh"
    command.parent.mkdir()
    shutil.copy2(bundle / "mesh", command)
    env = dict(HOME=str(home), PATH="/usr/bin:/bin", MESHDECK_DISABLE_AI="1", TERM="xterm-256color")
    state = home / ".local/state/meshdeck/meshdeck.sock"
    serial = SerialFixture()
    radio = home / ".config/meshdeck/radio"
    radio.parent.mkdir(parents=True)
    radio.symlink_to(os.ttyname(serial.slave))

    def health():
        return json.loads(
            subprocess.check_output([command, "--json", "health"], env=env, timeout=10)
        )

    daemon = subprocess.Popen(
        [app / "bin/python3", "-I", "-B", "-m", "meshdeck", "--serial", radio, "daemon"], env=env
    )
    try:
        serial.handshake()
        assert state.exists() and health()["connected"]
        assert health()["observations"] == 0
        serial.incoming(31, portnum=portnums_pb2.TEXT_MESSAGE_APP, payload=b"ping")
        pong = serial.read("packet")
        assert pong.channel == 1 and pong.to == PEER and pong.decoded.reply_id == 31
        text = pong.decoded.payload.decode()
        assert all(x in text for x in ("PONG!", "RF direct", "SNR +4.5dB", "RSSI -80dBm", "mi N"))
        trace = serial.read("packet")
        assert trace.decoded.portnum == portnums_pb2.TRACEROUTE_APP and trace.channel == 1
        serial.incoming(
            32,
            portnum=portnums_pb2.TRACEROUTE_APP,
            request_id=trace.id,
            payload=mesh_pb2.RouteDiscovery(snr_towards=[16], snr_back=[24]).SerializeToString(),
        )
        summary = serial.read("packet")
        assert summary.channel == 1 and summary.to == PEER
        assert summary.decoded.payload.startswith(b"Round-trip trace:")
        serial.incoming(
            33,
            portnum=portnums_pb2.ROUTING_APP,
            request_id=pong.id,
            payload=mesh_pb2.Routing(error_reason=0).SerializeToString(),
        )
        time.sleep(0.4)
        result = health()
        assert result["observations"] >= 3 and result["last_test_outcome"] == "replied", result
        assert result["last_roundtrip_outcome"] == "roundtrip_replied", result
        print("Synthetic USB handshake, channel 1 PONG, trace, summary and health passed.")
        open_terminal(command, env)
        assert health()["connected"]
        print("Terminal opened and quit. Daemon still connected.")
        serial.close()
        serial = SerialFixture()
        radio.unlink()
        radio.symlink_to(os.ttyname(serial.slave))
        serial.handshake()
        time.sleep(0.6)
        assert health()["connected"]
        serial.incoming(34, portnum=portnums_pb2.TEXT_MESSAGE_APP, payload=b"ping")
        time.sleep(0.5)
        assert health()["last_test_outcome"] == "held: sender_cooldown"
        print("Simulated USB reconnect preserved the sender cooldown.")
    finally:
        daemon.terminate()
        daemon.wait(timeout=10)
        serial.close()
    with sqlite3.connect(home / ".local/share/meshdeck/history.sqlite3") as db:
        assert db.execute("PRAGMA quick_check").fetchone()[0] == "ok"
        assert (
            db.execute("SELECT status FROM messages WHERE reply_id=31").fetchone()[0]
            == "acknowledged"
        )
        print("Synthetic receipt and persistent history passed.")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="meshdeck-pty-") as tmp:
        exercise(Path(sys.argv[1]).resolve(), Path(tmp))
