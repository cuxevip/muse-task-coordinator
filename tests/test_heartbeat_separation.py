"""v0.7.73: heartbeat/execution separation, busy != offline,
corrupt spool isolation, minimal update envelope, wake merge."""
import importlib.util
import json
import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, ".")
from coordinator import TaskQueue
from tests.test_inbox_pagination import Hub, OWNER, W2


def load_poll():
    spec = importlib.util.spec_from_file_location(
        "poll_hub", os.path.join(os.path.dirname(__file__),
                                 "..", "scripts", "poll-hub.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestBusyPresence(unittest.TestCase):
    def test_busy_member_not_offline_alert(self):
        q = TaskQueue()
        q.register_worker("muse-2", meta={
            "version": "0.7.73", "busy": True,
            "executing_task": "task-abc", "spool_pending": 3})
        q._workers["muse-2"]["last_seen"] = time.time() - 900
        card = [w for w in q.workers()
                if w["name"] == "muse-2"][0]
        self.assertTrue(card["busy"])
        self.assertEqual(card["presence"], "busy")
        self.assertEqual(card["executing_task"], "task-abc")
        self.assertEqual(card["spool_pending"], 3)

    def test_idle_member_still_alerts(self):
        q = TaskQueue()
        q.register_worker("muse-2", meta={"version": "0.7.73"})
        q._workers["muse-2"]["last_seen"] = time.time() - 900
        card = [w for w in q.workers()
                if w["name"] == "muse-2"][0]
        self.assertFalse(card["busy"])
        self.assertEqual(card["presence"], "alert")


class TestSpoolIsolation(unittest.TestCase):
    def test_corrupt_spool_isolated_data_preserved(self):
        mod = load_poll()
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "claimed.jsonl"), "w") as f:
                f.write('{"ok": 1}\nnot-json\n')
            with open(os.path.join(d, "inbox.jsonl"), "w") as f:
                f.write('{"id": "m1"}\n')
            counts = mod.spool_check(d)
            self.assertEqual(counts["claimed.jsonl"], 0)
            self.assertEqual(counts["inbox.jsonl"], 1)
            aside = [n for n in os.listdir(d)
                     if n.startswith("claimed.jsonl.corrupt-")]
            self.assertEqual(len(aside), 1)
            with open(os.path.join(d, aside[0])) as f:
                self.assertIn("not-json", f.read())
            state = mod.executor_state(d)
            self.assertTrue(state["busy"])  # inbox backlog
            self.assertEqual(state["spool_pending"], 1)

    def test_executing_json_marks_busy(self):
        mod = load_poll()
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "executing.json"), "w") as f:
                json.dump({"task_id": "t-123"}, f)
            state = mod.executor_state(d)
            self.assertTrue(state["busy"])
            self.assertEqual(state["executing_task"], "t-123")


class TestUpdateEnvelopeAndWakeMerge(unittest.TestCase):
    def test_minimal_envelope_and_no_redispatch_after_return(self):
        hub = Hub()
        try:
            hub.call("POST", "/api/workers",
                     {"worker": "muse-2",
                      "meta": {"version": "0.7.72"}}, W2)
            hub.call("GET", "/api/client-config", tok=W2)
            ups = [t for t in hub.q.all() if str(
                t.context or "").startswith("scheduled_update")]
            self.assertEqual(len(ups), 1)
            self.assertTrue(ups[0].title.startswith("版本更新"))
            for trigger in ("git pull", "下载", "执行任意"):
                self.assertNotIn(trigger, ups[0].prompt)
            self.assertLess(len(ups[0].prompt), 120)
            # safety return -> input_required, tick again: the
            # same envelope must not auto re-dispatch
            ups[0].status = ups[0].status.__class__(
                "input_required")
            ups[0].input_request = {
                "question": "领取内容未通过系统安全检查"}
            hub.call("GET", "/api/client-config", tok=W2)
            ups2 = [t for t in hub.q.all() if str(
                t.context or "").startswith("scheduled_update")]
            self.assertEqual(len(ups2), 1)
            code, out = hub.call("GET", "/api/tasks", tok=OWNER)
            row = [t for t in out["tasks"]
                   if t["id"] == ups[0].id][0]
            self.assertTrue(row["safety_returned"])
        finally:
            hub.close()

    def test_wake_merge_one_pending_per_member(self):
        hub = Hub()
        try:
            hub.call("POST", "/api/workers",
                     {"worker": "muse-2"}, W2)
            for i in range(3):
                hub.call("POST", "/api/chat",
                         {"to": "all", "text": f"msg{i}"}, OWNER)
            wakes = [t for t in hub.q.all()
                     if t.assigned_worker == "muse-2"
                     and t.status.value == "pending"
                     and "chat_wake" in str(t.context or "")]
            self.assertEqual(len(wakes), 1)
        finally:
            hub.close()


if __name__ == "__main__":
    unittest.main()
