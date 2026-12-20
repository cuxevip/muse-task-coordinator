import types
import unittest

from coordinator.disposition import classify


def task(status="pending", context="", title="t", worker="muse-2",
         age=0, now=100000.0):
    return types.SimpleNamespace(
        status=types.SimpleNamespace(value=status),
        context=context, title=title, assigned_worker=worker,
        created_at=now - age, updated_at=now - age)


class DispositionTest(unittest.TestCase):
    NOW = 100000.0

    def test_member_wake_batch_then_cancel(self):
        seen = set()
        self.assertEqual(classify(
            task(context="member_chat_wake", age=60),
            self.NOW, seen), "BATCH")
        self.assertEqual(classify(
            task(context="member_chat_wake", age=7200, title="x"),
            self.NOW, seen), "CANCEL")

    def test_real_task_never_auto_cancel(self):
        seen = set()
        self.assertEqual(classify(task(age=60), self.NOW, seen),
                         "EXECUTE")
        self.assertEqual(classify(
            task(age=90000, title="old real"), self.NOW, seen),
            "ESCALATE")

    def test_duplicate_merges(self):
        seen = set()
        self.assertEqual(classify(task(title="Same"), self.NOW, seen),
                         "EXECUTE")
        self.assertEqual(classify(task(title="same"), self.NOW, seen),
                         "MERGE")

    def test_superseded_update_cancels(self):
        seen = set()
        self.assertEqual(classify(
            task(context="scheduled_update v0.7.80"),
            self.NOW, seen, "0.7.87"), "CANCEL")
        self.assertEqual(classify(
            task(context="scheduled_update v0.7.87", title="u"),
            self.NOW, seen, "0.7.87"), "BATCH")

    def test_terminal_archives(self):
        self.assertEqual(classify(task(status="done"), self.NOW, set()),
                         "ARCHIVE")


if __name__ == "__main__":
    unittest.main()


class Round46Test(unittest.TestCase):
    NOW = 100000.0

    def test_budget_breaker(self):
        t = task(status="running", age=7200)
        t.budget = {"seconds": 3600}
        self.assertEqual(classify(t, self.NOW, set()), "ESCALATE")
        t2 = task(status="running", age=10)
        t2.budget = {"max_retries": 3}
        t2.retries = 3
        self.assertEqual(classify(t2, self.NOW, set()), "ESCALATE")

    def test_intent_gate(self):
        from coordinator.disposition import intent_gate
        self.assertEqual(intent_gate("muse-2", "收到"), "archive")
        self.assertEqual(intent_gate("muse-2", "报错了快看"), "immediate")
        self.assertEqual(intent_gate("owner", "收到"), "immediate")
        self.assertEqual(intent_gate("muse-2", "汇报一下进展细节"), "batch")
