import pathlib, tempfile, unittest
ROOT = pathlib.Path(__file__).resolve().parent.parent

class GeminiV075(unittest.TestCase):
    def test_worker_delete_member_button_name(self):
        src = (ROOT/"cloudflare-worker/src/worker.js").read_text()
        self.assertIn('data-act="delete" data-name="\'+escHtml(w.name)+\'"', src)
        self.assertNotIn(r"data-act=\"delete\" data-name=\"\\'", src)

    def test_cleanup_not_truncated_source(self):
        web = (ROOT/"coordinator/web.py").read_text()
        worker = (ROOT/"cloudflare-worker/src/worker.js").read_text()
        self.assertIn('batch_ids = ids if action == "cleanup_terminal"', web)
        self.assertIn("remaining_count", web)
        self.assertIn('action === "cleanup_terminal" ? ids : ids.slice(0, 500)', worker)
        self.assertIn("remaining_count: remaining.length", worker)

    def test_claim_long_poll_throttled(self):
        worker = (ROOT/"cloudflare-worker/src/worker.js").read_text()
        self.assertIn("setTimeout(r, 2000)", worker)

    def test_truncate_reason_keeps_tail(self):
        import worker_client as wc
        out = wc._truncate_reason("HEAD" + "x"*1000 + "TAIL-DIAG")
        self.assertLessEqual(len(out), 500)
        self.assertTrue(out.startswith("HEAD"))
        self.assertTrue(out.endswith("TAIL-DIAG"))

    def test_processed_keys_incremental_roundtrip(self):
        from coordinator import SQLiteStore, TaskQueue
        with tempfile.TemporaryDirectory() as d:
            path = f"{d}/c.db"
            store = SQLiteStore(path); q = TaskQueue()
            q.add("A", "p")
            q._processed = {"k1": None, "k2": None} if isinstance(
                getattr(q, "_processed", None), dict) else q._processed
            try:
                q._processed_keys = ["k1", "k2"]
            except Exception:
                pass
            store.save(q)
            q2 = SQLiteStore(path).load()
            self.assertEqual(len(q2.all()), 1)
            store.save(q2)  # second save: incremental path
            q3 = SQLiteStore(path).load()
            self.assertEqual(len(q3.all()), 1)

if __name__ == "__main__":
    unittest.main()

class AntiStuckV075(unittest.TestCase):
    def test_park_stale_running_frees_queue(self):
        import time
        from coordinator import TaskQueue
        q = TaskQueue()
        a = q.add("stuck", "p"); b = q.add("next", "p")
        # simulate claimed + stale heartbeat
        for t, hb in ((a, time.time()-3600),):
            t.status = t.status.__class__("running")
            t.claimed_by = "muse-2"; t.claim_id = "c1"
            t.heartbeat_at = hb; t.updated_at = hb
            t.assigned_worker = "muse-2"
        parked = q.park_stale_running()
        self.assertEqual([t.id for t in parked], [a.id])
        self.assertEqual(a.status.value, "input_required")
        self.assertTrue(a.input_request["parked_stale"])
        self.assertEqual(b.status.value, "pending")  # queue moves

    def test_wake_notice_aggregated_source(self):
        web = (ROOT/"coordinator/web.py").read_text()
        self.assertIn("唤醒任务重新派发（合并通知）", web)
        self.assertIn("park_stale_running", web)
        worker = (ROOT/"cloudflare-worker/src/worker.js").read_text()
        self.assertIn("task_parked_stale", worker)

class AuthRuleV075(unittest.TestCase):
    def test_auth_must_find_laoda_in_prompt_docs_board(self):
        for f in ["coordinator/web.py","docs/WORKER-TRAINING.md",
                  "docs/WORKER-CONNECT.md","coordinator/board.py"]:
            self.assertIn("授权必须找老大", (ROOT/f).read_text(), f)

class AuthQueueV075(unittest.TestCase):
    def test_dedup_merge_approve_sediment(self):
        from coordinator.extras import ExtrasStore
        ex = ExtrasStore()
        r1, a1 = ex.auth_request("https://Example.COM/path", "muse-2", "t1")
        r2, a2 = ex.auth_request("example.com", "muse-3", "t2")
        self.assertFalse(a1); self.assertFalse(a2)
        self.assertEqual(r1["site"], "example.com")
        self.assertEqual(sorted(r2["workers"]), ["muse-2", "muse-3"])
        self.assertEqual(sorted(r2["task_ids"]), ["t1", "t2"])
        self.assertEqual(len(ex.auth_list()["pending"]), 1)
        done, resume = ex.auth_approve(["example.com"])
        self.assertEqual(done, ["example.com"])
        self.assertEqual(sorted(resume), ["t1", "t2"])
        self.assertIn("example.com", ex.auth_list()["approved_sites"])
        # v0.7.76: approve begins approving; walk the state
        # machine to approved before re-requesting.
        self.assertTrue(ex.auth_mark_resumed(
            "example.com", ["t1", "t2"]))
        ex.auth_mark_approved("example.com")
        _, already = ex.auth_request("example.com", "muse-4", "t3")
        self.assertTrue(already)

class ConcurrencyV075(unittest.TestCase):
    def test_default_concurrency_10(self):
        from coordinator.queue import (DEFAULT_MAX_CONCURRENCY,
            MIN_MAX_CONCURRENCY, floor_concurrency)
        self.assertEqual(DEFAULT_MAX_CONCURRENCY, 10)
        self.assertEqual(MIN_MAX_CONCURRENCY, 5)
        self.assertEqual(floor_concurrency(5), 5)

    def test_spool_concurrent_10_owner_first_long_not_block(self):
        import importlib.util, json, os, tempfile, time
        spec = importlib.util.spec_from_file_location(
            "poll_hub", ROOT/"scripts/poll-hub.py")
        mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "claimed.jsonl")
            recs = [{"task": {"id": "long", "priority": 500},
                     "context": ""}]
            recs += [{"task": {"id": f"s{i}", "priority": 500}}
                     for i in range(8)]
            recs.append({"task": {"id": "owner", "priority": 950},
                         "context": "owner_chat_wake msg=x"})
            with open(path, "w") as f:
                for r in recs: f.write(json.dumps(r)+"\n")
            order = []
            def handler(r):
                tid = r["task"]["id"]; order.append(tid)
                if tid == "long": time.sleep(0.6)
                return tid
            t0 = time.time()
            out = mod.drain_spool_concurrent(path, handler, 10)
            self.assertLess(time.time()-t0, 2)
            self.assertEqual(len(out), 10)
            self.assertEqual(order[0], "owner")
