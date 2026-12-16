"""Member management: revoke enrolled token + board menus.

Owner can revoke an enrolled worker token (POST /api/enroll/revoke,
token dies immediately, env tokens unaffected) and the board has
explicit 添加新 Muse / 管理 Muse menu pages on both ends.
"""
import json
import os
import sys
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

sys.path.insert(0, ".")
from coordinator import TaskQueue
from coordinator.board import render_board
from coordinator.web import make_handler

OWNER = "owner-token-0123456789abcdef0123456789"


class Hub:
    def __init__(self, **kw):
        self.queue = TaskQueue()
        self.srv = ThreadingHTTPServer(
            ("127.0.0.1", 0), make_handler(self.queue, **kw))
        threading.Thread(target=self.srv.serve_forever,
                         daemon=True).start()
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def call(self, method, path, obj=None, tok=None):
        req = urllib.request.Request(
            self.base + path, method=method,
            data=json.dumps(obj).encode() if obj is not None else None,
            headers={"Content-Type": "application/json",
                     **({"Authorization": "Bearer " + tok} if tok else {})})
        try:
            with urllib.request.urlopen(req) as r:
                raw = r.read()
                return r.status, json.loads(raw or b"{}")
        except urllib.error.HTTPError as e:
            raw = e.read()
            return e.code, json.loads(raw or b"{}")

    def close(self):
        self.srv.shutdown(); self.srv.server_close()


class TestRevokeEnrolled(unittest.TestCase):
    def setUp(self):
        self.hub = Hub(owner_token=OWNER)

    def tearDown(self):
        self.hub.close()

    def _enroll(self, worker="muse-6"):
        status, pre = self.hub.call(
            "POST", "/api/enroll/preauthorize", {"worker": worker}, OWNER)
        self.assertEqual(status, 201)
        status, body = self.hub.call(
            "POST", "/api/enroll/claim",
            {"worker": worker, "claim_code": pre["claim_code"]})
        self.assertEqual(status, 200, body)
        return body["token"]

    def test_revoke_kills_token_and_records_event(self):
        hub = self.hub
        token = self._enroll()
        self.assertEqual(hub.call("GET", "/api/whoami", tok=token)[0], 200)
        # non-owner cannot revoke
        self.assertEqual(hub.call(
            "POST", "/api/enroll/revoke", {"worker": "muse-6"},
            token)[0], 403)
        status, body = hub.call(
            "POST", "/api/enroll/revoke", {"worker": "muse-6"}, OWNER)
        self.assertEqual(status, 200)
        self.assertTrue(body["revoked"])
        self.assertFalse(body["preauth_revoked"])
        self.assertEqual(body["codes_revoked"], 0)
        self.assertFalse(body["env_token_still_valid"])
        self.assertEqual(body["locks_released"], 0)
        # token dead, status no longer lists the member
        self.assertEqual(hub.call("GET", "/api/whoami", tok=token)[0], 401)
        _, st = hub.call("GET", "/api/enroll/status", tok=OWNER)
        self.assertEqual(st["enrolled"], [])
        # idempotent: second revoke reports nothing removed
        _, body = hub.call(
            "POST", "/api/enroll/revoke", {"worker": "muse-6"}, OWNER)
        self.assertFalse(body["revoked"])
        # event recorded, no token material in it
        ev = hub.queue.events(type="enroll_revoked")
        self.assertEqual(len(ev), 1)
        self.assertNotIn(token, json.dumps(ev))

    def test_delete_member_removes_card_and_token(self):
        hub = self.hub
        token = self._enroll()
        # member card exists (register/heartbeat creates it)
        hub.call("POST", "/api/workers",
                 {"worker": "muse-6", "capabilities": ["coding"]},
                 token)
        _, wk = hub.call("GET", "/api/workers", tok=OWNER)
        self.assertIn("muse-6", [w["name"] for w in wk["workers"]])
        # non-owner cannot delete
        self.assertEqual(hub.call(
            "POST", "/api/workers/delete", {"worker": "muse-6"},
            token)[0], 403)
        status, body = hub.call(
            "POST", "/api/workers/delete", {"worker": "muse-6"},
            OWNER)
        self.assertEqual(status, 200, body)
        self.assertTrue(body["deleted"])
        self.assertTrue(body["revoked"])
        # gone from member table sources, token dead
        _, wk = hub.call("GET", "/api/workers", tok=OWNER)
        self.assertNotIn("muse-6", [w["name"] for w in wk["workers"]])
        _, st = hub.call("GET", "/api/enroll/status", tok=OWNER)
        self.assertEqual(st["enrolled"], [])
        self.assertEqual(hub.call("GET", "/api/whoami", tok=token)[0],
                         401)
        # idempotent
        _, body = hub.call(
            "POST", "/api/workers/delete", {"worker": "muse-6"},
            OWNER)
        self.assertFalse(body["deleted"])
        self.assertFalse(body["revoked"])
        ev = hub.queue.events(type="worker_deleted")
        self.assertEqual(len(ev), 1)
        self.assertNotIn(token, json.dumps(ev))

    def test_revoke_validates_worker(self):
        self.assertEqual(self.hub.call(
            "POST", "/api/enroll/revoke", {"worker": "bad name!"},
            OWNER)[0], 400)
        self.assertEqual(self.hub.call(
            "POST", "/api/enroll/revoke", {}, OWNER)[0], 400)


