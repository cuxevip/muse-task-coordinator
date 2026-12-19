"""v0.7.82: empty tasks must not waste tokens.

Worker routine broadcasts wake only muse-main; input_required
owner wakes are never requeued into the same park; already-read
messages cancel their pending wake; stale member wakes expire.
"""
import sys
import unittest

sys.path.insert(0, ".")
from coordinator import TaskQueue
from tests.test_inbox_pagination import Hub, OWNER, W2


class TestEmptyZeroToken(unittest.TestCase):
    def setUp(self):
        self.hub = Hub()
        for name in ("muse-main", "muse-2", "muse-3"):
            self.hub.q.register_worker(name)

    def tearDown(self):
        self.hub.close()

    def wakes(self):
        return [t for t in self.hub.q.all()
                if str(t.context or "").endswith(
                    tuple("msg=" + m for m in ("",))) or
                "chat_wake" in str(t.context or "")]

    def test_worker_broadcast_wakes_only_main(self):
        code, out = self.hub.call(
            "POST", "/api/chat",
            {"to": "all", "text": "例行恢复报：在线"}, W2)
        self.assertEqual(code, 201, out)
        targets = {t.assigned_worker for t in self.wakes()
                   if t.status.value == "pending"}
        self.assertEqual(targets, {"muse-main"})

    def test_worker_direct_still_wakes_recipient(self):
        code, out = self.hub.call(
            "POST", "/api/chat",
            {"to": "muse-3", "text": "帮我看这个 bug"}, W2)
        self.assertEqual(code, 201, out)
        targets = {t.assigned_worker for t in self.wakes()
                   if t.status.value == "pending"}
        self.assertEqual(targets, {"muse-3"})

    def test_owner_broadcast_wakes_everyone(self):
        code, out = self.hub.call(
            "POST", "/api/chat", {"to": "all", "text": "开会"}, OWNER)
        self.assertEqual(code, 201, out)
        targets = {t.assigned_worker for t in self.wakes()
                   if t.status.value == "pending"}
        self.assertEqual(targets, {"muse-main", "muse-2", "muse-3"})

    def test_read_cancels_pending_wake(self):
        code, out = self.hub.call(
            "POST", "/api/chat", {"to": "muse-2", "text": "看一下"},
            OWNER)
        self.assertEqual(code, 201, out)
        msg_id = out["message"]["id"]
        wake = [t for t in self.wakes()
                if t.assigned_worker == "muse-2"][0]
        self.assertEqual(wake.status.value, "pending")
        code, out = self.hub.call(
            "POST", "/api/chat/read",
            {"worker": "muse-2", "ids": [msg_id]}, W2)
        self.assertEqual(code, 200, out)
        self.assertEqual(wake.status.value, "canceled")

    def test_input_required_owner_wake_never_requeues(self):
        q = TaskQueue()
        task = q.add("wake", "reply", assigned_worker="muse-4",
                     context="owner_chat_wake msg=abc")
        task.status = task.status.__class__("input_required")
        _, action = q.requeue_owner_wake(task.id, 3, now=2000)
        self.assertIsNone(action)
        self.assertEqual(task.status.value, "input_required")
        task.status = task.status.__class__("pending")
        _, action = q.requeue_owner_wake(task.id, 3, now=2000)
        self.assertEqual(action, "requeued")


if __name__ == "__main__":
    unittest.main()
