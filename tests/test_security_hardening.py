"""Security-audit fixes H1/H2/H4/H6 + M4/M8/M9 (Python hub).

H1 preauth claim needs a one-time claim code; H2 revoke voids
preauth/pairing codes and releases locks; H4 env identities may
not use reserved names; H6 hub_url validation + shell quoting;
M4 schedule prompts are secret-scanned; M8 CSP form-action
'self' (logout works); M9 non-ASCII download filenames.
"""
import json
import os
import re
import shlex
import sqlite3
import sys
import tempfile
import unittest
import urllib.parse
import urllib.request

sys.path.insert(0, ".")
from coordinator.enroll import (EnrollStore, switch_package,
                               validate_hub_url)
from coordinator.extras import ExtrasStore
from coordinator.identity import parse_worker_tokens
from tests.test_enroll import Hub, OWNER, ENV_WORKER

CLAIM_RE = re.compile(
    r"^[0-9A-HJKMNP-TV-Z]{4}(-[0-9A-HJKMNP-TV-Z]{4}){3}$")
WRONG = "AAAA-AAAA-AAAA-AAAA"


class TestClaimCodeStore(unittest.TestCase):
    def test_code_format_hash_only_and_rotation(self):
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "hub.db")
            store = EnrollStore(path)
            _, code = store.preauthorize("muse-2", 30, None, 5)
            self.assertRegex(code, CLAIM_RE)
            with open(path, "rb") as f:
                raw = f.read()
            self.assertNotIn(code.encode(), raw)
            self.assertNotIn(code.replace("-", "").encode(), raw)
            # no code / wrong code / malformed: all refused
            for bad in (None, "", WRONG, "short", 12345):
                token, reason = store.claim("muse-2", bad)
                self.assertIsNone(token, bad)
                self.assertEqual(reason, "invalid_claim_code")
            # re-preauthorize rotates: old code dies, new one works
            _, code2 = store.preauthorize("muse-2", 30, None, 5)
            self.assertIsNone(store.claim("muse-2", code)[0])
            token, spec = store.claim(
                "muse-2", code2.lower().replace("-", ""))
            self.assertTrue(token)
            self.assertEqual(spec["worker"], "muse-2")
            # single use
            self.assertIsNone(store.claim("muse-2", code2)[0])

    def test_old_db_migration_fails_closed(self):
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "hub.db")
            db = sqlite3.connect(path)
            db.execute(
                "CREATE TABLE enroll_preauth(worker TEXT PRIMARY KEY,"
                " capabilities TEXT, max_concurrency INTEGER NOT NULL,"
                " created_at REAL NOT NULL, expires_at REAL NOT NULL,"
                " claimed_at REAL, revoked_at REAL)")
            db.execute(
                "INSERT INTO enroll_preauth VALUES"
                "('muse-2',NULL,5,0,9999999999,NULL,NULL)")
            db.commit(); db.close()
            store = EnrollStore(path)  # ALTER adds claim_code_hash
            cols = {r[1] for r in store._db.execute(
                "PRAGMA table_info(enroll_preauth)")}
            self.assertIn("claim_code_hash", cols)
            # pre-upgrade window has no code: cannot be claimed
            self.assertIsNone(store.claim("muse-2", WRONG)[0])
            self.assertIsNone(store.claim("muse-2")[0])
            # owner re-preauthorizes -> claimable with the new code
            _, code = store.preauthorize("muse-2", 30, None, 5)
            self.assertTrue(store.claim("muse-2", code)[0])


class TestClaimLockoutHttp(unittest.TestCase):
    def test_wrong_claim_codes_lock_out(self):
        hub = Hub(owner_token=OWNER)
        try:
            _, pre, _ = hub.call("POST", "/api/enroll/preauthorize",
                                 {"worker": "muse-2"}, OWNER)
            for _ in range(5):
                self.assertEqual(hub.call(
                    "POST", "/api/enroll/claim",
                    {"worker": "muse-2", "claim_code": WRONG})[0],
                    403)
            # even the right code is locked out now
            self.assertEqual(hub.call(
                "POST", "/api/enroll/claim",
                {"worker": "muse-2",
                 "claim_code": pre["claim_code"]})[0], 429)
        finally:
            hub.close()


