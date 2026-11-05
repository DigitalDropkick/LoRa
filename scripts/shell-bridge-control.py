#!/usr/bin/env python3
"""Read bridge metadata through the sole radio owner's socket. Never opens a radio."""

import argparse
import json
import socket
from pathlib import Path

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("operation", choices=["status", "candidate", "ping"])
parser.add_argument("--node", default="!bd63d91c")
parser.add_argument(
    "--socket", type=Path, default=Path.home() / ".local/state/meshdeck/meshdeck.sock"
)
args = parser.parse_args()
operation = {"status": "shell_status", "candidate": "shell_identity", "ping": "ping"}[
    args.operation
]
with socket.socket(socket.AF_UNIX) as client:
    client.settimeout(15)
    client.connect(str(args.socket))
    stream = client.makefile()
    client.sendall(
        (json.dumps({"id": 1, "operation": operation, "args": {"node": args.node}}) + "\n").encode()
    )
    for line in stream:
        response = json.loads(line)
        if response.get("id") == 1:
            print(json.dumps(response.get("result", response), indent=2))
            raise SystemExit(1 if "error" in response else 0)
    raise SystemExit("Daemon disconnected before responding")
