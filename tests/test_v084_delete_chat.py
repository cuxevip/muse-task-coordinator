"""v0.8.4: owner delete really deletes, cleanup includes failed,
board chat Chinese names/default recipient, escalate digest dedup,
gzip for large JSON."""
import gzip
import json
import pathlib
import sys
import threading
import unittest
import urllib.request

sys.path.insert(0, ".")
from coordinator import TaskQueue
from coordinator.board import display_name, render_board
from coordinator.web import make_server

ROOT = pathlib.Path(__file__).resolve().parents[1]
OWNER = "o" * 40
TOKEN = "t" * 40


class ServerCase(unittest.TestCase):
    def setUp(self):
        self.q = TaskQueue()
        self.srv = make_server(self.q, "127.0.0.1", 0,
                               token=TOKEN, owner_token=OWNER)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever,
                         daemon=True).start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()

    def post(self, path, body):
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}",
            data=json.dumps(body).encode(), method="POST",
            headers={"Authorization": "Bearer " + OWNER,
                     "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read())


class TestDelete(ServerCase):
    def test_manage_delete_nonterminal_cancels_then_deletes(self):
        parent = self.q.add("parent", "p")
        child = self.q.add("child", "p", depends_on=[parent.id])
        self.q.manage_task(parent.id, "delete")
        self.assertIsNone(self.q.get(parent.id))
        # dependent cascaded to failed, then deletable too
        self.assertEqual(self.q.get(child.id).status.value, "failed")
        self.q.manage_task(child.id, "delete")
        self.assertIsNone(self.q.get(child.id))

    def test_batch_delete_mixed_statuses_all_gone(self):
        a = self.q.add("a", "p")
        b = self.q.add("b", "p", depends_on=[a.id])
        c = self.q.add("c", "p")
        self.q.cancel_task(c.id)
        out = self.post("/api/tasks/batch",
                        {"action": "delete",
                         "ids": [a.id, b.id, c.id, "missing"]})
        self.assertEqual(sorted(out["done"]),
                         sorted([a.id, b.id, c.id]))
        self.assertEqual(out["skipped"], ["missing"])
        self.assertEqual(out["skipped_reasons"][0]["reason"],
                         "task not found")
        self.assertEqual(self.q.all(), [])

    def test_cleanup_terminal_includes_failed(self):
        keep = self.q.add("keep", "p")
        done = self.q.add("done", "p")
        failed = self.q.add("failed", "p")
        canceled = self.q.add("canceled", "p")
        self.q.cancel_task(canceled.id)
        with self.q._lock:
            from coordinator.queue import TaskStatus
            self.q._tasks[done.id].status = TaskStatus.DONE
            self.q._tasks[failed.id].status = TaskStatus.FAILED
        out = self.post("/api/tasks/batch",
                        {"action": "cleanup_terminal", "ids": []})
        self.assertEqual(sorted(out["done"]),
                         sorted([done.id, failed.id, canceled.id]))
        self.assertEqual([t.id for t in self.q.all()], [keep.id])

    def test_large_json_gzip_when_accepted(self):
        for i in range(50):
            self.q.add(f"t{i}", "x" * 2000)
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/api/tasks"
            "?include_terminal=1",
            headers={"Authorization": "Bearer " + OWNER,
                     "Accept-Encoding": "gzip"})
        with urllib.request.urlopen(req, timeout=10) as r:
            body = r.read()
            self.assertEqual(r.headers.get("Content-Encoding"),
                             "gzip")
            self.assertEqual(int(r.headers["Content-Length"]),
                             len(body))
        self.assertEqual(
            len(json.loads(gzip.decompress(body))["tasks"]), 50)


def board_html():
    return render_board(
        version="0.8.4", tasks=[], counts={},
        workers=[{"name": "muse-main", "presence": "online"},
                 {"name": "muse-3", "presence": "alert"}],
        worker_names=["muse-main", "muse-3"], events=[],
        messages=[{"id": "m1", "from": "muse-main", "to": "all",
                   "text": "hi", "ts": 1},
                  {"id": "m2", "from": "muse-3", "to": "muse-main",
                   "recipients": ["muse-main"], "text": "yo",
                   "ts": 2}],
        threads=[], summary_md="")


class TestBoardChat(unittest.TestCase):
    def test_display_name_all_is_chinese(self):
        self.assertEqual(display_name("all"), "全体")
        html = board_html()
        self.assertIn("老大", html)
        self.assertIn("→ 全体", html)
        self.assertIn("→ 老大", html)
        self.assertNotIn("→ all", html)
        self.assertNotIn("全体（all）", html)

    def test_default_recipient_not_all(self):
        html = board_html()
        self.assertNotIn('class="chip on" data-to=all', html)
        self.assertIn("hub-chat-to", html)
        self.assertIn('saved:["muse-main"]', html)
        self.assertIn("initChatTo()", html)
        # click a member message selects that member
        self.assertIn('data-from="muse-3"', html)
        self.assertIn('closest(".wx-row[data-from]")', html)

    def test_chip_presence_labels(self):
        html = board_html()
        self.assertIn("🟢", html)
        self.assertIn("在线", html)
        self.assertIn("🔴", html)
        self.assertIn("离线", html)
        self.assertIn('title="老三：离线"', html)

    def test_batch_manage_confirm_and_reload(self):
        html = board_html()
        self.assertIn("清理已完成/失败/已取消", html)
        self.assertIn("Clean done/failed/canceled", html)
        self.assertIn("confirm(", html)
        self.assertIn("location.reload()", html)
        self.assertIn("skipped_reasons", html)


class TestEscalateDedup(unittest.TestCase):
    def test_digest_state_persisted_and_gated(self):
        web = (ROOT / "coordinator/web.py").read_text()
        self.assertIn("escalate_digest_ids", web)
        self.assertIn("_esc_ids != sorted(escalate_digest_ids)", web)
        self.assertIn("if _new_esc:", web)


if __name__ == "__main__":
    unittest.main()
