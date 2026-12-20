"""v0.8.0: heartbeat-timeout email wake + immediate laoda wake."""
import json
import os
import sys
import threading
import time
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from coordinator.disposition import intent_gate
from coordinator.notify import send_offline_wake_email
from coordinator.queue import TaskQueue
from coordinator.web import make_handler


class OfflineWakeEmailTest(unittest.TestCase):
    def test_sent_via_worker_emails_seed(self):
        sent = []
        env = {"WORKER_EMAILS": json.dumps({"muse-3": "rrw@muse.ai"})}
        r = send_offline_wake_email("muse-3", 75, sender=sent.append,
                                    env=env)
        self.assertEqual(r, "sent")
        self.assertEqual(sent[0]["To"], "rrw@muse.ai")
        self.assertIn("75", sent[0].get_content())

    def test_no_address_and_no_smtp(self):
        self.assertEqual(
            send_offline_wake_email("muse-2", 75, env={}),
            "no_address")
        self.assertEqual(
            send_offline_wake_email("muse-3", 75,
                                    env={"SMTP_HOST": ""},
                                    to="rrw@muse.ai"),
            "no_smtp")

    def test_malformed_address_never_sent(self):
        sent = []
        r = send_offline_wake_email(
            "muse-3", 75, sender=sent.append, env={},
            to="rrw@muse.ai\r\nBcc: x@y.z")
        self.assertEqual(r, "no_address")
        self.assertEqual(sent, [])


class IntentGateTest(unittest.TestCase):
    def test_direct_to_main_immediate(self):
        self.assertEqual(intent_gate("muse-3", "方案如下",
                                     "muse-main"), "immediate")

    def test_at_laoda_immediate(self):
        self.assertEqual(intent_gate("muse-3", "老大，请老大定",
                                     "all"), "immediate")
        self.assertEqual(intent_gate("muse-3", "掉线了", "all"),
                         "immediate")

    def test_routine_broadcast_batches(self):
        self.assertEqual(
            intent_gate("muse-4", "在线 v0.8.0 心跳正常", "all"),
            "batch")


class WatchdogOfflineWakeTest(unittest.TestCase):
    def _server(self, q):
        srv = ThreadingHTTPServer(
            ("127.0.0.1", 0), make_handler(q, allow_no_auth=True))
        threading.Thread(target=srv.serve_forever,
                         daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return f"http://127.0.0.1:{srv.server_address[1]}"

    def _get(self, base, path="/api/tasks"):
        with urllib.request.urlopen(base + path) as r:
            return json.loads(r.read() or b"{}")

    def test_offline_episode_wakes_main_once(self):
        q = TaskQueue()
        q.register_worker("muse-3", email="rrw@muse.ai")
        q.register_worker("muse-main")
        q._workers["muse-3"]["last_seen"] = time.time() - 90
        base = self._server(q)
        with mock.patch.dict(os.environ, {"SMTP_HOST": ""}):
            self._get(base)
            wakes = [t for t in q.all()
                     if str(t.context).startswith(
                         "offline_email_wake")]
            self.assertEqual(len(wakes), 1)
            self.assertEqual(wakes[0].assigned_worker, "muse-main")
            self.assertIn("rrw@muse.ai", wakes[0].prompt)
            # second tick (throttle bypassed by time travel on
            # the episode stamp): still one wake per episode
            self._get(base)
            wakes = [t for t in q.all()
                     if str(t.context).startswith(
                         "offline_email_wake")]
            self.assertEqual(len(wakes), 1)

    def test_online_worker_no_wake(self):
        q = TaskQueue()
        q.register_worker("muse-3", email="rrw@muse.ai")
        base = self._server(q)
        with mock.patch.dict(os.environ, {"SMTP_HOST": ""}):
            self._get(base)
        self.assertEqual([t for t in q.all()
                          if str(t.context).startswith(
                              "offline_email_wake")], [])


if __name__ == "__main__":
    unittest.main()
