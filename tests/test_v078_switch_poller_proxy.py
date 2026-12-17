"""v0.7.78: switch-hub 真轮询 + MUSE_HUB_USE_ENV_PROXY opt-in.

- No verified-live poller -> never report "每 N 秒轮询", never
  complete the wake task ok:true; say waiting-to-start and park
  the wake with input_required.
- Verified-live poller -> report polling and complete the wake.
- Proxy env: ignored by default; MUSE_HUB_USE_ENV_PROXY=1 uses
  only the https proxy, certificate verification stays on.
"""
import importlib.util
import json
import os
import signal
import ssl
import subprocess
import sys
import tempfile
import unittest
import urllib.request
from unittest import mock

sys.path.insert(0, ".")
from tests.test_switch import StubHub, SCRIPT, POLL

ROOT = os.path.join(os.path.dirname(__file__), "..")
SECRET = os.path.join(ROOT, "scripts", "secret-hub.py")
WORKER_CLIENT = os.path.join(ROOT, "worker_client.py")


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestProxyOptIn(unittest.TestCase):
    MODULES = ((SCRIPT, "switch_hub_v078"),
               (POLL, "poll_hub_v078"),
               (SECRET, "secret_hub_v078"),
               (WORKER_CLIENT, "worker_client_v078"))

    def _handler(self, mod):
        return mod._proxy_handler()

    def test_proxy_env_ignored_by_default(self):
        env = {"http_proxy": "http://127.0.0.1:9",
               "https_proxy": "http://127.0.0.1:9"}
        with mock.patch.dict(os.environ, env, clear=False):
            os.environ.pop("MUSE_HUB_USE_ENV_PROXY", None)
            for path, name in self.MODULES:
                mod = load(path, name)
                self.assertEqual(self._handler(mod).proxies, {},
                                 name)

    def test_opt_in_https_only_and_cert_verification_on(self):
        env = {"MUSE_HUB_USE_ENV_PROXY": "1",
               "http_proxy": "http://127.0.0.1:1111",
               "https_proxy": "http://127.0.0.1:2222",
               "HTTP_PROXY": "http://127.0.0.1:1111",
               "HTTPS_PROXY": "http://127.0.0.1:2222"}
        with mock.patch.dict(os.environ, env, clear=False):
            for path, name in self.MODULES:
                mod = load(path, name)
                proxies = self._handler(mod).proxies
                self.assertEqual(
                    proxies, {"https": "http://127.0.0.1:2222"},
                    (name, proxies))
                opener = mod._build_opener()
                https = [h for h in opener.handlers
                         if isinstance(
                             h, urllib.request.HTTPSHandler)]
                self.assertTrue(https, name)
                ctx = https[0]._context
                self.assertEqual(ctx.verify_mode,
                                 ssl.CERT_REQUIRED, name)
                self.assertTrue(ctx.check_hostname, name)

    def test_opt_in_without_https_proxy_means_no_proxy(self):
        env = {"MUSE_HUB_USE_ENV_PROXY": "1",
               "http_proxy": "http://127.0.0.1:1111"}
        with mock.patch.dict(os.environ, env, clear=False):
            for key in ("https_proxy", "HTTPS_PROXY"):
                os.environ.pop(key, None)
            for path, name in self.MODULES:
                mod = load(path, name)
                self.assertEqual(self._handler(mod).proxies, {},
                                 name)


