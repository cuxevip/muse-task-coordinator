"""Board regressions: inline JS must parse, CSP must allow fetch.

A quoting bug in the members table (''+name+'') plus a literal
newline inside a JS string made the whole board script a syntax
error (clicks dead), and the Python board CSP lacked connect-src
so every fetch was blocked. Both are pinned here.
"""
import json
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, ".")
from coordinator import TaskQueue
from coordinator.board import render_board
from coordinator.web import make_handler

OWNER = "owner-token-0123456789abcdef0123456789"


def scripts_of(html):
    return [s for s in re.findall(r"<script>(.*?)</script>", html, re.S)
            if s.strip()]


@unittest.skipUnless(shutil.which("node"), "node required")
class TestBoardJsSyntax(unittest.TestCase):
    def test_all_inline_scripts_parse(self):
        html = render_board(
            version="0", tasks=[], counts={}, workers=[],
            worker_names=["muse-2"], events=[], messages=[],
            threads=[], summary_md="")
        scripts = scripts_of(html)
        self.assertGreaterEqual(len(scripts), 2)
        for i, js in enumerate(scripts):
            with tempfile.NamedTemporaryFile(
                    "w", suffix=".js", delete=False) as f:
                f.write(js)
                path = f.name
            r = subprocess.run(["node", "--check", path],
                               capture_output=True, text=True)
            Path(path).unlink(missing_ok=True)
            self.assertEqual(r.returncode, 0,
                             f"script #{i}: {r.stderr[:800]}")
        # The broken quoting pattern must not come back.
        self.assertNotIn("''+escHtml", html)
        self.assertIn('data-act="prio"', html)
        self.assertIn("weekly_free_quota_percent", html)
        self.assertIn('data-en="Free quota"', html)
        self.assertIn('data-en="New Muse name"', html)
        # Concurrency table must not squeeze into vertical text on
        # phones (owner screenshot 2026-12-17): dedicated classes +
        # card-grid media query, mirrored in the Worker board.
        self.assertIn('class="data conc-table"', html)
        for cls in ("conc-member", "conc-active", "conc-count",
                    "conc-actions"):
            self.assertIn("class=" + cls, html)
        self.assertIn("table.conc-table tbody tr{display:grid", html)
        self.assertIn('grid-template-areas:"member member"', html)


class TestBoardCsp(unittest.TestCase):
    def test_board_csp_allows_same_origin_fetch(self):
        srv = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            make_handler(TaskQueue(), owner_token=OWNER))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            req = urllib.request.Request(
                f"http://127.0.0.1:{srv.server_address[1]}/",
                headers={"Authorization": "Bearer " + OWNER})
            with urllib.request.urlopen(req) as r:
                csp = r.headers.get("Content-Security-Policy", "")
                body = r.read().decode()
            self.assertIn("connect-src 'self'", csp)
            self.assertIn("default-src 'none'", csp)
            self.assertIn("frame-ancestors 'none'", csp)
            self.assertIn("添加新 Muse", body)
        finally:
            srv.shutdown(); srv.server_close()


