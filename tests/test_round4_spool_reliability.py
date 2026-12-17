import importlib.util
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "poll_hub_round4", ROOT / "scripts" / "poll-hub.py")
POLL = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(POLL)


class SpoolReliabilityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "claimed.jsonl")

    def tearDown(self):
        self.tmp.cleanup()

    def append(self, record):
        POLL._append_spool(self.path, record)

    def simulate_process_restart(self):
        # Model process death + lease expiry (v0.7.77 time-based lease):
        # expire every in-flight lease so replay can reclaim.
        import glob, json as _json
        for full in glob.glob(self.path + ".inflight/*.json"):
            with open(full, encoding="utf-8") as f:
                rec = _json.load(f)
            rec["lease_until"] = 0
            POLL._atomic_json(full, rec)
        POLL._SPOOL_ACTIVE.clear()

    def test_drain_moves_to_inflight_and_restart_replays_unacked(self):
        self.append({"message_id": "m-1", "payload": "hello"})
        first = POLL.drain_spool(self.path)
        self.assertEqual(len(first), 1)
        with open(self.path, encoding="utf-8") as f:
            self.assertFalse(f.read().strip())
        inflight = POLL._inflight_path(self.path, "m-1")
        self.assertTrue(os.path.isfile(inflight))
        self.simulate_process_restart()
        replay = POLL.drain_spool(self.path)
        self.assertEqual([r["message_id"] for r in replay], ["m-1"])

    def test_ack_before_restart_prevents_redelivery(self):
        self.append({"message_id": "m-ack", "payload": "done"})
        record = POLL.drain_spool(self.path)[0]
        POLL.ack_spool(self.path, record)
        self.simulate_process_restart()
        self.assertEqual(POLL.drain_spool(self.path), [])
        self.assertTrue(os.path.isfile(POLL._acked_path(self.path, "m-ack")))

    def test_duplicate_message_id_is_delivered_once(self):
        self.append({"message_id": "same-id", "payload": 1})
        self.append({"message_id": "same-id", "payload": 1})
        records = POLL.drain_spool(self.path)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["message_id"], "same-id")

    def test_crash_after_side_effect_before_ack_replays_same_id(self):
        self.append({"message_id": "retry-me", "payload": "x"})
        side_effect_ids = []
        def handler(record):
            side_effect_ids.append(record["message_id"])
            raise RuntimeError("simulated crash before ACK")
        with self.assertRaisesRegex(RuntimeError, "before ACK"):
            POLL.run_spool_executor(self.path, handler, max_workers=2)
        retry = POLL.drain_spool(self.path)
        self.assertEqual([r["message_id"] for r in retry], ["retry-me"])
        self.assertEqual(side_effect_ids, ["retry-me"])
        # The retried consumer receives the identical id and can deduplicate
        # the external side effect before acknowledging it.
        POLL.ack_spool(self.path, retry[0])
        self.simulate_process_restart()
        self.assertEqual(POLL.drain_spool(self.path), [])

    def test_nine_fast_one_blocked_new_task_uses_freed_slot(self):
        started = set()
        lock = threading.Lock()
        active = 0
        maximum = 0
        blocker_started = threading.Event()
        release_blocker = threading.Event()
        new_started = threading.Event()

        def handler(record):
            nonlocal active, maximum
            mid = record["message_id"]
            with lock:
                active += 1
                maximum = max(maximum, active)
                started.add(mid)
            try:
                if mid == "blocked":
                    blocker_started.set()
                    if not release_blocker.wait(5):
                        raise TimeoutError("test blocker timed out")
                elif mid == "new-arrival":
                    new_started.set()
                else:
                    time.sleep(0.04)
                return mid
            finally:
                with lock:
                    active -= 1

        for i in range(9):
            self.append({"message_id": f"fast-{i}"})
        self.append({"message_id": "blocked"})

        # The caller returns after its bounded wait although one handler is
        # still blocked; the persistent pool keeps that handler isolated.
        started_at = time.monotonic()
        POLL.run_spool_executor(
            self.path, handler, max_workers=10, wait_timeout=0.15)
        self.assertLess(time.monotonic() - started_at, 1.0)
        self.assertTrue(blocker_started.is_set())
        self.assertTrue(all(f"fast-{i}" in started for i in range(9)))

        # A new call submits newly arrived work to the already-running pool;
        # it starts in a free slot before the blocked task is released.
        self.append({"message_id": "new-arrival"})
        POLL.run_spool_executor(
            self.path, handler, max_workers=10, wait_timeout=1.0)
        self.assertTrue(new_started.wait(0.2),
                        "new task did not enter a free executor slot")
        self.assertEqual(maximum, 10)
        self.assertLessEqual(maximum, 10)
        self.assertIn("new-arrival", started)
        release_blocker.set()
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            if not os.path.exists(POLL._inflight_path(self.path, "blocked")):
                break
            time.sleep(0.01)
        self.assertFalse(os.path.exists(POLL._inflight_path(self.path, "blocked")))

    @staticmethod
    def _capture(errors, fn):
        try:
            fn()
        except BaseException as exc:
            errors.append(exc)


if __name__ == "__main__":
    unittest.main()
