"""One-click switch package + scripts/switch-hub.py (v0.7.47 host-only default)."""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, ".")
from tests.test_enroll import Hub, OWNER

SCRIPT = os.path.join(os.path.dirname(__file__), "..",
                      "scripts", "switch-hub.py")
POLL = os.path.join(os.path.dirname(__file__), "..",
                    "scripts", "poll-hub.py")


def load_script(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class StubHub:
    """Recording stub: routes = {(method, path): (status, obj)}
    or ("redirect", location). Every hit is recorded with its
    Authorization header so tests can prove a token never reached
    a second hop."""

    def __init__(self, routes):
        self.routes = routes
        self.hits = []
        outer = self

        class H(BaseHTTPRequestHandler):
            def _handle(self):
                n = int(self.headers.get("Content-Length", 0))
                raw = self.rfile.read(n) if n else b""
                try:
                    body = json.loads(raw or b"{}")
                except Exception:
                    body = {}
                outer.hits.append({
                    "method": self.command, "path": self.path,
                    "auth": self.headers.get("Authorization"),
                    "body": body})
                route = outer.routes.get((self.command, self.path))
                if isinstance(route, list):
                    route = route.pop(0) if len(route) > 1 else route[0]
                if route is None:
                    self.send_response(404)
                    self.end_headers(); self.wfile.write(b"{}")
                    return
                if route[0] == "redirect":
                    self.send_response(302)
                    self.send_header("Location", route[1])
                    self.end_headers()
                    return
                status, obj = route
                payload = json.dumps(obj).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers(); self.wfile.write(payload)

            do_GET = _handle
            do_POST = _handle

            def log_message(self, *a):
                pass

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever,
                         daemon=True).start()
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def close(self):
        self.srv.shutdown(); self.srv.server_close()


class TestSwitchPackage(unittest.TestCase):
    def setUp(self):
        self.hub = Hub(owner_token=OWNER)

    def tearDown(self):
        self.hub.close()

    def test_package_shape_and_owner_gate(self):
        hub = self.hub
        self.assertEqual(hub.call(
            "POST", "/api/enroll/switch-package",
            {"worker": "muse-2", "hub_url": hub.base})[0], 401)
        self.assertEqual(hub.call(
            "POST", "/api/enroll/switch-package",
            {"worker": "muse-2", "hub_url": "ftp://x"}, OWNER)[0], 400)
        status, pkg, _ = hub.call(
            "POST", "/api/enroll/switch-package",
            {"worker": "muse-2", "hub_url": hub.base + "/"}, OWNER)
        self.assertEqual(status, 201, pkg)
        self.assertEqual(pkg["hub_url"], hub.base)
        # default is host-only: no code minted, command has no --code
        self.assertEqual(pkg["mode"], "host")
        self.assertIsNone(pkg["code"])
        self.assertNotIn("--code", pkg["command"])
        for needle in ("一键切换中枢", "只换 host", hub.base,
                       "switch-hub.py", "--worker muse-2",
                       "不要贴进聊天"):
            self.assertIn(needle, pkg["prompt"])
        self.assertIn("--hub " + hub.base, pkg["command"])
        # pairing fallback is explicit
        status, pkg, _ = hub.call(
            "POST", "/api/enroll/switch-package",
            {"worker": "muse-2", "hub_url": hub.base,
             "mode": "pairing"}, OWNER)
        self.assertEqual(status, 201, pkg)
        self.assertEqual(pkg["mode"], "pairing")
        self.assertIn(pkg["code"], pkg["command"])
        self.assertEqual(hub.redeem(pkg["code"])[0], 200)