class TestRevokeThorough(unittest.TestCase):
    def test_revoke_voids_preauth_code_and_locks(self):
        hub = Hub(owner_token=OWNER)
        try:
            _, body, _ = hub.redeem(hub.create()["code"])
            token = body["token"]
            # pending preauth + unused pairing code + a held lock
            _, pre, _ = hub.call("POST", "/api/enroll/preauthorize",
                                 {"worker": "muse-2"}, OWNER)
            unused = hub.create()["code"]
            self.assertEqual(hub.call(
                "POST", "/api/locks/claim",
                {"resource": "src/a.py", "worker": "muse-2"},
                token)[0], 200)
            status, out, _ = hub.call(
                "POST", "/api/enroll/revoke", {"worker": "muse-2"},
                OWNER)
            self.assertEqual(status, 200)
            self.assertTrue(out["revoked"])
            self.assertTrue(out["preauth_revoked"])
            self.assertEqual(out["codes_revoked"], 1)
            self.assertFalse(out["env_token_still_valid"])
            self.assertEqual(out["locks_released"], 1)
            # no resurrection: token dead, claim/redeem refused,
            # lock gone
            self.assertEqual(hub.call(
                "GET", "/api/whoami", tok=token)[0], 401)
            self.assertEqual(hub.call(
                "POST", "/api/enroll/claim",
                {"worker": "muse-2",
                 "claim_code": pre["claim_code"]})[0], 403)
            self.assertEqual(hub.redeem(unused)[0], 401)
            _, locks, _ = hub.call("GET", "/api/locks", tok=OWNER)
            self.assertEqual(locks["locks"], [])
        finally:
            hub.close()

    def test_revoke_reports_env_token_still_valid(self):
        hub = Hub(owner_token=OWNER, worker_tokens=json.dumps(
            {"muse-2": {"token": ENV_WORKER}}))
        try:
            _, body, _ = hub.redeem(hub.create()["code"])
            enrolled = body["token"]
            _, out, _ = hub.call("POST", "/api/enroll/revoke",
                                 {"worker": "muse-2"}, OWNER)
            self.assertTrue(out["revoked"])
            self.assertTrue(out["env_token_still_valid"])
            self.assertEqual(hub.call(
                "GET", "/api/whoami", tok=enrolled)[0], 401)
            # env token really does still work (operator must
            # remove it from COORDINATOR_WORKER_TOKENS)
            self.assertEqual(hub.call(
                "GET", "/api/whoami", tok=ENV_WORKER)[0], 200)
        finally:
            hub.close()

    def test_release_all_unit(self):
        st = ExtrasStore()
        st.claim_lock("a", "muse-2", now=1000)
        st.claim_lock("b", "muse-2", now=1000)
        st.claim_lock("c", "muse-3", now=1000)
        self.assertEqual(st.release_all("muse-2", now=1001), 2)
        self.assertEqual([l["worker"] for l in st.list_locks(now=1001)],
                         ["muse-3"])
        self.assertEqual(st.release_all("muse-2", now=1001), 0)


class TestReservedEnvNames(unittest.TestCase):
    def test_reserved_and_case_variants_refused(self):
        for name in ("owner", "all", "system",
                     "Owner", "OWNER", "All", "SYSTEM"):
            with self.assertRaises(ValueError, msg=name) as ctx:
                parse_worker_tokens({name: "x" * 40})
            self.assertIn("reserved", str(ctx.exception))
        # ordinary names still parse
        spec = parse_worker_tokens({"muse-2": "x" * 40,
                                    "owner-2": "y" * 40})
        self.assertEqual(set(spec), {"muse-2", "owner-2"})


