import sys, time, unittest
from unittest.mock import patch
import worker_client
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
    def test_exhausted_alone_claims_urgent_bypasses(self):
        # Quota is priority order, never starvation: the last
        # worker standing claims even at 0% free quota.
        q = TaskQueue()
        q.register_worker("zero", ["coding"], weekly_free_quota_percent=0)
        q.add("A", "p", required_capabilities=["coding"])
        self.assertEqual(q.claim_next("zero").title, "A")
        q.add("U", "p", priority=900, required_capabilities=["coding"])
        self.assertEqual(q.claim_next("zero").title, "U")
    def test_exhausted_yields_then_window_releases(self):
        # Eligible non-exhausted candidate exists: exhausted
        # yields, but only within the 60s anti-starvation window.
        q = self._q()
        task = q.add("A", "p", required_capabilities=["coding"])
        self.assertIsNone(q.claim_next("zero"))
        self.assertGreater(task.quota_yield_since, 0)
        task.quota_yield_since = time.time() - 61
        self.assertEqual(q.claim_next("zero").id, task.id)
        self.assertEqual(task.quota_yield_since, 0)
    def test_exhausted_no_eligible_candidate_claims_at_once(self):
        # Everyone exhausted / incapable / stale: no yield.
        q = TaskQueue()
        q.register_worker("zero", ["coding"], weekly_free_quota_percent=0)
        q.register_worker("zero2", ["coding"], weekly_free_quota_percent=0)
        q.register_worker("reviewer", ["review"],
                          weekly_free_quota_percent=90)
        q.add("A", "p", required_capabilities=["coding"])
        self.assertEqual(q.claim_next("zero").title, "A")
        # A stale high card does not attract a yield either.
        q = TaskQueue()
        q.register_worker("zero", ["coding"], weekly_free_quota_percent=0)
        q.register_worker("high", ["coding"], weekly_free_quota_percent=90)
        q._workers["high"]["last_seen"] = time.time() - 3600
        q.add("B", "p", required_capabilities=["coding"])
        self.assertEqual(q.claim_next("zero").title, "B")
    def test_exhausted_directed_task_claims(self):
        q = self._q()
        q.add("D", "p", required_capabilities=["coding"],
              assigned_worker="zero")
        self.assertEqual(q.claim_next("zero").title, "D")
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
    def test_direct_claim_replay_updates_quota_keeps_claim(self):
        # idempotent direct claim: fresh quota report lands, but
        # claim_id and status are untouched
        q = TaskQueue()
        q.register_worker("w", ["coding"], weekly_free_quota_percent=90)
        task = q.add("A", "p", required_capabilities=["coding"])
        claimed, holds, reason = q.claim_task(task.id, "w")
        self.assertTrue(holds); self.assertIsNone(reason)
        claim_id = claimed.claim_id
        again, holds, reason = q.claim_task(
            task.id, "w", weekly_free_quota_percent=5)
        self.assertTrue(holds); self.assertIsNone(reason)
        self.assertEqual(again.claim_id, claim_id)
        self.assertEqual(again.status.value, "running")
        self.assertEqual(q.get_worker("w")["quota_tier"], "low")
        self.assertEqual(
            q.get_worker("w")["weekly_free_quota_percent"], 5)
    def test_fresh_percent_not_discarded_by_old_reset(self):
        now = time.time()
        # register path: new percent, no reset time, old reset
        # already passed -> new report tiers on its own
        q = TaskQueue()
        q.register_worker("w", ["coding"], weekly_free_quota_percent=90,
                          weekly_free_quota_resets_at=now - 10)
        self.assertEqual(q.get_worker("w")["quota_tier"], "unknown")
        q.register_worker("w", ["coding"], weekly_free_quota_percent=80)
        worker = q.get_worker("w")
        self.assertEqual(worker["quota_tier"], "high")
        self.assertIsNone(worker["weekly_free_quota_resets_at"])
        # claim path: same rule via claim_next's report
        q = TaskQueue()
        q.register_worker("w", ["coding"], weekly_free_quota_percent=90,
                          weekly_free_quota_resets_at=now - 10)
        q.add("A", "p", required_capabilities=["coding"])
        claimed = q.claim_next("w", weekly_free_quota_percent=80)
        self.assertIsNotNone(claimed)
        self.assertEqual(q.get_worker("w")["quota_tier"], "high")
        # direct claim path too
        q = TaskQueue()
        q.register_worker("w", ["coding"], weekly_free_quota_percent=90,
                          weekly_free_quota_resets_at=now - 10)
        task = q.add("A", "p", required_capabilities=["coding"])
        claimed, holds, _ = q.claim_task(
            task.id, "w", weekly_free_quota_percent=80)
        self.assertTrue(holds)
        self.assertEqual(q.get_worker("w")["quota_tier"], "high")
        # a still-future stored reset is kept with the new percent
        q = TaskQueue()
        q.register_worker("w", ["coding"], weekly_free_quota_percent=90,
                          weekly_free_quota_resets_at=now + 86400)
        q.register_worker("w", ["coding"], weekly_free_quota_percent=80)
        worker = q.get_worker("w")
        self.assertEqual(worker["quota_tier"], "high")
        self.assertEqual(worker["weekly_free_quota_resets_at"],
                         now + 86400)
    def test_explicit_expired_reset_still_unknown(self):
        # explicitly reporting an already-past reset with the new
        # percent: stored as given, tier unknown (register + claim)
        now = time.time()
        q = TaskQueue()
        q.register_worker("w", ["coding"], weekly_free_quota_percent=80,
                          weekly_free_quota_resets_at=now + 86400)
        q.register_worker("w", ["coding"], weekly_free_quota_percent=80,
                          weekly_free_quota_resets_at=now - 10)
        self.assertEqual(q.get_worker("w")["quota_tier"], "unknown")
        q = TaskQueue()
        q.register_worker("w", ["coding"], weekly_free_quota_percent=80,
                          weekly_free_quota_resets_at=now + 86400)
        q.add("A", "p", required_capabilities=["coding"])
        q.claim_next("w", weekly_free_quota_percent=80,
                     weekly_free_quota_resets_at=now - 10)
        self.assertEqual(q.get_worker("w")["quota_tier"], "unknown")
    def test_resets_at_upper_bound(self):
        # Round 9 #9: the accepted range's top end, for Worker
        # parity -- QUOTA_RESETS_AT_MAX itself is accepted and
        # stored, one second past it is a caller error on both
        # the register and claim paths.
        from coordinator.queue import (QUOTA_RESETS_AT_MAX,
                                       validate_weekly_quota)
        self.assertEqual(QUOTA_RESETS_AT_MAX, 253402300799)
        validate_weekly_quota(resets_at=QUOTA_RESETS_AT_MAX)
        with self.assertRaises(ValueError):
            validate_weekly_quota(resets_at=QUOTA_RESETS_AT_MAX + 1)
        q = TaskQueue()
        q.register_worker(
            "w", ["coding"], weekly_free_quota_percent=80,
            weekly_free_quota_resets_at=QUOTA_RESETS_AT_MAX)
        self.assertEqual(
            q.get_worker("w")["weekly_free_quota_resets_at"],
            QUOTA_RESETS_AT_MAX)
        with self.assertRaises(ValueError):
            q.register_worker(
                "w", ["coding"], weekly_free_quota_percent=80,
                weekly_free_quota_resets_at=QUOTA_RESETS_AT_MAX + 1)
        with self.assertRaises(ValueError):
            q.claim_next(
                "w", weekly_free_quota_resets_at=QUOTA_RESETS_AT_MAX + 1)
        # the rejected reports did not overwrite the stored value
        self.assertEqual(
            q.get_worker("w")["weekly_free_quota_resets_at"],
            QUOTA_RESETS_AT_MAX)
    def test_quota_yield_window_anti_starvation(self):
        # Architecture: yielding holds only within 60s of the
        # FIRST yield (persisted quota_yield_since). A high
        # worker who never claims -- however often it
        # refreshes its registration -- cannot starve the
        # task; after the window low/unknown may claim.
        q = self._q()
        task = q.add("A", "p", required_capabilities=["coding"])
        # Fixed clock: the 59s/60s boundary is judged exactly,
        # never against a wall clock that a paused test process
        # could drift past between stamping and claiming.
        import coordinator.queue as queue_module
        clock = [time.time()]
        with patch.object(queue_module.time, "time",
                          side_effect=lambda: clock[0]):
            self.assertIsNone(q.claim_next("low"))
            since = task.quota_yield_since
            self.assertEqual(since, clock[0])
            # Repeated yields and a registration refresh do not
            # extend the window.
            self.assertIsNone(q.claim_next("unknown"))
            q.register_worker("high", ["coding"],
                              weekly_free_quota_percent=90)
            self.assertIsNone(q.claim_next("low"))
            self.assertEqual(task.quota_yield_since, since)
            clock[0] = since + 59
            self.assertIsNone(q.claim_next("low"))
            self.assertEqual(task.quota_yield_since, since)
            clock[0] = since + 60
            claimed = q.claim_next("low")
        self.assertEqual(claimed.id, task.id)
        self.assertEqual(task.quota_yield_since, 0)  # claimed
        # Unknown tier likewise, direct claim likewise.
        q = self._q()
        task = q.add("A", "p", required_capabilities=["coding"])
        _t, holds, reason = q.claim_task(task.id, "unknown")
        self.assertFalse(holds)
        self.assertEqual(reason, "quota_priority")
        self.assertGreater(task.quota_yield_since, 0)
        task.quota_yield_since = time.time() - 61
        _t, holds, reason = q.claim_task(task.id, "unknown")
        self.assertTrue(holds)
        self.assertIsNone(reason)
        self.assertEqual(task.quota_yield_since, 0)
        # High claiming inside the window clears the stamp.
        q = self._q()
        task = q.add("A", "p", required_capabilities=["coding"])
        self.assertIsNone(q.claim_next("low"))
        self.assertGreater(task.quota_yield_since, 0)
        self.assertEqual(q.claim_next("high").id, task.id)
        self.assertEqual(task.quota_yield_since, 0)

    def test_quota_yield_window_urgent_exhausted_terminal(self):
        # Urgent bypasses even inside the window (and clears
        # on claim); exhausted yields like everyone else,
        # starting the window and released by it; terminal
        # transitions clear the stamp.
        q = self._q()
        urgent = q.add("U", "p", priority=900,
                       required_capabilities=["coding"])
        urgent.quota_yield_since = time.time()
        self.assertEqual(q.claim_next("zero").id, urgent.id)
        self.assertEqual(urgent.quota_yield_since, 0)
        task = q.add("A", "p", required_capabilities=["coding"])
        self.assertIsNone(q.claim_next("zero"))  # yields to high
        self.assertGreater(task.quota_yield_since, 0)  # window starts
        task.quota_yield_since = time.time() - 3600
        self.assertEqual(q.claim_next("zero").id, task.id)  # released
        task = q.add("B", "p", required_capabilities=["coding"])
        self.assertIsNone(q.claim_next("zero"))
        q.cancel_task(task.id)
        self.assertEqual(task.quota_yield_since, 0)  # terminal
        # Cascade failure is terminal too.
        q = self._q()
        parent = q.add("P", "p", required_capabilities=["coding"])
        child = q.add("C", "p", depends_on=[parent.id])
        child.quota_yield_since = time.time()
        q.cancel_task(parent.id)
        self.assertEqual(child.status.value, "failed")
        self.assertEqual(child.quota_yield_since, 0)

    def test_quota_yield_since_persists(self):
        # The first-yield stamp is a persisted task field:
        # the window survives a restart instead of restarting
        # (and a refresh after restart still cannot extend it).
        import os, tempfile
        from coordinator import SQLiteStore
        q = self._q()
        task = q.add("A", "p", required_capabilities=["coding"])
        self.assertIsNone(q.claim_next("low"))
        since = task.quota_yield_since
        self.assertGreater(since, 0)
        path = tempfile.mktemp(suffix=".db")
        store = SQLiteStore(path)
        try:
            store.save(q); store.close()
            store = SQLiteStore(path)
            q2 = store.load()
            task2 = q2.get(task.id)
            self.assertAlmostEqual(task2.quota_yield_since,
                                   since, places=3)
            q2.register_worker("high", ["coding"],
                               weekly_free_quota_percent=90)
            self.assertIsNone(q2.claim_next("low"))
            self.assertAlmostEqual(task2.quota_yield_since,
                                   since, places=3)
            task2.quota_yield_since = time.time() - 61
            self.assertEqual(q2.claim_next("low").id, task.id)
            self.assertEqual(task2.quota_yield_since, 0)
        finally:
            store.close()
            if os.path.exists(path):
                os.unlink(path)

    def test_worker_client_reports_startup_quota_only_at_registration(self):
        # Regression: resident polling must not re-send the startup
        # quota on every claim, or quota_reported_at refreshes
        # forever and a stale observation never ages out to unknown.
        calls = []
        def fake_call(hub, token, path, obj, allow_http=False):
            calls.append((path, dict(obj)))
            if path == "/api/workers":
                return 201, {"ok": True}
            if sum(p == "/api/claim" for p, _ in calls) >= 3:
                raise KeyboardInterrupt  # stop the resident loop
            return 204, None
        argv = ["worker_client.py", "--hub", "https://hub.example.com",
                "--worker", "muse-2", "--caps", "coding",
                "--command", "true", "--interval", "0",
                "--weekly-free-quota-percent", "80",
                "--weekly-free-quota-resets-at", "1765684800"]
        with patch.object(sys, "argv", argv), \
                patch.object(worker_client, "call", fake_call):
            with self.assertRaises(KeyboardInterrupt):
                worker_client.main()
        registrations = [o for p, o in calls if p == "/api/workers"]
        claims = [o for p, o in calls if p == "/api/claim"]
        self.assertEqual(len(registrations), 1)
        self.assertEqual(registrations[0]["weekly_free_quota_percent"], 80)
        self.assertEqual(
            registrations[0]["weekly_free_quota_resets_at"], 1765684800)
        self.assertEqual(len(claims), 3)
        for claim in claims:
            self.assertNotIn("weekly_free_quota_percent", claim)
            self.assertNotIn("weekly_free_quota_resets_at", claim)
