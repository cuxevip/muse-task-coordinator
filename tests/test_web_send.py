"""Web group-chat send regression (2026-12-16).

Behind nginx every request reaches the Python server from
127.0.0.1, so the per-IP concurrency cap (32) was a whole-hub
cap: the board loading dozens of chat images/videos filled it
and the owner's send POST was connection-reset. Pins: loopback
proxy exempt from the per-IP cap, chat media does not saturate
connections (lazy images, preload=none video), and the chat
send POST retries network errors.
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, ".")
from coordinator.board import render_board

ROOT = Path(__file__).resolve().parent.parent


class TestWebSend(unittest.TestCase):
    def test_loopback_proxy_exempt_from_per_ip_cap(self):
        src = (ROOT / "coordinator" / "web.py").read_text()
        self.assertIn('ip not in ("127.0.0.1", "::1")', src)
        self.assertIn('if ip in ("127.0.0.1", "::1"):', src)
        # Global thread bound stays.
        self.assertIn("BoundedSemaphore(max_threads)", src)

    def test_chat_media_does_not_saturate_connections(self):
        msg = {"id": "m1", "from": "muse-2", "to": "all",
               "text": "hi", "ts": 1,
               "files": [
                   {"id": "f1", "name": "a.png",
                    "content_type": "image/png", "size": 1,
                    "sha256": "x"},
                   {"id": "f2", "name": "b.mp4",
                    "content_type": "video/mp4", "size": 1,
                    "sha256": "y"}]}
        html = render_board(
            version="0", tasks=[], counts={}, workers=[],
            worker_names=["muse-2"], events=[], messages=[msg],
            threads=[], summary_md="")
        self.assertIn("loading=lazy", html)
        self.assertIn("preload=none", html)
        self.assertNotIn("preload=metadata", html)

    def test_chat_send_retries_network_errors_both_boards(self):
        for rel in ("coordinator/board.py",
                    "cloudflare-worker/src/worker.js"):
            src = (ROOT / rel).read_text()
            self.assertIn('path.endsWith("/api/chat")?3:1', src, rel)
            self.assertNotIn("preload=metadata", src, rel)


if __name__ == "__main__":
    unittest.main()
