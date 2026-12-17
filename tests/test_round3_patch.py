"""Regression tests for the v0.7.75 round-three partial patch."""
import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]


class WorkerAuthorizationParityTests(unittest.TestCase):
    def test_worker_auth_resume_sets_authorization_timestamp(self):
        src = (ROOT / "cloudflare-worker/src/worker.js").read_text()
        start = src.index('if (url.pathname === "/api/auth-requests" ||')
        end = src.index('if (req.method === "GET" && url.pathname === "/api/locks")', start)
        branch = src[start:end]
        self.assertIn('await this.replayAuthApprovals();', branch)
        replay = src[src.index('async replayAuthApprovals()'):src.index('  record(events,', src.index('async replayAuthApprovals()'))]
        self.assertIn('t.approved_at = now();', replay)
        self.assertIn('t.status = "pending"; t.input_request = null;', replay)

    def test_worker_auth_resume_preserves_owner_context_and_events(self):
        src = (ROOT / "cloudflare-worker/src/worker.js").read_text()
        start = src.index('if (url.pathname === "/api/auth-requests" ||')
        end = src.index('if (req.method === "GET" && url.pathname === "/api/locks")', start)
        branch = src[start:end]
        replay = src[src.index('async replayAuthApprovals()'):src.index('  record(events,', src.index('async replayAuthApprovals()'))]
        self.assertIn(r'"\n\nOwner response:\n"', replay)
        self.assertIn('auth_approved_sites: [entry.site]', replay)
        self.assertIn('"owner_approved"', replay)
        self.assertIn('"auth_approved"', replay)
        self.assertIn('await this.saveTasksAndEvents(tasks, events', replay)

    def test_worker_auth_request_is_event_traced(self):
        src = (ROOT / "cloudflare-worker/src/worker.js").read_text()
        start = src.index('if (url.pathname === "/api/auth-requests" ||')
        end = src.index('if (req.method === "GET" && url.pathname === "/api/locks")', start)
        branch = src[start:end]
        self.assertIn('"auth_requested"', branch)
        self.assertIn('await this.saveEvents(authEvents);', branch)


if __name__ == "__main__":
    unittest.main()