class TestBoardSubpathPrefix(unittest.TestCase):
    """Served under /muse/ (X-Forwarded-Prefix), board-internal
    absolute URLs must stay under the prefix: clicking a task title
    (e.g. a group-chat wake task) used to escape to /task/<id> at
    the domain root and 404 (owner report 2026-12-16)."""

    def _board(self, base_path):
        task = {"id": "a" * 32, "title": "主人群聊消息：请查看并回复",
                "status": "done", "claimed_by": "muse-5",
                "assigned_worker": "muse-5", "result": "ok",
                "updated_at": 1, "artifacts": []}
        return render_board(
            version="0", tasks=[task], counts={"done": 1}, workers=[],
            worker_names=["muse-5"], events=[], messages=[],
            threads=[], summary_md="", base_path=base_path)

    def test_prefixed_board_links_stay_under_prefix(self):
        html = self._board("/muse")
        self.assertIn('href="/muse/task/' + "a" * 32 + '"', html)
        self.assertIn('"/muse/api/chat"', html)
        self.assertIn("action=/muse/logout", html)
        self.assertNotIn('href="/task/', html)
        self.assertNotIn('"/api/', html)
        self.assertNotIn("action=/logout", html)
        self.assertNotIn("/muse/muse/", html)

    def test_root_board_unchanged(self):
        html = self._board("")
        self.assertIn('href="/task/' + "a" * 32 + '"', html)
        self.assertIn('"/api/chat"', html)

    def test_bad_prefix_ignored(self):
        html = self._board("/../evil")
        self.assertIn('href="/task/' + "a" * 32 + '"', html)
        self.assertNotIn("evil", html)

    def test_live_handler_honours_forwarded_prefix(self):
        q = TaskQueue()
        task = q.add("主人群聊消息：请查看并回复", "p")
        srv = ThreadingHTTPServer(
            ("127.0.0.1", 0), make_handler(q, owner_token=OWNER))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            base = f"http://127.0.0.1:{srv.server_address[1]}"
            headers = {"Authorization": "Bearer " + OWNER,
                       "X-Forwarded-Prefix": "/muse"}
            with urllib.request.urlopen(urllib.request.Request(
                    base + "/", headers=headers)) as r:
                body = r.read().decode()
            self.assertIn(f'href="/muse/task/{task.id}"', body)
            self.assertNotIn('href="/task/', body)
            with urllib.request.urlopen(urllib.request.Request(
                    base + "/task/" + task.id, headers=headers)) as r:
                detail = r.read().decode()
                self.assertEqual(r.status, 200)
            self.assertIn("href='/muse/#tasks'", detail)
        finally:
            srv.shutdown(); srv.server_close()


class TestChatUploadEntry(unittest.TestCase):
    """Group chat had no upload entry (owner report 2026-12-16):
    attach button + paste image beside the input, upload via
    /api/files, send with file_ids, image shows in the bubble."""

    def test_upload_entry_and_image_roundtrip(self):
        q = TaskQueue()
        srv = ThreadingHTTPServer(
            ("127.0.0.1", 0), make_handler(q, owner_token=OWNER))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            base = f"http://127.0.0.1:{srv.server_address[1]}"
            auth = {"Authorization": "Bearer " + OWNER}
            with urllib.request.urlopen(urllib.request.Request(
                    base + "/", headers=auth)) as r:
                board = r.read().decode()
                csp = r.headers.get("Content-Security-Policy", "")
            for needle in ('id=chat-file', 'id=chat-pending',
                           "chatAddFiles", "removeChatPending",
                           "chat-attach-btn", "📎",
                           'addEventListener("paste"'):
                self.assertIn(needle, board)
            self.assertIn("img-src 'self' blob:", csp)
            self.assertIn("media-src 'self' blob:", csp)
            png = b"\x89PNG\r\n\x1a\n" + b"0" * 32
            req = urllib.request.Request(
                base + "/api/files?name=shot.png&to=all", data=png,
                method="POST",
                headers={**auth, "Content-Type": "image/png"})
            with urllib.request.urlopen(req) as r:
                up = json.loads(r.read())
                self.assertEqual(r.status, 201)
            fid = (up.get("file") or {}).get("id") or up.get("id")
            self.assertTrue(fid)
            req = urllib.request.Request(
                base + "/api/chat", method="POST",
                data=json.dumps({"to": "all", "text": "",
                                 "file_ids": [fid]}).encode(),
                headers={**auth, "Content-Type": "application/json"})
            with urllib.request.urlopen(req) as r:
                self.assertEqual(r.status, 201)
            with urllib.request.urlopen(urllib.request.Request(
                    base + "/", headers=auth)) as r:
                board = r.read().decode()
            self.assertIn(f'<img class=wx-img loading=lazy decoding=async src="/api/files/{fid}"',
                          board)
            self.assertIn("shot.png", board)
            with urllib.request.urlopen(urllib.request.Request(
                    base + "/api/files/" + fid, headers=auth)) as r:
                self.assertEqual(r.read(), png)
            # v0.7.53: video plays inline in the bubble (not a
            # blue download link), with inline + Range support
            mp4 = b"\x00\x00\x00\x18ftypmp42" + b"v" * 64
            req = urllib.request.Request(
                base + "/api/files?name=clip.mp4&to=all", data=mp4,
                method="POST",
                headers={**auth, "Content-Type": "video/mp4"})
            with urllib.request.urlopen(req) as r:
                vid = (json.loads(r.read()).get("file") or {})["id"]
            req = urllib.request.Request(
                base + "/api/chat", method="POST",
                data=json.dumps({"to": "all", "text": "看视频",
                                 "file_ids": [vid]}).encode(),
                headers={**auth, "Content-Type": "application/json"})
            with urllib.request.urlopen(req) as r:
                self.assertEqual(r.status, 201)
            with urllib.request.urlopen(urllib.request.Request(
                    base + "/", headers=auth)) as r:
                board = r.read().decode()
            self.assertIn(
                f'<video class=wx-video controls preload=none '
                f'playsinline src="/api/files/{vid}?inline=1">', board)
            with urllib.request.urlopen(urllib.request.Request(
                    base + f"/api/files/{vid}?inline=1",
                    headers={**auth, "Range": "bytes=4-11"})) as r:
                self.assertEqual(r.status, 206)
                self.assertEqual(r.read(), mp4[4:12])
                self.assertTrue(r.headers.get(
                    "Content-Disposition", "").startswith("inline;"))
                self.assertEqual(r.headers.get("Content-Range"),
                                 f"bytes 4-11/{len(mp4)}")
            # plain download stays attachment
            with urllib.request.urlopen(urllib.request.Request(
                    base + "/api/files/" + vid, headers=auth)) as r:
                self.assertTrue(r.headers.get(
                    "Content-Disposition", "").startswith("attachment;"))
            # empty text + no files is refused (Worker parity)
            req = urllib.request.Request(
                base + "/api/chat", method="POST",
                data=json.dumps({"to": "all", "text": ""}).encode(),
                headers={**auth, "Content-Type": "application/json"})
            try:
                urllib.request.urlopen(req)
                self.fail("empty chat message accepted")
            except urllib.error.HTTPError as e:
                self.assertEqual(e.code, 400)
        finally:
            srv.shutdown(); srv.server_close()


