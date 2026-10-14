"""Read-only hardware smoke. Prints metadata/counts, never messages, keys or locations."""

import argparse
import json
import time

from meshdeck.connection import Session
from meshdeck.model import ConnectionSpec
from meshdeck.storage import Store


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--serial", required=True)
    args = parser.parse_args()
    store = Store()
    start = time.monotonic()
    try:
        with Session(ConnectionSpec("serial", args.serial, timeout=30), store) as session:
            snap = session.snapshot
            print(
                json.dumps(
                    {
                        "connected": snap["connected"],
                        "simulated": snap["demo"],
                        "firmware": snap["metadata"].get("firmware_version"),
                        "hardware": snap["metadata"].get("hw_model"),
                        "node_count": len(snap["nodes"]),
                        "active_channel_count": sum(
                            c["role"] != "DISABLED" for c in snap["channels"]
                        ),
                        "settings_count": len(snap["fields"]),
                        "elapsed_seconds": round(time.monotonic() - start, 2),
                        "outbound_text_sent": False,
                        "settings_write_requested": False,
                    }
                )
            )
    finally:
        store.close()


if __name__ == "__main__":
    main()
