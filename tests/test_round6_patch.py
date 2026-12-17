"""Regression coverage for fourth-round fixes (v0.7.77 candidate)."""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


class HeartbeatTaskMatchTests(unittest.TestCase):
    def _task(self):
        from coordinator.queue import TaskQueue
        q = TaskQueue()
        t = q.add("stale", "work")
        t.status = t.status.__class__("running")
        t.claimed_by = t.assigned_worker = "muse-2"
        t.claim_id = "claim-x"
        t.heartbeat_at = t.updated_at = 1
        q._workers["muse-2"] = {
            "name": "muse-2", "last_seen": 10950,
            "meta": {"busy": True, "executing": True,
                     "executing_task": "another-task"}}
        return q, t

    def test_fresh_but_mismatched_executor_does_not_pin_stale_task(self):
        q, t = self._task()
        self.assertEqual(q.park_stale_running(now=11000, threshold=1800), [t])
        self.assertEqual(t.status.value, "input_required")

    def test_fresh_but_idle_executor_does_not_pin_heartbeat_reap(self):
        q, t = self._task()
        q._workers["muse-2"]["meta"] = {
            "busy": False, "executing": False, "executing_task": ""}
        self.assertEqual(q.reap_stale(timeout=300, now=11000), [t.id])
        self.assertEqual(t.status.value, "pending")


class SpoolCrossProcessLeaseTests(unittest.TestCase):
    def test_two_processes_cannot_drain_same_inflight_message(self):
        # v0.7.78: lease lengthened 0.5s -> 3s. The second process
        # must start and drain well inside the lease window; at
        # 0.5s a loaded host could expire it first and flake.
        spec = """import importlib.util,sys,time
s=importlib.util.spec_from_file_location('poll',sys.argv[1]);m=importlib.util.module_from_spec(s);s.loader.exec_module(m)
r=m.drain_spool(sys.argv[2],lease_seconds=3.0);print(len(r),flush=True);time.sleep(3.8)
"""
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "claimed.jsonl")
            with open(path, "w") as f:
                f.write(json.dumps({"message_id": "cross-proc-1"}) + "\n")
            first = subprocess.Popen(
                [sys.executable, "-c", spec, str(ROOT / "scripts/poll-hub.py"), path],
                stdout=subprocess.PIPE, text=True)
            try:
                self.assertEqual(first.stdout.readline().strip(), "1")
                second = subprocess.check_output(
                    [sys.executable, "-c",
                     "import importlib.util,sys;s=importlib.util.spec_from_file_location('p',sys.argv[1]);m=importlib.util.module_from_spec(s);s.loader.exec_module(m);print(len(m.drain_spool(sys.argv[2])))",
                     str(ROOT / "scripts/poll-hub.py"), path], text=True)
                self.assertEqual(second.strip(), "0")
            finally:
                first.wait(timeout=10)
                if first.stdout:
                    first.stdout.close()
            third = subprocess.check_output(
                [sys.executable, "-c",
                 "import importlib.util,sys;s=importlib.util.spec_from_file_location('p',sys.argv[1]);m=importlib.util.module_from_spec(s);s.loader.exec_module(m);print(len(m.drain_spool(sys.argv[2])))",
                 str(ROOT / "scripts/poll-hub.py"), path], text=True)
            self.assertEqual(third.strip(), "1")


class ClaimReplayAndAuditTests(unittest.TestCase):
    def test_claim_recovers_missing_auth_requested_audit_event(self):
        from coordinator import TaskQueue
        from coordinator.web import make_handler
        from http.server import ThreadingHTTPServer
        import urllib.request
        import urllib.error
        OWNER = "owner-token-0123456789abcdef0123456789"
        W2 = "worker2-token-0123456789abcdef01234"
        q = TaskQueue()
        task = q.add("needs auth", "open site")
        task.status = task.status.__class__("input_required")
        task.input_request = {"question": "authorize?"}
        srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(
            q, owner_token=OWNER, worker_tokens={"muse-2": W2}))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = "http://127.0.0.1:%s" % srv.server_address[1]
        def post(path, body, token):
            req = urllib.request.Request(base + path, data=json.dumps(body).encode(),
                method="POST", headers={"Content-Type": "application/json",
                "Authorization": "Bearer " + token})
            try:
                with urllib.request.urlopen(req, timeout=3) as r:
                    return r.status, r.read()
            except urllib.error.HTTPError as e:
                return e.code, e.read()
        try:
            status, _ = post("/api/auth-requests", {
                "site": "example.com", "worker": "muse-2",
                "task_id": task.id}, W2)
            self.assertEqual(status, 200)
            # Simulate crash after ExtrasStore commit but before event-store
            # commit: remove the event while retaining the durable request.
            q._events.clear()
            status, _ = post("/api/claim", {"worker": "muse-2"}, W2)
            self.assertIn(status, (200, 204))
            events = q.events(type="auth_requested", limit=100)
            self.assertEqual(len(events), 1)
            self.assertEqual(events[0]["detail"]["site"], "example.com")
            self.assertTrue(events[0]["detail"].get("request_id"))
        finally:
            srv.shutdown(); srv.server_close()


class BackendParitySourceTests(unittest.TestCase):
    def test_worker_pending_includes_approving_and_replays_request_audit(self):
        source = (ROOT / "cloudflare-worker/src/worker.js").read_text()
        self.assertIn('["pending", "approving"].includes(r.status)', source)
        self.assertIn('auth_requested', source)
        self.assertIn('request_id: r.request_id', source)

    def test_executor_entrypoint_uses_bounded_concurrent_pool(self):
        source = (ROOT / "scripts/poll-hub.py").read_text()
        self.assertIn('def run_spool_executor(path, handler, max_workers=10', source)
        self.assertIn('return drain_spool_concurrent(path, handler, max_workers=max_workers', source)
