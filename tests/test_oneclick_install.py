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


class InstallPermissionTest(unittest.TestCase):
    def test_tar_modes_normalized_and_no_staging_left(self):
        # tar deploy left DST 2770 / files 660: service user
        # could not read code -> nginx 502. Install must
        # normalize modes and leave no staging/old dirs.
        with tempfile.TemporaryDirectory() as td:
            install_dir = Path(td) / "install"
            install_dir.mkdir()
            (install_dir / "VERSION").write_text("0.0.0\n")
            os.chmod(install_dir, 0o2770)
            os.chmod(install_dir / "VERSION", 0o660)
            env_file = str(Path(td) / "env")
            env = dict(os.environ,
                       MUSE_INSTALL_DIR=str(install_dir),
                       MUSE_ENV_FILE=env_file,
                       MUSE_SKIP_SYSTEMD="1")
            env.pop("COORDINATOR_TOKEN", None)
            env.pop("COORDINATOR_OWNER_TOKEN", None)
            r = subprocess.run(["sh", "deploy/install.sh"],
                               cwd=ROOT, env=env,
                               capture_output=True, text=True,
                               timeout=120)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual(
                oct(install_dir.stat().st_mode)[-3:], "755")
            self.assertEqual(
                oct((install_dir / "VERSION").stat().st_mode)[-3:],
                "644")
            self.assertEqual(
                oct((install_dir / "coordinator").stat().st_mode)[-3:],
                "755")
            leftovers = [x.name for x in install_dir.iterdir()
                         if x.name.startswith((".staging", ".old"))]
            self.assertEqual(leftovers, [])


class EntryValidationTest(unittest.TestCase):
    """H7/M12: install.sh DST/token guardrails and bootstrap.sh
    entry validation, all fail-closed before any write/clone.
    Only invalid inputs are exercised, so these are safe even
    when the test runner is root."""

    def run_script(self, script, **env):
        e = dict(os.environ)
        for k in ("MUSE_DOMAIN", "MUSE_PATH", "MUSE_EMAIL",
                  "MUSE_PUBLIC_IP", "MUSE_HUB_URL", "MUSE_BRANCH",
                  "MUSE_REPO_URL", "MUSE_SRC_DIR",
                  "COORDINATOR_TOKEN", "COORDINATOR_OWNER_TOKEN",
                  "CF_API_TOKEN", "CF_API_KEY", "CF_EMAIL"):
            e.pop(k, None)
        e.update(env)
        return subprocess.run(["sh", script], cwd=ROOT, env=e,
                              capture_output=True, text=True,
                              timeout=60, stdin=subprocess.DEVNULL)

    def test_install_rejects_dangerous_dst(self):
        for dst in ("/", "", "/etc", "/usr", "/opt", "/tmp",
                    "relative/path", "/tmp/x;rm", "/tmp/../etc/x",
                    "/etc/muse", "/usr/local/muse", "/a b/c",
                    "/tmp/$(id)"):
            with tempfile.TemporaryDirectory() as td:
                env_file = str(Path(td) / "env")
                r = self.run_script(
                    "deploy/install.sh", MUSE_INSTALL_DIR=dst,
                    MUSE_ENV_FILE=env_file, MUSE_SKIP_SYSTEMD="1")
                self.assertNotEqual(r.returncode, 0, (dst, r.stdout))
                self.assertIn("MUSE_INSTALL_DIR", r.stderr, dst)
                self.assertFalse(Path(env_file).exists(), dst)

    def test_install_rejects_system_env_file_and_bad_tokens(self):
        with tempfile.TemporaryDirectory() as td:
            dst = str(Path(td) / "install")
            for env_file in ("/etc/passwd", "/etc/shadow", "",
                             "relative/env"):
                r = self.run_script(
                    "deploy/install.sh", MUSE_INSTALL_DIR=dst,
                    MUSE_ENV_FILE=env_file, MUSE_SKIP_SYSTEMD="1")
                self.assertNotEqual(r.returncode, 0, env_file)
                self.assertIn("MUSE_ENV_FILE", r.stderr, env_file)
            # token with a newline would inject extra env lines
            env_file = str(Path(td) / "env")
            r = self.run_script(
                "deploy/install.sh", MUSE_INSTALL_DIR=dst,
                MUSE_ENV_FILE=env_file, MUSE_SKIP_SYSTEMD="1",
                COORDINATOR_TOKEN="a" * 32 + "\nEVIL=1")
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("COORDINATOR_TOKEN", r.stderr)
            self.assertFalse(Path(env_file).exists())
            self.assertFalse(Path(dst).exists())

    def test_install_rejects_bad_domain_path_hub_url(self):
        with tempfile.TemporaryDirectory() as td:
            base = {"MUSE_INSTALL_DIR": str(Path(td) / "install"),
                    "MUSE_ENV_FILE": str(Path(td) / "env"),
                    "MUSE_SKIP_SYSTEMD": "1"}
            for extra in ({"MUSE_DOMAIN": "hub.example.com;id"},
                          {"MUSE_PATH": "/muse/$(id)"},
                          {"MUSE_HUB_URL":
                           "http://hub.example.com/muse"},
                          {"MUSE_HUB_URL":
                           "https://user:pass@hub.example.com"}):
                r = self.run_script("deploy/install.sh",
                                    **{**base, **extra})
                self.assertNotEqual(r.returncode, 0, extra)
                self.assertIn("入口校验未通过", r.stderr, extra)
                self.assertFalse(
                    (Path(td) / "install").exists(), extra)

    def test_bootstrap_rejects_injection_samples(self):
        samples = [
            {"MUSE_DOMAIN": "hub.example.com; } evil {"},
            {"MUSE_DOMAIN": "hub.example.com\n} evil {"},
            {"MUSE_PATH": "/muse;}"},
            {"MUSE_PATH": "/muse/$(id)"},
            {"MUSE_EMAIL": "ops@example.com\n17 3 * * * root id"},
            {"MUSE_PUBLIC_IP": "999.999.999.999"},
            {"MUSE_PUBLIC_IP": "192.0.2.1;id"},
            {"MUSE_BRANCH": "--upload-pack=id"},
            {"MUSE_BRANCH": "main;id"},
            {"MUSE_BRANCH": "../main"},
            {"MUSE_REPO_URL": "ext::sh -c id"},
            {"MUSE_REPO_URL": "--upload-pack=id"},
            {"MUSE_REPO_URL": "http://hub.example.com/repo.git"},
            {"MUSE_REPO_URL":
             "https://user:pass@hub.example.com/repo.git"},
            {"MUSE_SRC_DIR": "/"},
            {"MUSE_SRC_DIR": "/etc"},
            {"MUSE_SRC_DIR": "relative/src"},
            {"COORDINATOR_TOKEN": "a" * 32 + "\nEVIL=1"},
        ]
        for extra in samples:
            r = self.run_script("deploy/bootstrap.sh", **extra)
            self.assertNotEqual(r.returncode, 0,
                                (extra, r.stdout, r.stderr))
            self.assertIn("入口校验未通过", r.stderr, extra)


if __name__ == "__main__":
    unittest.main()
