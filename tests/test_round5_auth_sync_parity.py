"""Regression tests for approved-site sync and auth audit parity."""
import hashlib
import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "poll_hub_round5", ROOT / "scripts" / "poll-hub.py")
POLL = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(POLL)


def version_for(sites):
    return hashlib.sha256(json.dumps(
        sorted(set(sites)), separators=(",", ":")
    ).encode()).hexdigest()


class ApprovedSiteSyncTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.allow = self.root / "allow-sites.txt"
        self.state = self.root / "poll-state.json"
        self.allow.write_text(
            "# Human list; keep this comment\nmanual.example\n",
            encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def config(self, sites):
        return {"_approved_sites": sites,
                "_approved_sites_version": version_for(sites),
                "allow_sites_path": str(self.allow),
                "approved_sites_sync_seconds": 60}

    def test_incremental_sync_preserves_manual_lines_and_is_atomic(self):
        state = {}
        cfg = self.config(["z.example", "a.example"])
        self.assertTrue(POLL.sync_approved_sites_from_client_config(
            cfg, state, str(self.state), now=1000))
        content = self.allow.read_text(encoding="utf-8")
        self.assertIn("# Human list; keep this comment", content)
        self.assertIn("manual.example", content)
        self.assertLess(content.index("a.example"), content.index("z.example"))
        self.assertEqual(state["approved_sites_version"],
                         cfg["_approved_sites_version"])
        # Same hash does not rewrite the file (mtime remains unchanged).
        before = self.allow.stat().st_mtime_ns
        self.assertFalse(POLL.sync_approved_sites_from_client_config(
            cfg, state, str(self.state), now=1100))
        self.assertEqual(self.allow.stat().st_mtime_ns, before)

    def test_changed_hash_replaces_only_managed_block(self):
        state = {}
        first = self.config(["one.example"])
        self.assertTrue(POLL.sync_approved_sites_from_client_config(
            first, state, str(self.state), now=1000))
        second = self.config(["two.example"])
        self.assertTrue(POLL.sync_approved_sites_from_client_config(
            second, state, str(self.state), now=1061))
        content = self.allow.read_text(encoding="utf-8")
        self.assertIn("manual.example", content)
        self.assertNotIn("one.example", content)
        self.assertIn("two.example", content)
        self.assertEqual(content.count(POLL._APPROVED_BEGIN), 1)

    def test_bad_or_missing_payload_never_clears_local_list(self):
        state = {}
        cfg = self.config(["safe.example"])
        self.assertTrue(POLL.sync_approved_sites_from_client_config(
            cfg, state, str(self.state), now=1000))
        before = self.allow.read_bytes()
        bad = dict(cfg, _approved_sites=["not a domain"])
        self.assertFalse(POLL.sync_approved_sites_from_client_config(
            bad, state, str(self.state), now=1100))
        missing = {"_approved_sites": None,
                   "_approved_sites_version": "bad"}
        self.assertFalse(POLL.sync_approved_sites_from_client_config(
            missing, state, str(self.state), now=1200))
        self.assertEqual(self.allow.read_bytes(), before)

    def test_empty_snapshot_cannot_clear_previously_approved_sites(self):
        state = {}
        first = self.config(["keep.example"])
        self.assertTrue(POLL.sync_approved_sites_from_client_config(
            first, state, str(self.state), now=1000))
        before = self.allow.read_bytes()
        empty = self.config([])
        self.assertFalse(POLL.sync_approved_sites_from_client_config(
            empty, state, str(self.state), now=1061))
        self.assertEqual(self.allow.read_bytes(), before)

    def test_malformed_managed_markers_fail_closed(self):
        state = {}
        self.allow.write_text("manual.example\n" + POLL._APPROVED_BEGIN + "\n",
                              encoding="utf-8")
        cfg = self.config(["safe.example"])
        self.assertFalse(POLL.sync_approved_sites_from_client_config(
            cfg, state, str(self.state), now=1000))
        self.assertIn("manual.example", self.allow.read_text())


class AuthAuditParityTests(unittest.TestCase):
    def test_python_and_worker_emit_same_auth_event_contract(self):
        py_web = (ROOT / "coordinator/web.py").read_text()
        py_queue = (ROOT / "coordinator/queue.py").read_text()
        js = (ROOT / "cloudflare-worker/src/worker.js").read_text()
        self.assertIn('"auth_requested"', py_web)
        self.assertIn('"auth_requested"', js)
        self.assertIn('"already_approved": already', py_web)
        self.assertIn('already_approved: true', js)
        self.assertIn('"task_resumed"', py_queue)
        self.assertIn('"task_resumed"', js)
        self.assertIn('"from_status": "input_required"', py_queue)
        self.assertIn('from_status: "input_required"', js)
        self.assertIn('"approval_id"', py_queue)
        self.assertIn('approval_id: entry.approval_id', js)

    def test_python_approved_request_and_resume_emit_matching_events(self):
        from coordinator.extras import ExtrasStore
        from coordinator.queue import TaskQueue
        extras = ExtrasStore(":memory:")
        queue = TaskQueue()
        task = queue.add("auth event", "open example.com")
        task.status = task.status.__class__("input_required")
        task.input_request = {"question": "approve"}
        extras.auth_request("example.com", "muse-2", task.id, now=100)
        req, already = extras.auth_request(
            "example.com", "muse-2", task.id, now=101)
        self.assertFalse(already)
        queue.record_event("auth_requested", task_id=task.id,
                           worker="muse-2", detail={
                               "site": req["site"],
                               "already_approved": already})
        task = queue.approve_task(task.id, {
            "auth_approved_sites": ["example.com"]},
            approval_id="auth:example.com:100")
        events = queue.events(limit=100)
        requested = next(e for e in events if e["type"] == "auth_requested")
        resumed = next(e for e in events if e["type"] == "task_resumed")
        owner = next(e for e in events if e["type"] == "owner_approved")
        self.assertEqual(requested["detail"], {
            "site": "example.com", "already_approved": False})
        self.assertEqual(resumed["detail"]["approval_id"],
                         "auth:example.com:100")
        self.assertEqual(resumed["detail"]["from_status"], "input_required")
        self.assertEqual(owner["detail"]["auth_approved_sites"],
                         ["example.com"])
        # Replay must not duplicate context or task_resumed events.
        context = task.context
        queue.approve_task(task.id, {
            "auth_approved_sites": ["example.com"]},
            approval_id="auth:example.com:100")
        self.assertEqual(task.context, context)
        self.assertEqual(len([e for e in queue.events(limit=100)
                              if e["type"] == "task_resumed"]), 1)

    def test_python_client_config_publishes_stable_approved_site_hash(self):
        src = (ROOT / "coordinator/web.py").read_text()
        self.assertIn('"approved_sites_version"', src)
        self.assertIn('"approved_sites": _approved_sites', src)


if __name__ == "__main__":
    unittest.main()
