"""v0.8.1: mbark topic long-connection wake + persistent queue
cursor + lease回收; email wake retired."""
import hashlib
import hmac
import importlib.util
import json
import os
import sys
import threading
import time
import unittest
import urllib.request
from http.server import ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from coordinator.notify import Notifier
from coordinator.queue import TaskQueue, TaskStatus
from coordinator.web import make_handler

_spec = importlib.util.spec_from_file_location(
    "mbark_sub", os.path.join(
        ROOT, "scripts", "mbark-wake-subscribe.py"))
mbark_sub = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mbark_sub)


def _mbark(sent, **kw):
    return Notifier(
        mbark_server="https://mbark.example.com",
        mbark_topic_secret="s" * 32,
        mbark_hmac_key="k" * 32,
        sender=lambda u, p, h=None: sent.append((u, p, h)), **kw)


class MbarkPublishTest(unittest.TestCase):
    def test_publish_topic_pub_token_and_sig(self):
        sent = []
        self.assertTrue(_mbark(sent).publish_wake(
            "muse-3", "t", "body-secret", event="task_assigned",
            task_id="t1"))
        url, payload, headers = sent[0]
        self.assertEqual(
            url,
            "https://mbark.example.com/topic/"
            "muse-wake-muse-3/publish")
        want = hmac.new(b"s" * 32, b"pub:muse-wake-muse-3",
                        hashlib.sha256).hexdigest()
        self.assertEqual(headers["Authorization"],
                         "Bearer " + want)
        self.assertEqual(payload["worker"], "muse-3")
        self.assertNotIn("body-secret", json.dumps(payload))
        self.assertTrue(mbark_sub.verify(
            payload, "muse-3", "k" * 32,
            topic="muse-wake-muse-3"))
        self.assertFalse(mbark_sub.verify(
            payload, "muse-4", "k" * 32,
            topic="muse-wake-muse-3"))

    def test_short_secret_and_bad_server_rejected(self):
        n = Notifier(mbark_server="https://mbark.example.com",
                     mbark_topic_secret="short",
                     mbark_hmac_key="k" * 32,
                     sender=lambda u, p, h=None: None)
        with self.assertRaises(ValueError):
            n.publish_mbark_wake("muse-3", "t", "b")
        n2 = Notifier(mbark_server="http://evil.example.com",
                      mbark_topic_secret="s" * 32,
                      mbark_hmac_key="k" * 32,
                      sender=lambda u, p, h=None: None)
        with self.assertRaises(ValueError):
            n2.publish_mbark_wake("muse-3", "t", "b")

    def test_mbark_failure_falls_back_ntfy(self):
        sent = []
        def sender(url, payload, headers=None):
            if "mbark" in url:
                raise OSError("down")
            sent.append((url, payload, headers))
        n = Notifier(
            mbark_server="https://mbark.example.com",
            mbark_topic_secret="s" * 32, mbark_hmac_key="k" * 32,
            ntfy_server="https://ntfy.example.com",
            ntfy_hmac_key="k" * 32, sender=sender)
        self.assertTrue(n.publish_wake("muse-2", "t", "b"))
        self.assertEqual(len(sent), 1)

    def test_sse_parse_and_cursor_state(self):
        lines = [b": heartbeat\n", b"id: gen1:7\n",
                 b'data: {"event_id":"e1"}\n', b"\n",
                 b"id: gen1:8\n", b"data: {}\n", b"\n"]
        self.assertEqual(
            list(mbark_sub.parse_sse(iter(lines))),
            [("gen1:7", '{"event_id":"e1"}'),
             ("gen1:8", "{}")])


class CursorLeaseTest(unittest.TestCase):
    def test_events_after_first_limit_and_gap(self):
        q = TaskQueue()
        for i in range(5):
            q.record_event("probe", detail={"i": i})
        snap = q.events_after(0, limit=2)
        self.assertEqual([e["seq"] for e in snap["events"]],
                         [1, 2])
        self.assertEqual(snap["next_cursor"], 2)
        self.assertTrue(snap["has_more"])
        snap2 = q.events_after(snap["next_cursor"], limit=100)
        self.assertEqual([e["seq"] for e in snap2["events"]],
                         [3, 4, 5])
        self.assertFalse(snap2["gap"])

    def test_wake_snapshot_pending_backlog(self):
        q = TaskQueue()
        q.register_worker("muse-3")
        a = q.add("mine", "p", assigned_worker="muse-3")
        q.add("other", "p", assigned_worker="muse-4")
        c = q.add("any", "p")
        snap = q.wake_snapshot("muse-3", 0)
        ids = [x["id"] for x in snap["pending"]]
        self.assertIn(a.id, ids)
        self.assertIn(c.id, ids)
        self.assertEqual(snap["pending_total"], 2)

    def test_lease_reclaim_returns_pending(self):
        q = TaskQueue()
        q.register_worker("muse-3")
        t = q.add("job", "p", assigned_worker="muse-3")
        claimed = q.claim_next("muse-3")
        self.assertEqual(claimed.id, t.id)
        t.heartbeat_at = time.time() - 1000
        self.assertEqual(q.reap_stale(300), [t.id])
        self.assertEqual(t.status, TaskStatus.PENDING)
        self.assertEqual(t.claimed_by, "")
        self.assertEqual(t.claim_id, "")


class WatchdogDoorbellTest(unittest.TestCase):
    def _server(self, q, notifier=None):
        srv = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            make_handler(q, allow_no_auth=True,
                         notifier=notifier))
        threading.Thread(target=srv.serve_forever,
                         daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return f"http://127.0.0.1:{srv.server_address[1]}"

    def test_offline_doorbell_once_no_email_task(self):
        sent = []
        q = TaskQueue()
        q.register_worker("muse-3", email="rrw@muse.ai")
        q.register_worker("muse-main")
        q._workers["muse-3"]["last_seen"] = time.time() - 90
        base = self._server(q, _mbark(sent))
        with urllib.request.urlopen(base + "/api/tasks") as r:
            r.read()
        self.assertEqual(len(sent), 1)
        self.assertIn("/topic/muse-wake-muse-3/publish",
                      sent[0][0])
        self.assertEqual(
            [t for t in q.all()
             if "offline_email_wake" in str(t.context)], [])
        with urllib.request.urlopen(base + "/api/tasks") as r:
            r.read()
        self.assertEqual(len(sent), 1)

    def test_wake_cursor_api(self):
        q = TaskQueue()
        q.register_worker("muse-3")
        q.add("job", "p", assigned_worker="muse-3")
        base = self._server(q)
        with urllib.request.urlopen(
                base + "/api/wake-cursor?worker=muse-3"
                       "&since=0") as r:
            data = json.loads(r.read())
        self.assertTrue(data["ok"])
        self.assertEqual(data["pending_total"], 1)
        self.assertGreaterEqual(data["next_cursor"], 1)


if __name__ == "__main__":
    unittest.main()
