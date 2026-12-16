"""Pairing-code enrollment (v0.7.46), Python hub."""
import json
import os
import re
import sqlite3
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

sys.path.insert(0, ".")
from coordinator import TaskQueue
from coordinator.enroll import EnrollStore, normalize_code
from coordinator.store import SQLiteStore
from coordinator.web import make_handler

OWNER = "owner-token-0123456789abcdef0123456789"
ENV_WORKER = "env-worker-token-0123456789abcdef0123"
CODE_RE = re.compile(r"^[0-9A-HJKMNP-TV-Z]{4}-[0-9A-HJKMNP-TV-Z]{4}$")


class Hub:
    def __init__(self, **kw):
        self.queue = kw.pop("queue", TaskQueue())
        self.srv = ThreadingHTTPServer(
            ("127.0.0.1", 0), make_handler(self.queue, **kw))
        threading.Thread(target=self.srv.serve_forever,
                         daemon=True).start()
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def call(self, method, path, obj=None, tok=None):
        req = urllib.request.Request(
            self.base + path, method=method,
            data=json.dumps(obj).encode() if obj is not None else None,
            headers={"Content-Type": "application/json",
                     **({"Authorization": "Bearer " + tok} if tok else {})})
        try:
            with urllib.request.urlopen(req) as r:
                raw = r.read()
                return r.status, json.loads(raw or b"{}"), raw.decode()
        except urllib.error.HTTPError as e:
            raw = e.read()
            return e.code, json.loads(raw or b"{}"), raw.decode()

    def create(self, worker="muse-2", **kw):
        status, body, _ = self.call(
            "POST", "/api/enroll/codes", {"worker": worker, **kw}, OWNER)
        assert status == 201, body
        return body

    def redeem(self, code, worker="muse-2"):
        return self.call("POST", "/api/enroll",
                         {"code": code, "worker": worker})

    def close(self):
        self.srv.shutdown(); self.srv.server_close()


