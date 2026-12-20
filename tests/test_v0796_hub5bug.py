import importlib.util, json, os, pathlib, tempfile, threading, unittest
ROOT = pathlib.Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("poll_hub_796", ROOT/"scripts/poll-hub.py")
POLL = importlib.util.module_from_spec(spec); spec.loader.exec_module(POLL)

class Hub5Bug(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "claimed.jsonl")
    def tearDown(self): self.tmp.cleanup()

    def test_ack_repeat_idempotent_safe(self):
        POLL._append_spool(self.path, {"message_id": "m1"})
        rec = POLL.drain_spool(self.path)[0]
        POLL.ack_spool(self.path, rec)
        ack = POLL._acked_path(self.path, "m1")
        with open(ack) as f: first = json.load(f)
        POLL.ack_spool(self.path, rec)  # repeat: no-op
        with open(ack) as f: second = json.load(f)
        self.assertGreaterEqual(second["acked_at"], first["acked_at"])

    def test_drain_batch_bounded_owner_first(self):
        for i in range(5):
            POLL._append_spool(self.path, {"message_id": f"m{i}"})
        POLL._append_spool(self.path, {"message_id": "own", "from": "owner"})
        out = POLL.drain_spool(self.path, batch_size=2)
        self.assertEqual(len(out), 2)
        self.assertEqual(out[0]["message_id"], "own")

    def test_watchdog_reboot_line_and_with_opens(self):
        s = (ROOT/"scripts/poll-hub.py").read_text()
        self.assertIn("@reboot", s)
        self.assertIn("watchdog-keepalive.sh", s)
        self.assertNotIn("open(_pid_path).read()", s)
        self.assertNotIn("open(cand, encoding=\"utf-8\").read()", s)

    def test_server_shutdown_closes_socket(self):
        from coordinator.queue import TaskQueue
        from coordinator.web import make_server
        srv = make_server(TaskQueue(), "127.0.0.1", 0)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        srv.shutdown(); srv.server_close()
        self.assertEqual(srv.socket.fileno(), -1)

    def test_reassign_same_worker_noop(self):
        from coordinator.queue import TaskQueue
        q = TaskQueue()
        t = q.add("t", "p", assigned_worker="muse-2")
        before = len(q._events); upd = t.updated_at
        q.manage_task(t.id, "reassign", "muse-2")
        self.assertEqual(len(q._events), before)
        self.assertEqual(t.updated_at, upd)
        q.manage_task(t.id, "reassign", "muse-3")
        self.assertEqual(t.assigned_worker, "muse-3")
        self.assertGreater(len(q._events), before)

if __name__ == "__main__":
    unittest.main()
