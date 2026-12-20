"""Bark+ntfy fusion wake (v0.7.89, Gemini+GPT reviewed): ntfy is
a doorbell outside terminal-channel settlement."""
import json, unittest
from coordinator.notify import Notifier, ntfy_topic

class FusionTest(unittest.TestCase):
    def _notifier(self, sent, **kw):
        return Notifier(
            bark_key="bark-key", bark_server="https://api.day.app",
            ntfy_server="https://ntfy.example.com",
            ntfy_token="tok",
            ntfy_hmac_key="k"*32, sender=lambda u, p, h=None: sent.append((u, p, h)), **kw)

    def test_topic_whitelist_rejects_injection(self):
        self.assertEqual(ntfy_topic("muse-wake-", "muse-2"),
                         "muse-wake-muse-2")
        for bad in ("../evil", "a/b", "a?poll=1", "a b", "", "x"*65,
                    None, 42):
            self.assertEqual(ntfy_topic("muse-wake-", bad), "", bad)
        self.assertEqual(ntfy_topic("../", "muse-2"), "")

    def test_fusion_bark_settled_ntfy_separate(self):
        sent = []
        out = self._notifier(sent).notify_detailed(
            "task", "body", event="task_assigned", task_id="t1",
            worker="muse-3")
        self.assertEqual(out["sent"], ["bark"])
        self.assertEqual(out["configured"], ["bark"])
        self.assertEqual(out["failed"], [])
        self.assertTrue(out["wake_delivered"])
        bark, ntfy = sent
        self.assertTrue(bark[0].endswith("/push"))
        self.assertEqual(ntfy[1]["topic"], "muse-wake-muse-3")
        self.assertEqual(ntfy[2]["Authorization"], "Bearer tok")
        payload = json.loads(ntfy[1]["message"])
        self.assertEqual(payload["event"], "task_assigned")
        self.assertTrue(payload["event_id"])
        self.assertNotIn("tok", ntfy[1]["message"])
        self.assertNotIn("bark-key", ntfy[1]["message"])

    def test_no_worker_no_ntfy(self):
        sent = []
        out = self._notifier(sent).notify_detailed("t", "b")
        self.assertEqual(out["sent"], ["bark"])
        self.assertNotIn("wake_attempts", out)
        self.assertEqual(len(sent), 1)

    def test_ntfy_failure_does_not_unsettle_bark(self):
        def sender(url, payload, headers=None):
            if "ntfy" in url:
                raise OSError("down")
        n = Notifier(bark_key="k",
                     ntfy_server="https://ntfy.example.com", ntfy_hmac_key="k"*32,
                     sender=sender)
        out = n.notify_detailed("t", "b", worker="muse-2")
        self.assertEqual(out["sent"], ["bark"])
        self.assertEqual(out["failed"], [])
        self.assertFalse(out["wake_delivered"])
        self.assertEqual(out["wake_attempts"][0]["error"], "OSError")

    def test_publish_wake_unconfigured_and_invalid(self):
        n = Notifier(sender=lambda u, p, h=None: None)
        self.assertFalse(n.publish_wake("muse-2", "t", "b"))
        sent = []
        self.assertFalse(self._notifier(sent).publish_wake(
            "../evil", "t", "b"))
        self.assertEqual(sent, [])

    def test_hmac_payload(self):
        sent = []
        n = self._notifier(sent)
        self.assertTrue(n.publish_wake("muse-5", "t", "hint",
                                       event="owner_chat_wake"))
        payload = json.loads(sent[0][1]["message"])
        self.assertIn("sig", payload)
        self.assertEqual(payload["hint"], "")

if __name__ == "__main__":
    unittest.main()
