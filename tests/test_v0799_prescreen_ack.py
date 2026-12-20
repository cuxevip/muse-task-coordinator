"""v0.7.99: bounded pending_reminder, ack-aware pending, stale ack discard."""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
spec = importlib.util.spec_from_file_location(
    "poll_hub", os.path.join(ROOT, "scripts", "poll-hub.py"))
poll = importlib.util.module_from_spec(spec)
spec.loader.exec_module(poll)


class PrescreenReminderCapTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def _append(self, obj):
        with open(os.path.join(self.dir, "claimed.jsonl"), "a") as f:
            f.write(json.dumps(obj) + "\n")

    def test_reminder_capped_with_backoff(self):
        self._append({"message_id": "m1", "task": {"context": "work"}})
        self.assertTrue(poll.prescreen(self.dir, now=1000)["wake"])
        wakes = []
        t = 1000
        for _ in range(60):  # 1 hour of 60s ticks, never drained
            t += 60
            r = poll.prescreen(self.dir, now=t)
            if r["wake"]:
                wakes.append((t, r["reason"]))
        self.assertEqual(len(wakes), poll.MAX_PENDING_REMINDERS)
        self.assertTrue(all(x[1] == "pending_reminder" for x in wakes))
        # backoff: gaps grow (120, 240, 480 nominal)
        gaps = [wakes[0][0] - 1000] + [
            wakes[i + 1][0] - wakes[i][0] for i in range(len(wakes) - 1)]
        self.assertEqual(gaps, sorted(gaps))
        self.assertGreater(gaps[-1], gaps[0])

    def test_new_content_resets_reminders(self):
        self._append({"message_id": "m1", "task": {"context": "work"}})
        poll.prescreen(self.dir, now=1000)
        for t in range(1060, 1000 + 3600, 60):
            poll.prescreen(self.dir, now=t)
        self._append({"message_id": "m2", "task": {"context": "work2"}})
        r = poll.prescreen(self.dir, now=5000)
        self.assertTrue(r["wake"])
        self.assertEqual(r["reason"], "new_spool")
        r = poll.prescreen(self.dir, now=5121)
        self.assertTrue(r["wake"])  # reminder budget restored
        self.assertEqual(r["reason"], "pending_reminder")

    def test_acked_rows_not_pending(self):
        self._append({"message_id": "m1", "task": {"context": "work"}})
        path = os.path.join(self.dir, "claimed.jsonl")
        poll.ack_spool(path, {"message_id": "m1"})
        r = poll.prescreen(self.dir, now=1000)
        self.assertEqual(r["pending_files"], 0)
        # never pending_reminder, however long
        for t in (2000, 10000, 100000):
            r = poll.prescreen(self.dir, now=t)
            self.assertNotEqual(r["reason"], "pending_reminder")


class StaleAckDiscardCliTest(unittest.TestCase):
    def test_stale_ack_cli_discarded_exit0(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "claimed.jsonl")
            with open(path, "w") as f:
                f.write(json.dumps({"message_id": "m1"}) + "\n")
            recs = poll.drain_spool(path, owner="owner-a")
            self.assertEqual(len(recs), 1)
            out = subprocess.run(
                [sys.executable,
                 os.path.join(ROOT, "scripts", "poll-hub.py"),
                 "--ack-spool", path, "--ack-message-id", "m1",
                 "--ack-lease-token", "wrong-token"],
                capture_output=True, text=True, timeout=30)
            self.assertEqual(out.returncode, 0, out.stderr)
            body = json.loads(out.stdout)
            self.assertTrue(body["stale_discarded"])
            self.assertIsNone(body["acked"])
            # current claim untouched: correct ack still works
            self.assertEqual(poll.ack_spool(path, recs[0]), "m1")


if __name__ == "__main__":
    unittest.main()
