"""deploy/quick-add.sh: count/list resolution, preauth calls,
printed one-command-per-member output (stubbed API), plus H6/M16
safety: local worker-name/hub-url validation, shell quoting,
claim_code embedding, no command on preauth failure, owner token
only to a validated loopback API without redirects."""
import json
import os
import shlex
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HUB = "https://hub.example.com/muse"


def command_argv(stdout, worker):
    """Extract the printed switch command for worker and shlex it."""
    for line in stdout.splitlines():
        if "switch-hub.py" in line and f"--worker '{worker}'" in line:
            return shlex.split(line)
    return None


class QuickAddTest(unittest.TestCase):
    def run_qa(self, td, **env):
        log = Path(td) / "preauth.log"
        stub = Path(td) / "api-stub.sh"
        stub.write_text(
            '#!/bin/sh\n'
            f'echo "$1" >> "{log}"\n'
            'printf \'{"claim_code": "code-%s"}\\n\' "$1"\n')
        stub.chmod(0o755)
        e = dict(os.environ, MUSE_HUB_URL=HUB,
                 MUSE_QUICK_ADD_API_CMD=str(stub))
        for k in ("MUSE_QUICK_ADD", "MUSE_QUICK_ADD_COUNT",
                  "MUSE_QUICK_ADD_DRY_RUN"):
            e.pop(k, None)
        e.update(env)
        r = subprocess.run(["sh", "deploy/quick-add.sh"], cwd=ROOT,
                           env=e, capture_output=True, text=True,
                           timeout=60, stdin=subprocess.DEVNULL)
        return r, log.read_text().split() if log.exists() else []

    def test_default_three_with_preauth(self):
        with tempfile.TemporaryDirectory() as td:
            r, called = self.run_qa(td)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual(called, ["muse-1", "muse-2", "muse-3"])
            for name in called:
                argv = command_argv(r.stdout, name)
                self.assertIsNotNone(argv, r.stdout)
                # every interpolation is shell-quoted: shlex must
                # recover the exact values as single argv tokens
                self.assertEqual(
                    argv[argv.index("--hub") + 1], HUB)
                self.assertIn("--claim", argv)
                self.assertEqual(
                    argv[argv.index("--claim-code") + 1],
                    f"code-{name}")
                self.assertEqual(
                    argv[argv.index("--worker") + 1], name)
            self.assertIn("过期", r.stdout)
            self.assertIn("管理 Muse", r.stdout)

    def test_count_and_zero_and_cap(self):
        with tempfile.TemporaryDirectory() as td:
            r, called = self.run_qa(td, MUSE_QUICK_ADD_COUNT="5")
            self.assertEqual(len(called), 5)
            self.assertIn("--worker 'muse-5'", r.stdout)
        with tempfile.TemporaryDirectory() as td:
            r, called = self.run_qa(td, MUSE_QUICK_ADD_COUNT="0")
            self.assertEqual(called, [])
            self.assertIn("不生成", r.stdout)
        with tempfile.TemporaryDirectory() as td:
            r, called = self.run_qa(td, MUSE_QUICK_ADD_COUNT="99")
            self.assertEqual(len(called), 20)
            self.assertIn("上限 20", r.stderr)

    def test_explicit_list_wins_and_invalid_count_falls_back(self):
        with tempfile.TemporaryDirectory() as td:
            r, called = self.run_qa(
                td, MUSE_QUICK_ADD="alice bob",
                MUSE_QUICK_ADD_COUNT="5")
            self.assertEqual(called, ["alice", "bob"])
        with tempfile.TemporaryDirectory() as td:
            r, called = self.run_qa(td, MUSE_QUICK_ADD_COUNT="abc")
            self.assertEqual(len(called), 3)
            self.assertIn("回落默认 3", r.stderr)

    def test_invalid_worker_names_rejected_no_command(self):
        for bad in ("$(id)", "a;id", "a$(id)", "--code", "-x",
                    "owner", "ALL", "system", "a/b", "a'b",
                    'a"b', "a|id", "a`id`", ".hidden", "a" * 65,
                    "good-name $(id)"):
            with tempfile.TemporaryDirectory() as td:
                r, called = self.run_qa(td, MUSE_QUICK_ADD=bad)
                self.assertNotEqual(r.returncode, 0, (bad, r.stdout))
                self.assertNotIn("curl -fsSL", r.stdout, bad)
                self.assertEqual(called, [], bad)

    def test_invalid_hub_url_rejected_no_command(self):
        for bad in ("https://hub.example.com/$(id)",
                    "http://hub.example.com/muse",
                    "https://user:pass@hub.example.com/muse",
                    "https://hub.example.com/muse?x=1",
                    "https://hub.example.com/a b",
                    "https://hub.example.com/';id;echo '"):
            with tempfile.TemporaryDirectory() as td:
                r, called = self.run_qa(td, MUSE_HUB_URL=bad,
                                        MUSE_QUICK_ADD_COUNT="1")
                self.assertNotEqual(r.returncode, 0, (bad, r.stdout))
                self.assertNotIn("curl -fsSL", r.stdout, bad)
                self.assertEqual(called, [], bad)

    def test_preauth_failure_prints_no_usable_command(self):
        with tempfile.TemporaryDirectory() as td:
            r, _ = self.run_qa(td, MUSE_QUICK_ADD_COUNT="1",
                               MUSE_QUICK_ADD_API_CMD="false")
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("预授权失败", r.stdout)
            self.assertIn("未生成可用命令", r.stdout)
            self.assertNotIn("curl -fsSL", r.stdout)
            self.assertNotIn("--claim", r.stdout)

    def test_preauth_without_claim_code_prints_no_command(self):
        # API answers 200 but no claim_code: the printed command
        # could never claim, so it must not be printed at all.
        with tempfile.TemporaryDirectory() as td:
            r, _ = self.run_qa(td, MUSE_QUICK_ADD_COUNT="1",
                               MUSE_QUICK_ADD_API_CMD="true")
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("预授权失败", r.stdout)
            self.assertNotIn("curl -fsSL", r.stdout)

    def test_non_loopback_hub_local_never_gets_owner_token(self):
        with tempfile.TemporaryDirectory() as td:
            e = dict(os.environ, MUSE_HUB_URL=HUB,
                     MUSE_QUICK_ADD_COUNT="1",
                     MUSE_OWNER_TOKEN="owner-test-token",
                     MUSE_HUB_LOCAL="https://hub.example.com")
            e.pop("MUSE_QUICK_ADD", None)
            e.pop("MUSE_QUICK_ADD_API_CMD", None)
            r = subprocess.run(["sh", "deploy/quick-add.sh"], cwd=ROOT,
                               env=e, capture_output=True, text=True,
                               timeout=60, stdin=subprocess.DEVNULL)
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("MUSE_HUB_LOCAL", r.stderr)
            self.assertNotIn("curl -fsSL", r.stdout)
            self.assertNotIn("owner-test-token",
                             r.stdout + r.stderr)

    def _serve(self, handler):
        srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=srv.serve_forever,
                         daemon=True).start()
        return srv

    def test_preauth_sends_origin_and_browser_ua(self):
        seen = {}
        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                seen["origin"] = self.headers.get("Origin")
                seen["ua"] = self.headers.get("User-Agent")
                seen["auth"] = self.headers.get("Authorization")
                n = int(self.headers.get("Content-Length", 0))
                seen["body"] = json.loads(self.rfile.read(n) or b"{}")
                payload = json.dumps(
                    {"claim_code": "WXYZ-2345-6789"}).encode()
                self.send_response(201)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers(); self.wfile.write(payload)
            def log_message(self, *a):
                pass
        srv = self._serve(H)
        try:
            e = dict(os.environ, MUSE_HUB_URL=HUB,
                     MUSE_QUICK_ADD_COUNT="1",
                     MUSE_OWNER_TOKEN="owner-test-token",
                     http_proxy="http://127.0.0.1:1",
                     https_proxy="http://127.0.0.1:1",
                     MUSE_HUB_LOCAL=
                     f"http://127.0.0.1:{srv.server_address[1]}")
            e.pop("MUSE_QUICK_ADD", None)
            e.pop("MUSE_QUICK_ADD_API_CMD", None)
            r = subprocess.run(["sh", "deploy/quick-add.sh"], cwd=ROOT,
                               env=e, capture_output=True, text=True,
                               timeout=60, stdin=subprocess.DEVNULL)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("预授权已开", r.stdout)
            # claim_code from the response is embedded, quoted
            self.assertIn("--claim-code 'WXYZ-2345-6789'", r.stdout)
            self.assertEqual(
                seen["origin"],
                f"http://127.0.0.1:{srv.server_address[1]}")
            self.assertIn("Mozilla/5.0", seen["ua"])
            self.assertEqual(seen["body"]["worker"], "muse-1")
            self.assertNotIn("owner-test-token", r.stdout)
        finally:
            srv.shutdown(); srv.server_close()

    def test_preauth_redirect_never_carries_owner_token(self):
        second_hits = []
        class Second(BaseHTTPRequestHandler):
            def do_POST(self):
                second_hits.append(
                    self.headers.get("Authorization"))
                self.send_response(201)
                self.end_headers(); self.wfile.write(b"{}")
            def log_message(self, *a):
                pass
        second = self._serve(Second)
        class First(BaseHTTPRequestHandler):
            def do_POST(self):
                n = int(self.headers.get("Content-Length", 0))
                self.rfile.read(n)
                self.send_response(302)
                self.send_header(
                    "Location",
                    f"http://127.0.0.1:{second.server_address[1]}"
                    "/api/enroll/preauthorize")
                self.end_headers()
            def log_message(self, *a):
                pass
        first = self._serve(First)
        try:
            e = dict(os.environ, MUSE_HUB_URL=HUB,
                     MUSE_QUICK_ADD_COUNT="1",
                     MUSE_OWNER_TOKEN="owner-test-token",
                     MUSE_HUB_LOCAL=
                     f"http://127.0.0.1:{first.server_address[1]}")
            e.pop("MUSE_QUICK_ADD", None)
            e.pop("MUSE_QUICK_ADD_API_CMD", None)
            r = subprocess.run(["sh", "deploy/quick-add.sh"], cwd=ROOT,
                               env=e, capture_output=True, text=True,
                               timeout=60, stdin=subprocess.DEVNULL)
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("预授权失败", r.stdout)
            self.assertNotIn("curl -fsSL", r.stdout)
            self.assertEqual(second_hits, [])
        finally:
            first.shutdown(); first.server_close()
            second.shutdown(); second.server_close()


if __name__ == "__main__":
    unittest.main()