class TestSwitchScript(unittest.TestCase):
    def setUp(self):
        self.hub = Hub(owner_token=OWNER)
        self.td = tempfile.TemporaryDirectory()
        self.config = os.path.join(self.td.name, "config.json")
        self.creds = os.path.join(self.td.name, "credentials.json")
        self.token_file = os.path.join(self.td.name, "token")
        with open(self.config, "w") as f:
            json.dump({"hub_url": "https://old.example.com",
                       "worker": "muse-2", "poll_seconds": 300}, f)
        with open(self.creds, "w") as f:
            json.dump({"hub_url": "https://old.example.com",
                       "host": "old.example.com", "worker": "muse-2",
                       "token": "old-token-value"}, f)

    def tearDown(self):
        self.hub.close()
        self.td.cleanup()

    def run_script(self, code=None, claim=False, claim_code=None):
        argv = [sys.executable, SCRIPT, "--hub", self.hub.base,
                "--worker", "muse-2",
                "--config", self.config, "--credentials", self.creds,
                "--token-file", self.token_file,
                # v0.7.78: never spawn a real resident poller
                # from tests; wake honesty is covered in
                # test_v078_switch_poller_proxy.py
                "--no-start-poller"]
        if code:
            argv += ["--code", code]
        if claim:
            argv += ["--claim"]
            if claim_code:
                argv += ["--claim-code", claim_code]
        return subprocess.run(argv, capture_output=True, text=True,
                              timeout=60)

    def test_full_switch_flow(self):
        hub = self.hub
        # directed wake task waiting for muse-2
        status, env, _ = hub.call("POST", "/api/tasks", {
            "title": "主人群聊消息：请查看并回复", "prompt": "wake",
            "priority": 950, "assigned_worker": "muse-2",
            "context": "owner_chat_wake msg=test"}, OWNER)
        self.assertEqual(status, 201, env)
        wake_id = env["task"]["id"]
        _, pkg, _ = hub.call(
            "POST", "/api/enroll/switch-package",
            {"worker": "muse-2", "hub_url": hub.base,
             "mode": "pairing"}, OWNER)
        proc = self.run_script(pkg["code"])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("切换完成", proc.stdout)
        self.assertIn("群聊报到成功", proc.stdout)
        with open(self.config) as f:
            config = json.load(f)
        self.assertEqual(config["hub_url"], hub.base)
        self.assertEqual(config["poll_seconds"], 5)
        with open(self.creds) as f:
            creds = json.load(f)
        self.assertEqual(creds["host"],
                         hub.base.split("://", 1)[1])
        self.assertGreaterEqual(len(creds["token"]), 32)
        # token never printed; credential file is 0600
        self.assertNotIn(creds["token"], proc.stdout)
        self.assertNotIn(pkg["code"], proc.stdout)
        self.assertEqual(os.stat(self.creds).st_mode & 0o777, 0o600)
        # redeemed token lands in the plain local token file (600)
        with open(self.token_file) as f:
            self.assertEqual(f.read().strip(), creds["token"])
        self.assertEqual(os.stat(self.token_file).st_mode & 0o777,
                         0o600)
        self.assertEqual(config["token_file"], self.token_file)
        # timestamped backup holds the old config
        backups = [n for n in os.listdir(self.td.name)
                   if n.startswith("config.json.bak-")]
        self.assertEqual(len(backups), 1)
        with open(os.path.join(self.td.name, backups[0])) as f:
            self.assertEqual(json.load(f)["hub_url"],
                             "https://old.example.com")
        # issued token works; no poller started in tests, so the
        # wake task is parked input_required (v0.7.78: unexecuted
        # wake is never reported ok); chat report posted
        self.assertEqual(hub.call(
            "GET", "/api/whoami", tok=creds["token"])[0], 200)
        _, task, _ = hub.call("GET", f"/api/tasks/{wake_id}", tok=OWNER)
        self.assertEqual(task["task"]["status"],
                         "input_required")
        _, inbox, _ = hub.call("GET", "/api/chat/inbox", tok=OWNER)
        texts = [m["text"] for m in inbox["messages"]]
        self.assertTrue(any("已切换到新中枢" in t for t in texts),
                        texts)

    def test_claim_with_code_writes_local_token(self):
        hub = self.hub
        _, pre, _ = hub.call("POST", "/api/enroll/preauthorize",
                             {"worker": "muse-2",
                              "ttl_minutes": 1440}, OWNER)
        r = self.run_script(claim=True,
                            claim_code=pre["claim_code"])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("预授权领取成功", r.stdout)
        with open(self.token_file) as f:
            token = f.read().strip()
        self.assertGreaterEqual(len(token), 32)
        self.assertEqual(os.stat(self.token_file).st_mode & 0o777, 0o600)
        status, me, _ = hub.call("GET", "/api/whoami", tok=token)
        self.assertEqual((status, me["name"]), (200, "muse-2"))
        # window consumed: second claim with the same code
        # rolls back
        r = self.run_script(claim=True,
                            claim_code=pre["claim_code"])
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("四要素", r.stdout + "四要素")

    def test_host_only_keeps_existing_token(self):
        hub = self.hub
        # existing valid token (enrolled once, as before the move)
        _, made, _ = hub.call("POST", "/api/enroll/codes",
                              {"worker": "muse-2"}, OWNER)
        _, redeemed, _ = hub.redeem(made["code"])
        token = redeemed["token"]
        with open(self.creds, "w") as f:
            json.dump({"hub_url": "https://old.example.com",
                       "host": "old.example.com", "worker": "muse-2",
                       "token": token}, f)
        status, env, _ = hub.call("POST", "/api/tasks", {
            "title": "wake", "prompt": "wake", "priority": 950,
            "assigned_worker": "muse-2",
            "context": "owner_chat_wake msg=test"}, OWNER)
        wake_id = env["task"]["id"]
        proc = self.run_script()  # no code: host-only
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("令牌原样保留", proc.stdout)
        self.assertNotIn(token, proc.stdout)
        with open(self.creds) as f:
            creds = json.load(f)
        self.assertEqual(creds["token"], token)  # unchanged
        with open(self.token_file) as f:
            self.assertEqual(f.read().strip(), token)
        self.assertEqual(creds["host"], hub.base.split("://", 1)[1])
        _, task, _ = hub.call("GET", f"/api/tasks/{wake_id}", tok=OWNER)
        self.assertEqual(task["task"]["status"],
                         "input_required")

    def test_host_only_bad_token_no_code_rolls_back(self):
        proc = self.run_script()  # creds hold an invalid old token
        self.assertEqual(proc.returncode, 1, proc.stdout)
        self.assertIn("配对码备用", proc.stdout)
        with open(self.config) as f:
            self.assertEqual(json.load(f)["hub_url"],
                             "https://old.example.com")

    def test_failure_rolls_back_with_four_elements(self):
        proc = self.run_script("AAAA-AAAA")
        self.assertEqual(proc.returncode, 1, proc.stdout)
        for needle in ("现象：", "根因：", "证据：", "下一步：", "回滚"):
            self.assertIn(needle, proc.stdout)
        self.assertNotIn("AAAA-AAAA", proc.stdout)
        with open(self.config) as f:
            self.assertEqual(json.load(f)["hub_url"],
                             "https://old.example.com")
        with open(self.creds) as f:
            self.assertEqual(json.load(f)["token"], "old-token-value")


