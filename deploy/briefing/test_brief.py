import json
import sqlite3
import unittest
from unittest.mock import patch

from report import summarize, when
from terrain import Terrain, project


class BriefTest(unittest.TestCase):
    def test_watch(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.execute("create table monitor_stations(scope,connected,last_seen)")
        db.execute("create table network_observations(scope,node,ingested,measurements,evidence)")
        ids = {"rook": "!00001111", "solar": "!00002222"}
        now = 1000000
        for name, v in ids.items():
            scope = "radio:" + v
            db.execute("insert into monitor_stations values(?,1,?)", (scope, now - 5))
            for src, dt, mqtt in [
                ("!abcd0001", 20, False),
                ("!abcd0001", 21, False),
                ("!abcd0002", 30, True),
                (v, 22, False),
                ("!abcd0003", 90000, False),
            ]:
                e = dict(
                    packet_id=3,
                    transport="TRANSPORT_LORA",
                    via_mqtt=mqtt,
                    hop_start=3,
                    hop_limit=3 if name == "solar" else 1,
                    relay_resolution={"status": "resolved", "node": ids["solar"]},
                )
                db.execute(
                    "insert into network_observations values(?,?,?,?,?)",
                    (scope, src, now - dt, "{}", json.dumps(e)),
                )
        with patch("report.sites", return_value=[]):
            text = summarize(db, ids, now, None, (38, -84))
        self.assertIn("1 distinct packets • 1 senders • 1 heard by both", text)
        self.assertIn("Solar → Rook 1", text)
        self.assertIn("1 direct indications", text)
        self.assertIn("1 newly seen", text)
        self.assertNotIn("0002", text)

    def test_path(self):
        a = (38, -84)
        b = project(a, 180, 1)
        terrain = Terrain(None)
        terrain.height = lambda p: 100
        self.assertGreater(terrain.clearance(a, b), 0)
        terrain.height = lambda p: 100 if p in (a, b) else 120
        self.assertLess(terrain.clearance(a, b), 0)
        terrain.height = lambda p: None
        self.assertIsNone(terrain.clearance(a, b))

    def test_timezone(self):
        self.assertIn("EST", when(0))
        self.assertIn("EDT", when(86400 * 180))
