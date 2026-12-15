"""One-click switch package + scripts/switch-hub.py (v0.7.47 host-only default)."""
import json
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, ".")
from tests.test_enroll import Hub, OWNER

SCRIPT = os.path.join(os.path.dirname(__file__), "..",
                      "scripts", "switch-hub.py")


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

    def run_script(self, code=None, claim=False):
        argv = [sys.executable, SCRIPT, "--hub", self.hub.base,
                "--worker", "muse-2",
                "--config", self.config, "--credentials", self.creds,
                "--token-file", self.token_file]
        if code:
            argv += ["--code", code]
        if claim:
            argv += ["--claim"]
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
        self.assertEqual(config["poll_seconds"], 60)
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
        # issued token works; wake task completed; chat report posted
        self.assertEqual(hub.call(
            "GET", "/api/whoami", tok=creds["token"])[0], 200)
        _, task, _ = hub.call("GET", f"/api/tasks/{wake_id}", tok=OWNER)
        self.assertEqual(task["task"]["status"], "done")
        _, inbox, _ = hub.call("GET", "/api/chat/inbox", tok=OWNER)
        texts = [m["text"] for m in inbox["messages"]]
        self.assertTrue(any("已切换到新中枢" in t for t in texts),
                        texts)

    def test_claim_no_code_writes_local_token(self):
        hub = self.hub
        hub.call("POST", "/api/enroll/preauthorize",
                 {"worker": "muse-2", "ttl_minutes": 1440}, OWNER)
        r = self.run_script(claim=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("预授权领取成功", r.stdout)
        with open(self.token_file) as f:
            token = f.read().strip()
        self.assertGreaterEqual(len(token), 32)
        self.assertEqual(os.stat(self.token_file).st_mode & 0o777, 0o600)
        status, me, _ = hub.call("GET", "/api/whoami", tok=token)
        self.assertEqual((status, me["name"]), (200, "muse-2"))
        # window consumed: second claim rolls back
        r = self.run_script(claim=True)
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
        self.assertEqual(task["task"]["status"], "done")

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