class TestChatRecipients(unittest.TestCase):
    """Selecting muse-2 on the board sent to all (owner report
    2026-12-16): chips post {recipients:[...]} with no `to`, and
    the Python hub defaulted `to` to "all"."""

    def test_single_and_multi_recipients(self):
        q = TaskQueue()
        w2 = "worker2-token-0123456789abcdef01234"
        w3 = "worker3-token-0123456789abcdef01234"
        srv = ThreadingHTTPServer(
            ("127.0.0.1", 0), make_handler(
                q, owner_token=OWNER,
                worker_tokens={"muse-2": w2, "muse-3": w3}))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            base = f"http://127.0.0.1:{srv.server_address[1]}"

            def call(method, path, obj=None, tok=OWNER):
                req = urllib.request.Request(
                    base + path, method=method,
                    data=json.dumps(obj).encode()
                    if obj is not None else None,
                    headers={"Authorization": "Bearer " + tok,
                             "Content-Type": "application/json"})
                with urllib.request.urlopen(req) as r:
                    return r.status, json.loads(r.read() or b"{}")

            code, out = call("POST", "/api/chat",
                             {"recipients": ["muse-2"],
                              "text": "只给老二"})
            self.assertEqual(code, 201)
            self.assertEqual(out["message"]["to"], "muse-2")
            self.assertEqual(out["message"]["recipients"], ["muse-2"])
            self.assertEqual(len(out["wake_tasks"]), 1)
            _, inbox2 = call("GET", "/api/chat/inbox?worker=muse-2",
                             tok=w2)
            _, inbox3 = call("GET", "/api/chat/inbox?worker=muse-3",
                             tok=w3)
            self.assertTrue(any(m["text"] == "只给老二"
                                for m in inbox2["messages"]))
            self.assertFalse(any(m["text"] == "只给老二"
                                 for m in inbox3["messages"]))
            code, out = call("POST", "/api/chat",
                             {"recipients": ["muse-2", "muse-3"],
                              "text": "给老二老三"})
            self.assertEqual(out["message"]["to"], "multi")
            self.assertEqual(len(out["wake_tasks"]), 2)
            code, out = call("POST", "/api/chat",
                             {"to": "all", "text": "全体消息"})
            self.assertEqual(out["message"]["to"], "all")
            with urllib.request.urlopen(urllib.request.Request(
                    base + "/", headers={
                        "Authorization": "Bearer " + OWNER})) as r:
                board = r.read().decode()
            self.assertIn("→ 老二", board)
            self.assertIn("→ 老二、老三", board)
            _, feed = call("GET", "/api/chat/messages?since=0")
            disp = {m["text"]: m["to_display"]
                    for m in feed["messages"]}
            self.assertEqual(disp["只给老二"], "老二")
            self.assertEqual(disp["给老二老三"], "老二、老三")
        finally:
            srv.shutdown(); srv.server_close()

    def test_wake_merge_dissolve_no_self_wake(self):
        """Wake pile-up (owner report 2026-12-16): every owner
        message created a new wake per member; busy members queued
        several pending wakes. Merge to one pending per member,
        dissolve it when the member speaks, never wake sender."""
        q = TaskQueue()
        w2 = "worker2-token-0123456789abcdef01234"
        w3 = "worker3-token-0123456789abcdef01234"
        srv = ThreadingHTTPServer(
            ("127.0.0.1", 0), make_handler(
                q, owner_token=OWNER,
                worker_tokens={"muse-2": w2, "muse-3": w3}))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            base = f"http://127.0.0.1:{srv.server_address[1]}"

            def call(path, obj, tok=OWNER):
                req = urllib.request.Request(
                    base + path, method="POST",
                    data=json.dumps(obj).encode(),
                    headers={"Authorization": "Bearer " + tok,
                             "Content-Type": "application/json"})
                with urllib.request.urlopen(req) as r:
                    return json.loads(r.read() or b"{}")

            def pending_wakes(worker):
                return [t for t in q.all()
                        if t.status.value == "pending"
                        and t.assigned_worker == worker
                        and str(t.context or "").startswith(
                            "owner_chat_wake")]

            first = call("/api/chat", {"to": "all", "text": "一"})
            self.assertEqual(len(first["wake_tasks"]), 2)
            second = call("/api/chat", {"to": "all", "text": "二"})
            third = call("/api/chat", {"to": "all", "text": "三"})
            # merged: same wake ids returned, one pending per member
            self.assertEqual(sorted(second["wake_tasks"]),
                             sorted(first["wake_tasks"]))
            self.assertEqual(sorted(third["wake_tasks"]),
                             sorted(first["wake_tasks"]))
            self.assertEqual(len(pending_wakes("muse-2")), 1)
            self.assertEqual(len(pending_wakes("muse-3")), 1)
            # refreshed to latest message
            self.assertIn(third["message"]["id"],
                          pending_wakes("muse-2")[0].context)
            # member speaks -> own pending wake dissolves, other's stays
            call("/api/chat", {"to": "all", "text": "老二收到"}, tok=w2)
            self.assertEqual(pending_wakes("muse-2"), [])
            self.assertEqual(len(pending_wakes("muse-3")), 1)
            # next owner message wakes muse-2 afresh, muse-3 merged
            fourth = call("/api/chat", {"to": "all", "text": "四"})
            self.assertEqual(len(fourth["wake_tasks"]), 2)
            self.assertEqual(len(pending_wakes("muse-2")), 1)
            self.assertEqual(len(pending_wakes("muse-3")), 1)
            # sender never woken; member broadcast wakes only
            # muse-main (v0.7.83 empty-task zero-token; none
            # registered here -> no wake); direct still wakes
            self.assertEqual(pending_wakes("owner"), [])
            out = call("/api/chat", {"to": "all", "text": "老三报到"},
                       tok=w3)
            self.assertEqual(len(out["wake_tasks"]), 0)
            self.assertEqual(pending_wakes("muse-3"), [])
            out = call("/api/chat", {"to": "muse-2", "text": "老三报到"},
                       tok=w3)
            self.assertEqual(len(out["wake_tasks"]), 1)
            mw = [t for t in q.all()
                  if t.id == out["wake_tasks"][0]][0]
            self.assertEqual(mw.assigned_worker, "muse-2")
            self.assertTrue(mw.context.startswith("member_chat_wake"))
            self.assertEqual(mw.created_by, "muse-3")
            from coordinator.protocol import authorization_info
            auth = authorization_info(mw)
            self.assertFalse(auth["authorized"])
            self.assertEqual(auth["source"], "member_chat")
        finally:
            srv.shutdown(); srv.server_close()


