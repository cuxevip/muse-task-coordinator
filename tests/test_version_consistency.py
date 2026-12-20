"""v0.7.93: script checks workers vs GitHub VERSION (ETag)."""
import importlib.util
import json
import os
import pathlib
import tempfile
import unittest

ROOT = os.path.join(os.path.dirname(__file__), "..")
spec = importlib.util.spec_from_file_location(
    "vc", os.path.join(ROOT, "scripts", "version-consistency.py"))
vc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vc)

W = [{"name": "muse-2", "online": True, "version": "0.7.91"},
     {"name": "muse-3", "online": True, "version": "0.7.93"},
     {"name": "muse-4", "online": False, "version": "0.7.90"},
     {"name": "muse-5", "online": True, "meta": {}}]
WANTED = ["muse-2", "muse-3", "muse-4", "muse-5"]


class TestPlan(unittest.TestCase):
    def test_only_online_mismatch(self):
        self.assertEqual(
            vc.plan(W, "0.7.93", WANTED, {}, 1000, 24),
            [("muse-2", "0.7.91")])

    def test_include_offline(self):
        self.assertEqual(
            vc.plan(W, "0.7.93", WANTED, {}, 1000, 24, True),
            [("muse-2", "0.7.91"), ("muse-4", "0.7.90")])

    def test_dedupe_until_rearm(self):
        state = {"dispatched": {"muse-2": {
            "version": "0.7.93", "at": 1000}}}
        self.assertEqual(
            vc.plan(W, "0.7.93", WANTED, state, 2000, 24), [])
        self.assertEqual(
            vc.plan(W, "0.7.93", WANTED, state,
                    1000 + 25 * 3600, 24),
            [("muse-2", "0.7.91")])


class TestGithub(unittest.TestCase):
    def test_etag_304_reuses_cache(self):
        state = {}
        seen = []

        def opener(method, url, token=None, body=None,
                   headers=None):
            seen.append(headers or {})
            if len(seen) == 1:
                return 200, {"ETag": '"e1"'}, b"0.7.93\n"
            return 304, {}, b""

        self.assertEqual(
            vc.github_version("a/b", state, opener),
            ("0.7.93", 200))
        self.assertEqual(state["etag"], '"e1"')
        self.assertEqual(
            vc.github_version("a/b", state, opener),
            ("0.7.93", 304))
        self.assertEqual(seen[1]["If-None-Match"], '"e1"')

    def test_bad_version_no_dispatch_target(self):
        def opener(*a, **k):
            return 200, {}, b"not-a-version"
        with self.assertRaises(vc.Fail):
            vc.github_version("a/b", {}, opener)

    def test_304_bad_cache_self_heals(self):
        state = {"version": "junk", "etag": '"e0"'}
        calls = []
        def opener(method, url, token=None, body=None,
                   headers=None):
            calls.append(headers or {})
            if "If-None-Match" in (headers or {}):
                return 304, {}, b""
            return 200, {"ETag": '"e2"'}, b"0.7.93\n"
        # bad cached version: no If-None-Match sent at all
        self.assertEqual(vc.github_version("a/b", state, opener),
                         ("0.7.93", 200))
        self.assertNotIn("If-None-Match", calls[0])

    def test_leading_zero_and_double_v_rejected(self):
        self.assertIsNone(vc.parse_version("0.07.93"))
        self.assertIsNone(vc.parse_version("vv0.7.93"))
        self.assertEqual(vc.parse_version("v0.7.93"), "0.7.93")


class TestValidate(unittest.TestCase):
    def test_duplicate_name_fails(self):
        with self.assertRaises(vc.Fail):
            vc.validate_workers({"workers": [
                {"name": "muse-2"}, {"name": "muse-2"}]})

    def test_bad_at_and_skew_fail(self):
        for at in (True, "x", -1):
            state = {"dispatched": {"muse-2": {
                "version": "0.7.93", "at": at}}}
            with self.assertRaises(vc.Fail):
                vc.plan(W, "0.7.93", WANTED, state, 1000, 24)
        state = {"dispatched": {"muse-2": {
            "version": "0.7.93", "at": 1000 + 8 * 86400}}}
        with self.assertRaises(vc.Fail):
            vc.plan(W, "0.7.93", WANTED, state, 1000, 24)

    def test_corrupt_state_fails_closed(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "s.json")
            pathlib.Path(p).write_text("{bad")
            with self.assertRaises(vc.Fail):
                vc.load_state(p)
            self.assertEqual(pathlib.Path(p).read_text(), "{bad")


class TestMain(unittest.TestCase):
    def test_dispatch_once_then_silent(self):
        posts = []

        def opener(method, url, token=None, body=None,
                   headers=None):
            if "api.github.com" in url:
                return 200, {"ETag": '"e1"'}, b"0.7.93\n"
            if url.endswith("/api/workers"):
                return 200, {}, json.dumps(
                    {"workers": W}).encode()
            posts.append(body)
            return 201, {}, b"{}"

        with tempfile.TemporaryDirectory() as d:
            env = {"OWNER_TOKEN": "t",
                   "VERSION_CONSISTENCY_STATE":
                       os.path.join(d, "s.json")}
            old = {k: os.environ.get(k) for k in env}
            os.environ.update(env)
            try:
                self.assertEqual(
                    vc.main([], opener=opener, now=1000), 0)
                self.assertEqual(
                    vc.main([], opener=opener, now=2000), 0)
            finally:
                for k, v in old.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v
        self.assertEqual(len(posts), 1)
        self.assertEqual(posts[0]["assigned_worker"], "muse-2")
        self.assertEqual(posts[0]["idempotency_key"],
                         "ghupdate:0.7.93:muse-2")


if __name__ == "__main__":
    unittest.main()
