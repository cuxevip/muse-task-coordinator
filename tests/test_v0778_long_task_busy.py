"""v0.7.78: long-task protection busy check (Worker parity).

Protect iff heartbeat fresh AND (busy OR executing) AND
executing_task matches. busy=False with a residual executing_task
(idle executor, poller alive) must park/reap; a real long task
(busy/executing True, id matching, heartbeat fresh) must survive
60 minutes. Absent busy/executing does not protect.
"""
import sys
import unittest

sys.path.insert(0, ".")
from coordinator.queue import TaskQueue, TaskStatus, executing_this_task
from coordinator.protocol import apply_message, claim_msg

NOW = 1_800_000_000.0
HOUR = 3600.0


def running_task(meta, last_seen_age=10.0, age=HOUR):
    q = TaskQueue()
    t = q.add("long", "p")
    apply_message(q, claim_msg(t.id, "w"))
    meta = dict(meta)
    meta.setdefault("executing_task", t.id)
    q.register_worker("w", meta=meta)
    q._workers["w"]["last_seen"] = NOW - last_seen_age
    t.heartbeat_at = NOW - age
    t.updated_at = NOW - age
    return q, t


class TestExecutingThisTask(unittest.TestCase):
    def card(self, meta, age=10.0):
        return {"last_seen": NOW - age, "meta": meta}

    def test_matrix(self):
        cases = [
            # protected: fresh AND (busy OR executing) AND id match
            ({"busy": True, "executing": True,
              "executing_task": "t1"}, 10, True),   # poll-hub real
            ({"busy": True, "executing_task": "t1"}, 10, True),
            ({"busy": False, "executing": True,
              "executing_task": "t1"}, 10, True),   # OR: executing
            ({"busy": True, "executing": False,
              "executing_task": "t1"}, 10, True),   # OR: busy
            ({"busy": False, "executing": ["t1"]}, 10, True),
            ({"busy": True, "executing_task": "other",
              "executing_tasks": ["other", "t1"]}, 10, True),
            # not protected
            ({"busy": False, "executing_task": "t1"}, 10, False),
            ({"busy": False, "executing": False,
              "executing_task": "t1"}, 10, False),
            ({"executing_task": "t1"}, 10, False),  # absent signals
            ({"busy": False, "executing_tasks": ["t1"],
              "executing_task": "t1"}, 10, False),  # residual list
            ({"busy": False, "executing": ["other"],
              "executing_task": "t1"}, 10, False),
            ({"busy": True, "executing_task": "other"}, 10, False),
            ({"busy": True}, 10, False),
            ({}, 10, False),
            ({"busy": True, "executing": True,
              "executing_task": "t1"}, 121, False),  # heartbeat stale
            ({"busy": True, "executing_task": "t1"}, 3600, False),
        ]
        for meta, age, want in cases:
            with self.subTest(meta=meta, age=age):
                self.assertIs(
                    executing_this_task(self.card(meta, age), "t1", NOW),
                    want)
        self.assertFalse(executing_this_task(None, "t1", NOW))


class TestReapBusyCheck(unittest.TestCase):
    def test_busy_false_residual_id_reaps(self):
        q, t = running_task({"busy": False, "executing": False})
        self.assertEqual(q.reap_stale(now=NOW), [t.id])
        self.assertEqual(t.status, TaskStatus.PENDING)
        self.assertEqual(t.claim_id, "")

    def test_absent_signals_reap(self):
        q, t = running_task({})
        self.assertEqual(q.reap_stale(now=NOW), [t.id])

    def test_real_long_task_survives_60_minutes(self):
        q, t = running_task({"busy": True, "executing": True})
        self.assertEqual(q.reap_stale(now=NOW), [])
        self.assertEqual(t.status, TaskStatus.RUNNING)

    def test_executing_true_alone_protects(self):
        q, t = running_task({"busy": False, "executing": True})
        self.assertEqual(q.reap_stale(now=NOW), [])

    def test_offline_member_does_not_protect(self):
        q, t = running_task({"busy": True, "executing": True},
                            last_seen_age=HOUR)
        self.assertEqual(q.reap_stale(now=NOW), [t.id])


class TestParkBusyCheck(unittest.TestCase):
    def test_busy_false_residual_id_parks(self):
        q, t = running_task({"busy": False, "executing": False})
        self.assertEqual([x.id for x in q.park_stale_running(now=NOW)],
                         [t.id])
        self.assertEqual(t.status, TaskStatus.INPUT_REQUIRED)
        self.assertTrue(t.input_request["parked_stale"])

    def test_real_long_task_not_parked_at_60_minutes(self):
        q, t = running_task({"busy": True, "executing": True})
        self.assertEqual(q.park_stale_running(now=NOW), [])
        self.assertEqual(t.status, TaskStatus.RUNNING)

    def test_offline_member_parks(self):
        q, t = running_task({"busy": True, "executing": True},
                            last_seen_age=HOUR)
        self.assertEqual([x.id for x in q.park_stale_running(now=NOW)],
                         [t.id])


if __name__ == "__main__":
    unittest.main()
