import importlib.util
import os
import pathlib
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
        self.assertIn("--ensure-running >>", s)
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


if __name__ == "__main__":
    unittest.main()