class TestSwitchPollerHonesty(unittest.TestCase):
    def _run(self, td, stub, extra=(), env_extra=None):
        config = os.path.join(td, "config.json")
        creds = os.path.join(td, "credentials.json")
        token_file = os.path.join(td, "token")
        with open(config, "w") as f:
            json.dump({"hub_url": "https://old.example.com",
                       "worker": "muse-2"}, f)
        with open(creds, "w") as f:
            json.dump({"hub_url": "https://old.example.com",
                       "worker": "muse-2",
                       "token": "existing-token-value"}, f)
        env = dict(os.environ)
        env.pop("MUSE_HUB_USE_ENV_PROXY", None)
        env.update(env_extra or {})
        return subprocess.run(
            [sys.executable, SCRIPT, "--hub", stub.base,
             "--worker", "muse-2", "--config", config,
             "--credentials", creds, "--token-file", token_file,
             "--poller-wait-seconds", "0.3", *extra],
            capture_output=True, text=True, timeout=60, env=env)

    def _stub(self):
        return StubHub({
            ("GET", "/health"): (200, {"ok": True}),
            ("GET", "/api/whoami"): (200, {"name": "muse-2"}),
            ("POST", "/api/claim"): (200, {"task": {
                "id": "wake12345678", "assigned_worker": "muse-2",
                "claim_id": "claim-1"}}),
            ("POST", "/api/chat"): (201, {"ok": True}),
            ("POST", "/api/message"): (200, {"ok": True})})

    def _chat_text(self, stub):
        hits = [h for h in stub.hits if h["path"] == "/api/chat"]
        self.assertEqual(len(hits), 1)
        return hits[0]["body"]["text"]

    def _messages(self, stub):
        return [h["body"] for h in stub.hits
                if h["path"] == "/api/message"]

    def test_no_poller_waiting_and_wake_parked_not_ok(self):
        stub = self._stub()
        try:
            with tempfile.TemporaryDirectory() as td:
                r = self._run(td, stub, ["--no-start-poller"])
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertIn("轮询尚未启动", r.stdout)
                self.assertIn("等待启动", r.stdout)
                self.assertIn("切换完成（轮询等待启动）", r.stdout)
                text = self._chat_text(stub)
                self.assertIn("轮询尚未启动", text)
                self.assertNotIn("开始每", text)
                self.assertNotIn("每 5 秒轮询", text)
                msgs = self._messages(stub)
                self.assertEqual(len(msgs), 1)
                self.assertEqual(msgs[0]["type"], "input_required")
                self.assertNotIn("ok", msgs[0])
        finally:
            stub.close()

    def test_missing_poll_script_waiting_and_wake_parked(self):
        stub = self._stub()
        try:
            with tempfile.TemporaryDirectory() as td:
                r = self._run(td, stub, ["--poll-script",
                                         os.path.join(td, "nope.py")])
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertIn("找不到 poll-hub.py", r.stdout)
                self.assertNotIn("每 5 秒轮询",
                                 self._chat_text(stub))
                self.assertEqual(self._messages(stub)[0]["type"],
                                 "input_required")
        finally:
            stub.close()

    def test_poller_exits_immediately_waiting_not_ok(self):
        stub = self._stub()
        try:
            with tempfile.TemporaryDirectory() as td:
                fake = os.path.join(td, "fake-poll.py")
                with open(fake, "w") as f:
                    f.write("import sys; sys.exit(3)\n")
                r = self._run(td, stub, ["--poll-script", fake])
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertIn("启动后立即退出", r.stdout)
                self.assertNotIn("每 5 秒轮询",
                                 self._chat_text(stub))
                self.assertEqual(self._messages(stub)[0]["type"],
                                 "input_required")
        finally:
            stub.close()

    def test_live_poller_reports_polling_and_wake_ok(self):
        stub = self._stub()
        pid = None
        try:
            with tempfile.TemporaryDirectory() as td:
                fake = os.path.join(td, "fake-poll.py")
                with open(fake, "w") as f:
                    f.write("import time; time.sleep(30)\n")
                r = self._run(td, stub, ["--poll-script", fake])
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertIn("每 5 秒轮询", r.stdout)
                text = self._chat_text(stub)
                self.assertIn("每 5 秒轮询", text)
                self.assertIn("存活已核验", text)
                msgs = self._messages(stub)
                self.assertEqual(len(msgs), 1)
                self.assertEqual(msgs[0]["type"], "result")
                self.assertTrue(msgs[0]["ok"])
                # installed copy + pid file in the config dir
                self.assertTrue(os.path.isfile(
                    os.path.join(td, "poll-hub.py")))
                with open(os.path.join(td, "poll-hub.pid")) as f:
                    pid = int(f.read().strip())
                os.kill(pid, 0)  # alive
        finally:
            if pid:
                try:
                    os.kill(pid, signal.SIGTERM)
                except OSError:
                    pass
            stub.close()

    def test_opt_in_proxy_never_proxies_http_loopback(self):
        stub = self._stub()
        proxy = StubHub({})
        try:
            with tempfile.TemporaryDirectory() as td:
                r = self._run(
                    td, stub, ["--no-start-poller"],
                    env_extra={
                        "MUSE_HUB_USE_ENV_PROXY": "1",
                        "http_proxy": proxy.base,
                        "https_proxy": proxy.base,
                        "HTTP_PROXY": proxy.base,
                        "HTTPS_PROXY": proxy.base})
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertEqual(proxy.hits, [])
                self.assertTrue(stub.hits)
        finally:
            stub.close(); proxy.close()


if __name__ == "__main__":
    unittest.main()
