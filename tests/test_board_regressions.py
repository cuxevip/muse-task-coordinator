"""Board regressions: inline JS must parse, CSP must allow fetch.

A quoting bug in the members table (''+name+'') plus a literal
newline inside a JS string made the whole board script a syntax
error (clicks dead), and the Python board CSP lacked connect-src
so every fetch was blocked. Both are pinned here.
"""
import json
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, ".")
from coordinator import TaskQueue
from coordinator.board import render_board
from coordinator.web import make_handler

OWNER = "owner-token-0123456789abcdef0123456789"


def scripts_of(html):
    return [s for s in re.findall(r"<script>(.*?)</script>", html, re.S)
            if s.strip()]


@unittest.skipUnless(shutil.which("node"), "node required")
class TestBoardJsSyntax(unittest.TestCase):
    def test_all_inline_scripts_parse(self):
        html = render_board(
            version="0", tasks=[], counts={}, workers=[],
            worker_names=["muse-2"], events=[], messages=[],
            threads=[], summary_md="")
        scripts = scripts_of(html)
        self.assertGreaterEqual(len(scripts), 2)
        for i, js in enumerate(scripts):
            with tempfile.NamedTemporaryFile(
                    "w", suffix=".js", delete=False) as f:
                f.write(js)
                path = f.name
            r = subprocess.run(["node", "--check", path],
                               capture_output=True, text=True)
            Path(path).unlink(missing_ok=True)
            self.assertEqual(r.returncode, 0,
                             f"script #{i}: {r.stderr[:800]}")
        # The broken quoting pattern must not come back.
        self.assertNotIn("''+escHtml", html)
        self.assertIn('data-act="prio"', html)
        self.assertIn("weekly_free_quota_percent", html)
        self.assertIn('data-en="Free quota"', html)
        self.assertIn('data-en="New Muse name"', html)


class TestBoardCsp(unittest.TestCase):
    def test_board_csp_allows_same_origin_fetch(self):
        srv = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            make_handler(TaskQueue(), owner_token=OWNER))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            req = urllib.request.Request(
                f"http://127.0.0.1:{srv.server_address[1]}/",
                headers={"Authorization": "Bearer " + OWNER})
            with urllib.request.urlopen(req) as r:
                csp = r.headers.get("Content-Security-Policy", "")
                body = r.read().decode()
            self.assertIn("connect-src 'self'", csp)
            self.assertIn("default-src 'none'", csp)
            self.assertIn("frame-ancestors 'none'", csp)
            self.assertIn("添加新 Muse", body)
        finally:
            srv.shutdown(); srv.server_close()


if __name__ == "__main__":
    unittest.main()
