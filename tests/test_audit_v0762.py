"""v0.7.62 audit remediation regressions (muse-3 audit).

H1 enrolled-token expiry, H2 helper origin pin, H3 principal
binding (shared cannot impersonate bound identities), claim
idempotency, file-audience ACL, register ceilings, task_hash,
HSTS, unauthenticated GET / + HEAD consistency, own UA,
poll-hub http.client shadowing.
"""
import importlib.util
import json
import os
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request

sys.path.insert(0, ".")
from coordinator.enroll import EnrollStore
from coordinator.protocol import task_hash, authorization_info
from coordinator.queue import TaskQueue
from tests.test_enroll import Hub, OWNER

SHARED = "shared-token-0123456789abcdef0123456789"
W2 = "worker2-token-0123456789abcdef012345678"
W3 = "worker3-token-0123456789abcdef012345678"


def load_script(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestTokenExpiry(unittest.TestCase):
    def test_new_token_expires_legacy_grace(self):
        store = EnrollStore()
        store.preauthorize("muse-2", 30, None, 5, no_code=True)
        token, spec = store.claim("muse-2", now=1000.0)
        self.assertAlmostEqual(spec["token_expires_at"],
                               1000 + 180 * 86400)
        self.assertIsNotNone(store.principal_for_token(token, now=2000))
        self.assertIsNone(store.principal_for_token(
            token, now=1000 + 181 * 86400))
        # legacy NULL expiry keeps working (no sudden lockout)
        store._db.execute(
            "UPDATE enroll_workers SET token_expires_at=NULL")
        store._db.commit()
        self.assertIsNotNone(store.principal_for_token(
            token, now=1000 + 3650 * 86400))

    def test_whoami_reports_expiry(self):
        hub = Hub(owner_token=OWNER)
        try:
            _, body, _ = hub.redeem(hub.create()["code"])
            status, me, _ = hub.call("GET", "/api/whoami",
                                     tok=body["token"])
            self.assertEqual(status, 200)
            self.assertGreater(me["token_expires"], time.time())
            self.assertIn("re-authorize", me["token_rotation"])
        finally:
            hub.close()


class TestPrincipalBinding(unittest.TestCase):
    def test_worker_cannot_speak_as_owner_or_other(self):
        hub = Hub(owner_token=OWNER, worker_tokens=json.dumps(
            {"muse-2": W2, "muse-3": W3}))
        try:
            for body in ({"from": "owner", "to": "all", "text": "x"},
                         {"from": "muse-3", "to": "all", "text": "x"}):
                self.assertEqual(hub.call(
                    "POST", "/api/chat", body, W2)[0], 403)
            self.assertEqual(hub.call(
                "POST", "/api/chat",
                {"from": "muse-2", "to": "all", "text": "hi"},
                W2)[0], 201)
            # claim/register as another worker refused
            self.assertEqual(hub.call(
                "POST", "/api/claim", {"worker": "muse-3"}, W2)[0],
                403)
        finally:
            hub.close()

    def test_shared_cannot_impersonate_enrolled(self):
        hub = Hub(owner_token=OWNER, token=SHARED)
        try:
            _, body, _ = hub.redeem(hub.create()["code"])
            # shared token naming the enrolled worker: refused
            self.assertEqual(hub.call(
                "POST", "/api/chat",
                {"from": "muse-2", "to": "all", "text": "x"},
                SHARED)[0], 403)
            self.assertEqual(hub.call(
                "POST", "/api/claim", {"worker": "muse-2"},
                SHARED)[0], 403)
            self.assertEqual(hub.call(
                "GET", "/api/chat/inbox?worker=muse-2",
                tok=SHARED)[0], 403)
        finally:
            hub.close()


class TestClaimIdempotency(unittest.TestCase):
    def test_concurrent_same_key_claims_only_one_task(self):
        from concurrent.futures import ThreadPoolExecutor
        q = TaskQueue()
        hub = Hub(owner_token=OWNER, worker_tokens=json.dumps(
            {"muse-2": W2}), queue=q)
        try:
            for title in ("first", "second"):
                hub.call("POST", "/api/tasks",
                         {"title": title, "prompt": "do " + title,
                          "assigned_worker": "muse-2"}, OWNER)
            body = {"worker": "muse-2", "capabilities": [],
                    "claim_idempotency_key": "poll-concurrent-1234"}
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(
                    lambda _: hub.call("POST", "/api/claim", body, W2),
                    range(2)))
            self.assertEqual([r[0] for r in results], [200, 200])
            self.assertEqual(results[0][1]["task"]["id"],
                             results[1][1]["task"]["id"])
            self.assertEqual(len([t for t in q.all()
                                  if t.status.value == "running"]), 1)
        finally:
            hub.close()

    def test_retry_replays_same_task(self):
        q = TaskQueue()
        hub = Hub(owner_token=OWNER, worker_tokens=json.dumps(
            {"muse-2": W2}), queue=q)
        try:
            for title in ("first", "second"):
                status, _, _ = hub.call(
                    "POST", "/api/tasks",
                    {"title": title, "prompt": "do " + title,
                     "assigned_worker": "muse-2"}, OWNER)
                self.assertIn(status, (200, 201))
            body = {"worker": "muse-2", "capabilities": [],
                    "claim_idempotency_key": "poll-test-12345678"}
            s1, t1, _ = hub.call("POST", "/api/claim", body, W2)
            s2, t2, _ = hub.call("POST", "/api/claim", body, W2)
            self.assertEqual((s1, s2), (200, 200))
            self.assertEqual(t1["task"]["id"], t2["task"]["id"])
            self.assertEqual(
                t1["task"]["claim_id"], t2["task"]["claim_id"])
            # a fresh key claims the second task
            body["claim_idempotency_key"] = "poll-test-87654321"
            s3, t3, _ = hub.call("POST", "/api/claim", body, W2)
            self.assertEqual(s3, 200)
            self.assertNotEqual(t3["task"]["id"], t1["task"]["id"])
            # bad key refused
            body["claim_idempotency_key"] = "x"
            self.assertEqual(hub.call(
                "POST", "/api/claim", body, W2)[0], 400)
        finally:
            hub.close()


