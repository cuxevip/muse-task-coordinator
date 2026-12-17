"""v0.7.77 auth transaction (GPT round-3 P1-01/P1-02/P2-03).

Same scenario group as cloudflare-worker/test/
auth-transaction.test.mjs: member task parked input_required ->
central approve -> re-claim authorized=true; crash left in
approving -> startup scan resumes; repeat approve never
re-appends context; auth_requested/auth_approved/task_resumed
events all present with the shared detail shape.
"""
import json
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

sys.path.insert(0, ".")
from coordinator import SQLiteStore, TaskQueue
from coordinator.extras import ExtrasStore
from coordinator.web import make_handler

OWNER = "owner-token-0123456789abcdef0123456789"
W2 = "worker2-token-0123456789abcdef01234"


class Hub:
    def __init__(self, queue=None, store=None):
        self.queue = queue or TaskQueue()
        self.srv = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            make_handler(self.queue, store=store,
                         owner_token=OWNER,
                         worker_tokens={"muse-2": W2}))
        threading.Thread(target=self.srv.serve_forever,
                         daemon=True).start()
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def call(self, method, path, obj=None, tok=None):
        req = urllib.request.Request(
            self.base + path, method=method,
            data=json.dumps(obj).encode() if obj is not None else None,
            headers={"Content-Type": "application/json",
                     **({"Authorization": "Bearer " + tok}
                        if tok else {})})
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    def close(self):
        self.srv.shutdown(); self.srv.server_close()


def parked_member_task(queue):
    t = queue.add("open site", "fetch https://example.com",
                  created_by="muse-2", assigned_worker="muse-2")
    t.status = t.status.__class__("input_required")
    t.input_request = {"reason": "authorization card"}
    return t


class AuthTransactionHttp(unittest.TestCase):
    def setUp(self):
        self.hub = Hub()

    def tearDown(self):
        self.hub.close()

    def test_parked_approve_reclaim_authorized_events(self):
        hub = self.hub
        t = parked_member_task(hub.queue)
        self.assertIsNone(t.approved_at)
        code, body = hub.call(
            "POST", "/api/auth-requests",
            {"site": "https://example.com/x", "worker": "muse-2",
             "task_id": t.id}, W2)
        self.assertEqual(code, 200, body)
        self.assertFalse(body["already_approved"])
        code, body = hub.call(
            "POST", "/api/auth-requests/approve",
            {"all_pending": True}, OWNER)
        self.assertEqual(code, 200, body)
        self.assertEqual(body["approved_sites"], ["example.com"])
        self.assertEqual(body["resumed_task_ids"], [t.id])
        self.assertEqual(t.status.value, "pending")
        self.assertIsNotNone(t.approved_at)
        # state machine landed in approved, snapshot recorded
        code, listing = hub.call("GET", "/api/auth-requests", tok=W2)
        rec = listing["requests"][0]
        self.assertEqual(rec["status"], "approved")
        self.assertEqual(rec["task_ids"], [t.id])  # GPT saga record shape
        # re-claim envelope: authorized=true
        code, env = hub.call("POST", "/api/claim",
                             {"worker": "muse-2"}, W2)
        self.assertEqual(code, 200, env)
        self.assertEqual(env["task"]["id"], t.id)
        self.assertTrue(env["task"]["authorized"])
        self.assertTrue(env["task"]["authorization"]["authorized"])
        # events: all three, shared detail shape
        evs = hub.queue.events(limit=100)
        by_type = {}
        for e in evs:
            by_type.setdefault(e["type"], []).append(e)
        detail = by_type["auth_requested"][0]["detail"]
        self.assertEqual(detail["site"], "example.com")
        self.assertFalse(detail["already_approved"])
        self.assertTrue(
            detail["request_id"].startswith("auth-req:example.com:"))
        self.assertEqual(by_type["auth_requested"][0]["task_id"], t.id)
        self.assertEqual(by_type["task_resumed"][0]["task_id"], t.id)
        self.assertEqual(
            by_type["task_resumed"][0]["detail"]["site"],
            "example.com")
        self.assertEqual(
            by_type["auth_approved"][0]["detail"]["sites"],
            ["example.com"])
        self.assertEqual(
            by_type["auth_approved"][0]["detail"]["resumed"], [t.id])

    def test_repeat_approve_no_duplicate_context_or_events(self):
        hub = self.hub
        t = parked_member_task(hub.queue)
        hub.call("POST", "/api/auth-requests",
                 {"site": "example.com", "worker": "muse-2",
                  "task_id": t.id}, W2)
        hub.call("POST", "/api/auth-requests/approve",
                 {"sites": ["example.com"]}, OWNER)
        ctx = t.context
        self.assertEqual(ctx.count("Owner response:"), 1)
        code, body = hub.call(
            "POST", "/api/auth-requests/approve",
            {"sites": ["example.com"]}, OWNER)
        self.assertEqual(code, 200, body)
        self.assertEqual(body["resumed_task_ids"], [])  # idempotent replay
        self.assertEqual(t.context, ctx)
        types = [e["type"] for e in hub.queue.events(limit=100)]
        self.assertEqual(types.count("task_resumed"), 1)
        self.assertEqual(types.count("auth_approved"), 1)
        self.assertEqual(types.count("owner_approved"), 1)
        # re-request after approval: already_approved, event kept
        code, body = hub.call(
            "POST", "/api/auth-requests",
            {"site": "example.com", "worker": "muse-2",
             "task_id": t.id}, W2)
        self.assertTrue(body["already_approved"])


