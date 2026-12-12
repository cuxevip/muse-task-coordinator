import sys, threading, time, unittest
sys.path.insert(0, ".")
from coordinator import TaskQueue, Dispatcher, summarize, TaskStatus

class TestCoordinator(unittest.TestCase):
    def test_parallel_and_dependency(self):
        order=[]; lock=threading.Lock()
        def worker(t):
            time.sleep(0.05)
            with lock: order.append(t.title)
            return "ok-"+t.title
        q=TaskQueue(); a=q.add("A","p"); b=q.add("B","p")
        q.add("C","p",depends_on=[a.id,b.id])
        counts=Dispatcher(q,worker,max_parallel=2).run_all()
        self.assertEqual(counts["done"],3)
        self.assertEqual(order[-1],"C")  # dependency runs last
    def test_retry_then_fail(self):
        def bad(t): raise RuntimeError("boom")
        q=TaskQueue(); q.add("X","p")
        counts=Dispatcher(q,bad).run_all()
        self.assertEqual(counts["failed"],1)
    def test_dependency_failed(self):
        def worker(t):
            if t.title=="A": raise RuntimeError("x")
            return "ok"
        q=TaskQueue(); a=q.add("A","p"); q.add("B","p",depends_on=[a.id])
        counts=Dispatcher(q,worker).run_all()
        self.assertEqual(counts["failed"],2)
    def test_summary(self):
        q=TaskQueue(); q.add("A","p")
        Dispatcher(q,lambda t:"result-A").run_all()
        s=summarize(q); self.assertIn("result-A",s); self.assertIn("done=1",s)
    def test_ready_gating(self):
        q=TaskQueue(); a=q.add("A","p"); q.add("B","p",depends_on=[a.id])
        self.assertEqual([t.title for t in q.ready()],["A"])

if __name__=="__main__": unittest.main()

class TestCollaboration(unittest.TestCase):
    def test_sqlite_resume(self):
        import os, tempfile
        from coordinator import SQLiteStore
        path = tempfile.mktemp(suffix=".db")
        store = SQLiteStore(path); q = TaskQueue()
        a = q.add("A", "p", context="bg"); b = q.add("B", "p", depends_on=[a.id])
        a.status = TaskStatus.RUNNING; store.save(q); store.close()
        q2 = SQLiteStore(path).load()  # running -> pending on resume
        self.assertEqual(q2.get(a.id).status, TaskStatus.PENDING)
        self.assertEqual(q2.get(a.id).context, "bg")
        self.assertEqual([t.title for t in q2.ready()], ["A"]); os.unlink(path)
    def test_protocol_claim_result(self):
        from coordinator import claim_msg, result_msg, apply_message, task_envelope
        q = TaskQueue(); a = q.add("A", "do it", context="ctx")
        env = task_envelope(a); self.assertEqual(env["task"]["context"], "ctx")
        apply_message(q, claim_msg(a.id, "worker-1"))
        self.assertEqual(a.status, TaskStatus.RUNNING); self.assertEqual(a.claimed_by, "worker-1")
        apply_message(q, result_msg(a.id, "worker-1", True, result="done!"))
        self.assertEqual(a.status, TaskStatus.DONE); self.assertEqual(a.result, "done!")
    def test_subagent_adapter(self):
        from coordinator import SubagentAdapter
        calls = {"n": 0}
        def spawn(env): self.assertIn("task", env); return "h1"
        def poll(h):
            calls["n"] += 1
            return (calls["n"] >= 2, True, "subagent result")
        q = TaskQueue(); q.add("A", "p")
        counts = Dispatcher(q, SubagentAdapter(spawn, poll, poll_interval=0.01)).run_all()
        self.assertEqual(counts["done"], 1)
    def test_command_adapter(self):
        from coordinator import CommandAdapter
        q = TaskQueue(); q.add("A", "hello")
        w = CommandAdapter("python3 -c \"import sys,json; print(json.load(sys.stdin)['task']['prompt'])\"")
        self.assertEqual(Dispatcher(q, w).run_all()["done"], 1)
        self.assertEqual(q.all()[0].result, "hello")
    def test_web_collaboration_api(self):
        import json, threading, urllib.request
        from http.server import ThreadingHTTPServer
        from coordinator.web import make_handler
        q = TaskQueue(); q.add("A", "p")
        srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(q))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        def post(path, obj):
            req = urllib.request.Request(base + path, data=json.dumps(obj).encode(),
                                         headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req) as r: return r.status, json.loads(r.read() or b"{}")
        code, env = post("/api/claim", {"worker": "muse-2"})
        self.assertEqual(code, 200); tid = env["task"]["id"]
        code, _ = post("/api/message", {"type": "result", "task_id": tid, "worker": "muse-2", "ok": True, "result": "ok"})
        self.assertEqual(q.get(tid).status, TaskStatus.DONE)
        with urllib.request.urlopen(base + "/") as r: self.assertIn("任务看板", r.read().decode())
        srv.shutdown()