class TestBoardMenus(unittest.TestCase):
    def test_python_board_has_add_and_manage_menus(self):
        html = render_board(version="0.7.49", tasks=[], counts={},
                            workers=[], worker_names=["muse-2"],
                            events=[], messages=[], threads=[],
                            summary_md="")
        for needle in ('data-page=add-member', 'data-page=members',
                       '添加新 Muse', '管理 Muse', 'id=add-member',
                       'id=members', 'enroll-claim checked',
                       '生成添加命令', 'loadMembers', 'revokeMember',
                       'rePreauthMember', '/api/enroll/revoke', 'deleteMember',
                       '删除成员', '/api/workers/delete',
                       'batchAddMembers', '批量生成添加命令'):
            self.assertIn(needle, html)

    def test_worker_board_mirrors_menus(self):
        path = os.path.join("cloudflare-worker", "src", "worker.js")
        with open(path, encoding="utf-8") as f:
            src = f.read()
        for needle in ('data-page=add-member', 'data-page=members',
                       '添加新 Muse', '管理 Muse', 'id=add-member',
                       'id=members', 'enroll-claim checked',
                       '生成添加命令', 'loadMembers', 'revokeMember',
                       'rePreauthMember', '/api/enroll/revoke', 'deleteMember',
                       '删除成员', '/api/workers/delete',
                       'handleEnrollRevoke', 'batchAddMembers',
                       '批量生成添加命令'):
            self.assertIn(needle, src)


if __name__ == "__main__":
    unittest.main()


class TestWorkerPriorityEndpoint(unittest.TestCase):
    def setUp(self):
        self.hub = Hub(owner_token=OWNER)

    def tearDown(self):
        self.hub.close()

    def test_owner_sets_priority_worker_cannot(self):
        status, body = self.hub.call(
            "POST", "/api/workers/priority",
            {"worker": "muse-2", "priority": 5}, OWNER)
        self.assertEqual(status, 200)
        self.assertEqual(body["dispatch_priority"], 5)
        status, _ = self.hub.call(
            "POST", "/api/workers/priority",
            {"worker": "muse-2", "priority": 99})
        self.assertIn(status, (401, 403))  # owner-only
        # Self-register carrying dispatch_priority is ignored.
        status, body = self.hub.call(
            "POST", "/api/workers",
            {"worker": "muse-2", "capabilities": ["coding"],
             "dispatch_priority": 99}, OWNER)
        self.assertEqual(body["dispatch_priority"], 5)
        status, _ = self.hub.call(
            "POST", "/api/workers/priority",
            {"worker": "muse-2", "priority": "high"}, OWNER)
        self.assertEqual(status, 400)

    def test_board_has_priority_input(self):
        html = render_board(version="0.7.49", tasks=[], counts={},
                            workers=[], worker_names=["muse-2"],
                            events=[], messages=[], threads=[],
                            summary_md="")
        self.assertIn("savePriority", html)
        self.assertIn("/api/workers/priority", html)
