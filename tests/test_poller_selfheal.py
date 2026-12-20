import importlib.util
import json
import os
import pathlib
import shlex
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]


def load_poll():
    spec = importlib.util.spec_from_file_location(
        "poll_hub_selfheal", ROOT / "scripts/poll-hub.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class SelfHeal(unittest.TestCase):
    def test_print_cron_is_ensure(self):
        s = (ROOT / "scripts/poll-hub.py").read_text()
        self.assertIn("--ensure-running", s)
        self.assertIn("shlex.quote", s)
        self.assertIn("poll-heartbeat.ts", s)
        self.assertIn("LOCK_EX", s)
        self.assertIn("--install-watchdog", s)

    def test_watchdog_thread(self):
        s = (ROOT / "coordinator/web.py").read_text()
        self.assertIn("hub-watchdog", s)
        self.assertIn("COORDINATOR_WATCHDOG_THREAD", s)


class ProxyEnvPersist(unittest.TestCase):
    """v0.7.95 (muse-2 report): cron/watchdog relaunches start
    with an empty env, so the opted-in proxy must survive on disk
    (600, beside the token), never in the crontab line; a VM
    without crontab gets a plain message, not a traceback."""

    def setUp(self):
        self.mod = load_poll()
        self.tmp = tempfile.TemporaryDirectory()
        self.base = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def test_persist_and_restore_for_child(self):
        env = {"MUSE_HUB_USE_ENV_PROXY": "1",
               "https_proxy": "http://127.0.0.1:7890",
               "http_proxy": "http://127.0.0.1:1111"}
        self.assertTrue(self.mod._persist_proxy_env(self.base, env))
        path = os.path.join(self.base, "proxy-env.json")
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        loaded = self.mod._load_proxy_env(self.base)
        self.assertEqual(loaded["MUSE_HUB_USE_ENV_PROXY"], "1")
        self.assertEqual(loaded["https_proxy"],
                         "http://127.0.0.1:7890")
        self.assertNotIn("http_proxy", loaded)
        # Cron-like empty env: child env restores the proxy.
        with mock.patch.dict(os.environ, {}, clear=True):
            child = self.mod._child_env(self.base)
        self.assertEqual(child["MUSE_HUB_USE_ENV_PROXY"], "1")
        self.assertEqual(child["https_proxy"],
                         "http://127.0.0.1:7890")

    def test_no_opt_in_no_persist(self):
        env = {"https_proxy": "http://127.0.0.1:7890"}
        self.assertFalse(self.mod._persist_proxy_env(self.base, env))
        self.assertEqual(self.mod._load_proxy_env(self.base), {})

    def test_invalid_proxy_value_rejected(self):
        for bad in ("http://127.0.0.1:7890; rm -rf /",
                    "ftp://127.0.0.1:21", "not a url", ""):
            env = {"MUSE_HUB_USE_ENV_PROXY": "1",
                   "https_proxy": bad}
            self.assertEqual(
                self.mod._proxy_env_from_environ(env), {}, bad)

    def test_install_watchdog_without_crontab_no_traceback(self):
        # PATH without crontab: graceful exit 2 + loop fallback.
        env = dict(os.environ)
        env["PATH"] = self.base  # empty dir, no crontab binary
        env["MUSE_HUB_USE_ENV_PROXY"] = "1"
        env["https_proxy"] = "http://127.0.0.1:7890"
        cfg = os.path.join(self.base, "config.json")
        r = subprocess.run(
            [sys.executable, str(ROOT / "scripts/poll-hub.py"),
             "--install-watchdog", "--config", cfg],
            capture_output=True, text=True, env=env, timeout=30)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("没有 crontab", r.stdout)
        self.assertIn("while true", r.stdout)
        self.assertNotIn("Traceback", r.stdout + r.stderr)
        # Proxy env was still persisted for the fallback loop.
        self.assertEqual(
            self.mod._load_proxy_env(self.base)["https_proxy"],
            "http://127.0.0.1:7890")

    # ---- PR #124 CodeRabbit 7 + GPT/Gemini 3-cycle hardening ----
    BAD = ("http://127.0.0.1:7890;$(id)", "http://127.0.0.1:7890`id`",
           'http://user"@127.0.0.1:7890', "http://user'@127.0.0.1:7890",
           "http://127.0.0.1:7890\nid", "http://127.0.0.1:7890 id",
           "http://127.0.0.1:7890;id", "http://127.0.0.1:7890|id",
           "http://127.0.0.1:7890&id", "http://127.0.0.1:99999",
           "http://127.0.0.1:0", "http://127.0.0.1:abc",
           "http://[::1", "http://[::1]:99999",
           "ftp://127.0.0.1:21", "not a url", "")

    def test_injection_and_malformed_rejected_everywhere(self):
        for bad in self.BAD:
            with self.subTest(value=bad):
                env = {"MUSE_HUB_USE_ENV_PROXY": "1",
                       "https_proxy": bad}
                self.assertFalse(self.mod._valid_proxy_value(bad))
                self.assertEqual(
                    self.mod._proxy_env_from_environ(env), {})
                self.assertFalse(
                    self.mod._persist_proxy_env(self.base, env))
                self.assertFalse(os.path.exists(
                    os.path.join(self.base, "proxy-env.json")))
                with mock.patch.dict(os.environ, env, clear=True):
                    child = self.mod._child_env(self.base)
                self.assertNotIn("https_proxy", child)

    def test_malicious_cache_rejected_on_restore(self):
        path = os.path.join(self.base, "proxy-env.json")
        for bad in self.BAD[:9]:
            with self.subTest(value=bad):
                pathlib.Path(path).write_text(json.dumps({
                    "MUSE_HUB_USE_ENV_PROXY": "1",
                    "https_proxy": bad}), encoding="utf-8")
                os.chmod(path, 0o600)
                self.assertEqual(self.mod._load_proxy_env(self.base), {})
                with mock.patch.dict(os.environ, {
                        "MUSE_HUB_USE_ENV_PROXY": "1"}, clear=True):
                    self.assertNotIn(
                        "https_proxy", self.mod._child_env(self.base))

    def test_cache_symlink_and_wide_mode_refused(self):
        target = os.path.join(self.base, "elsewhere.json")
        pathlib.Path(target).write_text(json.dumps({
            "MUSE_HUB_USE_ENV_PROXY": "1",
            "https_proxy": "http://127.0.0.1:7890"}), encoding="utf-8")
        os.chmod(target, 0o600)
        os.symlink(target, os.path.join(self.base, "proxy-env.json"))
        self.assertEqual(self.mod._load_proxy_env(self.base), {})
        os.unlink(os.path.join(self.base, "proxy-env.json"))
        os.rename(target, os.path.join(self.base, "proxy-env.json"))
        os.chmod(os.path.join(self.base, "proxy-env.json"), 0o644)
        self.assertEqual(self.mod._load_proxy_env(self.base), {})

    def test_valid_ipv6_and_encoded_cred_roundtrip(self):
        for value in ("https://user:p%40ss@127.0.0.1:7890",
                      "http://[::1]:7890"):
            env = {"MUSE_HUB_USE_ENV_PROXY": "1",
                   "https_proxy": value}
            self.assertTrue(self.mod._persist_proxy_env(self.base, env))
            self.assertEqual(
                self.mod._load_proxy_env(self.base)["https_proxy"],
                value)

    def test_explicit_zero_never_restores_cache(self):
        self.assertTrue(self.mod._persist_proxy_env(self.base, {
            "MUSE_HUB_USE_ENV_PROXY": "1",
            "https_proxy": "http://127.0.0.1:7890"}))
        with mock.patch.dict(os.environ, {
                "MUSE_HUB_USE_ENV_PROXY": "0",
                "HTTPS_PROXY": "http://127.0.0.1:9999"}, clear=True):
            child = self.mod._child_env(self.base)
        self.assertEqual(child["MUSE_HUB_USE_ENV_PROXY"], "0")
        self.assertNotIn("https_proxy", child)
        self.assertEqual(child["HTTPS_PROXY"], "http://127.0.0.1:9999")

    def test_switch_one_invalid_current_falls_back_to_cache(self):
        self.assertTrue(self.mod._persist_proxy_env(self.base, {
            "MUSE_HUB_USE_ENV_PROXY": "1",
            "https_proxy": "http://127.0.0.1:8888"}))
        with mock.patch.dict(os.environ, {
                "MUSE_HUB_USE_ENV_PROXY": "1",
                "https_proxy": "http://127.0.0.1:99999"}, clear=True):
            child = self.mod._child_env(self.base)
        self.assertEqual(child["https_proxy"], "http://127.0.0.1:8888")

    def test_invalid_lowercase_does_not_shadow_valid_uppercase(self):
        with mock.patch.dict(os.environ, {
                "MUSE_HUB_USE_ENV_PROXY": "1",
                "https_proxy": "http://127.0.0.1:99999",
                "HTTPS_PROXY": "http://127.0.0.1:7890"}, clear=True):
            child = self.mod._child_env(self.base)
        self.assertNotIn("https_proxy", child)
        self.assertEqual(child["HTTPS_PROXY"], "http://127.0.0.1:7890")

    def test_atomic_short_write_and_failures(self):
        real_write = os.write
        calls = []
        def short_write(fd, data):
            calls.append(len(data))
            return real_write(fd, data[:3])
        with mock.patch.object(os, "write", side_effect=short_write):
            self.assertTrue(self.mod._persist_proxy_env(self.base, {
                "MUSE_HUB_USE_ENV_PROXY": "1",
                "https_proxy": "http://127.0.0.1:7890"}))
        self.assertGreater(len(calls), 1)
        path = os.path.join(self.base, "proxy-env.json")
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        # write / fsync / replace failures: old cache intact, no temp
        for name in ("write", "fsync", "replace"):
            with self.subTest(fail=name), mock.patch.object(
                    self.mod.os, name,
                    side_effect=OSError("simulated")):
                self.assertFalse(self.mod._persist_proxy_env(
                    self.base, {"MUSE_HUB_USE_ENV_PROXY": "1",
                                "https_proxy": "http://127.0.0.1:9999"}))
            self.assertEqual(
                self.mod._load_proxy_env(self.base)["https_proxy"],
                "http://127.0.0.1:7890")
            self.assertEqual(
                [n for n in os.listdir(self.base)
                 if n.startswith(".proxy-env-")], [])

    def test_proxy_handler_validates(self):
        with mock.patch.dict(os.environ, {
                "MUSE_HUB_USE_ENV_PROXY": "1",
                "https_proxy": "http://127.0.0.1:99999"}, clear=True):
            handler = self.mod._proxy_handler()
        self.assertEqual(handler.proxies, {})
        with mock.patch.dict(os.environ, {
                "MUSE_HUB_USE_ENV_PROXY": "1",
                "https_proxy": "http://127.0.0.1:7890"}, clear=True):
            handler = self.mod._proxy_handler()
        self.assertEqual(handler.proxies,
                         {"https": "http://127.0.0.1:7890"})

    def test_watchdog_fallback_quotes_and_preserves_args(self):
        cfg = os.path.join(self.base, "config with spaces $(id).json")
        tok = os.path.join(self.base, "tok'en.json")
        env = dict(os.environ); env["PATH"] = self.base
        r = subprocess.run(
            [sys.executable, str(ROOT / "scripts/poll-hub.py"),
             "--install-watchdog", "--config", cfg,
             "--token-file", tok],
            capture_output=True, text=True, env=env, timeout=30)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        # Outer sh -c argument is itself quoted, so inner quoted
        # paths appear in escaped form; parse the printed command
        # back with shlex and check exact round-trip.
        line = [l.strip() for l in r.stdout.splitlines()
                if "nohup" in l][0]
        outer = shlex.split(line)
        inner = [t.rstrip(";") for t in shlex.split(outer[3])]
        self.assertIn(cfg, inner)
        self.assertIn(tok, inner)
        self.assertIn("--config", inner)
        self.assertIn("--token-file", inner)
        self.assertNotIn("Traceback", r.stdout + r.stderr)

    def test_worker_version_matches_repo_version(self):
        version = (ROOT / "VERSION").read_text().strip()
        worker = (ROOT / "cloudflare-worker/src/worker.js").read_text()
        self.assertIn(f'const VERSION = "{version}";', worker)


if __name__ == "__main__":
    unittest.main()