class TestEnrollHttp(unittest.TestCase):
    def setUp(self):
        self.hub = Hub(owner_token=OWNER)

    def tearDown(self):
        self.hub.close()

    def test_create_requires_owner_and_validates(self):
        hub = self.hub
        self.assertEqual(hub.call(
            "POST", "/api/enroll/codes", {"worker": "muse-2"})[0], 401)
        for body in ({"worker": "bad name!"}, {"worker": "owner"},
                     {"worker": "muse-2", "ttl_minutes": 0},
                     {"worker": "muse-2", "ttl_minutes": 99999},
                     {"worker": "muse-2", "max_concurrency": 99},
                     {"worker": "muse-2", "capabilities": [42]}):
            status, out, _ = hub.call(
                "POST", "/api/enroll/codes", body, OWNER)
            self.assertEqual(status, 400, (body, out))
        made = hub.create()
        self.assertRegex(made["code"], CODE_RE)
        self.assertEqual(made["worker"], "muse-2")
        # default ttl 30 minutes
        import time
        self.assertAlmostEqual(made["expires_at"] - time.time(),
                               1800, delta=60)

    def test_redeem_whoami_reuse_and_generic_refusals(self):
        hub = self.hub
        code = hub.create()["code"]
        # wrong code, wrong worker, unknown worker: identical refusal
        refusals = [hub.redeem("AAAA-AAAA"),
                    hub.redeem(code, "muse-3"),
                    hub.redeem("BBBB-BBBB", "no-such-worker")]
        for status, body, _ in refusals:
            self.assertEqual(status, 401)
            self.assertEqual(body, {"error":
                                    "invalid or expired pairing code"})
        # lowercase / ungrouped spelling redeems
        status, body, _ = hub.redeem(code.lower().replace("-", ""))
        self.assertEqual(status, 200, body)
        self.assertGreaterEqual(len(body["token"]), 32)
        self.assertIn("vault", body["hint"])
        status, me, _ = hub.call("GET", "/api/whoami", tok=body["token"])
        self.assertEqual((status, me["role"], me["name"]),
                         (200, "worker", "muse-2"))
        # single use
        self.assertEqual(hub.redeem(code)[0], 401)
        # enrolled worker is not owner
        self.assertEqual(hub.call(
            "POST", "/api/enroll/codes", {"worker": "muse-9"},
            body["token"])[0], 403)
        self.assertEqual(hub.call(
            "GET", "/api/enroll/status", tok=body["token"])[0], 403)

    def test_new_code_supersedes_old_and_reenroll_replaces_token(self):
        hub = self.hub
        first = hub.create()["code"]
        second = hub.create()["code"]
        self.assertEqual(hub.redeem(first)[0], 401)  # superseded
        _, body, _ = hub.redeem(second)
        old_token = body["token"]
        _, body, _ = hub.redeem(hub.create()["code"])
        new_token = body["token"]
        self.assertNotEqual(old_token, new_token)
        self.assertEqual(hub.call(
            "GET", "/api/whoami", tok=old_token)[0], 401)
        self.assertEqual(hub.call(
            "GET", "/api/whoami", tok=new_token)[0], 200)

    def test_status_events_and_board_hide_secrets(self):
        hub = self.hub
        made = hub.create(capabilities=["coding"], max_concurrency=8)
        _, body, _ = hub.redeem(made["code"])
        token = body["token"]
        status, out, raw = hub.call(
            "GET", "/api/enroll/status", tok=OWNER)
        self.assertEqual(status, 200)
        self.assertEqual(out["codes"][0]["state"], "used")
        self.assertTrue(out["codes"][0]["used"])
        self.assertEqual(out["enrolled"][0]["worker"], "muse-2")
        self.assertEqual(out["enrolled"][0]["capabilities"], ["coding"])
        self.assertEqual(out["enrolled"][0]["max_concurrency"], 8)
        self.assertNotIn(token, raw)
        self.assertNotIn(made["code"].replace("-", ""), raw)
        _, events, raw = hub.call("GET", "/api/events", tok=OWNER)
        types = [e["type"] for e in events["events"]]
        for want in ("enroll_code_created", "enroll_redeemed"):
            self.assertIn(want, types)
        self.assertNotIn(token, raw)
        self.assertNotIn(made["code"], raw)
        req = urllib.request.Request(
            hub.base + "/", headers={"Authorization": "Bearer " + OWNER})
        with urllib.request.urlopen(req) as r:
            board = r.read().decode()
        for needle in ("id=enroll", "createSwitchPackage",
                       "loadEnrollStatus", "enroll-code"):
            self.assertIn(needle, board)
        self.assertNotIn(token, board)

    def test_caps_ceiling_and_impersonation_gate(self):
        hub = self.hub
        _, body, _ = hub.redeem(
            hub.create(capabilities=["coding"])["code"])
        token = body["token"]
        # naming another worker is refused, like an env identity
        self.assertEqual(hub.call(
            "POST", "/api/claim", {"worker": "muse-3"}, token)[0], 403)
        # declared caps clamp to the enrolled ceiling
        status, card, _ = hub.call(
            "POST", "/api/workers",
            {"worker": "muse-2",
             "capabilities": ["coding", "research"]}, token)
        self.assertEqual(status, 201, card)
        self.assertNotIn("research", card["capabilities"])
        self.assertIn("coding", card["capabilities"])


class TestEnrollEnvCoexistence(unittest.TestCase):
    def test_env_token_survives_enrollment_and_reenrollment(self):
        hub = Hub(owner_token=OWNER, worker_tokens=json.dumps(
            {"muse-2": {"token": ENV_WORKER}}))
        try:
            _, body, _ = hub.redeem(hub.create()["code"])
            enrolled = body["token"]
            for tok in (ENV_WORKER, enrolled):
                self.assertEqual(hub.call(
                    "GET", "/api/whoami", tok=tok)[0], 200)
            _, body, _ = hub.redeem(hub.create()["code"])
            self.assertEqual(hub.call(
                "GET", "/api/whoami", tok=enrolled)[0], 401)
            self.assertEqual(hub.call(
                "GET", "/api/whoami", tok=body["token"])[0], 200)
            # env token still works after re-enrollment
            self.assertEqual(hub.call(
                "GET", "/api/whoami", tok=ENV_WORKER)[0], 200)
        finally:
            hub.close()


