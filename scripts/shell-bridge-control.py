"""Operator-only host utility for inspecting or preparing local RF shell state."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from meshdeck.connection import Session
from meshdeck.model import ConnectionSpec
from meshdeck.station_config import pinned_node_id
from meshdeck.storage import Store

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("operation", choices=["status", "candidate", "ping"])
parser.add_argument("--node", default=None, help="Pinned node ID (!hex)")
parser.add_argument(
    "--socket", type=Path, default=Path.home() / ".local/state/meshdeck/meshdeck.sock"
)
args = parser.parse_args()
args.node = args.node or pinned_node_id() or "!00000001"
store = Store()
try:
    with Session(ConnectionSpec("socket", str(args.socket)), store) as session:
        session.start()
        if args.operation == "status":
            result = session.call("shell_status")
        elif args.operation == "candidate":
            result = session.call("shell_enrollment_candidate", node=args.node)
        else:
            result = session.call("ping")
    print(json.dumps(result, indent=2, sort_keys=True))
finally:
    store.close()
