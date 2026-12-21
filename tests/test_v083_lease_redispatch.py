import time
import unittest

from coordinator.queue import (
    Task,
    TaskQueue,
    TaskStatus,
    designated_worker,
)


class V083LeaseRedispatchTests(unittest.TestCase):

    def setUp(self):
        self.queue = TaskQueue()
        self.now = 2_000_000.0

    def add_task(self, **kwargs):
        defaults = {
            "title": "test",
            "prompt": "test",
            "created_at": self.now - 100,
            "updated_at": self.now - 100,
        }
        defaults.update(kwargs)
        task = Task(**defaults)
        self.queue._tasks[task.id] = task
        return task

    def worker(self, name, last_seen, meta=None):
        self.queue._workers[name] = {
            "last_seen": last_seen,
            "meta": meta or {},
        }

    def test_offline_designated_task_returns_to_public_pool(self):
        task = self.add_task(
            status=TaskStatus.PENDING,
            created_at=self.now - 400,
            assigned_worker="worker-a",
            required_capabilities=[
                "python",
                "worker:worker-a",
            ],
        )

        self.worker("worker-a", self.now - 301)

        result = self.queue.redispatch_offline_designated(
            now=self.now,
            timeout=300,
        )

        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["task_id"], task.id)
        self.assertEqual(task.assigned_worker, "")
        self.assertEqual(task.required_capabilities, ["python"])
        self.assertEqual(designated_worker(task), "")

        # Old worker returns: the task must remain public.
        self.worker("worker-a", self.now)

        self.assertEqual(designated_worker(task), "")
        self.assertEqual(
            self.queue.redispatch_offline_designated(
                now=self.now,
                timeout=300,
            ),
            [],
        )

    def test_online_designated_worker_is_not_redispatched(self):
        task = self.add_task(
            assigned_worker="worker-a",
            status=TaskStatus.PENDING,
        )
        self.worker("worker-a", self.now - 119)

        result = self.queue.redispatch_offline_designated(
            now=self.now,
        )

        self.assertEqual(result, [])
        self.assertEqual(task.assigned_worker, "worker-a")

    def test_owner_chat_wake_is_not_redispatched(self):
        task = self.add_task(
            assigned_worker="worker-a",
            context="owner_chat_wake:123",
        )
        self.worker("worker-a", self.now - 1000)

        result = self.queue.redispatch_offline_designated(
            now=self.now,
        )

        self.assertEqual(result, [])
        self.assertEqual(task.assigned_worker, "worker-a")

    def test_unsatisfied_dependency_prevents_redispatch(self):
        dependency = self.add_task(
            status=TaskStatus.RUNNING,
        )
        task = self.add_task(
            assigned_worker="worker-a",
            depends_on=[dependency.id],
        )
        self.worker("worker-a", self.now - 1000)

        result = self.queue.redispatch_offline_designated(
            now=self.now,
        )

        self.assertEqual(result, [])
        self.assertEqual(task.assigned_worker, "worker-a")

        # Missing dependency is also unsatisfied.
        task.depends_on = ["missing-task"]
        result = self.queue.redispatch_offline_designated(
            now=self.now,
        )
        self.assertEqual(result, [])

    def test_old_input_required_alert_only_once(self):
        task = self.add_task(
            status=TaskStatus.INPUT_REQUIRED,
            updated_at=self.now - 1801,
            input_request={
                "reason": "manual confirmation",
            },
        )

        first = self.queue.alert_old_input_required(
            now=self.now,
            threshold=1800,
        )
        second = self.queue.alert_old_input_required(
            now=self.now + 100,
            threshold=1800,
        )

        self.assertEqual(len(first), 1)
        self.assertEqual(second, [])
        self.assertIn(
            "parked_alerted_at",
            task.input_request,
        )

        # Leaving input_required starts a new episode.
        task.status = TaskStatus.PENDING
        task.input_request = None
        task.status = TaskStatus.INPUT_REQUIRED
        task.updated_at = self.now - 2000

        third = self.queue.alert_old_input_required(
            now=self.now + 200,
            threshold=1800,
        )
        self.assertEqual(len(third), 1)

    def test_online_presence_protects_long_running_task_from_reap(self):
        task = self.add_task(
            status=TaskStatus.RUNNING,
            claimed_by="worker-a",
            heartbeat_at=self.now - 301,
        )
        # Poll alive + busy signal, but no executing_task written.
        self.worker("worker-a", self.now - 30, meta={"busy": True})

        result = self.queue.reap_stale(
            timeout=300,
            now=self.now,
        )

        self.assertEqual(result, [])
        self.assertEqual(task.status, TaskStatus.RUNNING)

    def test_online_poller_does_not_prevent_1800_second_park(self):
        task = self.add_task(
            status=TaskStatus.RUNNING,
            claimed_by="worker-a",
            heartbeat_at=self.now - 1900,
            updated_at=self.now - 1900,
        )
        self.worker(
            "worker-a",
            self.now - 10,
            meta={
                "busy": True,
                "executing": False,
                "executing_task": "",
            },
        )

        parked = self.queue.park_stale_running(
            now=self.now,
            threshold=1800,
        )

        self.assertIn(task, parked)
        self.assertEqual(task.status, TaskStatus.INPUT_REQUIRED)
        self.assertTrue(task.input_request["parked_stale"])

    def test_fourth_expired_lease_parks_instead_of_requeue(self):
        task = self.add_task(
            status=TaskStatus.RUNNING,
            claimed_by="worker-a",
            heartbeat_at=self.now - 301,
            reap_count=3,
        )

        # No worker card means offline.
        result = self.queue.reap_stale(
            timeout=300,
            now=self.now,
        )

        self.assertIn(task.id, result)
        self.assertEqual(task.reap_count, 4)
        self.assertEqual(task.status, TaskStatus.INPUT_REQUIRED)
        self.assertTrue(
            task.input_request["reap_limit_exceeded"]
        )

        # It must not be reaped repeatedly.
        second = self.queue.reap_stale(
            timeout=300,
            now=self.now + 5000,
        )
        self.assertNotIn(task.id, second)
        self.assertEqual(task.status, TaskStatus.INPUT_REQUIRED)

    def test_three_expired_leases_can_requeue(self):
        task = self.add_task(
            status=TaskStatus.RUNNING,
            claimed_by="worker-a",
            heartbeat_at=self.now - 301,
            reap_count=0,
        )

        for count in range(1, 4):
            task.status = TaskStatus.RUNNING
            task.claimed_by = "worker-a"
            task.heartbeat_at = self.now - 301 - count
            result = self.queue.reap_stale(
                timeout=300,
                now=self.now + count,
            )

            self.assertIn(task.id, result)
            self.assertEqual(task.reap_count, count)
            self.assertEqual(task.status, TaskStatus.PENDING)

        self.assertEqual(task.retries, 0)


if __name__ == "__main__":
    unittest.main()