class TestSettingsOwnerToken(unittest.TestCase):
    """Top gear went to concurrency and mobile hid the language
    toggle (owner report 2026-12-16). Gear opens Settings with
    owner-token change; stored hash wins over env bootstrap."""

    def test_settings_page_and_token_rotation(self):
        q = TaskQueue()
        srv = ThreadingHTTPServer(
            ("127.0.0.1", 0), make_handler(q, owner_token=OWNER))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            base = f"http://127.0.0.1:{srv.server_address[1]}"

            def call(method, path, obj=None, tok=OWNER):
                req = urllib.request.Request(
                    base + path, method=method,
                    data=json.dumps(obj).encode()
                    if obj is not None else None,
                    headers={"Authorization": "Bearer " + tok,
                             "Content-Type": "application/json"})
                try:
                    with urllib.request.urlopen(req) as r:
                        return r.status, json.loads(r.read() or b"{}"), r.headers
                except urllib.error.HTTPError as e:
                    return e.code, json.loads(e.read() or b"{}"), e.headers

            with urllib.request.urlopen(urllib.request.Request(
                    base + "/", headers={
                        "Authorization": "Bearer " + OWNER})) as r:
                board = r.read().decode()
            self.assertIn('href="#settings" title="设置', board)
            self.assertIn('id=settings', board)
            self.assertIn('id=set-cur-token', board)
            self.assertIn('changeOwnerToken', board)
            self.assertIn('#lang-toggle{display:inline-flex', board)
            code, out, _ = call("GET", "/api/settings")
            self.assertEqual(out["owner_token_source"], "env")
            new = "new-owner-token-0123456789abcdef0123456789"
            code, out, _ = call(
                "POST", "/api/settings/owner-token",
                {"current_token": "wrong", "new_token": new})
            self.assertEqual(code, 403)
            code, out, hdrs = call(
                "POST", "/api/settings/owner-token",
                {"current_token": OWNER, "new_token": new})
            self.assertEqual(code, 200)
            self.assertIn("hub_session=", hdrs.get("Set-Cookie", ""))
            code, _, _ = call("GET", "/api/whoami", tok=OWNER)
            self.assertEqual(code, 401)
            code, out, _ = call("GET", "/api/whoami", tok=new)
            self.assertEqual(code, 200)
            code, out, _ = call("GET", "/api/settings", tok=new)
            self.assertEqual(out["owner_token_source"], "stored")
        finally:
            srv.shutdown(); srv.server_close()


