"""v0.8.2: poller proxy 407 auto-refresh.

Field failure: after a VM restart the proxy credentials in the
process environ rotated, but ~/.muse-hub/proxy-env.json still
held the old ones. The watchdog relaunched the poller from the
stale cache (no MUSE_HUB_USE_ENV_PROXY in its env), every CONNECT
407'd, and only a manual restart with =1 refreshed the cache.

Fix contract:
- A proxy-env cache is itself the opt-in record: with a cache
  present, a valid https_proxy in the current environ refreshes
  and re-persists the cache and is used at once, switch or not.
- Explicit MUSE_HUB_USE_ENV_PROXY=0 is authoritative: the cache
  is never read, never refreshed, never applied.
- No cache and no =1: a stray https_proxy never opts in.
- http() on a proxy 407 refreshes from the current environ,
  rebuilds the opener, persists, and retries exactly once.
  CONNECT tunnel 407 (URLError) means the proxy refused CONNECT
  and the request never reached the hub, so replaying a claim
  POST cannot double-claim. HTTPError 407 arrived through the
  tunnel and may be origin-generated, so only GETs replay on
  it. Same proxy, =0, or no opt-in evidence: no retry.
"""
import importlib.util
import io
import os
import pathlib
import stat
import tempfile
import unittest
import urllib.error
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
OLD = "http://user:oldpass@127.0.0.1:7890"
NEW = "http://user:newpass@127.0.0.1:7890"
HUB = "https://hub.example.com/muse"


