import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import gateway as g


class GatewayTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.feed = self.folder / "report"
        self.feed.write_text(
            "Kestrel • Mesh watch\nNew (up to six suffixes) abcd\n"
            "South 38.00000, -84.00000 • 3 km\nrelay 1234 ×9"
        )
        self.enterContext(patch.multiple(g, STATE=self.folder, FEED=self.feed, HOME=self.folder))
        self.calls = []
        self.enterContext(patch.object(g, "cli", self.fake))
        store = self.folder / "agents/main/sessions"
        store.mkdir(parents=True)
        self.allowed = ["123456"]
        (store / "sessions.json").write_text(
            json.dumps(
                {
                    "agent:main:telegram:direct:123456": {
                        "deliveryContext": {"channel": "telegram", "to": "telegram:123456"}
                    }
                }
            )
        )
        self.reply = {"payload": {"messageId": "1"}}

    def fake(self, *args):
        self.calls.append(args)
        if args[0] == "config":
            return self.allowed
        if args[0] == "agent":
            return {
                "status": "ok",
                "result": {
                    "payloads": [
                        {"text": "Baseline only. Verify both hops before choosing a site."}
                    ]
                },
            }
        if "--dry-run" in args:
            return {"dryRun": True, "channel": "telegram"}
        return self.reply

    def test_comparisons(self):
        now = datetime(2026, 3, 8, 8, tzinfo=g.ZONE)
        for hours in (12, 24, 48, 168):
            ts = int((now - timedelta(hours=hours)).timestamp())
            (self.folder / f"{ts}.json").write_text(json.dumps({"report": str(hours)}))
        self.assertEqual(g.history(self.folder, now), ["12", "24", "168"])

    def test_private(self):
        self.allowed.append("654321")
        with self.assertRaises(RuntimeError):
            g.run("send")
        self.assertEqual(len(self.calls), 1)

    def test_check(self):
        g.run("check")
        self.assertIn("--dry-run", self.calls[-1])
        self.assertFalse(list(self.folder.glob("*.json")))
        prompt = self.calls[1][-1]
        for value in ("abcd", "38.00000", "1234", "123456"):
            self.assertNotIn(value, prompt)
        self.assertIn("38.00000", self.calls[-1][-2])

    def test_archive(self):
        g.run("send")
        record = json.loads(next(self.folder.glob("*.json")).read_text())
        self.assertTrue(record["delivered"])
        self.assertEqual(record["report"], self.feed.read_text())
        self.assertIn("Baseline", record["analysis"])

    def test_unknown_delivery(self):
        self.reply = {}
        with self.assertRaises(RuntimeError):
            g.run("send")
        record = json.loads(next(self.folder.glob("*.json")).read_text())
        self.assertFalse(record["delivered"])

    def modern(self, account="default", dest="123456", kind="direct"):
        self.allowed = []
        state = self.folder / "state"
        state.mkdir()
        db = self.enterContext(closing(sqlite3.connect(state / "openclaw.sqlite")))
        db.execute("create table channel_pairing_allow_entries(channel_key,account_id,entry)")
        db.executemany(
            "insert into channel_pairing_allow_entries values(?,?,?)",
            [("telegram", account, "123456"), ("other", "default", "222222")],
        )
        db.commit()
        loc = self.folder / "agents/main/agent"
        loc.mkdir()
        sessions = self.enterContext(closing(sqlite3.connect(loc / "openclaw-agent.sqlite")))
        sessions.execute("create table session_nodes(session_key,entry_valid,entry_json)")
        entry = {
            "chatType": kind,
            "deliveryContext": {
                "channel": "telegram",
                "accountId": "default",
                "to": "telegram:" + dest,
            },
        }
        sessions.execute(
            "insert into session_nodes values(?,1,?)",
            ("agent:main:telegram:direct:" + dest, json.dumps(entry)),
        )
        sessions.commit()
        return db

    def test_modern_pair(self):
        self.modern()
        self.assertEqual(g.owner(), ("main", "default", "123456"))

    def test_revoked_sqlite_never_uses_stale_json(self):
        db = self.modern()
        db.execute("delete from channel_pairing_allow_entries where channel_key='telegram'")
        db.commit()
        cred = self.folder / "credentials"
        cred.mkdir()
        (cred / "telegram-allowFrom.json").write_text('{"allowFrom":["123456"]}')
        with self.assertRaisesRegex(RuntimeError, "found 0"):
            g.owner()

    def test_other_account(self):
        self.modern(account="elsewhere")
        with self.assertRaisesRegex(RuntimeError, "0 matching"):
            g.owner()

    def test_unapproved_modern_recipient(self):
        self.modern(dest="444444")
        with self.assertRaisesRegex(RuntimeError, "0 matching"):
            g.owner()

    def test_group_session(self):
        self.modern(kind="group")
        with patch.object(g, "bound_routes", return_value=[]):
            with self.assertRaisesRegex(RuntimeError, "0 matching"):
                g.owner()

    def test_no_cached_chat(self):
        with (
            patch.object(g, "route_rows", return_value=[]),
            patch.object(g, "bound_routes", return_value=[("lanwatch", "default", True)]),
        ):
            self.assertEqual(g.owner(), ("lanwatch", "default", "123456"))
            g.run("check")
            self.assertIn("lanwatch", self.calls[-2])
            self.assertIn("--dry-run", self.calls[-1])

    def test_pairing_only_without_cached_chat(self):
        self.modern()
        with (
            patch.object(g, "route_rows", return_value=[]),
            patch.object(g, "bound_routes", return_value=[("lanwatch", "default", False)]),
        ):
            self.assertEqual(g.owner(), ("lanwatch", "default", "123456"))

    def test_ambiguous_bindings(self):
        with (
            patch.object(g, "route_rows", return_value=[]),
            patch.object(
                g, "bound_routes", return_value=[("main", "one", True), ("other", "two", True)]
            ),
        ):
            with self.assertRaisesRegex(RuntimeError, "2 matching"):
                g.owner()

    def test_wrong_binding_account(self):
        self.modern()
        with (
            patch.object(g, "route_rows", return_value=[]),
            patch.object(g, "bound_routes", return_value=[("main", "other", False)]),
        ):
            with self.assertRaisesRegex(RuntimeError, "0 matching"):
                g.owner()
