"""v0.7.97 latency: owner-first, wake dedup, prescreen watermark."""
import importlib.util
import json
import os
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
spec = importlib.util.spec_from_file_location(
    "poll_hub", os.path.join(ROOT, "scripts", "poll-hub.py"))
poll = importlib.util.module_from_spec(spec)
spec.loader.exec_module(poll)


class SpoolPriorityTest(unittest.TestCase):
    def test_owner_real_member_order_fifo(self):
        recs = [
            {"task": {"context": "member_chat_wake msg=1",
                      "priority": 900, "created_at": 1}},
            {"task": {"context": "work", "priority": 5,
                      "created_at": 2}},
            {"task": {"context": "owner_chat_wake msg=2",
                      "priority": 950, "created_at": 3}},
            {"task": {"context": "work", "priority": 5,
                      "created_at": 1}},
        ]
        ordered = sorted(recs, key=poll._spool_priority)
        ctx = [r["task"]["context"] for r in ordered]
        self.assertEqual(ctx[0], "owner_chat_wake msg=2")
        self.assertEqual(ctx[-1], "member_chat_wake msg=1")
        # FIFO within same tier+priority
        self.assertEqual(ordered[1]["task"]["created_at"], 1)
        self.assertEqual(ordered[2]["task"]["created_at"], 2)


class PrescreenTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def _append(self, name, obj):
        with open(os.path.join(self.dir, name), "a") as f:
            f.write(json.dumps(obj) + "\n")

    def test_wake_once_dedup_owner_first(self):
        self._append("claimed.jsonl",
                     {"task": {"context": "owner_chat_wake msg=9"}})
        r1 = poll.prescreen(self.dir, now=1000)
        self.assertTrue(r1["wake"])
        self.assertTrue(r1["owner_first"])
        self.assertEqual(r1["new"], 1)
        # same batch: silent on next ticks (no duplicate wake)
        for t in (1005, 1010, 1100):
            r = poll.prescreen(self.dir, now=t)
            self.assertFalse(r["wake"], r)
        # new member content wakes, not owner_first
        self._append("inbox.jsonl", {"from": "muse-2", "text": "hi"})
        r2 = poll.prescreen(self.dir, now=1110)
        self.assertTrue(r2["wake"])
        self.assertFalse(r2["owner_first"])

    def test_drain_truncation_no_wake(self):
        self._append("claimed.jsonl", {"task": {"context": "work"}})
        self.assertTrue(poll.prescreen(self.dir, now=1000)["wake"])
        # drain truncates spool to empty
        open(os.path.join(self.dir, "claimed.jsonl"), "w").close()
        r = poll.prescreen(self.dir, now=1005)
        self.assertFalse(r["wake"])
        # append after truncation wakes again
        self._append("claimed.jsonl", {"from": "owner", "text": "x"})
        r = poll.prescreen(self.dir, now=1010)
        self.assertTrue(r["wake"])
        self.assertTrue(r["owner_first"])

    def test_pending_reminder_after_window(self):
        self._append("claimed.jsonl", {"task": {"context": "work"}})
        self.assertTrue(poll.prescreen(self.dir, now=1000)["wake"])
        self.assertFalse(poll.prescreen(self.dir, now=1100)["wake"])
        r = poll.prescreen(self.dir, now=1121)
        self.assertTrue(r["wake"])
        self.assertEqual(r["reason"], "pending_reminder")

    def test_same_size_rewrite_wakes(self):
        self._append("claimed.jsonl", {"task": {"context": "work"}})
        self.assertTrue(poll.prescreen(self.dir, now=1000)["wake"])
        path = os.path.join(self.dir, "claimed.jsonl")
        data = open(path, "rb").read().replace(b"work", b"play")
        with open(path, "wb") as f:
            f.write(data)
        os.utime(path, ns=(2_000_000_000_000_000_000,
                           2_000_000_000_000_000_000))
        self.assertTrue(poll.prescreen(self.dir, now=1005)["wake"])

    def test_empty_silent(self):
        r = poll.prescreen(self.dir, now=1000)
        self.assertFalse(r["wake"])


class ClaimBreakTest(unittest.TestCase):
    def test_claim_loop_breaks_on_owner_wake(self):
        calls = []
        tasks = [
            {"id": "a" * 32, "context": "owner_chat_wake msg=1"},
            {"id": "b" * 32, "context": "work"},
        ]

        def fake_post(hub, path, token, body, left, tries=3):
            calls.append(path)
            return 200, {"task": tasks[len(calls) - 1]}

        orig = poll._post_retry
        poll._post_retry = fake_post
        try:
            with tempfile.TemporaryDirectory() as d:
                state = {}
                n = poll._claim_loop(
                    "https://hub.example", "t", "muse-2", state,
                    os.path.join(d, "poll-state.json"), d,
                    time.monotonic() + 25, lambda cap: cap, [])
                self.assertEqual(n, 1)
                self.assertEqual(len(calls), 1)  # broke, no 2nd claim
                with open(os.path.join(d, "claimed.jsonl")) as f:
                    self.assertIn("owner_chat_wake", f.read())
        finally:
            poll._post_retry = orig


if __name__ == "__main__":
    unittest.main()
