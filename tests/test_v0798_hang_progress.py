"""v0.7.98: main-loop progress hang detection (50s, anti-storm),
prescreen lock dedup, hook template flock."""
import importlib.util
import json
import os
import tempfile
import threading
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location(
    "poll_hub_v0798", os.path.join(ROOT, "scripts", "poll-hub.py"))
poll = importlib.util.module_from_spec(spec)
spec.loader.exec_module(poll)


class HungDecisionTest(unittest.TestCase):
    def test_threshold_50(self):
        self.assertEqual(poll.HANG_THRESHOLD_SECONDS, 50)
        # normal: round cap 25 + sleep 5 -> age 35 alive
        self.assertFalse(poll._poller_hung(35, 5, 3600, None)[0])
        self.assertFalse(poll._poller_hung(50, 5, 3600, None)[0])
        self.assertTrue(poll._poller_hung(51, 5, 3600, None)[0])

    def test_heartbeat_fresh_does_not_mask_wedged_main(self):
        # heartbeat thread fresh (5s), main progress stale: hung
        hung, reason = poll._poller_hung(300, 5, 3600, None)
        self.assertTrue(hung)
        self.assertIn("progress_age=300", reason)

    def test_update_stage_180(self):
        self.assertFalse(
            poll._poller_hung(120, 5, 3600, None, "update")[0])
        self.assertTrue(
            poll._poller_hung(181, 5, 3600, None, "update")[0])
        # same age in a normal stage is hung
        self.assertTrue(
            poll._poller_hung(120, 5, 3600, None, "inbox")[0])

    def test_startup_grace_no_storm(self):
        # fresh pid file (just spawned): never kill, even with
        # stale progress from the previous poller
        hung, reason = poll._poller_hung(9999, 9999, 10, 10)
        self.assertFalse(hung)
        self.assertEqual(reason, "startup_grace")

    def test_restart_cooldown_no_storm(self):
        hung, reason = poll._poller_hung(9999, 5, 3600, 30)
        self.assertFalse(hung)
        self.assertEqual(reason, "restart_cooldown")
        # after cooldown a still-wedged poller is killed
        self.assertTrue(poll._poller_hung(9999, 5, 3600, 61)[0])

    def test_fallback_without_progress(self):
        # pre-v0.7.98 poller: no progress file, heartbeat judges
        self.assertFalse(poll._poller_hung(None, 20, 3600, None)[0])
        self.assertTrue(poll._poller_hung(None, 80, 3600, None)[0])
        self.assertFalse(poll._poller_hung(None, None, 20, None)[0])


class ProgressTouchTest(unittest.TestCase):
    def test_touch_and_stage(self):
        with tempfile.TemporaryDirectory() as d:
            poll.touch_progress(d, "inbox")
            path = os.path.join(d, "poll-progress.ts")
            self.assertTrue(os.path.exists(path))
            self.assertEqual(poll._progress_stage(d), "inbox")
            self.assertLess(poll._file_age(path), 5)
            self.assertEqual(
                oct(os.stat(path).st_mode)[-3:], "600")


class PrescreenLockDedupTest(unittest.TestCase):
    def test_concurrent_prescreen_wakes_once(self):
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "claimed.jsonl"), "a") as f:
                f.write(json.dumps(
                    {"task": {"context": "owner_chat_wake x"}})
                    + "\n")
            results = []
            threads = [threading.Thread(
                target=lambda: results.append(
                    poll.prescreen(d, now=1000)))
                for _ in range(8)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            wakes = [r for r in results if r["wake"]]
            self.assertEqual(len(wakes), 1, results)
            self.assertTrue(wakes[0]["owner_first"])


class TemplateTest(unittest.TestCase):
    def test_template_flock_dedup(self):
        with open(os.path.join(
                ROOT, "scripts", "hook-keepalive-template.sh"),
                encoding="utf-8") as f:
            body = f.read()
        self.assertIn("flock -n", body)
        self.assertIn("tick_locked", body)
        self.assertIn("--ensure-running", body)
        self.assertIn("--prescreen", body)


if __name__ == "__main__":
    unittest.main()