def load_poll():
    spec = importlib.util.spec_from_file_location(
        "poll_hub_v082", ROOT / "scripts/poll-hub.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class FakeResp:
    def __init__(self, status=200, body=b'{"ok": true}'):
        self.status = status
        self._body = body

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeOpener:
    """Each open() pops one outcome: exception instance to raise,
    or a FakeResp to return. Requests are recorded verbatim."""

    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.requests = []

    def open(self, req, timeout=None):
        self.requests.append(req)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


def http_407():
    return urllib.error.HTTPError(
        HUB + "/api/claim", 407, "Proxy Authentication Required",
        hdrs=None, fp=io.BytesIO(b"proxy auth required"))


def tunnel_407():
    return urllib.error.URLError(OSError(
        "Tunnel connection failed: 407 "
        "Proxy Authentication Required"))


class ProxyRefreshBase(unittest.TestCase):
    def setUp(self):
        self.mod = load_poll()
        self.tmp = tempfile.TemporaryDirectory()
        self.base = self.tmp.name
        self.mod._PROXY_ENV_BASE_DIR = self.base

    def tearDown(self):
        self.tmp.cleanup()

    def seed_cache(self, proxy=OLD):
        self.assertTrue(self.mod._persist_proxy_env(self.base, {
            "MUSE_HUB_USE_ENV_PROXY": "1", "https_proxy": proxy}))

    def cache_path(self):
        return os.path.join(self.base, "proxy-env.json")


class ChildEnvRefresh(ProxyRefreshBase):
    def test_cache_plus_fresh_environ_refreshes_without_switch(self):
        self.seed_cache()
        with mock.patch.dict(os.environ,
                             {"https_proxy": NEW}, clear=True):
            child = self.mod._child_env(self.base)
        self.assertEqual(child["MUSE_HUB_USE_ENV_PROXY"], "1")
        self.assertEqual(child["https_proxy"], NEW)
        # Cache re-persisted with the fresh credentials, still 600.
        self.assertEqual(
            self.mod._load_proxy_env(self.base)["https_proxy"], NEW)
        self.assertEqual(
            stat.S_IMODE(os.stat(self.cache_path()).st_mode), 0o600)

    def test_no_cache_no_switch_never_opts_in(self):
        with mock.patch.dict(os.environ,
                             {"https_proxy": NEW}, clear=True):
            child = self.mod._child_env(self.base)
            self.assertEqual(self.mod._refresh_proxy_env(self.base),
                             {})
            self.assertEqual(self.mod._apply_proxy_env(self.base),
                             {})
            self.assertNotIn("MUSE_HUB_USE_ENV_PROXY", os.environ)
        self.assertNotIn("MUSE_HUB_USE_ENV_PROXY", child)
        self.assertFalse(os.path.exists(self.cache_path()))

    def test_explicit_zero_never_reads_or_refreshes_cache(self):
        self.seed_cache()
        with mock.patch.dict(os.environ, {
                "MUSE_HUB_USE_ENV_PROXY": "0",
                "https_proxy": NEW}, clear=True):
            child = self.mod._child_env(self.base)
            self.assertEqual(self.mod._apply_proxy_env(self.base),
                             {})
            self.assertEqual(os.environ["MUSE_HUB_USE_ENV_PROXY"],
                             "0")
        self.assertEqual(child["MUSE_HUB_USE_ENV_PROXY"], "0")
        self.assertEqual(
            self.mod._load_proxy_env(self.base)["https_proxy"], OLD)

    def test_fresh_uppercase_replaces_cached_lowercase(self):
        self.seed_cache()
        with mock.patch.dict(os.environ,
                             {"HTTPS_PROXY": NEW}, clear=True):
            child = self.mod._child_env(self.base)
        self.assertNotIn("https_proxy", child)
        self.assertEqual(child["HTTPS_PROXY"], NEW)
        loaded = self.mod._load_proxy_env(self.base)
        self.assertNotIn("https_proxy", loaded)
        self.assertEqual(loaded["HTTPS_PROXY"], NEW)

    def test_invalid_fresh_environ_falls_back_to_cache(self):
        self.seed_cache()
        with mock.patch.dict(os.environ, {
                "https_proxy": "http://127.0.0.1:99999"},
                clear=True):
            child = self.mod._child_env(self.base)
        self.assertEqual(child["https_proxy"], OLD)
        self.assertEqual(
            self.mod._load_proxy_env(self.base)["https_proxy"], OLD)


class ApplyProxyEnv(ProxyRefreshBase):
    def test_startup_refresh_adopts_fresh_proxy_and_rebuilds(self):
        self.seed_cache()
        with mock.patch.dict(os.environ,
                             {"https_proxy": NEW}, clear=True):
            applied = self.mod._apply_proxy_env(self.base)
            self.assertEqual(applied["https_proxy"], NEW)
            self.assertEqual(os.environ["MUSE_HUB_USE_ENV_PROXY"],
                             "1")
            self.assertEqual(os.environ["https_proxy"], NEW)
            self.assertEqual(self.mod._OPENER_PROXY, NEW)
        self.assertEqual(
            self.mod._load_proxy_env(self.base)["https_proxy"], NEW)

    def test_startup_restores_cache_when_environ_empty(self):
        self.seed_cache()
        with mock.patch.dict(os.environ, {}, clear=True):
            applied = self.mod._apply_proxy_env(self.base)
            self.assertEqual(applied["https_proxy"], OLD)
            self.assertEqual(os.environ["MUSE_HUB_USE_ENV_PROXY"],
                             "1")
            self.assertEqual(self.mod._OPENER_PROXY, OLD)

    def test_switch_one_without_cache_still_opts_in(self):
        with mock.patch.dict(os.environ, {
                "MUSE_HUB_USE_ENV_PROXY": "1",
                "https_proxy": NEW}, clear=True):
            applied = self.mod._apply_proxy_env(self.base)
            self.assertEqual(applied["https_proxy"], NEW)
            self.assertEqual(self.mod._OPENER_PROXY, NEW)
        self.assertEqual(
            self.mod._load_proxy_env(self.base)["https_proxy"], NEW)


class Http407Retry(ProxyRefreshBase):
    def arm_opener(self, outcomes, proxy=OLD):
        """Opener in use carries `proxy`; the next rebuild (407
        refresh) must produce the second fake opener."""
        first = FakeOpener(outcomes[:1])
        second = FakeOpener(outcomes[1:])
        self.mod._OPENER = first
        self.mod._OPENER_PROXY = proxy
        return first, second

    def call_http(self, second, method="POST", path="/api/claim",
                  body=None):
        with mock.patch.object(self.mod.urllib.request,
                               "build_opener", return_value=second):
            return self.mod.http(HUB, method, path, token="tok",
                                 body=body)

    def test_http_error_407_refreshes_persists_retries_get_once(self):
        self.seed_cache()
        first, second = self.arm_opener(
            [http_407(), FakeResp(200, b'{"claimed": true}')])
        # Fresh environ credentials, no switch: cache is opt-in.
        with mock.patch.dict(os.environ,
                             {"https_proxy": NEW}, clear=True):
            status, payload = self.call_http(
                second, method="GET", path="/api/inbox")
            self.assertEqual(os.environ["MUSE_HUB_USE_ENV_PROXY"],
                             "1")
            self.assertEqual(os.environ["https_proxy"], NEW)
        self.assertEqual(status, 200)
        self.assertEqual(payload, {"claimed": True})
        self.assertEqual(len(first.requests), 1)
        self.assertEqual(len(second.requests), 1)
        self.assertEqual(second.requests[0].method, "GET")
        self.assertEqual(self.mod._OPENER_PROXY, NEW)
        self.assertEqual(
            self.mod._load_proxy_env(self.base)["https_proxy"], NEW)

    def test_tunnel_407_refreshes_and_retries_get(self):
        self.seed_cache()
        first, second = self.arm_opener(
            [tunnel_407(), FakeResp(200, b'{"ok": true}')])
        with mock.patch.dict(os.environ, {
                "MUSE_HUB_USE_ENV_PROXY": "1",
                "https_proxy": NEW}, clear=True):
            status, payload = self.call_http(
                second, method="GET", path="/api/inbox")
        self.assertEqual((status, payload), (200, {"ok": True}))
        self.assertEqual(len(first.requests), 1)
        self.assertEqual(len(second.requests), 1)
        self.assertEqual(
            self.mod._load_proxy_env(self.base)["https_proxy"], NEW)

    def test_second_407_is_not_retried_again(self):
        self.seed_cache()
        first, second = self.arm_opener([http_407(), http_407()])
        with mock.patch.dict(os.environ,
                             {"https_proxy": NEW}, clear=True):
            status, _ = self.call_http(
                second, method="GET", path="/api/inbox")
        self.assertEqual(status, 407)
        self.assertEqual(len(first.requests), 1)
        self.assertEqual(len(second.requests), 1)

    def test_http_error_407_post_never_replayed(self):
        # HTTPError 407 may be origin-generated after the hub saw
        # the claim POST; replaying could double-claim.
        self.seed_cache()
        first, second = self.arm_opener([http_407(), FakeResp()])
        with mock.patch.dict(os.environ,
                             {"https_proxy": NEW}, clear=True):
            status, _ = self.call_http(second, body={"worker": "w"})
        self.assertEqual(status, 407)
        self.assertEqual(len(first.requests), 1)
        self.assertEqual(len(second.requests), 0)

    def test_tunnel_407_replays_claim_post_once(self):
        # CONNECT refused: claim never reached the hub.
        self.seed_cache()
        first, second = self.arm_opener(
            [tunnel_407(), FakeResp(200, b'{"claimed": true}')])
        with mock.patch.dict(os.environ,
                             {"https_proxy": NEW}, clear=True):
            status, payload = self.call_http(
                second, body={"worker": "muse-2"})
        self.assertEqual((status, payload), (200, {"claimed": True}))
        self.assertEqual(len(first.requests), 1)
        self.assertEqual(len(second.requests), 1)
        self.assertEqual(second.requests[0].method, "POST")
        self.assertEqual(second.requests[0].data,
                         first.requests[0].data)

    def test_same_proxy_407_not_replayed(self):
        self.seed_cache()
        first, second = self.arm_opener([tunnel_407(), FakeResp()])
        with mock.patch.dict(os.environ, {
                "MUSE_HUB_USE_ENV_PROXY": "1",
                "https_proxy": OLD}, clear=True):
            status, _ = self.call_http(second, body={"worker": "w"})
        self.assertIsNone(status)
        self.assertEqual(len(first.requests), 1)
        self.assertEqual(len(second.requests), 0)

    def test_407_without_opt_in_evidence_not_replayed(self):
        # No cache, no switch: fresh environ proxy must not opt in.
        first, second = self.arm_opener([tunnel_407(), FakeResp()])
        with mock.patch.dict(os.environ,
                             {"https_proxy": NEW}, clear=True):
            status, _ = self.call_http(second, body={"worker": "w"})
        self.assertIsNone(status)
        self.assertEqual(len(second.requests), 0)
        self.assertFalse(os.path.exists(self.cache_path()))

    def test_407_explicit_zero_not_replayed_cache_untouched(self):
        self.seed_cache()
        first, second = self.arm_opener([tunnel_407(), FakeResp()])
        with mock.patch.dict(os.environ, {
                "MUSE_HUB_USE_ENV_PROXY": "0",
                "https_proxy": NEW}, clear=True):
            status, payload = self.call_http(
                second, body={"worker": "w"})
        self.assertIsNone(status)
        self.assertIn("407", payload)
        self.assertEqual(len(second.requests), 0)
        self.assertEqual(
            self.mod._load_proxy_env(self.base)["https_proxy"], OLD)

    def test_is_proxy_407_detection(self):
        self.assertTrue(self.mod._is_proxy_407(http_407()))
        self.assertTrue(self.mod._is_proxy_407(tunnel_407()))
        self.assertFalse(self.mod._is_proxy_407(
            urllib.error.URLError(OSError(
                "Tunnel connection failed: 403 Forbidden"))))
        self.assertFalse(self.mod._is_proxy_407(
            urllib.error.HTTPError(
                HUB, 500, "err", hdrs=None,
                fp=io.BytesIO(b""))))
        self.assertFalse(self.mod._is_proxy_407(
            ConnectionError("reset by peer")))


class Version083(unittest.TestCase):
    def test_version_files_agree(self):
        self.assertEqual((ROOT / "VERSION").read_text().strip(),
                         "0.8.4")
        self.assertIn('__version__ = "0.8.4"',
                      (ROOT / "coordinator/__init__.py").read_text())
        self.assertIn('const VERSION = "0.8.4";',
                      (ROOT / "cloudflare-worker/src/worker.js")
                      .read_text())
        for name in ("README.md", "README.en.md",
                     "CHANGELOG.md", "CHANGELOG.en.md"):
            self.assertIn("v0.8.4", (ROOT / name).read_text(), name)


if __name__ == "__main__":
    unittest.main()