class TestEnrollRateLimit(unittest.TestCase):
    def test_five_failures_lock_out_even_the_right_code(self):
        hub = Hub(owner_token=OWNER)
        try:
            code = hub.create()["code"]
            for _ in range(5):
                self.assertEqual(hub.redeem("AAAA-AAAA")[0], 401)
            self.assertEqual(hub.redeem(code)[0], 429)
        finally:
            hub.close()

    def test_ten_attempts_per_minute(self):
        hub = Hub(owner_token=OWNER)
        try:
            # 4 failures + success resets the failure streak, twice:
            # 10 attempts inside a minute, the 11th is rate-limited
            # even though it presents a valid code.
            for _ in range(2):
                for _ in range(4):
                    self.assertEqual(hub.redeem("AAAA-AAAA")[0], 401)
                self.assertEqual(
                    hub.redeem(hub.create()["code"])[0], 200)
            self.assertEqual(hub.redeem(hub.create()["code"])[0], 429)
        finally:
            hub.close()


class TestEnrollPersistence(unittest.TestCase):
    def test_restart_keeps_enrolled_token_and_expiry_refuses(self):
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "hub.db")
            store = SQLiteStore(path)
            hub = Hub(queue=store.load(), store=store, owner_token=OWNER)
            try:
                code = hub.create()["code"]
                # force expiry in the stored record
                db = sqlite3.connect(path)
                db.execute("UPDATE enroll_codes SET expires_at=0")
                db.commit(); db.close()
                self.assertEqual(hub.redeem(code)[0], 401)
                _, body, _ = hub.redeem(hub.create()["code"])
                token = body["token"]
            finally:
                hub.close(); store.close()
            # new process shape: fresh queue/store/handler, same DB
            store2 = SQLiteStore(path)
            hub2 = Hub(queue=store2.load(), store=store2,
                       owner_token=OWNER)
            try:
                status, me, _ = hub2.call(
                    "GET", "/api/whoami", tok=token)
                self.assertEqual((status, me["name"]), (200, "muse-2"))
                status, out, _ = hub2.call(
                    "GET", "/api/enroll/status", tok=OWNER)
                # newest first; the expired code was then
                # superseded by minting its replacement
                self.assertEqual(
                    [c["state"] for c in out["codes"]],
                    ["used", "superseded"])
            finally:
                hub2.close(); store2.close()
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)


