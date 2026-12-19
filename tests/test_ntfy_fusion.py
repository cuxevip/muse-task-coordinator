"""Bark+ntfy fusion wake (v0.7.89): one event, Bark to the
owner's phone and ntfy publish to the target worker's topic."""
import unittest
from coordinator.notify import Notifier, ntfy_topic

class FusionTest(unittest.TestCase):
    def _notifier(self, sent):
        return Notifier(
            bark_key="bark-key", bark_server="https://api.day.app",
            ntfy_server="https://ntfy.example.com",
            ntfy_token="tok",
            sender=lambda u, p, h=None: sent.append((u, p, h)))

    def test_topic_sanitized(self):
        self.assertEqual(ntfy_topic("muse-wake-", "muse-2"),
                         "muse-wake-muse-2")
        self.assertEqual(ntfy_topic("muse-wake-", "../evil"),
                         "muse-wake-evil")
        self.assertEqual(ntfy_topic("muse-wake-", ""), "")

    def test_fusion_sends_bark_and_ntfy(self):
        sent = []
        out = self._notifier(sent).notify_detailed(
            "task", "body", event="task_assigned", task_id="t1",
            worker="muse-3")
        self.assertEqual(out["sent"], ["bark", "ntfy"])
        bark, ntfy = sent
        self.assertTrue(bark[0].endswith("/push"))
        self.assertEqual(ntfy[0], "https://ntfy.example.com/")
        self.assertEqual(ntfy[1]["topic"], "muse-wake-muse-3")
        self.assertEqual(ntfy[2]["Authorization"], "Bearer tok")

    def test_no_worker_no_ntfy(self):
        sent = []
        out = self._notifier(sent).notify_detailed("t", "b")
        self.assertEqual(out["sent"], ["bark"])

    def test_publish_wake_unconfigured(self):
        n = Notifier(sender=lambda u, p, h=None: None)
        self.assertFalse(n.publish_wake("muse-2", "t", "b"))

    def test_publish_wake_payload_no_credentials(self):
        sent = []
        self.assertTrue(self._notifier(sent).publish_wake(
            "muse-5", "中枢唤醒", "msg=abc", event="owner_chat_wake"))
        payload = sent[0][1]
        self.assertEqual(payload["topic"], "muse-wake-muse-5")
        self.assertNotIn("tok", str(payload))
        self.assertNotIn("bark-key", str(payload))

    def test_ntfy_failure_recorded_not_silent(self):
        def sender(url, payload, headers=None):
            if "ntfy" in url:
                raise OSError("down")
        n = Notifier(bark_key="k", ntfy_server="https://ntfy.example.com",
                     sender=sender)
        out = n.notify_detailed("t", "b", worker="muse-2")
        self.assertEqual(out["sent"], ["bark"])
        self.assertEqual(out["failed"], ["ntfy"])

if __name__ == "__main__":
    unittest.main()