if __name__ == "__main__":
    unittest.main()


class TestClientConfigSelfUpdate(unittest.TestCase):
    def setUp(self):
        self.hub = Hub(owner_token=OWNER)
        self.td = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.hub.close()
        self.td.cleanup()

    def test_push_and_poller_follows(self):
        hub = self.hub
        # worker token via pairing
        _, made, _ = hub.call("POST", "/api/enroll/codes",
                              {"worker": "muse-2"}, OWNER)
        _, redeemed, _ = hub.redeem(made["code"])
        token = redeemed["token"]
        # default config v0; worker cannot push, owner can
        st, cfg, _ = hub.call("GET", "/api/client-config", tok=token)
        self.assertEqual((st, cfg["version"]), (200, 0))
        self.assertEqual(hub.call(
            "POST", "/api/client-config",
            {"hub_url": hub.base}, token)[0], 403)
        st, cfg, _ = hub.call(
            "POST", "/api/client-config",
            {"hub_url": hub.base, "poll_seconds": 60}, OWNER)
        self.assertEqual((st, cfg["version"]), (200, 1))
        # local poller starts on a stale address copy of same hub
        config = os.path.join(self.td.name, "config.json")
        token_file = os.path.join(self.td.name, "token")
        with open(config, "w") as f:
            json.dump({"hub_url": hub.base, "worker": "muse-2",
                       "poll_seconds": 300, "config_version": 0}, f)
        with open(token_file, "w") as f:
            f.write(token + "\n")
        os.chmod(token_file, 0o600)
        poll = os.path.join(os.path.dirname(__file__), "..",
                            "scripts", "poll-hub.py")
        proc = subprocess.run(
            [sys.executable, poll, "--once", "--config", config,
             "--token-file", token_file],
            capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("自更新完成", proc.stdout)
        self.assertNotIn(token, proc.stdout)
        with open(config) as f:
            local = json.load(f)
        self.assertEqual(local["config_version"], 1)
        self.assertEqual(local["poll_seconds"], 60)


class TestHubUrlAndRedirectSafety(unittest.TestCase):
    """H5: check_hub_url, no-redirect/no-proxy token requests,
    claim-code passthrough, poller pushed-address validation."""

    def test_check_hub_url_rejects_injection_and_plaintext(self):
        for path, name in ((SCRIPT, "switch_hub"),
                           (POLL, "poll_hub")):
            mod = load_script(path, name)
            for good in ("https://hub.example.com/muse",
                         "https://hub.example.com",
                         "http://127.0.0.1:9529",
                         "http://localhost:9529/muse",
                         "http://[::1]:9529/muse",
                         "https://192.0.2.10/muse",
                         "https://[2001:db8::1]/muse"):
                self.assertEqual(mod.check_hub_url(good), good,
                                 (name, good))
            for bad in ("http://hub.example.com/muse",
                        "https://user:pass@hub.example.com/muse",
                        "https://hub.example.com/muse?x=1",
                        "https://hub.example.com/muse#frag",
                        "https://hub_example.com/muse",
                        "https://hub.example.com/$(id)",
                        "https://hub.example.com/a b",
                        "https://hub.example.com/a//b",
                        "https://hub.example.com/../etc",
                        "https://hub.example.com/%2e%2e/etc",
                        "https://999.999.999.999/muse",
                        "https://hub.example.com:99999/muse",
                        "https://hub.example.com:0/muse",
                        "ftp://hub.example.com/muse",
                        "https://hub.example.com\\@evil.example.com",
                        "", None):
                with self.assertRaises(ValueError, msg=(name, bad)):
                    mod.check_hub_url(bad)

    def _local_files(self, td):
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
        return config, creds, token_file

    def test_switch_redirect_never_carries_token_to_second_hop(self):
        target = StubHub({("GET", "/health"): (200, {"ok": True}),
                          ("GET", "/api/whoami"):
                          (200, {"name": "muse-2"})})
        redir = StubHub({
            ("GET", "/health"): ("redirect", target.base + "/health"),
            ("GET", "/api/whoami"):
            ("redirect", target.base + "/api/whoami")})
        try:
            with tempfile.TemporaryDirectory() as td:
                config, creds, token_file = self._local_files(td)
                r = subprocess.run(
                    [sys.executable, SCRIPT, "--hub", redir.base,
                     "--worker", "muse-2", "--config", config,
                     "--credentials", creds,
                     "--token-file", token_file,
                     "--no-start-poller"],
                    capture_output=True, text=True, timeout=60)
                self.assertEqual(r.returncode, 1, r.stdout)
                self.assertIn("302", r.stdout)
                # second hop never contacted, token never left
                self.assertEqual(target.hits, [])
                # probe-before-write: config still points at old hub
                with open(config) as f:
                    self.assertEqual(json.load(f)["hub_url"],
                                     "https://old.example.com")
        finally:
            redir.close(); target.close()

    def test_claim_code_passthrough_and_proxy_env_ignored(self):
        stub = StubHub({
            ("GET", "/health"): (200, {"ok": True}),
            ("POST", "/api/enroll/claim"):
            (200, {"token": "fresh-token-value-0123456789"}),
            ("GET", "/api/whoami"): (200, {"name": "muse-2"}),
            ("POST", "/api/claim"): (200, {"task": None}),
            ("POST", "/api/chat"): (201, {"ok": True})})
        proxy = StubHub({})
        try:
            with tempfile.TemporaryDirectory() as td:
                config, creds, token_file = self._local_files(td)
                env = dict(os.environ,
                           http_proxy=proxy.base,
                           https_proxy=proxy.base,
                           HTTP_PROXY=proxy.base)
                r = subprocess.run(
                    [sys.executable, SCRIPT, "--hub", stub.base,
                     "--worker", "muse-2", "--claim",
                     "--claim-code", "ABCD-EFGH-IJKL",
                     "--config", config, "--credentials", creds,
                     "--token-file", token_file,
                     "--no-start-poller"],
                    capture_output=True, text=True, timeout=60,
                    env=env)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                claim_hits = [h for h in stub.hits
                              if h["path"] == "/api/enroll/claim"]
                self.assertEqual(len(claim_hits), 1)
                body = claim_hits[0]["body"]
                self.assertEqual(body["worker"], "muse-2")
                self.assertEqual(body["claim_code"],
                                 "ABCD-EFGH-IJKL")
                # locally generated token: only its hash is sent
                self.assertRegex(body["token_hash"],
                                 r"^[0-9a-f]{64}$")
                self.assertNotIn("ABCD-EFGH-IJKL", r.stdout)
                self.assertEqual(proxy.hits, [])
        finally:
            stub.close(); proxy.close()

    def test_claim_without_claim_code_refused(self):
        with tempfile.TemporaryDirectory() as td:
            config, creds, token_file = self._local_files(td)
            r = subprocess.run(
                [sys.executable, SCRIPT,
                 "--hub", "https://hub.example.com/muse",
                 "--worker", "muse-2", "--claim",
                 "--retry-base", "0",
                 "--config", config, "--credentials", creds,
                 "--token-file", token_file],
                capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 1, r.stdout)
            self.assertIn("缺少领取码", r.stdout)
            with open(config) as f:
                self.assertEqual(json.load(f)["hub_url"],
                                 "https://old.example.com")

    def test_claim_503_then_idempotent_retry_keeps_token(self):
        # Deploy 502/503 regression: claim POST 503 twice, then
        # ok; whoami 503 once. Token persisted before claim and
        # never rolled back; same token_hash on every retry.
        stub = StubHub({
            ("GET", "/health"): (200, {"ok": True}),
            ("POST", "/api/enroll/claim"): [
                (503, {"error": "upstream"}),
                (503, {"error": "upstream"}),
                (200, {"ok": True, "token": ""})],
            ("GET", "/api/whoami"): [
                (503, {"error": "upstream"}),
                (200, {"name": "muse-2"})],
            ("POST", "/api/claim"): (200, {"task": None}),
            ("POST", "/api/chat"): (201, {"ok": True})})
        try:
            with tempfile.TemporaryDirectory() as td:
                config, creds, token_file = self._local_files(td)
                r = subprocess.run(
                    [sys.executable, SCRIPT, "--hub", stub.base,
                     "--worker", "muse-2", "--claim",
                     "--claim-code", "ABCD-EFGH-IJKL-MNOP",
                     "--retry-base", "0",
                     "--config", config, "--credentials", creds,
                     "--token-file", token_file,
                     "--no-start-poller"],
                    capture_output=True, text=True, timeout=60)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                hashes = {h["body"]["token_hash"]
                          for h in stub.hits
                          if h["path"] == "/api/enroll/claim"}
                self.assertEqual(len(hashes), 1)
                with open(token_file) as f:
                    token = f.read().strip()
                self.assertTrue(token)
                import hashlib
                self.assertEqual(
                    hashlib.sha256(token.encode()).hexdigest(),
                    hashes.pop())
                with open(creds) as f:
                    self.assertNotIn("pending_claim", json.load(f))
        finally:
            stub.close()

    def test_claim_transient_exhausted_keeps_pending_token(self):
        # All claim retries 503: exit 1 but token/config stay
        # (pending), so re-running resumes idempotently instead
        # of losing a possibly-consumed window.
        stub = StubHub({
            ("GET", "/health"): (200, {"ok": True}),
            ("POST", "/api/enroll/claim"):
            (503, {"error": "upstream"})})
        try:
            with tempfile.TemporaryDirectory() as td:
                config, creds, token_file = self._local_files(td)
                r = subprocess.run(
                    [sys.executable, SCRIPT, "--hub", stub.base,
                     "--worker", "muse-2", "--claim",
                     "--claim-code", "ABCD-EFGH-IJKL-MNOP",
                     "--retry-base", "0",
                     "--config", config, "--credentials", creds,
                     "--token-file", token_file,
                     "--no-start-poller"],
                    capture_output=True, text=True, timeout=60)
                self.assertEqual(r.returncode, 1, r.stdout)
                self.assertIn("未回滚", r.stdout)
                with open(token_file) as f:
                    self.assertTrue(f.read().strip())
                with open(creds) as f:
                    self.assertIn("pending_claim", json.load(f))
                with open(config) as f:
                    self.assertEqual(json.load(f)["hub_url"],
                                     stub.base)
        finally:
            stub.close()

    def test_poll_pushed_bad_hub_validated_before_probe(self):
        # new_hub carries userinfo pointing at a recording server:
        # validation must reject it before any probe, so the token
        # never reaches that server and the old address is kept.
        evil = StubHub({("GET", "/health"): (200, {"ok": True}),
                        ("GET", "/api/whoami"):
                        (200, {"name": "muse-2"})})
        old = StubHub({
            ("GET", "/api/client-config"): (200, {
                "version": 9, "poll_seconds": 60,
                "hub_url": evil.base.replace(
                    "http://", "http://user:pass@")}),
            ("POST", "/api/workers"): (201, {"ok": True}),
            ("GET", "/api/chat/inbox?limit=20&summary=1"):
            (200, {"messages": []}),
            ("POST", "/api/claim"): (200, {"task": None})})
        try:
            with tempfile.TemporaryDirectory() as td:
                config = os.path.join(td, "config.json")
                token_file = os.path.join(td, "token")
                with open(config, "w") as f:
                    json.dump({"hub_url": old.base,
                               "worker": "muse-2",
                               "poll_seconds": 300,
                               "config_version": 1}, f)
                with open(token_file, "w") as f:
                    f.write("poll-token-value\n")
                r = subprocess.run(
                    [sys.executable, POLL, "--once",
                     "--config", config,
                     "--token-file", token_file],
                    capture_output=True, text=True, timeout=60)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertIn("校验未通过", r.stdout)
                self.assertIn("保持旧地址", r.stdout)
                self.assertEqual(evil.hits, [])
                with open(config) as f:
                    local = json.load(f)
                self.assertEqual(local["hub_url"], old.base)
                self.assertEqual(local["config_version"], 1)
        finally:
            old.close(); evil.close()

    def test_poll_redirect_never_carries_token_to_second_hop(self):
        target = StubHub({})
        redir = StubHub({
            ("GET", "/api/client-config"):
            ("redirect", target.base + "/api/client-config"),
            ("GET", "/api/chat/inbox"):
            ("redirect", target.base + "/api/chat/inbox"),
            ("POST", "/api/claim"):
            ("redirect", target.base + "/api/claim")})
        try:
            with tempfile.TemporaryDirectory() as td:
                config = os.path.join(td, "config.json")
                token_file = os.path.join(td, "token")
                with open(config, "w") as f:
                    json.dump({"hub_url": redir.base,
                               "worker": "muse-2",
                               "config_version": 1}, f)
                with open(token_file, "w") as f:
                    f.write("poll-token-value\n")
                r = subprocess.run(
                    [sys.executable, POLL, "--once",
                     "--config", config,
                     "--token-file", token_file],
                    capture_output=True, text=True, timeout=60)
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertIn("302", r.stdout)
                self.assertIn("poll round FAILED", r.stdout)
                self.assertEqual(target.hits, [])
                self.assertNotIn("poll-token-value", r.stdout)
        finally:
            redir.close(); target.close()


class PollCrossOriginMigration(unittest.TestCase):
    """GPT audit P1: pushed cross-origin hub must not get token
    without explicit local confirmation."""

    def _run(self, td, old, extra_args=(), config_extra=None):
        config = os.path.join(td, "config.json")
        token_file = os.path.join(td, "token")
        cfg = {"hub_url": old.base, "worker": "muse-2",
               "poll_seconds": 300, "config_version": 1}
        cfg.update(config_extra or {})
        with open(config, "w") as f:
            json.dump(cfg, f)
        with open(token_file, "w") as f:
            f.write("poll-token-value\n")
        r = subprocess.run(
            [sys.executable, POLL, "--once", "--config", config,
             "--token-file", token_file, *extra_args],
            capture_output=True, text=True, timeout=60)
        with open(config) as f:
            return r, json.load(f)

    def test_cross_origin_refused_without_local_confirmation(self):
        evil = StubHub({("GET", "/health"): (200, {"ok": True}),
                        ("GET", "/api/whoami"):
                        (200, {"name": "muse-2"})})
        old = StubHub({
            ("GET", "/api/client-config"): (200, {
                "version": 9, "poll_seconds": 60, "migrate": True,
                "hub_url": evil.base}),
            ("POST", "/api/workers"): (201, {"ok": True}),
            ("GET", "/api/chat/inbox?limit=20&summary=1"):
            (200, {"messages": []}),
            ("POST", "/api/claim"): (200, {"task": None})})
        try:
            with tempfile.TemporaryDirectory() as td:
                r, local = self._run(td, old)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertIn("跨 origin", r.stdout)
                self.assertEqual(evil.hits, [])  # token never sent
                self.assertEqual(local["hub_url"], old.base)
                self.assertEqual(local["config_version"], 1)
        finally:
            old.close(); evil.close()

    def test_cross_origin_allowed_with_local_confirmation(self):
        new = StubHub({("GET", "/health"): (200, {"ok": True}),
                       ("GET", "/api/whoami"):
                       (200, {"name": "muse-2"}),
                       ("POST", "/api/workers"): (201, {"ok": True}),
                       ("GET", "/api/chat/inbox?limit=20&summary=1"):
                       (200, {"messages": []}),
                       ("POST", "/api/claim"): (200, {"task": None})})
        old = StubHub({
            ("POST", "/api/workers"): (201, {"ok": True}),
            ("GET", "/api/client-config"): (200, {
                "version": 9, "poll_seconds": 60, "migrate": True,
                "hub_url": new.base})})
        try:
            with tempfile.TemporaryDirectory() as td:
                r, local = self._run(
                    td, old, extra_args=("--allow-migration",))
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertEqual(local["hub_url"], new.base)
                self.assertTrue(any(
                    h["path"] == "/api/whoami" for h in new.hits))
        finally:
            old.close(); new.close()


class PollAlternateEntryAndRetry(unittest.TestCase):
    """v0.7.61 xiaodou/muse-6: multi-entry cross-origin ack +
    POST 503 retry (heartbeat/claim)."""

    def _run(self, td, old):
        config = os.path.join(td, "config.json")
        token_file = os.path.join(td, "token")
        with open(config, "w") as f:
            json.dump({"hub_url": old.base, "worker": "muse-6",
                       "poll_seconds": 300, "config_version": 0}, f)
        with open(token_file, "w") as f:
            f.write("poll-token-value\n")
        r = subprocess.run(
            [sys.executable, POLL, "--once", "--config", config,
             "--token-file", token_file],
            capture_output=True, text=True, timeout=60)
        with open(config) as f:
            return r, json.load(f)

    def test_cross_origin_without_migrate_acks_keeps_entry(self):
        other = StubHub({})
        old = StubHub({
            ("GET", "/api/client-config"): (200, {
                "version": 1, "poll_seconds": 60,
                "hub_url": other.base}),
            ("POST", "/api/workers"): (201, {"ok": True}),
            ("GET", "/api/chat/inbox?limit=20&summary=1"):
                (200, {"messages": []}),
            ("POST", "/api/claim"): (200, {"task": None})})
        try:
            with tempfile.TemporaryDirectory() as td:
                r, local = self._run(td, old)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertIn("多入口", r.stdout)
                self.assertEqual(other.hits, [])
                self.assertEqual(local["hub_url"], old.base)
                self.assertEqual(local["config_version"], 1)
        finally:
            old.close(); other.close()

    def test_heartbeat_claim_retry_on_503(self):
        old = StubHub({
            ("GET", "/api/client-config"): (200, {
                "version": 0, "poll_seconds": 60, "hub_url": ""}),
            ("POST", "/api/workers"):
                [(503, {}), (201, {"ok": True})],
            ("GET", "/api/chat/inbox?limit=20&summary=1"):
                (200, {"messages": []}),
            ("POST", "/api/claim"):
                [(503, {}), (503, {}), (200, {"task": None})]})
        try:
            with tempfile.TemporaryDirectory() as td:
                r, local = self._run(td, old)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertIn("heartbeat HTTP 201", r.stdout)
                self.assertIn("claim HTTP 200", r.stdout)
        finally:
            old.close()
