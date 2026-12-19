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
