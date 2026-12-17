"""Regression tests for replayable auth approval and offline-only parking."""
import pathlib
import tempfile
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]


class PythonAuthApprovalReplayTests(unittest.TestCase):
    def test_crash_after_task_commit_replays_without_duplicate_context(self):
        from coordinator.extras import ExtrasStore
        from coordinator.queue import TaskQueue
        with tempfile.TemporaryDirectory() as d:
            extras = ExtrasStore(str(pathlib.Path(d) / "hub.db"))
            queue = TaskQueue()
            task = queue.add("needs access", "open site")
            task.status = task.status.__class__("input_required")
            task.input_request = {"question": "authorize?"}
            rec, already = extras.auth_request(
                "example.com", "muse-2", task.id, now=1000)
            self.assertFalse(already)

            sites, ids = extras.auth_approve(["example.com"], now=1010)
            self.assertEqual(sites, ["example.com"])
            self.assertEqual(ids, [task.id])
            journal = extras.auth_pending_approvals(sites)
            approval_id = journal[0]["approval_id"]

            # Crash window A: approval journal committed, task not yet resumed.
            sites_retry, ids_retry = extras.auth_approve(["example.com"], now=1005)
            self.assertEqual(sites_retry, sites)
            self.assertEqual(ids_retry, [task.id])

            # Crash window B: task snapshot committed, journal ACK not yet saved.
            queue.approve_task(task.id, {"auth_approved_sites": sites},
                               approval_id=approval_id)
            context_after_first_commit = task.context
            sites2, ids2 = extras.auth_approve(["example.com"], now=1020)
            self.assertEqual(sites2, sites)
            self.assertEqual(ids2, [task.id])
            queue.approve_task(task.id, {"auth_approved_sites": sites2},
                               approval_id=approval_id)
            self.assertEqual(task.context, context_after_first_commit)
            self.assertEqual(task.status.value, "pending")

            extras.auth_complete_approvals(sites2, now=1030)
            self.assertEqual(extras.auth_pending_approvals(), [])
            # Duplicate approval after completion must not resume or append.
            _, ids3 = extras.auth_approve(["example.com"], now=1040)
            self.assertEqual(ids3, [])
            self.assertEqual(task.context, context_after_first_commit)

    def test_online_busy_or_executing_long_task_is_not_parked(self):
        from coordinator.queue import TaskQueue
        q = TaskQueue()
        t = q.add("long", "run for an hour")
        t.status = t.status.__class__("running")
        t.claimed_by = "muse-2"
        t.assigned_worker = "muse-2"
        t.claim_id = "claim-1"
        t.heartbeat_at = 1
        t.updated_at = 1
        q._workers["muse-2"] = {
            "name": "muse-2", "last_seen": 10950,
            "meta": {"busy": True, "executing": True,
                     "executing_task": t.id}}
        self.assertEqual(q.park_stale_running(now=11000, threshold=1800), [])
        self.assertEqual(t.status.value, "running")

    def test_fresh_worker_presence_blocks_heartbeat_reap(self):
        from coordinator.queue import TaskQueue
        q = TaskQueue()
        t = q.add("long child process", "run")
        t.status = t.status.__class__("running")
        t.claimed_by = "muse-2"
        t.assigned_worker = "muse-2"
        t.claim_id = "claim-3"
        t.heartbeat_at = 9000
        t.updated_at = 9000
        q._workers["muse-2"] = {
            "name": "muse-2", "last_seen": 9950,
            "meta": {"busy": True, "executing": True,
                     "executing_task": t.id}}
        self.assertEqual(q.reap_stale(timeout=300, now=10000), [])
        self.assertEqual(t.status.value, "running")
        q._workers["muse-2"]["last_seen"] = 9000
        self.assertEqual(q.reap_stale(timeout=300, now=10000), [t.id])
        self.assertEqual(t.status.value, "pending")

    def test_only_offline_claimant_is_parked(self):
        from coordinator.queue import TaskQueue
        q = TaskQueue()
        t = q.add("offline", "run")
        t.status = t.status.__class__("running")
        t.claimed_by = "muse-2"
        t.assigned_worker = "muse-2"
        t.claim_id = "claim-2"
        t.heartbeat_at = 1
        t.updated_at = 1
        q._workers["muse-2"] = {
            "name": "muse-2", "last_seen": 100,
            "meta": {"busy": True, "executing": True,
                     "executing_task": t.id}}
        parked = q.park_stale_running(now=10000, threshold=1800)
        self.assertEqual([x.id for x in parked], [t.id])
        self.assertEqual(t.status.value, "input_required")


class CrossBackendSourceParityTests(unittest.TestCase):
    def test_python_and_worker_share_offline_only_rule_and_replay_markers(self):
        py = (ROOT / "coordinator/queue.py").read_text()
        js = (ROOT / "cloudflare-worker/src/worker.js").read_text()
        self.assertIn("now - float(card.get(\"last_seen\") or 0) <= WORKER_ONLINE_SEC", py)
        self.assertIn("now() - (Number(card.last_seen) || 0) <= 120", js)
        self.assertIn("[auth-approval:", py)
        self.assertIn("[auth-approval:", js)
        self.assertIn("WORKER_ONLINE_SEC", py[py.index("def reap_stale("):])
        self.assertIn("async reap(tasks, events, workers = {})", js)
        self.assertIn("auth-approval-journal", js)
        self.assertIn("auth_pending_approvals", (ROOT / "coordinator/web.py").read_text())


if __name__ == "__main__":
    unittest.main()