class AuthTransactionCrashRecovery(unittest.TestCase):
    def test_approving_left_by_crash_resumes_on_startup(self):
        with tempfile.TemporaryDirectory() as d:
            path = f"{d}/hub.db"
            store = SQLiteStore(path)
            q = TaskQueue()
            t = parked_member_task(q)
            store.save(q)
            # Approve commit lands (approving + snapshot +
            # allow-sites, one transaction), then "crash":
            # no resume step ever runs in this process.
            ex = ExtrasStore(path)
            ex.auth_request("example.com", "muse-2", t.id)
            done, resume = ex.auth_approve(["example.com"])
            self.assertEqual(resume, [t.id])
            rec = ex.auth_list()["requests"][0]
            self.assertEqual(rec["status"], "approving")
            self.assertEqual(rec["task_ids"], [t.id])
            # Restart: fresh queue from disk + handler startup
            # scan must resume and finish the state machine.
            store2 = SQLiteStore(path)
            q2 = store2.load()
            hub = Hub(queue=q2, store=store2)
            try:
                t2 = q2.get(t.id)
                self.assertEqual(t2.status.value, "pending")
                self.assertIsNotNone(t2.approved_at)
                self.assertEqual(
                    t2.context.count("Owner response:"), 1)
                code, listing = hub.call(
                    "GET", "/api/auth-requests", tok=W2)
                self.assertEqual(
                    listing["requests"][0]["status"], "approved")
                types = [e["type"]
                         for e in q2.events(limit=100)]
                self.assertIn("task_resumed", types)
                self.assertIn("auth_approved", types)
                code, env = hub.call(
                    "POST", "/api/claim", {"worker": "muse-2"}, W2)
                self.assertEqual(code, 200, env)
                self.assertTrue(env["task"]["authorized"])
            finally:
                hub.close()


class ClaimReplayAndAuditOutbox(unittest.TestCase):
    """v0.7.77: claim replays approving; auth_requested outbox."""

    def test_claim_replays_approving_and_audit_exactly_once(self):
        with tempfile.TemporaryDirectory() as d:
            path = f"{d}/hub.db"
            store = SQLiteStore(path)
            q = TaskQueue()
            t = parked_member_task(q)
            store.save(q)
            hub = Hub(queue=q, store=store)
            try:
                # Crash window simulated AFTER startup: request +
                # approval commit in extras, no event, no resume.
                ex = ExtrasStore(path)
                rec, _ = ex.auth_request("example.com", "muse-2", t.id)
                self.assertTrue(rec["request_id"].startswith(
                    "auth-req:example.com:"))
                self.assertFalse(rec["audit_recorded"])
                ex.auth_approve(["example.com"])
                self.assertEqual(t.status.value, "input_required")
                # Pending query unifies pending+approving: replay on
                # GET settles it, so assert via a fresh approving
                # record below instead; claim must resume + claim.
                code, env = hub.call(
                    "POST", "/api/claim", {"worker": "muse-2"}, W2)
                self.assertEqual(code, 200, env)
                self.assertEqual(env["task"]["id"], t.id)
                self.assertTrue(env["task"]["authorized"])
                evs = [e for e in q.events(limit=100)
                       if e["type"] == "auth_requested"]
                self.assertEqual(len(evs), 1)
                self.assertEqual(evs[0]["detail"]["request_id"],
                                 rec["request_id"])
                # Replay again (list + claim): no duplicate audit.
                hub.call("GET", "/api/auth-requests", tok=W2)
                hub.call("POST", "/api/claim",
                         {"worker": "muse-2"}, W2)
                evs = [e for e in q.events(limit=100)
                       if e["type"] == "auth_requested"]
                self.assertEqual(len(evs), 1)
                listing = ex.auth_list()
                self.assertTrue(
                    listing["requests"][0]["audit_recorded"])
                self.assertEqual(listing["pending"], [])
            finally:
                hub.close()


if __name__ == "__main__":
    unittest.main()
