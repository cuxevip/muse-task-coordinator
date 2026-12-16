"""Inbox cursor pagination + poll-hub claim/execution split
(v0.7.58): before/after pages never skip/repeat, bad cursor 400,
poller spools instead of executing and reads incrementally."""
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from urllib.parse import quote

sys.path.insert(0, ".")
from coordinator import TaskQueue
from coordinator.web import make_handler

OWNER = "owner-token-0123456789abcdef0123456789"
W2 = "worker2-token-0123456789abcdef01234"


class Hub:
    def __init__(self):
        self.q = TaskQueue()
        self.srv = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            make_handler(self.q, owner_token=OWNER,
                         worker_tokens={"muse-2": W2}))
        threading.Thread(target=self.srv.serve_forever,
                         daemon=True).start()
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def call(self, method, path, obj=None, tok=None):
        req = urllib.request.Request(
            self.base + path, method=method,
            data=json.dumps(obj).encode() if obj is not None else None,
            headers={"Content-Type": "application/json",
                     **({"Authorization": "Bearer " + tok}
                        if tok else {})})
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    def close(self):
        self.srv.shutdown(); self.srv.server_close()


class TestInboxPagination(unittest.TestCase):
    def setUp(self):
        self.hub = Hub()
        for i in range(1, 6):
            code, _ = self.hub.call(
                "POST", "/api/chat", {"to": "all", "text": f"m{i}"},
                OWNER)
            self.assertEqual(code, 201)

    def tearDown(self):
        self.hub.close()

    def texts(self, path):
        code, out = self.hub.call("GET", path, tok=OWNER)
        self.assertEqual(code, 200, out)
        return out, [m["text"] for m in out["messages"]]

    def test_before_pages_walk_to_oldest(self):
        p1, t = self.texts("/api/chat/inbox?limit=2")
        self.assertEqual(t, ["m4", "m5"])
        self.assertTrue(p1["has_more"])
        p2, t = self.texts("/api/chat/inbox?limit=2&before="
                           + quote(p1["next_before"]))
        self.assertEqual(t, ["m2", "m3"])
        self.assertTrue(p2["has_more"])
        p3, t = self.texts("/api/chat/inbox?limit=2&before="
                           + quote(p2["next_before"]))
        self.assertEqual(t, ["m1"])
        self.assertFalse(p3["has_more"])

    def test_after_pages_incremental_no_repeats(self):
        p, _ = self.texts("/api/chat/inbox?limit=5")
        first = p["messages"][0]
        cursor = f"{first['ts']}:{first['id']}"
        a1, t = self.texts("/api/chat/inbox?limit=2&after="
                           + quote(cursor))
        self.assertEqual(t, ["m2", "m3"])
        self.assertTrue(a1["has_more"])
        a2, t = self.texts("/api/chat/inbox?limit=2&after="
                           + quote(a1["next_after"]))
        self.assertEqual(t, ["m4", "m5"])
        self.assertFalse(a2["has_more"])

    def test_bad_cursor_400(self):
        code, _ = self.hub.call("GET", "/api/chat/inbox?before=nope",
                                tok=OWNER)
        self.assertEqual(code, 400)
        p, _ = self.texts("/api/chat/inbox?limit=2")
        code, _ = self.hub.call(
            "GET", "/api/chat/inbox?before=" + quote(p["next_before"])
            + "&after=" + quote(p["next_after"]), tok=OWNER)
        self.assertEqual(code, 400)


class TestPollHubSplit(unittest.TestCase):
    def test_round_spools_and_reads_incrementally(self):
        import importlib.util
        hub = Hub()
        try:
            hub.call("POST", "/api/chat",
                     {"to": "all", "text": "旧消息"}, OWNER)
            task = hub.q.add("干活", "p", assigned_worker="muse-2")
            spec = importlib.util.spec_from_file_location(
                "poll_hub", os.path.join(
                    os.path.dirname(__file__), "..", "scripts",
                    "poll-hub.py"))
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            with tempfile.TemporaryDirectory() as td:
                cfg_path = os.path.join(td, "config.json")
                config = {"hub_url": hub.base, "worker": "muse-2",
                          "poll_seconds": 60, "config_version": 0}
                # round 1: baseline cursor (no replay), claim spooled
                mod.poll_once(config, cfg_path, W2)
                self.assertFalse(os.path.exists(
                    os.path.join(td, "inbox.jsonl")))
                with open(os.path.join(td, "claimed.jsonl")) as f:
                    claimed = [json.loads(x) for x in f]
                # wake task (priority 950) claims before the work
                # task; both spool, neither executes in the poller
                self.assertTrue(claimed[0]["task"]["id"])
                self.assertEqual(
                    os.stat(os.path.join(td, "claimed.jsonl"))
                    .st_mode & 0o777, 0o600)
                # round 2: only the new message is spooled
                hub.call("POST", "/api/chat",
                         {"to": "all", "text": "新消息"}, OWNER)
                mod.poll_once(config, cfg_path, W2, mode="inbox")
                with open(os.path.join(td, "inbox.jsonl")) as f:
                    spooled = [json.loads(x) for x in f]
                self.assertEqual([m["text"] for m in spooled],
                                 ["新消息"])
                # claim-only does not touch inbox spool again, and
                # now claims the work task itself
                for _ in range(4):
                    mod.poll_once(config, cfg_path, W2, mode="claim")
                with open(os.path.join(td, "claimed.jsonl")) as f:
                    claimed = [json.loads(x) for x in f]
                self.assertIn(task.id,
                              [c["task"]["id"] for c in claimed])
                with open(os.path.join(td, "inbox.jsonl")) as f:
                    self.assertEqual(len(f.readlines()), 1)
        finally:
            hub.close()



class TestMonotonicMessageTs(unittest.TestCase):
    """v0.7.63 regression (muse-4 flaky pagination): messages
    sharing a timestamp sorted by (ts, random id) came back in
    random order. New messages get a strictly increasing ts;
    re-putting an existing message keeps its ts."""

    def test_same_ts_messages_keep_insertion_order(self):
        from coordinator.chatstore import ChatStore, uid
        store = ChatStore()
        ids = []
        for i in range(1, 6):
            mid = uid()
            ids.append(mid)
            store.put_message({
                "id": mid, "thread_id": "all", "from": "owner",
                "to": "all", "text": f"m{i}", "file_ids": [],
                "links": [], "reply_to": "", "ts": 1000.0,
                "read_by": {}})
        msgs = store.list_messages(limit=5)
        self.assertEqual([m["text"] for m in msgs],
                         ["m1", "m2", "m3", "m4", "m5"])
        tss = [m["ts"] for m in msgs]
        self.assertEqual(tss, sorted(tss))
        self.assertEqual(len(set(tss)), 5)
        # re-put (read_by mark) must not move the message
        again = dict(msgs[0])
        again["read_by"] = {"muse-2": 2000.0}
        store.put_message(again)
        msgs2 = store.list_messages(limit=5)
        self.assertEqual([m["text"] for m in msgs2],
                         ["m1", "m2", "m3", "m4", "m5"])
        self.assertEqual(msgs2[0]["ts"], tss[0])


if __name__ == "__main__":
    unittest.main()
