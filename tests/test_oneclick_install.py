"""One-click install regression: install.sh (SKIP_SYSTEMD) into an
isolated dir, boot the installed copy, health/401/owner checks,
create->claim->result loop, then re-run install and verify tokens
and database survive (idempotent update)."""
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def call(port, method, path, token=None, body=None):
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}", method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json",
                 **({"Authorization": f"Bearer {token}"} if token else {})})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, {}


class OneClickInstallTest(unittest.TestCase):
    def run_install(self, env):
        r = subprocess.run(["sh", "deploy/install.sh"], cwd=ROOT, env=env,
                           capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def boot(self, install_dir, env_file, port):
        env = dict(os.environ)
        for line in Path(env_file).read_text().splitlines():
            if "=" in line and not line.startswith("#"):
                k, v = line.split("=", 1)
                env[k] = v
        env["PORT"], env["HOST"] = str(port), "127.0.0.1"
        proc = subprocess.Popen(
            [sys.executable, "-m", "coordinator.server"], cwd=install_dir,
            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(50):
            try:
                code, _ = call(port, "GET", "/health")
                if code == 200:
                    return proc, env
            except Exception:
                pass
            time.sleep(0.2)
        proc.kill()
        self.fail("installed server did not become healthy")

    def test_install_boot_loop_and_idempotent_rerun(self):
        with tempfile.TemporaryDirectory() as td:
            install_dir = str(Path(td) / "install")
            env_file = str(Path(td) / "env")
            env = dict(os.environ, MUSE_INSTALL_DIR=install_dir,
                       MUSE_ENV_FILE=env_file, MUSE_SKIP_SYSTEMD="1")
            env.pop("COORDINATOR_TOKEN", None)
            env.pop("COORDINATOR_OWNER_TOKEN", None)
            self.run_install(env)
            self.assertEqual(oct(Path(env_file).stat().st_mode)[-3:], "600")
            port = free_port()
            proc, senv = self.boot(install_dir, env_file, port)
            try:
                owner, worker = senv["COORDINATOR_OWNER_TOKEN"], senv["COORDINATOR_TOKEN"]
                self.assertNotEqual(owner, worker)
                self.assertEqual(call(port, "GET", "/api/tasks")[0], 401)
                self.assertEqual(call(port, "GET", "/api/tasks", "wrong")[0], 401)
                self.assertEqual(call(port, "GET", "/api/tasks", owner)[0], 200)
                code, created = call(port, "POST", "/api/tasks", owner,
                                     {"title": "loop", "prompt": "hi",
                                      "assigned_worker": "tester"})
                self.assertEqual(code, 201)
                tid = created["task"]["id"]
                code, claimed = call(port, "POST", "/api/claim", worker,
                                     {"worker": "tester", "capabilities": []})
                self.assertEqual(code, 200)
                self.assertEqual(claimed["task"]["id"], tid)
                code, _ = call(port, "POST", "/api/message", worker,
                               {"type": "result", "task_id": tid,
                                "worker": "tester", "ok": True, "result": "hi",
                                "error": "", "artifacts": [],
                                "claim_id": claimed["task"]["claim_id"],
                                "idempotency_key": "oneclick-test-1"})
                self.assertEqual(code, 200)
            finally:
                proc.terminate(); proc.wait(timeout=10)
            env_before = Path(env_file).read_bytes()
            self.run_install(env)  # idempotent update
            self.assertEqual(Path(env_file).read_bytes(), env_before)
            proc, senv = self.boot(install_dir, env_file, port)
            try:
                code, summary = call(port, "GET", "/api/summary",
                                     senv["COORDINATOR_OWNER_TOKEN"])
                self.assertEqual(code, 200)
                self.assertEqual(summary["counts"]["done"], 1)
            finally:
                proc.terminate(); proc.wait(timeout=10)


if __name__ == "__main__":
    unittest.main()
