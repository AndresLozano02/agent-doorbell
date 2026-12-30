"""Runs the watcher against a fake agent server that behaves like the real one."""

import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "watcher"))
from wake import Server, tick  # noqa: E402


class FakeServer(ThreadingHTTPServer):
    def __init__(self, config):
        super().__init__(("127.0.0.1", 0), Handler)
        self.schedules = {
            config[k]: {"id": config[k], "enabled": on, "revision": 3}
            for k, on in (("watcher_schedule", True), ("responder_schedule", False))
        }
        self.runs, self.fail = set(), None


class Handler(BaseHTTPRequestHandler):
    def reply(self, code, body):
        self.send_response(code)
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())

    def handle_any(self):
        size = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(size) or b"null")
        if self.headers["Authorization"] != "Bearer secret":
            return self.reply(401, {})
        if self.command == "GET":
            return self.reply(200, list(self.server.schedules.values()))
        schedule = self.server.schedules[self.path.split("/")[3]]
        if body["expectedRevision"] != schedule["revision"]:
            return self.reply(409, {})
        if self.command == "PATCH":
            schedule["enabled"] = body["enabled"]
            return self.reply(200, schedule)
        if self.server.fail == "busy":
            return self.reply(409, {})
        self.server.runs.add(body["requestId"])
        # "lost": the order started but the answer never arrived
        return self.reply(502 if self.server.fail == "lost" else 200, {})

    do_GET = do_POST = do_PATCH = handle_any

    def log_message(self, *_):
        pass


class WakeTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.config = json.loads((ROOT / "watcher/config.example.json").read_text())
        for key in ("inbox", "followups", "state"):
            self.config[key] = str(Path(folder.name) / f"{key}.json")
        self.fake = FakeServer(self.config)
        threading.Thread(target=self.fake.serve_forever, daemon=True).start()
        self.addCleanup(self.fake.server_close)
        self.addCleanup(self.fake.shutdown)
        self.server = Server(f"http://127.0.0.1:{self.fake.server_port}", "secret")
        self.now = datetime(2026, 1, 15, 12, 0, tzinfo=ZoneInfo("America/Monterrey"))
        self.followup()
        self.inbox("m1")

    def followup(self, **changes):
        base = {"id": "f1", "thread": "Supplier", "active": True}
        base["until"] = (self.now + timedelta(hours=6)).isoformat()
        Path(self.config["followups"]).write_text(json.dumps([{**base, **changes}]))

    def inbox(self, *ids, thread="supplier", age=0):
        messages = [{"thread": thread, "id": i} for i in ids]
        Path(self.config["inbox"]).write_text(json.dumps({"messages": messages}))
        when = self.now.timestamp() - age
        os.utime(self.config["inbox"], (when, when))

    def tick(self, minutes=0, **options):
        return tick(self.config, self.server, self.now + timedelta(minutes=minutes), **options)

    def test_wakes_once_per_batch(self):
        self.assertEqual(self.tick(), "woke")
        self.assertEqual(self.tick(5), "already-answered")
        self.inbox("m1", "m2")
        self.assertEqual(self.tick(10), "woke")
        self.assertEqual(len(self.fake.runs), 2)

    def test_lost_reply_does_not_answer_twice(self):
        self.fake.fail = "lost"
        with self.assertRaises(urllib.error.HTTPError):
            self.tick()
        self.assertEqual(self.tick(1), "too-soon")
        self.fake.fail = None
        self.assertEqual(self.tick(3), "woke")
        self.assertEqual(len(self.fake.runs), 1)

    def test_busy_agent_is_retried(self):
        self.fake.fail = "busy"
        self.assertEqual(self.tick(), "busy")
        self.fake.fail = None
        self.assertEqual(self.tick(3), "woke")

    def test_ignores_what_nobody_asked_to_follow(self):
        self.inbox("m1", thread="someone else")
        self.assertEqual(self.tick(), "nothing-new")
        self.inbox("m1")
        self.followup(until=(self.now - timedelta(minutes=1)).isoformat())
        self.assertEqual(self.tick(), "nothing-new")

    def test_ignores_a_stale_or_broken_inbox(self):
        self.inbox("m1", age=1501)
        self.assertEqual(self.tick(), "nothing-new")
        Path(self.config["inbox"]).write_text('{"messages": [')
        self.assertEqual(self.tick(), "nothing-new")

    def test_pausing_the_watcher_stops_answers(self):
        self.fake.schedules[self.config["watcher_schedule"]]["enabled"] = False
        self.assertEqual(self.tick(), "watcher-off")
        self.assertFalse(self.fake.runs)

    def test_daily_limit(self):
        self.config["max_per_day"] = 1
        self.assertEqual(self.tick(), "woke")
        self.inbox("m2")
        self.assertEqual(self.tick(5), "daily-limit")

    def test_turns_the_watcher_off_when_the_last_followup_ends(self):
        self.followup(active=False, stop_watcher_when_done=True)
        self.assertEqual(self.tick(), "stopped-watcher")
        self.assertFalse(self.fake.schedules[self.config["watcher_schedule"]]["enabled"])
        self.assertEqual(self.tick(5), "nothing-new")

    def test_dry_run_changes_nothing(self):
        self.assertEqual(self.tick(dry_run=True), "would-wake")
        self.assertFalse(self.fake.runs)
        self.assertFalse(Path(self.config["state"]).exists())


if __name__ == "__main__":
    unittest.main()
