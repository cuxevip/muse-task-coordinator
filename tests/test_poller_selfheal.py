import pathlib, unittest
ROOT = pathlib.Path(__file__).resolve().parents[1]
class SelfHeal(unittest.TestCase):
    def test_print_cron_is_ensure(self):
        s=(ROOT/"scripts/poll-hub.py").read_text()
        self.assertIn("--ensure-running >>", s)
        self.assertIn("poll-heartbeat.ts", s)
        self.assertIn("LOCK_EX", s)
        self.assertIn("--install-watchdog", s)
    def test_watchdog_thread(self):
        s=(ROOT/"coordinator/web.py").read_text()
        self.assertIn("hub-watchdog", s)
        self.assertIn("COORDINATOR_WATCHDOG_THREAD", s)
if __name__=="__main__": unittest.main()