if __name__ == "__main__":
    unittest.main()

class TestDispatchPriority(unittest.TestCase):
    def _pair(self):
        q = TaskQueue()
        q.register_worker("boss", ["coding"],
                          weekly_free_quota_percent=0)
        q.register_worker("hand", ["coding"],
                          weekly_free_quota_percent=90)
        return q

    def test_priority_beats_quota_then_window_releases(self):
        q = self._pair()
        q.set_worker_priority("boss", 10)
        task = q.add("A", "p", required_capabilities=["coding"])
        # Higher priority claims first even exhausted vs high.
        self.assertIsNone(q.claim_next("hand"))
        self.assertEqual(q.claim_next("boss").id, task.id)
        # Low priority is not starved: window passes, may claim.
        task = q.add("B", "p", required_capabilities=["coding"])
        self.assertIsNone(q.claim_next("hand"))
        task.quota_yield_since = time.time() - 61
        self.assertEqual(q.claim_next("hand").id, task.id)

    def test_default_zero_random_no_name_bias(self):
        import random as _random
        q = TaskQueue()
        for name in ("aaa", "bbb"):
            q.register_worker(name, ["coding"],
                              weekly_free_quota_percent=90)
        firsts = set()
        for seed in range(40):
            _random.seed(seed)
            firsts.add(q.workers()[0]["name"])
        self.assertEqual(firsts, {"aaa", "bbb"})
        # Equal priority+quota: neither yields, first poll wins.
        q.add("A", "p", required_capabilities=["coding"])
        self.assertIsNotNone(q.claim_next("bbb"))

    def test_worker_cannot_self_set_priority(self):
        q = self._pair()
        q.set_worker_priority("boss", 7)
        q.register_worker("boss", ["coding"],
                          weekly_free_quota_percent=50)
        self.assertEqual(q.get_worker("boss")["dispatch_priority"], 7)
        with self.assertRaises(ValueError):
            q.set_worker_priority("boss", "high")
