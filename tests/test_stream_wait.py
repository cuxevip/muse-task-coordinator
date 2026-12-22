"""Push phase 1 client: stream_wait outcomes + cursor handling."""
import importlib.util
import json
import os
import tempfile
import unittest

spec = importlib.util.spec_from_file_location(
    "poll_hub", os.path.join(os.path.dirname(__file__), "..",
                             "scripts", "poll-hub.py"))
poll_hub = importlib.util.module_from_spec(spec)
spec.loader.exec_module(poll_hub)

CFG = {"hub_url": "https://hub.example.com", "worker": "muse-7"}


class StreamWaitTest(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.orig_http = poll_hub.http
        fd, self.state = tempfile.mkstemp(suffix=".json")
        with os.fdopen(fd, "w") as f:
            json.dump({"inbox_cursor": "123.5:" + "a" * 32}, f)

    def tearDown(self):
        poll_hub.http = self.orig_http
        os.unlink(self.state)

    def fake(self, status, data):
        def http(hub, method, path, token=None, timeout=15, **kw):
            self.calls.append((method, path))
            return status, data
        poll_hub.http = http

    def test_event(self):
        self.fake(200, {"ok": True, "events": [{"kind": "chat"}]})
        outcome, _ = poll_hub.stream_wait(CFG, "tok", self.state, 25)
        self.assertEqual(outcome, "event")
        self.assertIn("after=123.5:" + "a" * 32, self.calls[0][1])
        self.assertIn("timeout=25", self.calls[0][1])

    def test_timeout(self):
        self.fake(200, {"ok": True, "events": []})
        outcome, _ = poll_hub.stream_wait(CFG, "tok", self.state, 25)
        self.assertEqual(outcome, "timeout")

    def test_disabled_falls_back(self):
        self.fake(409, {"error": "push stream disabled"})
        outcome, _ = poll_hub.stream_wait(CFG, "tok", self.state, 25)
        self.assertEqual(outcome, "disabled")

    def test_error(self):
        self.fake(None, "boom")
        outcome, _ = poll_hub.stream_wait(CFG, "tok", self.state, 25)
        self.assertEqual(outcome, "error")

    def test_no_cursor_baseline_path(self):
        with open(self.state, "w") as f:
            json.dump({}, f)
        self.fake(200, {"ok": True, "events": []})
        poll_hub.stream_wait(CFG, "tok", self.state, 5)
        self.assertNotIn("after=", self.calls[0][1])


if __name__ == "__main__":
    unittest.main()
