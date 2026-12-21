"""Board group chat auto-refresh: incremental, never a page reload.

GET /api/chat/messages?since=<ts> is owner-only and returns only
newer messages; the board polls it every 5s and appends bubbles,
leaving the input box, focus and member chips untouched.
"""
import json
import sys
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

sys.path.insert(0, ".")
from coordinator import TaskQueue
from coordinator.board import render_board
from coordinator.web import make_handler

OWNER = "owner-token-0123456789abcdef0123456789"
W2 = "worker2-token-0123456789abcdef01234"


class Hub:
    def __init__(self):
        self.srv = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            make_handler(TaskQueue(), owner_token=OWNER,
                         worker_tokens={"muse-2": W2}))
        threading.Thread(target=self.srv.serve_forever,
                         daemon=True).start()
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def call(self, method, path, obj=None, tok=None):
        req = urllib.request.Request(
            self.base + path, method=method,
            data=json.dumps(obj).encode() if obj is not None else None,
            headers={"Content-Type": "application/json",
                     **({"Authorization": "Bearer " + tok} if tok else {})})
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    def close(self):
        self.srv.shutdown(); self.srv.server_close()


class TestChatMessagesEndpoint(unittest.TestCase):
    def setUp(self):
        self.hub = Hub()

    def tearDown(self):
        self.hub.close()

    def test_incremental_since_and_owner_only(self):
        code, out = self.hub.call(
            "POST", "/api/chat", {"to": "all", "text": "第一条"}, OWNER)
        self.assertEqual(code, 201)
        code, feed = self.hub.call(
            "GET", "/api/chat/messages?since=0", tok=OWNER)
        self.assertEqual(code, 200)
        texts = [m["text"] for m in feed["messages"]]
        self.assertIn("第一条", texts)
        last_ts = max(m["ts"] for m in feed["messages"])
        first_ids = {m["id"] for m in feed["messages"]}
        # nothing newer than the last message
        code, feed = self.hub.call(
            "GET", f"/api/chat/messages?since={last_ts}", tok=OWNER)
        self.assertEqual(code, 200)
        self.assertEqual(feed["messages"], [])
        # a new message shows up incrementally, old ones do not repeat
        code, _ = self.hub.call(
            "POST", "/api/chat", {"to": "owner", "text": "第二条"}, W2)
        self.assertEqual(code, 201)
        code, feed = self.hub.call(
            "GET", f"/api/chat/messages?since={last_ts}", tok=OWNER)
        self.assertEqual([m["text"] for m in feed["messages"]], ["第二条"])
        self.assertTrue(first_ids.isdisjoint(
            m["id"] for m in feed["messages"]))
        self.assertEqual(feed["messages"][0]["from_display"], "老二")
        # worker token and anonymous are refused (owner feed)
        code, _ = self.hub.call(
            "GET", "/api/chat/messages?since=0", tok=W2)
        self.assertEqual(code, 403)
        code, _ = self.hub.call("GET", "/api/chat/messages?since=0")
        self.assertEqual(code, 401)


class TestBoardChatPollJs(unittest.TestCase):
    def test_poll_appends_without_reload(self):
        html = render_board(
            version="0", tasks=[], counts={}, workers=[],
            worker_names=["muse-2"], events=[],
            messages=[{"id": "a" * 32, "from": "muse-2", "to": "all",
                       "text": "hi", "ts": 1700000000}],
            threads=[], summary_md="")
        self.assertIn('id=chat-wx', html)
        self.assertIn('data-last-ts="1700000000"', html)
        self.assertIn('data-mid="' + "a" * 32 + '"', html)
        self.assertIn("/api/chat/messages?since=", html)
        self.assertIn("setInterval(pollChat,5000)", html)
        self.assertIn("visibilitychange", html)
        self.assertIn("insertAdjacentHTML", html)
        self.assertIn("chat-new-tip", html)
        # v0.8.4: batchManage/manageTask reload after delete;
        # chat polling itself must still append without reload.
        poll = html.split("async function pollChat()", 1)[1]
        poll = poll.split("chatInit();", 1)[0]
        self.assertNotIn("location.reload", poll)
        self.assertNotIn("不自动刷新", html)


if __name__ == "__main__":
    unittest.main()