class TestPresenceWatchdog(unittest.TestCase):
    """muse-2 request: polling must not depend on connector login,
    offline members alert red, unclaimed wakes escalate."""

    def test_offline_alert_and_wake_escalation(self):
        import time as _time
        q = TaskQueue()
        w2 = "worker2-token-0123456789abcdef01234"
        q.touch_worker("muse-2")
        q._workers["muse-2"]["last_seen"] = _time.time() - 900
        wake = q.add("主人群聊消息：请查看并回复", "x",
                     assigned_worker="muse-2",
                     context="owner_chat_wake msg=abc")
        wake.created_at = _time.time() - 600
        wake.updated_at = _time.time() - 600
        srv = ThreadingHTTPServer(
            ("127.0.0.1", 0), make_handler(
                q, owner_token=OWNER,
                worker_tokens={"muse-2": w2}))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            base = f"http://127.0.0.1:{srv.server_address[1]}"
            auth = {"Authorization": "Bearer " + OWNER}
            with urllib.request.urlopen(urllib.request.Request(
                    base + "/api/workers", headers=auth)) as r:
                workers = json.loads(r.read())["workers"]
            card = [w for w in workers if w["name"] == "muse-2"][0]
            self.assertEqual(card["presence"], "alert")
            self.assertGreater(card["offline_seconds"], 600)
            with urllib.request.urlopen(urllib.request.Request(
                    base + "/api/chat/messages?since=0",
                    headers=auth)) as r:
                texts = [m["text"] for m in
                         json.loads(r.read())["messages"]]
            self.assertTrue(any("成员离线告警" in x and "muse-2" in x
                                for x in texts))
            self.assertTrue(any("唤醒任务重新派发" in x for x in texts))
            self.assertEqual(wake.status.value, "pending")
            self.assertEqual(wake.retries, 1)
            with urllib.request.urlopen(urllib.request.Request(
                    base + "/", headers=auth)) as r:
                board = r.read().decode()
            self.assertIn("🔴", board)
            self.assertIn("离线告警", board)
        finally:
            srv.shutdown(); srv.server_close()


if __name__ == "__main__":
    unittest.main()
