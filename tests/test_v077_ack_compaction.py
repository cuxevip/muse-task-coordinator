"""v0.7.77: ACK ledger retention/compaction safety."""
import importlib.util
import json
import os
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "poll_hub_v077", ROOT / "scripts" / "poll-hub.py")
POLL = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(POLL)
DAY = 86400


class AckCompactionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "claimed.jsonl")
        self.now = time.time()

    def tearDown(self):
        self.tmp.cleanup()

    def ack(self, mid, age_days=None):
        POLL._append_spool(self.path, {"message_id": mid})
        rec = [r for r in POLL.drain_spool(self.path)
               if r["message_id"] == mid][0]
        POLL.ack_spool(self.path, rec)
        if age_days is not None:
            POLL._atomic_json(
                POLL._acked_path(self.path, mid),
                {"message_id": mid, "acked_at": self.now - age_days * DAY})

    def compact(self, **kw):
        kw.setdefault("retention_seconds", 30 * DAY)
        kw.setdefault("now", self.now)
        return POLL.compact_acked(self.path, **kw)

    def test_ack_marker_carries_acked_at(self):
        self.ack("m-ts")
        with open(POLL._acked_path(self.path, "m-ts"),
                  encoding="utf-8") as f:
            marker = json.load(f)
        self.assertAlmostEqual(marker["acked_at"], self.now, delta=60)

    def test_old_clean_marker_deleted_young_kept(self):
        self.ack("m-old", age_days=40)
        self.ack("m-young", age_days=1)
        stats = self.compact()
        self.assertEqual(stats["deleted"], 1)
        self.assertFalse(os.path.exists(POLL._acked_path(self.path, "m-old")))
        self.assertTrue(os.path.exists(POLL._acked_path(self.path, "m-young")))

    def test_legacy_marker_uses_mtime(self):
        self.ack("m-legacy")
        ack_path = POLL._acked_path(self.path, "m-legacy")
        POLL._atomic_json(ack_path, {"message_id": "m-legacy"})
        old = self.now - 40 * DAY
        os.utime(ack_path, (old, old))
        self.assertEqual(self.compact()["deleted"], 1)

    def test_inflight_and_source_and_corrupt_and_future_kept(self):
        self.ack("m-inflight", age_days=40)
        self.ack("m-source", age_days=40)
        self.ack("m-future", age_days=-1)
        POLL._append_spool(self.path, {"message_id": "m-source"})
        _, acked_dir = POLL._spool_paths(self.path)
        with open(os.path.join(acked_dir, "deadbeef.ack"), "w",
                  encoding="utf-8") as f:
            f.write("not json")
        POLL._atomic_json(POLL._inflight_path(self.path, "m-inflight"),
                          {"message_id": "m-inflight"})
        stats = self.compact()
        self.assertEqual(stats["deleted"], 0)
        self.assertEqual(stats["kept_inflight"], 1)
        self.assertEqual(stats["kept_in_source"], 1)
        self.assertGreaterEqual(stats["kept_bad"], 1)
        self.assertGreaterEqual(stats["kept_young"], 1)

    def test_corrupt_source_row_fails_closed(self):
        self.ack("m-old", age_days=40)
        with open(self.path, "ab") as f:
            f.write(b"not json\n")
        stats = self.compact()
        self.assertEqual(stats["deleted"], 0)
        self.assertGreaterEqual(stats["kept_bad"], 1)
        self.assertTrue(os.path.exists(POLL._acked_path(self.path, "m-old")))

    def test_nan_acked_at_kept(self):
        self.ack("m-nan", age_days=40)
        POLL._atomic_json(POLL._acked_path(self.path, "m-nan"),
                          {"message_id": "m-nan", "acked_at": float("nan")})
        stats = self.compact()
        self.assertEqual(stats["deleted"], 0)
        self.assertGreaterEqual(stats["kept_bad"], 1)

    def test_reack_refreshes_acked_at(self):
        self.ack("m-re", age_days=40)
        POLL.ack_spool(self.path, {"message_id": "m-re"})
        with open(POLL._acked_path(self.path, "m-re"),
                  encoding="utf-8") as f:
            marker = json.load(f)
        self.assertAlmostEqual(marker["acked_at"], self.now, delta=60)
        self.assertEqual(self.compact()["deleted"], 0)

    def test_dry_run_and_disabled_and_batch_cap(self):
        for i in range(3):
            self.ack(f"m-{i}", age_days=40)
        self.assertEqual(self.compact(dry_run=True)["deleted"], 3)
        self.assertEqual(self.compact(retention_seconds=0)["deleted"], 0)
        capped = self.compact(batch_limit=2)
        self.assertEqual(capped["deleted"], 2)
        self.assertEqual(capped["kept_over_batch"], 1)
        self.assertEqual(self.compact()["deleted"], 1)


if __name__ == "__main__":
    unittest.main()
