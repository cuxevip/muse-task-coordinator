import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class HookKeepaliveTemplateTest(unittest.TestCase):
    def test_template_revives_poller_zero_token(self):
        path = os.path.join(ROOT, "scripts", "hook-keepalive-template.sh")
        with open(path, encoding="utf-8") as f:
            body = f.read()
        self.assertIn("--ensure-running", body)
        self.assertIn("watchdog.log", body)
        self.assertNotIn("TOKEN=", body)
        self.assertNotIn("password", body.lower())


if __name__ == "__main__":
    unittest.main()