class TestHubUrlValidation(unittest.TestCase):
    def test_accepts(self):
        cases = {
            "https://hub.example.com": "https://hub.example.com",
            "https://hub.example.com/muse":
                "https://hub.example.com/muse",
            "https://hub.example.com/muse/":
                "https://hub.example.com/muse",
            "HTTPS://Hub.Example.COM:8443/Muse":
                "https://hub.example.com:8443/Muse",
            "http://127.0.0.1:9529": "http://127.0.0.1:9529",
            "http://localhost:8080/x": "http://localhost:8080/x",
            "http://[::1]:8080": "http://[::1]:8080",
            "https://192.168.1.10/muse": "https://192.168.1.10/muse",
        }
        for raw, want in cases.items():
            self.assertEqual(validate_hub_url(raw), want, raw)

    def test_rejects_injection_and_weak_urls(self):
        bad = [
            "http://hub.example.com",            # public http
            "http://192.168.1.10",               # LAN http
            "ftp://hub.example.com",
            "https://user:pass@hub.example.com",
            "https://hub.example.com?x=1",
            "https://hub.example.com#frag",
            "https://hub.example.com/$(id)",
            "https://hub.example.com/`id`",
            "https://hub.example.com/a b",
            "https://hub.example.com/a;id",
            "https://hub.example.com/a|id",
            "https://hub.example.com/--code",
            "https://hub.example.com/../etc",
            "https://hub.example.com/%2e%2e/etc",
            "https://hub_example.com",
            "https://-bad.example.com",
            "https://bad-.example.com",
            "https://999.1.1.1",
            "https://hub.example.com:99999",
            "https://hub.example.com:0",
            "https://hub.example.com:",
            "https://hub.example.com:8x",
            "https://hub.example.com\\@evil.example",
            "//hub.example.com",
            "hub.example.com",
            "", None, 42,
        ]
        for raw in bad:
            with self.assertRaises(ValueError, msg=repr(raw)):
                validate_hub_url(raw)

    def test_client_config_and_switch_package_reject(self):
        hub = Hub(owner_token=OWNER)
        try:
            for url in ("http://hub.example.com",
                        "https://hub.example.com/$(id)"):
                self.assertEqual(hub.call(
                    "POST", "/api/client-config",
                    {"hub_url": url}, OWNER)[0], 400, url)
                self.assertEqual(hub.call(
                    "POST", "/api/enroll/switch-package",
                    {"worker": "muse-2", "hub_url": url},
                    OWNER)[0], 400, url)
            status, cfg, _ = hub.call(
                "POST", "/api/client-config",
                {"hub_url": "https://hub.example.com/muse"}, OWNER)
            self.assertEqual((status, cfg["hub_url"]),
                             (200, "https://hub.example.com/muse"))
        finally:
            hub.close()

    def test_switch_package_shell_quoting(self):
        evil_worker = "x;id"
        evil_url = "https://h.example/$(id)"
        evil_code = "A B;id"
        pkg = switch_package(evil_worker, evil_url, evil_code,
                             9999999999, mode="claim")
        argv = shlex.split(pkg["command"])
        # each evil value survives as exactly one argv word
        self.assertEqual(argv[argv.index("--hub") + 1], evil_url)
        self.assertEqual(argv[argv.index("--claim-code") + 1],
                         evil_code)
        self.assertEqual(argv[argv.index("--worker") + 1],
                         evil_worker)
        self.assertNotIn("id", argv)
        for mode, code in (("pairing", evil_code), ("host", None)):
            pkg = switch_package(evil_worker, evil_url, code,
                                 9999999999, mode=mode)
            argv = shlex.split(pkg["command"])
            self.assertEqual(argv[argv.index("--hub") + 1], evil_url)
            self.assertEqual(argv[argv.index("--worker") + 1],
                             evil_worker)
        with self.assertRaises(ValueError):
            switch_package("muse-2", "https://h.example", None,
                           9999999999, mode="claim")


class TestScheduleSecretScan(unittest.TestCase):
    def test_owner_token_in_prompt_refused(self):
        hub = Hub(owner_token=OWNER)
        try:
            status, out, _ = hub.call(
                "POST", "/api/schedules",
                {"title": "巡检",
                 "prompt": "use token " + OWNER,
                 "interval_minutes": 60}, OWNER)
            self.assertEqual(status, 422, out)
            _, out, _ = hub.call("GET", "/api/schedules", tok=OWNER)
            self.assertEqual(out["schedules"], [])
            status, _, _ = hub.call(
                "POST", "/api/schedules",
                {"title": "巡检", "prompt": "查健康",
                 "interval_minutes": 60}, OWNER)
            self.assertEqual(status, 201)
        finally:
            hub.close()


class TestBoardCspAndDownload(unittest.TestCase):
    def test_form_action_self(self):
        hub = Hub(owner_token=OWNER)
        try:
            req = urllib.request.Request(
                hub.base + "/",
                headers={"Authorization": "Bearer " + OWNER})
            with urllib.request.urlopen(req) as r:
                csp = r.headers["Content-Security-Policy"]
                body = r.read().decode()
            self.assertIn("form-action 'self'", csp)
            self.assertNotIn("form-action 'none'", csp)
            self.assertIn("action=/logout", body)
        finally:
            hub.close()

    def test_chinese_filename_download(self):
        hub = Hub(owner_token=OWNER)
        try:
            name = "中文报告 final.pdf"
            qs = urllib.parse.urlencode(
                {"from": "owner", "to": "all", "name": name})
            req = urllib.request.Request(
                hub.base + "/api/files?" + qs, method="POST",
                data=b"hello-file",
                headers={"Authorization": "Bearer " + OWNER,
                         "Content-Type": "application/octet-stream"})
            with urllib.request.urlopen(req) as r:
                self.assertEqual(r.status, 201)
                fid = json.loads(r.read())["file"]["id"]
            req = urllib.request.Request(
                hub.base + f"/api/files/{fid}",
                headers={"Authorization": "Bearer " + OWNER})
            with urllib.request.urlopen(req) as r:
                self.assertEqual(r.status, 200)
                disp = r.headers["Content-Disposition"]
                self.assertEqual(r.read(), b"hello-file")
            self.assertIn("filename*=UTF-8''", disp)
            self.assertIn(urllib.parse.quote(name, safe=""), disp)
            disp.encode("latin-1")  # header-safe, no crash
        finally:
            hub.close()


if __name__ == "__main__":
    unittest.main()
