"""Resource locks, dependency graph, activity feed, schedules."""
import json
import sys
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

sys.path.insert(0, ".")
from coordinator import TaskQueue
from coordinator.board import render_board
from coordinator.extras import ExtrasStore
from coordinator.web import make_handler

OWNER = "owner-token-0123456789abcdef0123456789"
W2 = "worker2-token-0123456789abcdef01234"
W3 = "worker3-token-0123456789abcdef01234"


class Hub:
    def __init__(self):
        self.queue = TaskQueue()
        self.srv = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            make_handler(self.queue, owner_token=OWNER,
                         worker_tokens={"muse-2": W2, "muse-3": W3}))
        threading.Thread(target=self.srv.serve_forever,
                         daemon=True).start()
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def call(self, method, path, obj=None, tok=None):
        req = urllib.request.Request(
            self.base + path, method=method,
            data=json.dumps(obj).encode() if obj is not None else None,
            headers={"Content-Type": "application/json",
                     **({"Authorization": "Bearer " + tok}
                        if tok else {})})
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    def close(self):
        self.srv.shutdown(); self.srv.server_close()


class TestLockStore(unittest.TestCase):
    def test_conflict_renew_expire_force(self):
        st = ExtrasStore()
        ok, lock = st.claim_lock("src/a.py", "muse-2", "t1", 60,
                                 now=1000)
        self.assertTrue(ok)
        ok, holder = st.claim_lock("src/a.py", "muse-3", now=1001)
        self.assertFalse(ok)
        self.assertEqual(holder["worker"], "muse-2")
        self.assertEqual(holder["task_id"], "t1")
        ok, lock = st.claim_lock("src/a.py", "muse-2", "t1", 60,
                                 now=1030)  # heartbeat renew
        self.assertTrue(ok and lock["renewed"])
        self.assertEqual(lock["expires_at"], 1090)
        released, holder = st.release_lock("src/a.py", "muse-3",
                                           now=1040)
        self.assertFalse(released)
        released, _ = st.release_lock("src/a.py", "muse-3",
                                      force=True, now=1040)
        self.assertTrue(released)
        st.claim_lock("src/b.py", "muse-2", ttl=10, now=2000)
        self.assertEqual(st.list_locks(now=2011), [])  # expired


class TestLocksHttp(unittest.TestCase):
    def setUp(self):
        self.hub = Hub()

    def tearDown(self):
        self.hub.close()

    def test_worker_lock_conflict_owner_force(self):
        code, out = self.hub.call(
            "POST", "/api/locks/claim",
            {"resource": "docs/x.md", "worker": "muse-2",
             "task_id": "abc", "ttl": 120}, W2)
        self.assertEqual(code, 200)
        code, out = self.hub.call(
            "POST", "/api/locks/claim",
            {"resource": "docs/x.md", "worker": "muse-3"}, W3)
        self.assertEqual(code, 409)
        self.assertEqual(out["holder"]["worker"], "muse-2")
        # worker cannot impersonate another for locks
        code, _ = self.hub.call(
            "POST", "/api/locks/claim",
            {"resource": "docs/y.md", "worker": "muse-2"}, W3)
        self.assertEqual(code, 403)
        # worker cannot release another's; owner can force
        code, _ = self.hub.call(
            "POST", "/api/locks/release",
            {"resource": "docs/x.md", "worker": "muse-3"}, W3)
        self.assertEqual(code, 403)
        code, out = self.hub.call("GET", "/api/locks", tok=W3)
        self.assertEqual(code, 200)
        self.assertEqual(len(out["locks"]), 1)
        code, out = self.hub.call(
            "POST", "/api/locks/release",
            {"resource": "docs/x.md", "worker": "muse-2"}, OWNER)
        self.assertEqual((code, out["released"]), (200, True))
        types = [e["type"] for e in self.hub.queue.events(limit=50)]
        for t in ("lock_claimed", "lock_conflict", "lock_released"):
            self.assertIn(t, types)


class TestSchedulesHttp(unittest.TestCase):
    def setUp(self):
        self.hub = Hub()

    def tearDown(self):
        self.hub.close()

    def test_create_list_delete_and_due_dispatch(self):
        code, _ = self.hub.call(
            "POST", "/api/schedules",
            {"title": "巡检", "prompt": "查健康",
             "interval_minutes": 60}, W2)
        self.assertEqual(code, 403)  # owner only
        code, out = self.hub.call(
            "POST", "/api/schedules",
            {"title": "巡检", "prompt": "查健康",
             "interval_minutes": 1, "assigned_worker": "muse-2"},
            OWNER)
        self.assertEqual(code, 201)
        sid = out["schedule"]["id"]
        code, out = self.hub.call("GET", "/api/schedules", tok=OWNER)
        self.assertEqual(len(out["schedules"]), 1)
        # simulate due: backdate next_run_at in store via tick path
        # by creating a second store-level due check is covered in
        # store test; here verify delete + validation
        code, _ = self.hub.call(
            "POST", "/api/schedules",
            {"title": "x", "prompt": "y", "interval_minutes": 0},
            OWNER)
        self.assertEqual(code, 400)
        code, out = self.hub.call(
            "POST", "/api/schedules/delete", {"id": sid}, OWNER)
        self.assertEqual((code, out["deleted"]), (200, True))

    def test_store_due_collapses_missed_slots(self):
        st = ExtrasStore()
        rec = st.create_schedule(
            {"title": "t", "prompt": "p", "interval_minutes": 10},
            now=1000)
        due = st.due_schedules(now=1000 + 35 * 60)
        self.assertEqual(len(due), 1)
        self.assertGreater(due[0][0]["next_run_at"], 1000 + 35 * 60)
        self.assertEqual(st.due_schedules(now=1000 + 36 * 60), [])


class TestBoardExtras(unittest.TestCase):
    def test_dag_activity_locks_schedules_sections(self):
        html = render_board(
            version="0", tasks=[], counts={},
            workers=[], worker_names=[], messages=[], events=[],
            threads=[], summary_md="")
        for needle in ('id=dag', 'id=activity', 'id=locks-list',
                       'id=schedules-list', "loadDag", "pollActivity",
                       "loadLocks", "createSchedule",
                       'data-page=dag', 'data-page=activity',
                       "Dependency graph", "Live activity"):
            self.assertIn(needle, html)
        self.assertNotIn("location.reload", html.split(
            "pollActivity")[1][:2000])


if __name__ == "__main__":
    unittest.main()
