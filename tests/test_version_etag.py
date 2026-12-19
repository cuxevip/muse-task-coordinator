"""v0.7.92: ETag version check, backoff, script self-update,
auto-claim loop, board select-all + event trace readability."""
import importlib.util
import os
import time
import unittest
import urllib.error
from unittest import mock

ROOT = os.path.join(os.path.dirname(__file__), "..")


def load_poll():
    spec = importlib.util.spec_from_file_location(
        "poll_hub_v092", os.path.join(ROOT, "scripts", "poll-hub.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class FakeResp:
    def __init__(self, body=b"0.7.92\n", etag='"abc123"', status=200):
        self._body = body
        self.headers = {"ETag": etag} if etag else {}
        self.status = status

    def read(self, n=-1):
        return self._body[:n] if n and n > 0 else self._body

    def getcode(self):
        return self.status

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class TestEtag(unittest.TestCase):
    def setUp(self):
        self.mod = load_poll()

    def test_200_stores_etag_and_304_uses_cache(self):
        state = {}
        with mock.patch.object(self.mod._OPENER, "open",
                               return_value=FakeResp()) as op:
            ver, status, _ = self.mod._github_version({}, state)
        self.assertEqual((ver, status), ("0.7.92", 200))
        self.assertEqual(state["github_version_etag"], '"abc123"')
        self.assertEqual(state["github_version_cached"], "0.7.92")
        err = urllib.error.HTTPError(
            "u", 304, "not modified", {}, None)
        with mock.patch.object(self.mod._OPENER, "open",
                               side_effect=err) as op:
            ver, status, _ = self.mod._github_version({}, state)
            req = op.call_args[0][0]
        self.assertEqual((ver, status), ("0.7.92", 304))
        self.assertEqual(req.headers.get("If-none-match"),
                         '"abc123"')

    def test_interval_default_and_clamp(self):
        m = self.mod
        self.assertEqual(m._parse_update_interval({}), 21600)
        self.assertEqual(
            m._parse_update_interval(
                {"update_check_seconds": 60}), 3600)
        self.assertEqual(
            m._parse_update_interval(
                {"update_check_seconds": 0}), 0)
        self.assertEqual(
            m._parse_update_interval(
                {"update_check_seconds": "x"}), 21600)

    def test_failure_backoff_grows_and_caps(self):
        state = {}
        d1 = self.mod._record_check_failure(state, 21600, 1000.0)
        d2 = self.mod._record_check_failure(state, 21600, 1000.0)
        self.assertEqual(d1, 21600)
        self.assertEqual(d2, 43200)
        for _ in range(10):
            d = self.mod._record_check_failure(
                state, 21600, 1000.0)
        self.assertEqual(d, 86400)
        self.mod._clear_check_backoff(state)
        self.assertEqual(state["next_update_check"], 0.0)

    def test_retry_after_respected(self):
        state = {}
        d = self.mod._record_check_failure(
            state, 3600, 0.0, retry_after=80000)
        self.assertEqual(d, 80000)


class TestClaimLoop(unittest.TestCase):
    def setUp(self):
        self.mod = load_poll()

    def test_drains_pending_until_204(self):
        tasks = [{"id": f"t{i}"} for i in range(3)]
        calls = []

        def fake_post(hub, path, token, body, left):
            calls.append(body["claim_idempotency_key"])
            if tasks:
                return 200, {"task": tasks.pop(0)}
            return 204, {}

        state, errors, spooled = {}, [], []
        with mock.patch.object(self.mod, "_post_retry", fake_post), \
                mock.patch.object(
                    self.mod, "_append_spool",
                    lambda p, o: spooled.append(o)), \
                mock.patch.object(self.mod, "write_json600",
                                  lambda p, s: None):
            n = self.mod._claim_loop(
                "h", "tok", "muse-2", state, "/tmp/s.json",
                "/tmp", time.monotonic() + 60, lambda c: c, errors)
        self.assertEqual(n, 3)
        self.assertEqual(len(spooled), 3)
        self.assertEqual(len(set(calls)), 4)  # unique keys
        self.assertEqual(errors, [])

    def test_claim_error_backs_off(self):
        state, errors = {}, []
        with mock.patch.object(
                self.mod, "_post_retry",
                return_value=(500, {})), \
                mock.patch.object(self.mod, "write_json600",
                                  lambda p, s: None):
            n = self.mod._claim_loop(
                "h", "tok", "muse-2", state, "/tmp/s.json",
                "/tmp", time.monotonic() + 60, lambda c: c, errors)
        self.assertEqual(n, 0)
        self.assertGreater(state["next_claim_after"], time.time())


class TestBoard(unittest.TestCase):
    def render(self):
        from coordinator.board import render_board
        now = time.time()
        tasks = [{"id": "a" * 32, "title": "任务一",
                  "status": "pending", "claimed_by": "",
                  "assigned_worker": "muse-2", "result": "",
                  "error": "", "artifacts": [],
                  "updated_at": now}]
        events = [{"seq": 1, "type": "task_created",
                   "task_id": "a" * 32, "worker": "muse-2",
                   "detail": {"title": "任务一",
                              "assigned_worker": "muse-2",
                              "nested": {"x": "y" * 100}}}]
        return render_board(
            version="0.7.92", tasks=tasks, counts={},
            workers=[{"name": "muse-2"}],
            worker_names=["muse-2"], events=events,
            messages=[], threads=[], summary_md="x")

    def test_select_all_hooks(self):
        html = self.render()
        for hook in ("selectAllTasks", "invertTaskSelection",
                     "clearTaskSelection", "task-select-all",
                     "task-selected-count", "全选", "反选"):
            self.assertIn(hook, html)

    def test_event_trace_chinese_compact(self):
        html = self.render()
        self.assertIn("events-table", html)
        self.assertIn("派活", html)
        self.assertIn("标题：任务一", html)
        self.assertNotIn('"assigned_worker"', html)
        self.assertNotIn("task_created</td>", html)


if __name__ == "__main__":
    unittest.main()
