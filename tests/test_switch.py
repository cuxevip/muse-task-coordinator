"""One-click switch package + scripts/switch-hub.py (v0.7.46)."""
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
        for needle in ("一键切换中枢", hub.base, pkg["code"],
                       pkg["expires_at_iso"], "switch-hub.py",
                       "--worker muse-2", "不要贴进聊天"):
            self.assertIn(needle, pkg["prompt"])
        self.assertIn(pkg["code"], pkg["command"])
        self.assertIn("--hub " + hub.base, pkg["command"])
        # the packed code redeems like any pairing code
        self.assertEqual(hub.redeem(pkg["code"])[0], 200)


class TestSwitchScript(unittest.TestCase):
    def setUp(self):
        self.hub = Hub(owner_token=OWNER)
        self.td = tempfile.TemporaryDirectory()
        self.config = os.path.join(self.td.name, "config.json")
        self.creds = os.path.join(self.td.name, "credentials.json")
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

    def run_script(self, code):
        return subprocess.run(
            [sys.executable, SCRIPT, "--hub", self.hub.base,
             "--code", code, "--worker", "muse-2",
             "--config", self.config, "--credentials", self.creds],
            capture_output=True, text=True, timeout=60)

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
            {"worker": "muse-2", "hub_url": hub.base}, OWNER)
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