class TestHubDeployment(unittest.TestCase):
    def _srv(self, token=""):
        import threading
        from http.server import ThreadingHTTPServer
        from coordinator.web import make_handler
        q = TaskQueue(); q.add("A", "p")
        srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(q, token=token))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        return q, srv, f"http://127.0.0.1:{srv.server_address[1]}"
    def test_token_auth(self):
        import urllib.request, urllib.error
        q, srv, base = self._srv(token="secret-token")
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(base + "/api/tasks")
        self.assertEqual(cm.exception.code, 401)
        req = urllib.request.Request(base + "/api/tasks",
            headers={"Authorization": "Bearer secret-token"})
        with urllib.request.urlopen(req) as r: self.assertEqual(r.status, 200)
        srv.shutdown()
    def test_worker_client_roundtrip(self):
        import sys
        sys.path.insert(0, ".")
        from worker_client import run_once
        q, srv, base = self._srv()
        worked = run_once(base, "", "muse-2",
            "python3 -c \"import sys,json; print('got:'+json.load(sys.stdin)['task']['title'])\"")
        self.assertTrue(worked)
        self.assertEqual(q.all()[0].status, TaskStatus.DONE)
        self.assertEqual(q.all()[0].result, "got:A")
        self.assertFalse(run_once(base, "", "muse-2", "true"))  # queue empty
        srv.shutdown()

class TestV040(unittest.TestCase):
    def test_priority_order(self):
        q=TaskQueue(); q.add("low","p",priority=1); q.add("high","p",priority=9); q.add("mid","p",priority=5)
        self.assertEqual([t.title for t in q.ready()],["high","mid","low"])
    def test_heartbeat_requeue(self):
        import time as _t
        from coordinator import claim_msg, apply_message
        q=TaskQueue(); a=q.add("A","p"); apply_message(q, claim_msg(a.id,"w1"))
        a.heartbeat_at=_t.time()-1000
        self.assertEqual(q.reap_stale(300),[a.id]); self.assertEqual(a.status,TaskStatus.PENDING)
        self.assertEqual(q.reap_stale(300),[])
    def test_worker_registry_and_notify(self):
        from coordinator import Notifier
        q=TaskQueue(); q.register_worker("muse-2",["code"])
        self.assertTrue(q.workers()[0]["online"]); self.assertEqual(q.workers()[0]["capabilities"],["code"])
        sent=[]
        n=Notifier(webhook_url="https://example.com/hook", sender=lambda u,p,h=None: sent.append((u,p)))
        t=q.add("A","p"); Dispatcher(q,lambda x:"ok",notifier=n).run_all()
        self.assertEqual(sent[0][1]["event"],"task_done")
    def test_web_workers_priority_reap(self):
        import json, threading, urllib.request
        from http.server import ThreadingHTTPServer
        from coordinator.web import make_handler
        q=TaskQueue(); q.add("low","p",priority=1); q.add("high","p",priority=9)
        srv=ThreadingHTTPServer(("127.0.0.1",0),make_handler(q))
        threading.Thread(target=srv.serve_forever,daemon=True).start()
        base=f"http://127.0.0.1:{srv.server_address[1]}"
        def post(path,obj):
            req=urllib.request.Request(base+path,data=json.dumps(obj).encode(),headers={"Content-Type":"application/json"})
            with urllib.request.urlopen(req) as r: return r.status,json.loads(r.read() or b"{}")
        self.assertEqual(post("/api/workers",{"worker":"muse-2","capabilities":["code"]})[0],201)
        code,env=post("/api/claim",{"worker":"muse-2"})
        self.assertEqual(env["task"]["title"],"high")
        with urllib.request.urlopen(base+"/api/workers") as r:
            self.assertEqual(json.loads(r.read())["workers"][0]["name"],"muse-2")
        srv.shutdown()
