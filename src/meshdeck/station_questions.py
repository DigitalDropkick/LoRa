"""Local, read-only Kestrel adapter. Install the worker separately as the agent user."""

import argparse
import json
import os
import socket
import struct
import subprocess
import tempfile
from pathlib import Path


def address(uid):
    return f"\0meshdeck.questions.v1.{uid}"


def receive(sock, uid):
    credentials = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
    if struct.unpack("3i", credentials)[1] != uid:
        raise PermissionError("Wrong agent identity")
    with sock.makefile("rb") as stream:
        line = stream.readline(65536)
    if not line.endswith(b"\n"):
        raise ValueError("Incomplete question")
    return json.loads(line)


def send(sock, data):
    sock.sendall(json.dumps(data, allow_nan=False).encode() + b"\n")


def context(report):
    # Do not pass IDs, positions, names, notes, payloads or config to the provider.
    from meshdeck.observations import KINDS, observation_values

    if "analytics" in report:
        return {
            "comparison": report["analytics"],
            "method": (
                "A and B are half-open receiver observation windows. Paired medians are "
                "Solar minus Rook for candidate same packets. Direct change is the "
                "median B minus A across shared direct senders. Limited means newest "
                "25000 records per receiver. Activity is not uptime. Battery 101 means "
                "external power. Avoid causal claims. Report sample sizes. "
            ),
        }
    result = {
        k: report[k]
        for k in (
            "start",
            "end",
            "count",
            "sampled",
            "unique",
            "shared",
            "matched",
            "kinds",
            "differences",
        )
    }
    result["kinds"] = {k: v for k, v in report["kinds"].items() if k in KINDS}
    result["stations"] = {k: v for k, v in report["stations"].items() if k in ("rook", "solar")}
    result["recent"] = [
        {k: e[k] for k in ("at", "kind", "path", "hops", "snr", "rssi", "matched") if k in e}
        for e in report["events"][:25]
        if e["kind"] in KINDS
    ]
    result["metrics"] = {
        k: dict(
            at=v["at"],
            value=observation_values({"kind": "telemetry", "data": {k: v["value"]}})[0].get(k, {}),
        )
        for k, v in report["latest"].items()
        if k != "position"
    }
    result["neighbors"] = [dict(at=n["at"], snr=n["snr"]) for n in report["neighbors"][:32]]
    result["traces"] = [
        {k: t.get(k) for k in ("requested", "state", "elapsed", "rf_verified")}
        for t in report.get("traces", [])[:25]
    ]
    return result


def ask(uid, question, report):
    if type(uid) is not int or uid <= 0 or uid == os.getuid():
        raise ValueError("Agent disabled")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(100)
        sock.connect(address(uid))
        if (
            struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[1]
            != uid
        ):
            raise PermissionError
        send(sock, dict(question=question, evidence=context(report)))
        return receive(sock, uid)["answer"]


def answer(job):
    policy = {
        "tools": {"deny": ["*"], "exec": {"security": "deny"}, "elevated": {"enabled": False}},
        "agents": {"defaults": {"skipBootstrap": True}},
    }
    prompt = (
        "You are Kestrel inside MeshDeck. Answer only from this retained evidence. "
        "Distinguish a receiver from a sender and relayed reception from direct. "
        "Use UTC epoch seconds for timestamps. Mention missing evidence and sample limits. "
        "You cannot take actions. Give a short answer in plain text. Input JSON follows.\n"
        + json.dumps(job)
    )
    with tempfile.TemporaryDirectory() as tmp:
        args = [
            "openclaw",
            "agent",
            "exec",
            "--cwd",
            tmp,
            "--code-mode",
            "direct",
            "--config-override",
            json.dumps(policy),
            "--timeout",
            "75",
            "--json",
            "--message-file",
            "-",
        ]
        if model := os.environ.get("MESHDECK_CHAT_MODEL"):
            args += ["--model", model]
        out = subprocess.run(
            args,
            input=prompt,
            cwd=Path(tmp),
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=90,
            check=True,
        )
    data = json.loads(out.stdout)
    if data.get("ok") is not True or not isinstance(data.get("final"), str):
        raise ValueError
    return data["final"][:3200]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--station-uid", type=int, required=True)
    uid = parser.parse_args().station_uid
    if uid <= 0 or os.getuid() in (0, uid):
        raise SystemExit("Distinct unprivileged users required")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
        server.bind(address(os.getuid()))
        server.listen(2)
        while True:
            sock, _ = server.accept()
            with sock:
                sock.settimeout(5)
                try:
                    send(sock, dict(answer=answer(receive(sock, uid))))
                except (OSError, ValueError, TypeError, AttributeError, subprocess.SubprocessError):
                    print("Kestrel question unavailable", flush=True)


if __name__ == "__main__":
    main()
