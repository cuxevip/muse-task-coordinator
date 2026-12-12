import time, unittest
from coordinator.queue import TaskQueue, quota_tier

class TestWeeklyQuotaDispatch(unittest.TestCase):
    def _q(self):
        q = TaskQueue()
        q.register_worker("low", ["coding"], weekly_free_quota_percent=10)
        q.register_worker("high", ["coding"], weekly_free_quota_percent=90)
        q.register_worker("zero", ["coding"], weekly_free_quota_percent=0)
        q.register_worker("unknown", ["coding"])
        return q
    def test_dispatch_order_and_tiers(self):
        q = self._q()
        self.assertEqual([(w["name"], w["quota_tier"], w["dispatch_rank"])
                          for w in q.workers()],
                         [("high", "high", 1), ("low", "low", 2),
                          ("unknown", "unknown", 3), ("zero", "exhausted", 4)])
    def test_low_unknown_zero_yield_high_claims(self):
        q = self._q(); q.add("A", "p", required_capabilities=["coding"])
        self.assertIsNone(q.claim_next("low"))
        self.assertIsNone(q.claim_next("unknown"))
        self.assertIsNone(q.claim_next("zero"))
        self.assertEqual(q.claim_next("high").claimed_by, "high")
    def test_exhausted_blocked_even_alone_urgent_bypasses(self):
        q = TaskQueue()
        q.register_worker("zero", ["coding"], weekly_free_quota_percent=0)
        q.add("A", "p", required_capabilities=["coding"])
        self.assertIsNone(q.claim_next("zero"))
        q.add("U", "p", priority=900, required_capabilities=["coding"])
        self.assertEqual(q.claim_next("zero").title, "U")
    def test_low_claims_task_high_ineligible_for(self):
        q = self._q(); q.add("R", "p", required_capabilities=["review"])
        self.assertEqual(q.claim_next("low", ["coding", "review"]).title, "R")
    def test_stale_or_reset_passed_is_unknown(self):
        now = time.time()
        self.assertEqual(quota_tier({"weekly_free_quota_percent": 90,
                                     "quota_reported_at": now - 8 * 86400}, now),
                         "unknown")
        self.assertEqual(quota_tier({"weekly_free_quota_percent": 90,
                                     "quota_reported_at": now,
                                     "weekly_free_quota_resets_at": now - 1}, now),
                         "unknown")
    def test_validation_strict(self):
        q = TaskQueue()
        for bad in (-1, 101, "80", True, float("nan")):
            with self.assertRaises(ValueError):
                q.register_worker("w", weekly_free_quota_percent=bad)
    def test_claim_reports_fresh_quota(self):
        q = self._q(); q.add("A", "p", required_capabilities=["coding"])
        t = q.claim_next("low", weekly_free_quota_percent=95)
        self.assertEqual(t.claimed_by, "low")
        self.assertEqual(q.get_worker("low")["quota_tier"], "high")
if __name__ == "__main__":
    unittest.main()
