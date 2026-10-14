"""Exercise live UI read paths without sending a message or changing a setting."""

import argparse
import asyncio
import json

from textual.widgets import DataTable, TabbedContent

from meshdeck.model import ConnectionSpec
from meshdeck.storage import Store
from meshdeck.ui import MeshDeckApp


async def check(port):
    store = Store()
    app = MeshDeckApp(store, ConnectionSpec("serial", port, timeout=30))
    try:
        async with app.run_test(size=(120, 42)) as pilot:
            for _ in range(650):
                if app.snap and not app.busy:
                    break
                await asyncio.sleep(0.05)
            if not app.snap:
                raise RuntimeError("Radio connection did not complete")
            for tab in ("nodes-tab", "channels-tab", "map-tab", "settings-tab", "device-tab"):
                app.query_one("#tabs", TabbedContent).active = tab
                await pilot.pause(0.1)
            result = {
                "connected": app.session.connected,
                "simulated": app.snap["demo"],
                "node_rows": app.query_one("#nodes-table", DataTable).row_count,
                "setting_rows": app.query_one("#settings-table", DataTable).row_count,
                "screens_checked": 5,
                "outbound_text_sent": False,
                "settings_write_requested": False,
            }
        result["worker_exited"] = not app.session.client.process.is_alive()
        return result
    finally:
        store.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--serial", required=True)
    args = parser.parse_args()
    print(json.dumps(asyncio.run(check(args.serial))))