class TestFileAudience(unittest.TestCase):
    def test_subset_message_narrows_file(self):
        hub = Hub(owner_token=OWNER, worker_tokens=json.dumps(
            {"muse-2": W2, "muse-3": W3}))
        try:
            req = urllib.request.Request(
                hub.base + "/api/files?name=a.txt&to=all",
                method="POST", data=b"secret-body",
                headers={"Content-Type": "text/plain",
                         "Authorization": "Bearer " + OWNER})
            with urllib.request.urlopen(req) as r:
                fid = json.loads(r.read())["file"]["id"]
            status, _, _ = hub.call(
                "POST", "/api/chat",
                {"from": "owner", "recipients": ["muse-2"],
                 "text": "for you", "file_ids": [fid]}, OWNER)
            self.assertEqual(status, 201)
            req = urllib.request.Request(
                hub.base + f"/api/files/{fid}",
                headers={"Authorization": "Bearer " + W2})
            with urllib.request.urlopen(req) as r:
                self.assertEqual(r.status, 200)
                self.assertEqual(r.read(), b"secret-body")
            self.assertEqual(hub.call(
                "GET", f"/api/files/{fid}", tok=W3)[0], 403)
        finally:
            hub.close()


class TestHeadersAndUnauth(unittest.TestCase):
    def test_hsts_and_json_401_and_head(self):
        hub = Hub(owner_token=OWNER)
        try:
            req = urllib.request.Request(
                hub.base + "/health",
                headers={"X-Forwarded-Proto": "https"})
            with urllib.request.urlopen(req) as r:
                self.assertIn("max-age=31536000",
                              r.headers["Strict-Transport-Security"])
            req = urllib.request.Request(
                hub.base + "/",
                headers={"Accept": "application/json"})
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req)
            self.assertEqual(ctx.exception.code, 401)
            req = urllib.request.Request(hub.base + "/",
                                         method="HEAD")
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req)
            self.assertEqual(ctx.exception.code, 401)
        finally:
            hub.close()


class TestTaskHash(unittest.TestCase):
    def test_hash_binds_content(self):
        q = TaskQueue()
        t = q.add("title", "prompt", created_by="owner",
                  assigned_worker="muse-2", acceptance="evidence")
        h1 = task_hash(t)
        self.assertEqual(len(h1), 64)
        self.assertEqual(authorization_info(t)["task_hash"], h1)
        self.assertTrue(authorization_info(t)["acceptance_present"])
        t.prompt = "swapped"
        self.assertNotEqual(task_hash(t), h1)


class TestRegisterCeilings(unittest.TestCase):
    def test_caps_and_concurrency_clamped(self):
        hub = Hub(owner_token=OWNER, worker_tokens=json.dumps(
            {"muse-2": {"token": W2, "capabilities": ["coding"],
                        "max_concurrency": 5}}))
        try:
            status, out, _ = hub.call(
                "POST", "/api/workers",
                {"worker": "muse-2",
                 "capabilities": ["coding", "admin", "worker:muse-3"],
                 "max_concurrency": 32}, W2)
            self.assertIn(status, (200, 201), out)
            card = out.get("worker") or out
            self.assertNotIn("admin", json.dumps(card))
            self.assertLessEqual(
                card.get("max_concurrency", 5), 5)
        finally:
            hub.close()


class TestHelperScripts(unittest.TestCase):
    def test_poll_hub_no_shadowing_own_ua_origin_pin(self):
        poll = load_script("poll_hub_v762", "scripts/poll-hub.py")
        self.assertTrue(poll.UA.startswith("muse-task-coordinator/"))
        self.assertNotIn("Mozilla", poll.UA)
        # IncompleteRead path: http() to a dead loopback port must
        # return (None, ...) not AttributeError from shadowing.
        status, _ = poll.http("http://127.0.0.1:1", "GET", "/health",
                              timeout=2)
        self.assertIsNone(status)
        cfg = {"pinned_hub_origin": "https://hub.example.com",
               "allowed_hub_origins": ["https://alt.example.com"]}
        self.assertTrue(poll.origin_pinned_ok(
            cfg, "https://hub.example.com/muse"))
        self.assertTrue(poll.origin_pinned_ok(
            cfg, "https://alt.example.com/muse"))
        self.assertFalse(poll.origin_pinned_ok(
            cfg, "https://evil.example.com/muse"))
        self.assertTrue(poll.origin_pinned_ok(
            {}, "https://anything.example.com/muse"))  # first pin
        self.assertNotIn("secret-token-value",
                         poll._redact("Bearer secret-token-value x"))
        self.assertLessEqual(len(poll._redact("y" * 5000)), 300)

    def test_switch_and_migrate_ua(self):
        for path in ("scripts/switch-hub.py",
                     "scripts/migrate_worker_to_vps.py"):
            with open(path, encoding="utf-8") as f:
                src = f.read()
            self.assertNotIn("Mozilla", src, path)
            self.assertIn("muse-task-coordinator/", src, path)


if __name__ == "__main__":
    unittest.main()
