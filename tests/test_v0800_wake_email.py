"""v0.8.0 intent gate; email wake retired in v0.8.1
(doorbell covered by test_v081_mbark_wake)."""
import json
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from coordinator.disposition import intent_gate
from coordinator.notify import send_offline_wake_email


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


if __name__ == "__main__":
    unittest.main()