class TestPreauthClaim(unittest.TestCase):
    def setUp(self):
        self.hub = Hub(owner_token=OWNER)
    def tearDown(self):
        self.hub.close()
    def test_claim_window_once_revoke_and_status(self):
        hub = self.hub
        # no window -> generic refusal; preauthorize is owner-only
        self.assertEqual(hub.call("POST", "/api/enroll/claim",
                                  {"worker": "muse-2"})[0], 403)
        self.assertEqual(hub.call("POST", "/api/enroll/preauthorize",
                                  {"worker": "muse-2"})[0], 401)
        status, body, _ = hub.call(
            "POST", "/api/enroll/preauthorize",
            {"worker": "muse-2", "ttl_minutes": 1440,
             "require_code": True}, OWNER)
        self.assertEqual(status, 201, body)
        claim_code = body["claim_code"]
        self.assertRegex(
            claim_code,
            r"^[0-9A-HJKMNP-TV-Z]{4}(-[0-9A-HJKMNP-TV-Z]{4}){3}$")
        status, out, raw = hub.call("GET", "/api/enroll/status",
                                    tok=OWNER)
        self.assertEqual(out["preauth"][0]["state"], "pending")
        self.assertNotIn(claim_code, raw)  # hash only, never re-shown
        # old codeless claim and a wrong code: same generic 403
        for payload in ({"worker": "muse-2"},
                        {"worker": "muse-2",
                         "claim_code": "AAAA-AAAA-AAAA-AAAA"}):
            status, out, _ = hub.call("POST", "/api/enroll/claim",
                                      payload)
            self.assertEqual(status, 403)
            self.assertEqual(out, {"error": "invalid or expired "
                                            "preauthorization claim"})
        # claim once with the code, token works, second refused
        status, body, _ = hub.call(
            "POST", "/api/enroll/claim",
            {"worker": "muse-2", "claim_code": claim_code})
        self.assertEqual(status, 200, body)
        token = body["token"]
        self.assertGreaterEqual(len(token), 32)
        status, me, _ = hub.call("GET", "/api/whoami", tok=token)
        self.assertEqual((status, me["name"]), (200, "muse-2"))
        self.assertEqual(hub.call(
            "POST", "/api/enroll/claim",
            {"worker": "muse-2", "claim_code": claim_code})[0], 403)
        # revoke closes an unclaimed window
        _, pre3, _ = hub.call("POST", "/api/enroll/preauthorize",
                              {"worker": "muse-3", "ttl_minutes": 60, "require_code": True},
                              OWNER)
        status, body, _ = hub.call(
            "POST", "/api/enroll/preauthorize/revoke",
            {"worker": "muse-3"}, OWNER)
        self.assertTrue(body["revoked"])
        self.assertEqual(hub.call(
            "POST", "/api/enroll/claim",
            {"worker": "muse-3",
             "claim_code": pre3["claim_code"]})[0], 403)
        # switch-package claim mode embeds the one-time claim code
        status, pkg, _ = hub.call(
            "POST", "/api/enroll/switch-package",
            {"worker": "muse-4", "hub_url": hub.base,
             "mode": "claim", "ttl_minutes": 1440,
             "require_code": True}, OWNER)
        self.assertEqual(status, 201, pkg)
        self.assertEqual(pkg["mode"], "claim")
        self.assertRegex(
            pkg["code"],
            r"^[0-9A-HJKMNP-TV-Z]{4}(-[0-9A-HJKMNP-TV-Z]{4}){3}$")
        self.assertIn("--claim --claim-code " + pkg["code"],
                      pkg["command"])
        self.assertEqual(hub.call("POST", "/api/enroll/claim",
                                  {"worker": "muse-4"})[0], 403)
        # the code field spelling is accepted too
        self.assertEqual(hub.call(
            "POST", "/api/enroll/claim",
            {"worker": "muse-4", "code": pkg["code"]})[0], 200)


class TestIdempotentClaim(unittest.TestCase):
    """Lost claim response (deploy 502/503): same client token
    hash retries idempotently; a different hash is refused."""

    def test_claim_same_hash_retry_other_hash_refused(self):
        import hashlib
        store = EnrollStore()
        store.preauthorize("muse-6", 30, None, 5, now=1000.0,
                           no_code=True)
        token = "a" * 64
        th = hashlib.sha256(token.encode()).hexdigest()
        got, spec = store.claim("muse-6", now=1001.0,
                                token_hash=th)
        self.assertEqual(got, "")  # client already holds token
        self.assertEqual(
            store.principal_for_token(token, now=1002.0)[0], "muse-6")
        # retry after lost response, even past window expiry
        got, spec = store.claim("muse-6", now=99999.0,
                                token_hash=th)
        self.assertEqual(got, "")
        self.assertTrue(spec["idempotent"])
        other = hashlib.sha256(b"b" * 64).hexdigest()
        got, reason = store.claim("muse-6", now=1002.0,
                                  token_hash=other)
        self.assertIsNone(got)
        self.assertEqual(reason, "already_claimed")
        got, reason = store.claim("muse-6", now=1002.0,
                                  token_hash="not-a-hash")
        self.assertIsNone(got)


class TestEnrollStoreUnit(unittest.TestCase):
    def test_expiry_and_confusable_spelling(self):
        store = EnrollStore()
        code, expires = store.create_code("muse-2", 30, None, 5,
                                          now=1000.0)
        token, reason = store.redeem(code, "muse-2", now=expires)
        self.assertIsNone(token)
        self.assertEqual(reason, "expired")
        # Crockford confusables normalize to the same code
        self.assertEqual(normalize_code("o1l0-oooo"), "01100000")
        self.assertIsNone(normalize_code("UUUU-UUUU"))
        self.assertIsNone(normalize_code("SHORT"))


if __name__ == "__main__":
    unittest.main()
