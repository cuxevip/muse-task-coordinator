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
        apply_message(q, result_msg(a.id, "worker-1", True, result="done!",claim_id=a.claim_id))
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
        srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(q, allow_no_auth=True))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        def post(path, obj):
            req = urllib.request.Request(base + path, data=json.dumps(obj).encode(),
                                         headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req) as r: return r.status, json.loads(r.read() or b"{}")
        code, env = post("/api/claim", {"worker": "muse-2"})
        self.assertEqual(code, 200); tid = env["task"]["id"]
        code, _ = post("/api/message", {"type": "result", "task_id": tid, "worker": "muse-2", "ok": True, "result": "ok", "claim_id": env["task"]["claim_id"]})
        self.assertEqual(q.get(tid).status, TaskStatus.DONE)
        with urllib.request.urlopen(base + "/") as r:
            board = r.read().decode()
        self.assertIn("任务看板", board)
        # M_Bot shell (v0.7.43): topbar hamburger/logo/version,
        # drawer sidebar + mask, dark toggle, github/settings/logout
        for needle in ("id=menu-toggle", "logo-mark", "logo-version",
                       "class=sidebar", "menu-mask", "id=theme-toggle",
                       "hub-theme", "action=/logout",
                       "github.com/jimu2000/muse-task-coordinator"):
            self.assertIn(needle, board)
        self.assertLess(board.index("id=menu-toggle"),
                        board.index("class=logo-mark"))
        # v0.7.53: topbar version stays visible on mobile too
        self.assertIn("logo-version>v0.7.98<", board)
        self.assertNotIn(".logo-version{display:none}", board)
        self.assertIn(".logo-version{display:inline-flex", board)
        # v0.7.53: zoom locked, layout still adaptive, no x-overflow
        self.assertIn("maximum-scale=1,user-scalable=no", board)
        self.assertIn("html,body{max-width:100%;overflow-x:hidden}",
                      board)
        self.assertIn("-webkit-text-size-adjust:100%", board)
        self.assertIn("touch-action:pan-x pan-y", board)
        # GitHub icon restored on mobile topbar
        self.assertIn(
            ".topbar a.icon-btn[href*=github]{display:inline-flex}",
            board)
        # v0.7.54: topbar menu icons bigger (42px desktop/34px mobile)
        self.assertIn(".topbar .icon-btn{width:42px;height:42px", board)
        self.assertIn(".topbar .icon-btn svg{width:22px;height:22px}",
                      board)
        self.assertIn(".topbar .icon-btn{width:34px;height:34px", board)
        # v0.7.54: stats no longer sticky-overlaps cards; dag isolated nodes
        self.assertIn(".stats{position:static", board)
        self.assertIn("暂无依赖关系，下图为当前任务孤立节点", board)
        self.assertIn("const W=220,H=66", board)
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a, **k): return None
        opener = urllib.request.build_opener(NoRedirect)
        req = urllib.request.Request(base + "/logout", data=b"",
                                     method="POST")
        try:
            opener.open(req)
            self.fail("logout must redirect to /login")
        except urllib.error.HTTPError as e:
            self.assertEqual(e.code, 302)
            self.assertEqual(e.headers["Location"], "/login")
            self.assertIn("hub_session=;", e.headers["Set-Cookie"])
        srv.shutdown(); srv.server_close()


class TestHubDeployment(unittest.TestCase):
    def _srv(self, token=""):
        import threading
        from http.server import ThreadingHTTPServer
        from coordinator.web import make_handler
        q = TaskQueue(); q.add("A", "p")
        srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(q, token=token, allow_no_auth=True))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        return q, srv, f"http://127.0.0.1:{srv.server_address[1]}"
    def test_token_auth(self):
        import urllib.request, urllib.error, json
        q, srv, base = self._srv(token="secret-token-0123456789abcdef0123")
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(base + "/api/tasks")
        self.assertEqual(cm.exception.code, 401)
        req = urllib.request.Request(base + "/api/tasks",
            headers={"Authorization": "Bearer secret-token-0123456789abcdef0123"})
        with urllib.request.urlopen(req) as r: self.assertEqual(r.status, 200)
        srv.shutdown(); srv.server_close()
    def test_board_login_session(self):
        import urllib.request, urllib.error, urllib.parse
        tok = "x" * 40
        q, srv, base = self._srv(token=tok)
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a, **k): return None
        opener = urllib.request.build_opener(NoRedirect)
        def no_redirect(req):
            try:
                with opener.open(req) as r: return r.status, r.headers, r.read()
            except urllib.error.HTTPError as e:
                return e.code, e.headers, e.read()
        # unauthenticated board -> login page redirect; API stays 401
        code, headers, _ = no_redirect(urllib.request.Request(base + "/"))
        self.assertEqual((code, headers["Location"]), (302, "/login"))
        code, _, body = no_redirect(urllib.request.Request(base + "/login"))
        self.assertEqual(code, 200)
        self.assertIn("主人令牌", body.decode())
        # wrong token -> login page with error, no cookie
        req = urllib.request.Request(
            base + "/login", method="POST",
            data=urllib.parse.urlencode({"token": "wrong"}).encode(),
            headers={"Content-Type": "application/x-www-form-urlencoded"})
        code, headers, body = no_redirect(req)
        self.assertEqual(code, 200)
        self.assertIn("令牌不对", body.decode())
        # right token -> session cookie; cookie opens board + API
        req = urllib.request.Request(
            base + "/login", method="POST",
            data=urllib.parse.urlencode(
                {"token": tok}).encode(),
            headers={"Content-Type": "application/x-www-form-urlencoded",
                     "X-Forwarded-Prefix": "/muse"})
        code, headers, _ = no_redirect(req)
        self.assertEqual((code, headers["Location"]), (302, "/"))
        cookie = headers["Set-Cookie"].split(";")[0]
        self.assertIn("Path=/muse", headers["Set-Cookie"])
        self.assertIn("HttpOnly", headers["Set-Cookie"])
        req = urllib.request.Request(base + "/api/tasks",
                                     headers={"Cookie": cookie})
        with urllib.request.urlopen(req) as r:
            self.assertEqual(r.status, 200)
        srv.shutdown(); srv.server_close()
    def test_chat_threads_files_parity(self):
        import urllib.request, urllib.error, json
        from http.server import ThreadingHTTPServer
        from coordinator.web import make_handler
        q = TaskQueue()
        owner = "o" * 40; w2 = "w" * 40; w3 = "x" * 40
        srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(
            q, owner_token=owner,
            worker_tokens={"muse-2": w2, "muse-3": w3}))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        def call(method, path, tok=None, obj=None, raw=None,
                 ctype="application/json"):
            data = raw if raw is not None else (
                json.dumps(obj).encode() if obj is not None else None)
            req = urllib.request.Request(base + path, data=data,
                method=method, headers={"Content-Type": ctype,
                    **({"Authorization": "Bearer " + tok} if tok else {})})
            try:
                with urllib.request.urlopen(req) as r:
                    body = r.read()
                    try:
                        return r.status, json.loads(body or b"{}")
                    except Exception:
                        return r.status, body
            except urllib.error.HTTPError as e:
                return e.code, {}
        # owner broadcast wakes both workers; inbox sees it
        code, out = call("POST", "/api/chat", owner,
                         {"from": "owner", "to": "all", "text": "集合"})
        self.assertEqual(code, 201)
        self.assertEqual(len(out["wake_tasks"]), 2)
        code, inbox = call("GET", "/api/chat/inbox?worker=muse-2", w2)
        self.assertEqual(code, 200)
        self.assertEqual(inbox["messages"][-1]["text"], "集合")
        # worker identity cannot impersonate another
        code, _ = call("GET", "/api/chat/inbox?worker=muse-3", w2)
        self.assertEqual(code, 403)
        # direct message + read marking
        code, out = call("POST", "/api/chat", w2,
                         {"from": "muse-2", "to": "muse-3",
                          "text": "私聊"})
        self.assertEqual(code, 201)
        mid = out["message"]["id"]
        code, inbox = call("GET", "/api/chat/inbox?worker=muse-3", w3)
        self.assertIn("私聊", [m["text"] for m in inbox["messages"]])
        code, out = call("POST", "/api/chat/read", w3,
                         {"worker": "muse-3", "ids": [mid]})
        self.assertEqual(out["marked"], 1)
        # thread create/list/join
        code, out = call("POST", "/api/threads", owner,
                         {"from": "owner", "title": "组",
                          "participants": ["muse-2"]})
        self.assertEqual(code, 201)
        tid = out["thread"]["id"]
        code, out = call("POST", "/api/threads/join", w3,
                         {"from": "muse-3", "thread_id": tid})
        self.assertIn("muse-3", out["thread"]["participants"])
        code, out = call("GET", "/api/threads?worker=muse-3", w3)
        self.assertEqual([t["id"] for t in out["threads"]], [tid])
        # file upload -> chat attach -> download -> delete
        code, out = call("POST",
            "/api/files?from=muse-2&to=all&name=a.txt", w2,
            raw=b"hello-file", ctype="text/plain")
        self.assertEqual(code, 201)
        fid = out["file"]["id"]
        code, out = call("POST", "/api/chat", w2,
                         {"from": "muse-2", "to": "all", "text": "附件",
                          "file_ids": [fid]})
        self.assertEqual(code, 201)
        req = urllib.request.Request(
            base + f"/api/files/{fid}?worker=muse-3",
            headers={"Authorization": "Bearer " + w3})
        with urllib.request.urlopen(req) as r:
            self.assertEqual(r.read(), b"hello-file")
        code, _ = call("GET", f"/api/files/{fid}/link?worker=muse-3", w3)
        self.assertEqual(code, 403)
        code, out = call("DELETE", f"/api/files/{fid}?worker=muse-2", w2)
        self.assertEqual(code, 200)
        srv.shutdown(); srv.server_close()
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
        srv.shutdown(); srv.server_close()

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
        srv=ThreadingHTTPServer(("127.0.0.1",0),make_handler(q, allow_no_auth=True))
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
        srv.shutdown(); srv.server_close()

class TestV077Remediation(unittest.TestCase):
    def test_email_card_validation(self):

        from coordinator.queue import TaskQueue
        q = TaskQueue()
        worker = q.register_worker("mailer", email="wake@example.com")
        self.assertEqual(worker["email"], "wake@example.com")
        for bad in (True, "plain", "a b@example.com",
                    "a@example.com\r\nBcc:x@example.com", "<a@example.com>"):
            with self.subTest(email=bad):
                with self.assertRaises(ValueError):
                    q.register_worker("bad-mailer", email=bad)
    def test_stale_threshold_query_fallback(self):
        from coordinator.web import _parse_stale_threshold
        self.assertEqual(_parse_stale_threshold("120", 600), 120)
        self.assertEqual(_parse_stale_threshold("", 600), 600)
        self.assertEqual(_parse_stale_threshold("not-a-number", 600), 600)
        self.assertEqual(_parse_stale_threshold(None, 600), 600)
    def test_stale_filter_malformed_threshold_does_not_500(self):
        import json, threading, urllib.request
        from http.server import ThreadingHTTPServer
        from coordinator.web import make_handler
        q = TaskQueue(); q.add("A", "p")
        srv = ThreadingHTTPServer(("127.0.0.1", 0),
                                   make_handler(q, allow_no_auth=True))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        try:
            with urllib.request.urlopen(
                    base + "/api/tasks?stale=1&stale_after_seconds=not-a-number") as r:
                body = json.loads(r.read() or b"{}")
            self.assertEqual(body["counts"]["pending"], 1)
        finally:
            srv.shutdown(); srv.server_close()
    def test_parallel_stale_list_requests_send_one_wake_per_task(self):
        import json, threading, urllib.request
        from http.server import ThreadingHTTPServer
        from coordinator.web import make_handler
        from coordinator.notify import Notifier
        q = TaskQueue(); q.add("A", "p", priority=950)
        calls = {"webhook": 0}
        notifier = Notifier(webhook_url="https://notify.example/hook",
                            sender=lambda *args, **kwargs: calls.__setitem__("webhook", calls["webhook"] + 1))
        srv = ThreadingHTTPServer(("127.0.0.1", 0),
                                  make_handler(q, notifier=notifier, allow_no_auth=True))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        def list_tasks():
            with urllib.request.urlopen(base + "/api/tasks?stale=1&stale_after_seconds=0") as r:
                return json.loads(r.read() or b"{}")
        threads = [threading.Thread(target=list_tasks) for _ in range(4)]
        for t in threads: t.start()
        for t in threads: t.join()
        time.sleep(0.15)
        self.assertLessEqual(calls["webhook"], 1)
        srv.shutdown(); srv.server_close()

class TestV050(unittest.TestCase):
    def _srv(self, q, token=""):
        import threading
        from http.server import ThreadingHTTPServer
        from coordinator.web import make_handler
        srv=ThreadingHTTPServer(("127.0.0.1",0),make_handler(q,token=token,allow_no_auth=True))
        threading.Thread(target=srv.serve_forever,daemon=True).start()
        return srv, f"http://127.0.0.1:{srv.server_address[1]}"
    def test_idempotency_key_dedup_queue_and_web(self):
        import json, urllib.request
        q=TaskQueue()
        a=q.add("A","p",idempotency_key="k1"); b=q.add("A2","p2",idempotency_key="k1")
        self.assertEqual(a.id,b.id); self.assertEqual(len(q.all()),1)
        srv,base=self._srv(q)
        def post(path,obj):
            req=urllib.request.Request(base+path,data=json.dumps(obj).encode(),
                                       headers={"Content-Type":"application/json"})
            with urllib.request.urlopen(req) as r: return r.status,json.loads(r.read())
        code1,env1=post("/api/tasks",{"title":"B","prompt":"p","idempotency_key":"k2"})
        code2,env2=post("/api/tasks",{"title":"B","prompt":"p","idempotency_key":"k2"})
        self.assertEqual((code1,env1["deduplicated"]),(201,False))
        self.assertEqual((code2,env2["deduplicated"]),(200,True))
        self.assertEqual(env1["task"]["id"],env2["task"]["id"]); self.assertEqual(len(q.all()),2)
        srv.shutdown(); srv.server_close()
    def test_event_trace_and_artifacts(self):
        from coordinator import claim_msg, result_msg, apply_message
        q=TaskQueue(); q.register_worker("muse-2",["code"])
        a=q.add("A","p")
        apply_message(q, claim_msg(a.id,"muse-2"))
        apply_message(q, result_msg(a.id,"muse-2",True,result="done",
            artifacts=[{"name":"报告","url":"https://example.com/r.md"},
                       "https://example.com/r.md",
                       {"name":"报告","url":"https://example.com/r.md"}],
            idempotency_key="res-1",claim_id=a.claim_id))
        # duplicate result message: no state change, no double count
        apply_message(q, result_msg(a.id,"muse-2",False,error="boom",
                                    idempotency_key="res-1",claim_id=a.claim_id))
        self.assertEqual(a.status,TaskStatus.DONE); self.assertEqual(a.retries,0)
        self.assertEqual(len(a.artifacts),2)  # dict + string form, exact dup dropped
        types=[e["type"] for e in q.events(task_id=a.id)]
        self.assertEqual(types,["task_created","task_claimed","task_done","message_deduplicated"])
        seqs=[e["seq"] for e in q.events()]
        self.assertEqual(seqs,sorted(seqs))
        self.assertEqual([e["type"] for e in q.events(since=seqs[-2])],["message_deduplicated"])
        self.assertIn("[报告](https://example.com/r.md)",summarize(q))
    def test_health_summary_events_api(self):
        import json, urllib.request, urllib.error
        q=TaskQueue(); a=q.add("A","p",idempotency_key="k9")
        srv,base=self._srv(q,token="s3cret-token-0123456789abcdef0123")
        with urllib.request.urlopen(base+"/health") as r:  # no auth needed
            h=json.loads(r.read()); self.assertTrue(h["ok"]); self.assertNotIn("version",h)
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(base+"/api/summary")
        self.assertEqual(cm.exception.code,401)
        auth={"Authorization":"Bearer s3cret-token-0123456789abcdef0123"}
        with urllib.request.urlopen(urllib.request.Request(base+"/api/summary",headers=auth)) as r:
            s=json.loads(r.read())
        self.assertEqual(s["counts"]["pending"],1); self.assertEqual(s["total"],1)
        self.assertNotIn("idempotency_key",s["tasks"][0]); self.assertNotIn("claim_id",s["tasks"][0]); self.assertIn("任务汇总",s["markdown"])
        with urllib.request.urlopen(urllib.request.Request(
                base+f"/api/events?task_id={a.id}&type=task_created",headers=auth)) as r:
            evs=json.loads(r.read())["events"]
        self.assertEqual(len(evs),1); self.assertEqual(evs[0]["detail"]["title"],"A")
        srv.shutdown(); srv.server_close()
    def test_store_persists_trace_artifacts_dedup(self):
        import os, tempfile
        from coordinator import SQLiteStore, claim_msg, result_msg, apply_message
        path=tempfile.mktemp(suffix=".db")
        store=SQLiteStore(path); q=TaskQueue()
        a=q.add("A","p",idempotency_key="k1")
        apply_message(q,claim_msg(a.id,"w"))
        apply_message(q,result_msg(a.id,"w",True,result="ok",
                      artifacts=[{"name":"out","ref":"https://example.com/o"}],
                      idempotency_key="res-1",claim_id=a.claim_id))
        store.save(q); store.close()
        q2=SQLiteStore(path).load()
        t=q2.get(a.id)
        self.assertEqual(t.artifacts,[{"name":"out","url":"https://example.com/o"}])
        # explicitly empty creator round-trips as "" and is not the
        # legacy marker (only a missing created_by column / NULL is)
        self.assertEqual(t.created_by,"")
        self.assertFalse(t.created_by_legacy)
        self.assertEqual(q2.add("A","p",idempotency_key="k1",
                                created_by="").id,a.id)  # dedup after restart
        self.assertNotEqual(q2.add("A","p",idempotency_key="k1",
                                   created_by="owner").id,a.id)
        self.assertTrue(q2.was_processed(f"{a.id}\0w\0res-1"))  # scoped key
        self.assertEqual([e["type"] for e in q2.events(task_id=a.id)],
                         ["task_created","task_claimed","task_done","task_deduplicated"])
        os.unlink(path)
    def test_dispatcher_dict_artifacts_and_trace(self):
        q=TaskQueue(); q.add("A","p")
        Dispatcher(q,lambda t:{"result":"ok","artifacts":["/tmp/out.md"]}).run_all()
        t=q.all()[0]
        self.assertEqual(t.result,"ok")
        self.assertEqual(t.artifacts,[{"name":"/tmp/out.md","url":"/tmp/out.md"}])
        self.assertEqual([e["type"] for e in q.events(task_id=t.id)],
                         ["task_created","task_claimed","task_done"])
    def test_worker_client_artifacts(self):
        import sys; sys.path.insert(0,".")
        from worker_client import run_once
        q=TaskQueue(); q.add("A","p")
        srv,base=self._srv(q)
        cmd=("python3 -c \"import json;print(json.dumps({'result':'done',"
             "'artifacts':[{'name':'r','url':'https://example.com/r'}]}))\"")
        self.assertTrue(run_once(base,"","muse-2",cmd))
        t=q.all()[0]
        self.assertEqual(t.result,"done")
        self.assertEqual(t.artifacts,[{"name":"r","url":"https://example.com/r"}])
        srv.shutdown(); srv.server_close()

class TestCapsStateExportDemo(unittest.TestCase):
    def _srv(self, q, token=""):
        import threading
        from http.server import ThreadingHTTPServer
        from coordinator.web import make_handler
        srv=ThreadingHTTPServer(("127.0.0.1",0),make_handler(q,token=token,allow_no_auth=True))
        threading.Thread(target=srv.serve_forever,daemon=True).start()
        return srv, f"http://127.0.0.1:{srv.server_address[1]}"
    def test_caps_claim_routing(self):
        import json, urllib.request, urllib.error
        q=TaskQueue()
        q.add("research-task","p",priority=9,required_capabilities=["research"])
        q.add("any-task","p",priority=1)
        self.assertEqual([t.title for t in q.ready(capabilities=[])],["any-task"])
        self.assertEqual([t.title for t in q.ready(capabilities="research,coding")][0],
                         "research-task")
        srv,base=self._srv(q)
        def post(path,obj):
            req=urllib.request.Request(base+path,data=json.dumps(obj).encode(),
                                       headers={"Content-Type":"application/json"})
            try:
                with urllib.request.urlopen(req) as r:
                    body=r.read(); return r.status,json.loads(body) if body else None
            except urllib.error.HTTPError as e: return e.code,None
        # no caps: high-priority research task is skipped, any-task claimed
        code,env=post("/api/claim",{"worker":"plain"})
        self.assertEqual(env["task"]["title"],"any-task")
        # caps via claim body; max_concurrency=1 is raised to the
        # owner floor 5 and must not lower the registered card
        code,env=post("/api/claim",{"worker":"scholar","caps":"research","max_concurrency":1})
        self.assertEqual(env["task"]["title"],"research-task")
        self.assertEqual(env["task"]["required_capabilities"],["research"])
        self.assertEqual(q.get_worker("scholar")["max_concurrency"],10)
        for i in range(4):
            q.add(f"research-x{i}","p",required_capabilities=["research"])
            code,env=post("/api/claim",{"worker":"scholar","max_concurrency":1})
            self.assertEqual(code,200)
        q.add("research-2","p",required_capabilities=["research"])
        code,env=post("/api/claim",{"worker":"scholar","max_concurrency":1})
        self.assertEqual(code,204); self.assertIsNone(env)  # floor 5 full
        code,_=post("/api/workers",{"worker":"scholar","max_concurrency":6})
        self.assertEqual(code,201)
        # registered caps survive a later claim without caps field, and
        # omitting max_concurrency uses the registered card limit
        code,env=post("/api/claim",{"worker":"scholar"})
        self.assertEqual(env["task"]["title"],"research-2")
        srv.shutdown(); srv.server_close()
    def test_state_export_upstream(self):
        import json, urllib.request
        from coordinator import claim_msg, result_msg, apply_message
        q=TaskQueue(); q.register_worker("muse-2",["code"])
        a=q.add("A","p"); b=q.add("B","p",depends_on=[a.id])
        apply_message(q,claim_msg(a.id,"muse-2"))
        apply_message(q,result_msg(a.id,"muse-2",True,result="A-out",
                      artifacts=[{"name":"r","url":"https://example.com/r"}],claim_id=a.claim_id))
        srv,base=self._srv(q)
        def post(path,obj):
            req=urllib.request.Request(base+path,data=json.dumps(obj).encode(),
                                       headers={"Content-Type":"application/json"})
            with urllib.request.urlopen(req) as r: return r.status,json.loads(r.read() or b"{}")
        code,env=post("/api/claim",{"worker":"muse-2","capabilities":["code"]})
        self.assertEqual(env["task"]["id"],b.id)
        self.assertEqual(env["upstream_results"][a.id]["result"],"A-out")
        self.assertEqual(env["upstream_results"][a.id]["artifacts"][0]["name"],"r")
        with urllib.request.urlopen(base+"/api/state") as r:
            st=json.loads(r.read())
        self.assertEqual(st["counts"]["done"],1)
        self.assertEqual(st["tasks"][a.id]["status"],"done")
        self.assertTrue(st["workers"]["muse-2"]["online"])
        self.assertEqual(st["workers"]["muse-2"]["capabilities"],["code"])
        self.assertIn("task_done",[e["type"] for e in st["events"]])
        with urllib.request.urlopen(base+"/api/export.md") as r:
            md=r.read().decode()
            self.assertIn("text/markdown",r.headers["Content-Type"])
            self.assertIn("muse-summary-report.md",r.headers["Content-Disposition"])
        self.assertIn("A-out",md); self.assertIn("[r](https://example.com/r)",md)
        with urllib.request.urlopen(base+"/") as r:
            board=r.read().decode()
        self.assertIn("导出汇总报告",board); self.assertIn("exportMarkdown",board)
        srv.shutdown(); srv.server_close()
    def test_orchestrator_demo_dedup(self):
        import os, subprocess, sys
        q=TaskQueue(); srv,base=self._srv(q)
        env={**os.environ,"MUSE_HUB_URL":base,"COORDINATOR_TOKEN":""}
        for _ in range(2):  # rerun must not duplicate the DAG
            out=subprocess.run([sys.executable,"orchestrator_demo.py"],
                               capture_output=True,text=True,env=env,timeout=30)
            self.assertEqual(out.returncode,0,out.stderr)
        self.assertEqual(len(q.all()),3)
        titles={t.title:t for t in q.all()}
        integ=[t for t in q.all() if t.required_capabilities==["review"]][0]
        self.assertEqual(len(integ.depends_on),2)
        self.assertEqual([t.title for t in q.ready(capabilities=["research"])],
                         ["设计 API 协议与数据表结构"])
        srv.shutdown(); srv.server_close()
    def test_store_caps_persist(self):
        import os, tempfile
        from coordinator import SQLiteStore
        path=tempfile.mktemp(suffix=".db")
        store=SQLiteStore(path); q=TaskQueue()
        a=q.add("A","p",required_capabilities="research, coding")
        store.save(q); store.close()
        q2=SQLiteStore(path).load()
        self.assertEqual(q2.get(a.id).required_capabilities,["research","coding"])
        os.unlink(path)

class TestFullMerge(unittest.TestCase):
    """FULL-package features merged into the Python hub: role/acceptance/
    budget/ledgers, worker capability cards, result guards, input_required
    + approve, cancel cascade, templates, stall detection."""
    def _srv(self, q, token=""):
        import threading
        from http.server import ThreadingHTTPServer
        from coordinator.web import make_handler
        srv=ThreadingHTTPServer(("127.0.0.1",0),make_handler(q,token=token,allow_no_auth=True))
        threading.Thread(target=srv.serve_forever,daemon=True).start()
        return srv, f"http://127.0.0.1:{srv.server_address[1]}"
    def _post(self, base, path, obj):
        import json, urllib.request, urllib.error
        req=urllib.request.Request(base+path,data=json.dumps(obj).encode(),
                                   headers={"Content-Type":"application/json"})
        try:
            with urllib.request.urlopen(req) as r:
                body=r.read(); return r.status,json.loads(body) if body else None
        except urllib.error.HTTPError as e:
            body=e.read(); return e.code,json.loads(body) if body else None
    def _get(self, base, path):
        import json, urllib.request
        with urllib.request.urlopen(base+path) as r: return r.status,json.loads(r.read())

    def test_task_fields_defaults_and_envelope(self):
        from coordinator import task_envelope
        q=TaskQueue(); a=q.add("A","p")
        self.assertEqual((a.role,a.expected_output,a.acceptance,a.budget),
                         ("general","","",{}))
        self.assertEqual(a.task_ledger,{"known_facts":[],"unknowns":[],
                                        "assumptions":[],"plan":[]})
        self.assertEqual(a.progress_ledger,{"completion":0,"stalled":False,
                                            "next_action":""})
        self.assertEqual((a.stall_count,a.input_request),(0,None))
        self.assertEqual(a.updated_at,a.created_at)
        b=q.add("B","p",role="review",expected_output="verdict",
                acceptance="tests pass",budget={"tokens":1000},
                task_ledger={"plan":["read diff"]},
                progress_ledger={"completion":10})
        env=task_envelope(b)["task"]
        self.assertEqual(env["role"],"review"); self.assertEqual(env["acceptance"],"tests pass")
        self.assertEqual(env["budget"],{"tokens":1000})
        self.assertEqual(env["task_ledger"]["plan"],["read diff"])
        self.assertEqual(env["task_ledger"]["known_facts"],[])  # defaults merged
        self.assertEqual(env["progress_ledger"]["completion"],10)
        self.assertEqual(q.counts()["input_required"],0)
        self.assertEqual(q.counts()["canceled"],0)
        with self.assertRaises(ValueError): q.add("C","p",budget=[1])
        with self.assertRaises(ValueError): q.add("C","p",task_ledger="x")

    def test_worker_capability_card_and_active_count(self):
        from coordinator import claim_msg, apply_message
        q=TaskQueue()
        w=q.register_worker("muse-2",["code"],tools="git, web",
                            model_tier="high",cost_level="free",max_concurrency=2)
        self.assertEqual(w["tools"],["git","web"]); self.assertEqual(w["model_tier"],"high")
        self.assertEqual(w["cost_level"],"free"); self.assertEqual(w["max_concurrency"],5)  # 2 raised to floor
        self.assertEqual(w["active_count"],0)
        a=q.add("A","p"); apply_message(q,claim_msg(a.id,"muse-2"))
        self.assertEqual(q.workers()[0]["active_count"],1)
        self.assertEqual(q.get_worker("muse-2")["active_count"],1)
        # re-register without card fields keeps the card
        q.register_worker("muse-2")
        self.assertEqual(q.get_worker("muse-2")["max_concurrency"],5)
        self.assertEqual(q.get_worker("muse-2")["tools"],["git","web"])
        for bad in (0,33,-1):
            with self.assertRaises(ValueError):
                q.register_worker("muse-2",max_concurrency=bad)
        q.register_worker("plain")
        plain=q.get_worker("plain")
        self.assertEqual((plain["tools"],plain["model_tier"],plain["max_concurrency"]),
                         ([],"unknown",10))

    def test_result_acceptance_guard(self):
        from coordinator import claim_msg, result_msg, apply_message
        from coordinator.protocol import ResultRejected
        q=TaskQueue(); a=q.add("A","p",acceptance="tests pass")
        apply_message(q,claim_msg(a.id,"w"))
        with self.assertRaises(ResultRejected):
            apply_message(q,result_msg(a.id,"w",True,result="done",claim_id=a.claim_id))
        self.assertTrue(issubclass(ResultRejected,ValueError))
        with self.assertRaises(ResultRejected):
            apply_message(q,result_msg(a.id,"w",True,result="done",acceptance_passed=False,claim_id=a.claim_id))
        self.assertEqual(a.status,TaskStatus.RUNNING)  # resubmittable
        self.assertIn("result_rejected",[e["type"] for e in q.events(task_id=a.id)])
        apply_message(q,result_msg(a.id,"w",True,result="done",acceptance_passed=True,claim_id=a.claim_id))
        self.assertEqual(a.status,TaskStatus.DONE)
        # failure results need no attestation; no-acceptance tasks unaffected
        b=q.add("B","p",acceptance="x"); apply_message(q,claim_msg(b.id,"w"))
        apply_message(q,result_msg(b.id,"w",False,error="boom",claim_id=b.claim_id))
        self.assertEqual(b.status,TaskStatus.PENDING)

    def test_result_size_and_secret_guards(self):
        from coordinator import claim_msg, result_msg, apply_message
        from coordinator.protocol import ResultRejected
        q=TaskQueue(); q.register_worker("w",max_concurrency=32)
        a=q.add("A","p"); apply_message(q,claim_msg(a.id,"w"))
        with self.assertRaises(ResultRejected):  # >50 KB payload
            apply_message(q,result_msg(a.id,"w",True,result="x"*60000,
                                       idempotency_key="big-1",claim_id=a.claim_id))
        self.assertEqual(a.status,TaskStatus.RUNNING)
        # rejection does not consume the idempotency key
        apply_message(q,result_msg(a.id,"w",True,result="small",
                                   idempotency_key="big-1",claim_id=a.claim_id))
        self.assertEqual(a.status,TaskStatus.DONE)
        secrets=["-----BEGIN RSA PRIVATE KEY-----",
                 "Authorization: Bearer "+"x"*24,
                 "token ghp_"+"A"*16,
                 "key AKIA"+"1234567890ABCDEF",
                 "sk-"+"a"*24]
        for i,secret in enumerate(secrets):
            t=q.add(f"S{i}","p"); apply_message(q,claim_msg(t.id,"w"))
            with self.assertRaises(ResultRejected,msg=secret[:20]):
                apply_message(q,result_msg(t.id,"w",True,result=f"leaked {secret}",claim_id=t.claim_id))
            self.assertEqual(t.status,TaskStatus.RUNNING)
        # ordinary prose mentioning credentials is not rejected
        t=q.add("ok","p"); apply_message(q,claim_msg(t.id,"w"))
        apply_message(q,result_msg(t.id,"w",True,result=(
            "the password field is required; the bearer of this news paid "
            "the token fee; Bearer token auth is documented; sk-short ok"),claim_id=t.claim_id))
        self.assertEqual(t.status,TaskStatus.DONE)

    def test_heartbeat_progress_and_input_required_flow(self):
        from coordinator import claim_msg, heartbeat_msg, apply_message
        from coordinator.protocol import input_required_msg
        q=TaskQueue(); q.register_worker("w",max_concurrency=1)
        a=q.add("A","p",context="bg"); apply_message(q,claim_msg(a.id,"w"))
        apply_message(q,heartbeat_msg(a.id,"w",progress={"completion":40,
                                                          "next_action":"tests"},claim_id=a.claim_id))
        self.assertEqual(a.progress_ledger["completion"],40)
        self.assertEqual(a.progress_ledger["next_action"],"tests")
        self.assertFalse(a.progress_ledger["stalled"])
        self.assertGreaterEqual(a.updated_at,a.created_at)
        apply_message(q,input_required_msg(a.id,"w",{"question":"which region?"},claim_id=a.claim_id))
        self.assertEqual(a.status,TaskStatus.INPUT_REQUIRED)
        self.assertEqual(a.input_request,{"question":"which region?"})
        self.assertEqual(q.get_worker("w")["active_count"],0)  # slot freed
        self.assertEqual(q.counts()["input_required"],1)
        self.assertIn("等待输入",summarize(q))
        q.approve_task(a.id,"use Singapore")
        self.assertEqual(a.status,TaskStatus.PENDING); self.assertIsNone(a.input_request)
        self.assertIn("Owner response:\nuse Singapore",a.context)
        with self.assertRaises(ValueError): q.approve_task(a.id,"again")
        self.assertIsNone(q.approve_task("nope","x"))
        types=[e["type"] for e in q.events(task_id=a.id)]
        self.assertIn("input_required",types); self.assertIn("owner_approved",types)

    def test_cancel_cascades_to_dependents(self):
        from coordinator import claim_msg, apply_message
        q=TaskQueue(); a=q.add("A","p"); b=q.add("B","p",depends_on=[a.id])
        c=q.add("C","p",depends_on=[b.id]); d=q.add("D","p")
        q.cancel_task(a.id,reason="no longer needed")
        self.assertEqual(a.status,TaskStatus.CANCELED); self.assertEqual(a.error,"no longer needed")
        self.assertEqual(b.status,TaskStatus.FAILED); self.assertIn("canceled",b.error)
        self.assertEqual(c.status,TaskStatus.FAILED)  # recursive
        self.assertEqual(d.status,TaskStatus.PENDING)
        self.assertEqual(q.counts()["canceled"],1)
        with self.assertRaises(ValueError): q.cancel_task(a.id)  # terminal
        self.assertIsNone(q.cancel_task("nope"))
        # canceling a running task frees the worker slot
        q.register_worker("w",max_concurrency=1)
        apply_message(q,claim_msg(d.id,"w"))
        self.assertEqual(q.get_worker("w")["active_count"],1)
        q.cancel_task(d.id)
        self.assertEqual(q.get_worker("w")["active_count"],0)

    def test_web_task_fields_templates_and_422(self):
        q=TaskQueue(); srv,base=self._srv(q)
        code,env=self._post(base,"/api/tasks",{
            "title":"A","prompt":"p","role":"implementation",
            "expected_output":"patch","acceptance":"tests pass",
            "budget":{"seconds":600},"task_ledger":{"plan":["x"]}})
        self.assertEqual(code,201)
        task=env["task"]
        self.assertEqual((task["role"],task["acceptance"],task["budget"]),
                         ("implementation","tests pass",{"seconds":600}))
        code,listing=self._get(base,"/api/tasks")
        listed=listing["tasks"][0]
        for field in ("role","expected_output","acceptance","budget","task_ledger",
                      "progress_ledger","stall_count","input_request","updated_at"):
            self.assertIn(field,listed)
        self.assertEqual(listing["counts"]["canceled"],0)
        code,tpl=self._get(base,"/api/templates")
        self.assertEqual(code,200)
        self.assertIn("research",tpl["roles"]); self.assertIn("review",tpl["role_descriptions"])
        self.assertTrue(any(s["steps"]==["research","implementation","review","synthesis"]
                            for s in tpl["sops"]))
        code,env=self._post(base,"/api/claim",{"worker":"w"})
        tid=env["task"]["id"]
        code,err=self._post(base,"/api/message",{"type":"result","task_id":tid,
            "worker":"w","ok":True,"result":"done","claim_id":env["task"]["claim_id"]})  # no acceptance_passed
        self.assertEqual(code,422); self.assertIn("acceptance_passed",err["error"])
        self.assertEqual(q.get(tid).status,TaskStatus.RUNNING)
        code,_=self._post(base,"/api/message",{"type":"result","task_id":tid,
            "worker":"w","ok":True,"result":"done","acceptance_passed":True,"claim_id":env["task"]["claim_id"]})
        self.assertEqual(code,200); self.assertEqual(q.get(tid).status,TaskStatus.DONE)
        code,_=self._post(base,"/api/tasks",{"title":"bad","prompt":"p","budget":[1]})
        self.assertEqual(code,400)
        srv.shutdown(); srv.server_close()

    def test_web_approve_cancel_ledger(self):
        q=TaskQueue(); a=q.add("A","p",context="bg")
        b=q.add("B","p",depends_on=[a.id])
        srv,base=self._srv(q)
        code,env=self._post(base,"/api/claim",{"worker":"w"})
        self.assertEqual(env["task"]["id"],a.id)
        code,_=self._post(base,"/api/message",{"type":"input_required",
            "task_id":a.id,"worker":"w","input_request":{"question":"region?"},
            "claim_id":env["task"]["claim_id"]})
        self.assertEqual(code,200); self.assertEqual(a.status,TaskStatus.INPUT_REQUIRED)
        code,out=self._post(base,f"/api/tasks/{a.id}/approve",{"response":"Singapore"})
        self.assertEqual((code,out["status"]),(200,"pending"))
        self.assertIn("Owner response:\nSingapore",a.context)
        code,_=self._post(base,f"/api/tasks/{a.id}/approve",{"response":"again"})
        self.assertEqual(code,409)  # no longer awaiting input
        code,_=self._post(base,"/api/tasks/nope/approve",{"response":"x"})
        self.assertEqual(code,404)
        code,out=self._post(base,f"/api/tasks/{a.id}/ledger",{
            "task_ledger":{"known_facts":["f1"]},"progress_ledger":{"completion":50}})
        self.assertEqual(code,200)
        self.assertEqual(out["task_ledger"]["known_facts"],["f1"])
        self.assertEqual(out["progress_ledger"]["completion"],50)
        self.assertEqual(a.task_ledger["plan"],[])  # defaults preserved
        code,_=self._post(base,f"/api/tasks/{a.id}/ledger",{"task_ledger":[1]})
        self.assertEqual(code,400)
        code,out=self._post(base,f"/api/tasks/{a.id}/cancel",{"reason":"stop"})
        self.assertEqual((code,out["status"]),(200,"canceled"))
        self.assertEqual(b.status,TaskStatus.FAILED)  # cascade
        code,_=self._post(base,f"/api/tasks/{a.id}/cancel",{})
        self.assertEqual(code,409)  # already terminal
        code,_=self._post(base,"/api/tasks/nope/cancel",{})
        self.assertEqual(code,404)
        srv.shutdown(); srv.server_close()

    def test_web_stalls_maintenance(self):
        import time as _t
        from coordinator import claim_msg, apply_message
        q=TaskQueue(); q.register_worker("w",max_concurrency=2)
        a=q.add("A","p"); fresh=q.add("F","p")
        apply_message(q,claim_msg(a.id,"w")); apply_message(q,claim_msg(fresh.id,"w"))
        a.updated_at=_t.time()-2000; a.heartbeat_at=_t.time()-2000
        srv,base=self._srv(q)
        code,out=self._post(base,"/api/maintenance/stalls",{})
        self.assertEqual((code,out["detected"]),(200,[a.id]))
        self.assertEqual(a.stall_count,1); self.assertTrue(a.progress_ledger["stalled"])
        self.assertIn("stall_detected",[e["type"] for e in q.events(task_id=a.id)])
        code,out=self._post(base,"/api/maintenance/stalls",{})  # not re-counted
        self.assertEqual(out["detected"],[]); self.assertEqual(a.stall_count,1)
        srv.shutdown(); srv.server_close()

    def test_web_claim_max_concurrency(self):
        q=TaskQueue()
        for i in range(7): q.add(f"T{i}","p")
        srv,base=self._srv(q)
        code,w=self._post(base,"/api/workers",{"worker":"w","capabilities":["code"],
            "tools":["git"],"model_tier":"high","cost_level":"free","max_concurrency":1})
        self.assertEqual(code,201)
        self.assertEqual((w["tools"],w["model_tier"],w["active_count"]),(["git"],"high",0))
        for bad in (0,33):
            code,_=self._post(base,"/api/workers",{"worker":"x","max_concurrency":bad})
            self.assertEqual(code,400)
        code,env=self._post(base,"/api/claim",{"worker":"w"})
        self.assertEqual(code,200); first=env["task"]["id"]; first_claim=env["task"]["claim_id"]
        for _ in range(4):  # card 1 raised to floor 5
            code,env=self._post(base,"/api/claim",{"worker":"w"})
            self.assertEqual(code,200)
        code,env=self._post(base,"/api/claim",{"worker":"w"})
        self.assertEqual(code,204); self.assertIsNone(env)  # at floor 5
        code,workers=self._get(base,"/api/workers")
        card=[x for x in workers["workers"] if x["name"]=="w"][0]
        self.assertEqual(card["active_count"],5); self.assertEqual(card["max_concurrency"],5)
        self._post(base,"/api/message",{"type":"result","task_id":first,
                                        "worker":"w","ok":True,"result":"ok","claim_id":first_claim})
        code,env=self._post(base,"/api/claim",{"worker":"w"})
        self.assertEqual(code,200); self.assertNotEqual(env["task"]["id"],first)
        srv.shutdown(); srv.server_close()

    def test_store_persists_new_fields_and_card(self):
        import os, tempfile
        from coordinator import SQLiteStore, claim_msg, apply_message
        from coordinator.protocol import input_required_msg
        path=tempfile.mktemp(suffix=".db")
        store=SQLiteStore(path); q=TaskQueue()
        q.register_worker("w",["code"],tools=["git"],model_tier="high",
                          cost_level="free",max_concurrency=3)
        a=q.add("A","p",role="review",expected_output="verdict",
                acceptance="ok",budget={"tokens":5},
                task_ledger={"plan":["p1"]},progress_ledger={"completion":30},
                stall_count=2)
        apply_message(q,claim_msg(a.id,"w"))
        apply_message(q,input_required_msg(a.id,"w",{"question":"q?"},claim_id=a.claim_id))
        store.save(q); store.close()
        q2=SQLiteStore(path).load(); t=q2.get(a.id)
        self.assertEqual(t.status,TaskStatus.INPUT_REQUIRED)
        self.assertEqual((t.role,t.expected_output,t.acceptance,t.budget),
                         ("review","verdict","ok",{"tokens":5}))
        self.assertEqual(t.task_ledger["plan"],["p1"])
        self.assertEqual(t.progress_ledger["completion"],30)
        self.assertEqual(t.stall_count,2); self.assertEqual(t.input_request,{"question":"q?"})
        self.assertGreater(t.updated_at,0)
        card=q2.get_worker("w")
        self.assertEqual((card["tools"],card["model_tier"],card["max_concurrency"],
                          card["active_count"]),(["git"],"high",5,0))  # 3 raised to floor
        os.unlink(path)

    def test_store_migrates_old_db(self):
        import os, sqlite3, tempfile, time as _t
        from coordinator import SQLiteStore
        path=tempfile.mktemp(suffix=".db")
        db=sqlite3.connect(path)  # pre-merge schema: no role/ledger columns
        db.execute("""CREATE TABLE tasks(id TEXT PRIMARY KEY, title TEXT, prompt TEXT,
            status TEXT, result TEXT, error TEXT, retries INTEGER, created_at REAL,
            finished_at REAL, depends_on TEXT, context TEXT, claimed_by TEXT,
            heartbeat_at REAL, priority INTEGER DEFAULT 0,
            idempotency_key TEXT DEFAULT '', artifacts TEXT DEFAULT '[]',
            required_capabilities TEXT DEFAULT '[]')""")
        db.execute("INSERT INTO tasks VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   ("old1","Old","p","pending","","",0,_t.time(),0,"[]","","",0,0,"","[]","[]"))
        db.commit(); db.close()
        store=SQLiteStore(path)  # opening migrates the schema
        cols=[r[1] for r in store._db.execute("PRAGMA table_info(tasks)")]
        for col in ("role","acceptance","budget","task_ledger","progress_ledger",
                    "stall_count","input_request","updated_at"):
            self.assertIn(col,cols)
        q=store.load(); t=q.get("old1")
        self.assertEqual((t.role,t.budget,t.stall_count,t.input_request),
                         ("general",{},0,None))
        self.assertEqual(t.task_ledger["plan"],[])
        self.assertEqual(t.updated_at,t.created_at)
        t.role="research"; store.save(q); store.close()
        self.assertEqual(SQLiteStore(path).load().get("old1").role,"research")
        os.unlink(path)

    def test_worker_client_card_and_acceptance(self):
        import sys; sys.path.insert(0,".")
        from worker_client import run_once, register_worker
        q=TaskQueue(); q.add("A","p",acceptance="command exits 0")
        srv,base=self._srv(q)
        code,_=register_worker(base,"","muse-2",["code"],tools=["git","web"],
                               model_tier="high",cost_level="free",max_concurrency=2)
        self.assertEqual(code,201)
        card=q.get_worker("muse-2")
        self.assertEqual((card["tools"],card["model_tier"],card["max_concurrency"]),
                         (["git","web"],"high",5))  # 2 raised to floor
        # exit 0 alone does not attest acceptance; the operator flag does
        self.assertTrue(run_once(base,"","muse-2","echo done-ok",
                                 attest_acceptance=True))
        t=q.all()[0]
        self.assertEqual(t.status,TaskStatus.DONE); self.assertEqual(t.result,"done-ok")
        srv.shutdown(); srv.server_close()

class TestCodeRabbitPR1(unittest.TestCase):
    """Regressions for PR #1 review: credential-scan escaping, claim
    capability/concurrency fallbacks, heartbeat stall clearing, atomic
    dedup/approve/claim, depends_on + max_concurrency validation,
    snapshot-consistent persistence, canceled terminal handling,
    worker_client rejection reporting."""
    def _srv(self, q, token="", notifier=None):
        import threading
        from http.server import ThreadingHTTPServer
        from coordinator.web import make_handler
        srv=ThreadingHTTPServer(("127.0.0.1",0),
                                make_handler(q,token=token,notifier=notifier,allow_no_auth=True))
        threading.Thread(target=srv.serve_forever,daemon=True).start()
        return srv, f"http://127.0.0.1:{srv.server_address[1]}"
    def _post(self, base, path, obj):
        import json, urllib.request, urllib.error
        req=urllib.request.Request(base+path,data=json.dumps(obj).encode(),
                                   headers={"Content-Type":"application/json"})
        try:
            with urllib.request.urlopen(req) as r:
                body=r.read(); return r.status,json.loads(body) if body else None
        except urllib.error.HTTPError as e:
            body=e.read(); return e.code,json.loads(body) if body else None

    def test_secret_scan_raw_strings_not_json_escaped(self):
        from coordinator import claim_msg, result_msg, apply_message
        from coordinator.protocol import ResultRejected
        q=TaskQueue(); q.register_worker("w",max_concurrency=32)
        payloads=[
            {"result":"Bearer\n"+"A"*20},          # newline separator
            {"result":"Bearer\t"+"A"*20},          # tab separator
            {"result":"ok","error":"Bearer\n"+"B"*20},
            {"result":{"nested":["Bearer\n"+"C"*20]}},
            {"result":"ok","artifacts":[{"name":"Bearer\n"+"D"*20,"url":"x"}]},
            {"result":"ok","artifacts":[{"name":"r","url":"sk-"+"e"*24}]},
        ]
        for i,payload in enumerate(payloads):
            t=q.add(f"S{i}","p"); apply_message(q,claim_msg(t.id,"w"))
            with self.assertRaises(ResultRejected,msg=str(payload)[:40]):
                apply_message(q,result_msg(t.id,"w",True,**payload,claim_id=t.claim_id))
            self.assertEqual(t.status,TaskStatus.RUNNING)
        # size guard still applies to the serialized payload
        t=q.add("big","p"); apply_message(q,claim_msg(t.id,"w"))
        with self.assertRaises(ResultRejected):
            apply_message(q,result_msg(t.id,"w",True,result="x"*60000,claim_id=t.claim_id))

    def test_claim_without_capabilities_uses_registered_card(self):
        from coordinator import claim_msg, apply_message
        q=TaskQueue(); q.register_worker("coder",["coding"])
        a=q.add("A","p",required_capabilities=["review"])
        apply_message(q,claim_msg(a.id,"coder"))  # no capabilities field
        self.assertEqual(a.status,TaskStatus.PENDING)  # coding != review
        self.assertIn("task_claim_rejected",
                      [e["type"] for e in q.events(task_id=a.id)])
        q.register_worker("reviewer",["review"])
        apply_message(q,claim_msg(a.id,"reviewer"))
        self.assertEqual((a.status,a.claimed_by),(TaskStatus.RUNNING,"reviewer"))
        # explicit empty capabilities override the registered card
        b=q.add("B","p",required_capabilities=["review"])
        apply_message(q,{"type":"claim","task_id":b.id,"worker":"reviewer",
                         "capabilities":[]})
        self.assertEqual(b.status,TaskStatus.PENDING)
        # unregistered worker has no capabilities
        apply_message(q,claim_msg(b.id,"stranger"))
        self.assertEqual(b.status,TaskStatus.PENDING)

    def test_plain_heartbeat_clears_stalled_keeps_count(self):
        import time as _t
        from coordinator import claim_msg, heartbeat_msg, apply_message
        q=TaskQueue(); a=q.add("A","p"); apply_message(q,claim_msg(a.id,"w"))
        a.updated_at=_t.time()-2000
        self.assertEqual(q.detect_stalls(1),[a.id])
        self.assertTrue(a.progress_ledger["stalled"]); self.assertEqual(a.stall_count,1)
        apply_message(q,heartbeat_msg(a.id,"w",claim_id=a.claim_id))  # no progress payload
        self.assertFalse(a.progress_ledger["stalled"])
        self.assertEqual(a.stall_count,1)  # cumulative count kept
        a.updated_at=_t.time()-2000
        self.assertEqual(q.detect_stalls(1),[a.id])  # detected again
        self.assertEqual(a.stall_count,2)
        # stale heartbeat from another worker changes nothing
        apply_message(q,heartbeat_msg(a.id,"other",claim_id=a.claim_id))
        self.assertTrue(a.progress_ledger["stalled"])

    def test_concurrent_duplicate_result_applies_once(self):
        from coordinator import claim_msg, result_msg, apply_message
        q=TaskQueue(); a=q.add("A","p"); apply_message(q,claim_msg(a.id,"w"))
        msg=result_msg(a.id,"w",False,error="boom",idempotency_key="dup-1",claim_id=a.claim_id)
        barrier=threading.Barrier(8)
        def send():
            barrier.wait(); apply_message(q,dict(msg))
        threads=[threading.Thread(target=send) for _ in range(8)]
        for t in threads: t.start()
        for t in threads: t.join()
        self.assertEqual(a.retries,1)  # not 8, not prematurely failed
        self.assertEqual(a.status,TaskStatus.PENDING)
        types=[e["type"] for e in q.events(task_id=a.id)]
        self.assertEqual(types.count("task_retry"),1)
        self.assertEqual(types.count("message_deduplicated"),7)

    def test_web_duplicate_result_notifies_once_with_true_dedup_flag(self):
        q=TaskQueue(); a=q.add("A","p")
        notified=[]
        class N:
            def task_finished(self,t): notified.append(t.id)
        srv,base=self._srv(q,notifier=N())
        code,env=self._post(base,"/api/claim",{"worker":"w"})
        self.assertEqual(code,200)
        barrier=threading.Barrier(6); results=[]
        def send():
            barrier.wait()
            results.append(self._post(base,"/api/message",
                {"type":"result","task_id":a.id,"worker":"w","ok":True,
                 "result":"ok","idempotency_key":"dup-web",
                 "claim_id":env["task"]["claim_id"]}))
        threads=[threading.Thread(target=send) for _ in range(6)]
        for t in threads: t.start()
        for t in threads: t.join()
        self.assertEqual([r[0] for r in results],[200]*6)
        self.assertEqual(sum(1 for _,b in results if not b["deduplicated"]),1)
        self.assertEqual(notified,[a.id])  # exactly one notification
        srv.shutdown(); srv.server_close()

    def test_depends_on_validated_before_task_or_key_stored(self):
        q=TaskQueue()
        for bad in (1,"some-id",[1],[None],[""],{"a":1}):
            with self.assertRaises(ValueError,msg=repr(bad)):
                q.add("A","p",depends_on=bad,idempotency_key="k-bad")
            self.assertEqual(len(q.all()),0)
            self.assertIsNone(q.get_by_idempotency_key("k-bad"))
        # corrected retry with the same key creates the task
        a=q.add("A","p",depends_on=[],idempotency_key="k-bad")
        b=q.add("B","p",depends_on=[a.id,a.id],idempotency_key="k-b")
        self.assertEqual(b.depends_on,[a.id])  # deduped
        self.assertEqual(q.add("B2","p",depends_on=[a.id],
                               idempotency_key="k-b").id,b.id)  # idempotent
        srv,base=self._srv(q)
        code,_=self._post(base,"/api/tasks",{"title":"C","prompt":"p",
            "depends_on":1,"idempotency_key":"k-web"})
        self.assertEqual(code,400)
        code,env=self._post(base,"/api/tasks",{"title":"C","prompt":"p",
            "depends_on":[],"idempotency_key":"k-web"})
        self.assertEqual(code,201); self.assertFalse(env["deduplicated"])
        srv.shutdown(); srv.server_close()

    def test_concurrency_floor_and_owner_override(self):
        # owner rule: stored/requested/identity 1-4 raise to 5;
        # owner board edit wins over identity ceiling, read back
        q=TaskQueue()
        w=q.register_worker("muse-2",max_concurrency=1)
        self.assertEqual(w["max_concurrency"],5)
        w=q.register_worker("muse-2",max_concurrency=8,
                            owner_set_concurrency=True)
        self.assertEqual(w["max_concurrency"],8)
        self.assertEqual(q.get_worker("muse-2")["max_concurrency"],8)
        for i in range(9): q.add(f"T{i}","p")
        for _ in range(8):
            self.assertIsNotNone(q.claim_next("muse-2",max_concurrency=1))
        self.assertIsNone(q.claim_next("muse-2",max_concurrency=32))
    def test_max_concurrency_strict_int(self):
        q=TaskQueue(); q.register_worker("w",max_concurrency=2)
        self.assertEqual(q.get_worker("w")["max_concurrency"],5)  # floor
        for bad in (1.5,True,False,"2",0,33,-1,2.0):
            with self.assertRaises(ValueError,msg=repr(bad)):
                q.register_worker("w",max_concurrency=bad)
            self.assertEqual(q.get_worker("w")["max_concurrency"],5)  # unchanged
        for good,want in ((1,5),(4,5),(32,32)):
            self.assertEqual(q.register_worker("w",max_concurrency=good)
                             ["max_concurrency"],want)
        srv,base=self._srv(q)
        for bad in (1.5,True,"2"):
            code,_=self._post(base,"/api/workers",
                              {"worker":"x","max_concurrency":bad})
            self.assertEqual(code,400,msg=repr(bad))
        srv.shutdown(); srv.server_close()

    def test_concurrent_approve_exactly_one_wins(self):
        from coordinator import claim_msg, apply_message
        from coordinator.protocol import input_required_msg
        q=TaskQueue(); a=q.add("A","p",context="bg")
        apply_message(q,claim_msg(a.id,"w"))
        apply_message(q,input_required_msg(a.id,"w",{"question":"?"},claim_id=a.claim_id))
        barrier=threading.Barrier(6); outcomes=[]
        def approve():
            barrier.wait()
            try:
                q.approve_task(a.id,"answer"); outcomes.append("ok")
            except ValueError:
                outcomes.append("conflict")
        threads=[threading.Thread(target=approve) for _ in range(6)]
        for t in threads: t.start()
        for t in threads: t.join()
        self.assertEqual(outcomes.count("ok"),1)
        self.assertEqual(outcomes.count("conflict"),5)
        self.assertEqual(a.context.count("Owner response:"),1)
        types=[e["type"] for e in q.events(task_id=a.id)]
        self.assertEqual(types.count("owner_approved"),1)
        self.assertEqual(a.status,TaskStatus.PENDING)

    def test_store_save_uses_one_snapshot(self):
        import os, tempfile
        from coordinator import SQLiteStore, claim_msg, result_msg, apply_message
        path=tempfile.mktemp(suffix=".db")
        store=SQLiteStore(path); q=TaskQueue()
        a=q.add("A","p"); apply_message(q,claim_msg(a.id,"w"))
        orig_snapshot=q.snapshot
        def snapshot_then_apply_result(persisted=None):
            snap=orig_snapshot(persisted)
            # Result lands after the snapshot, mid-save: it must be
            # wholly absent from this save (old task state AND no key),
            # never key-without-transition.
            apply_message(q,result_msg(a.id,"w",True,result="late",
                                       idempotency_key="res-snap",claim_id=a.claim_id))
            return snap
        q.snapshot=snapshot_then_apply_result
        store.save(q); store.close()
        self.assertEqual(a.status,TaskStatus.DONE)  # applied in memory
        q2=SQLiteStore(path).load()
        self.assertFalse(q2.was_processed("res-snap"))
        t=q2.get(a.id)
        self.assertEqual(t.status,TaskStatus.PENDING)  # running->pending resume
        # the retry is not mistaken for a duplicate: it can still land
        apply_message(q2,claim_msg(a.id,"w"))
        apply_message(q2,result_msg(a.id,"w",True,result="late",
                                    idempotency_key="res-snap",claim_id=t.claim_id))
        self.assertEqual(t.status,TaskStatus.DONE)
        os.unlink(path)

    def test_concurrent_claim_never_exceeds_max_concurrency(self):
        q=TaskQueue()
        for i in range(8): q.add(f"T{i}","p")
        srv,base=self._srv(q)
        self._post(base,"/api/workers",{"worker":"w","max_concurrency":1})
        barrier=threading.Barrier(8); codes=[]
        def claim():
            barrier.wait()
            codes.append(self._post(base,"/api/claim",{"worker":"w"})[0])
        threads=[threading.Thread(target=claim) for _ in range(8)]
        for t in threads: t.start()
        for t in threads: t.join()
        self.assertEqual(codes.count(200),5)  # floor 5, never 1
        self.assertEqual(codes.count(204),3)
        self.assertEqual(q.get_worker("w")["active_count"],5)
        srv.shutdown(); srv.server_close()

    def test_direct_claim_message_respects_max_concurrency(self):
        from coordinator import claim_msg, result_msg, apply_message
        q=TaskQueue(); q.register_worker("w",max_concurrency=1)
        a=q.add("A","p"); b=q.add("B","p")
        for i in range(4):
            apply_message(q,claim_msg(q.add(f"X{i}","p").id,"w"))
        apply_message(q,claim_msg(a.id,"w"))  # 5th = floor
        apply_message(q,claim_msg(b.id,"w"))  # /api/message path, full
        self.assertEqual(b.status,TaskStatus.PENDING)
        rejected=[e for e in q.events(task_id=b.id)
                  if e["type"]=="task_claim_rejected"]
        self.assertEqual(rejected[0]["detail"]["reason"],"max_concurrency")
        apply_message(q,result_msg(a.id,"w",True,result="ok",claim_id=a.claim_id))
        apply_message(q,claim_msg(b.id,"w"))  # slot freed
        self.assertEqual(b.status,TaskStatus.RUNNING)
        # re-claiming own running task is a harmless no-op
        apply_message(q,claim_msg(b.id,"w"))
        self.assertEqual((b.status,b.claimed_by),(TaskStatus.RUNNING,"w"))

    def test_canceled_terminal_survives_late_result_and_input(self):
        from coordinator import claim_msg, result_msg, apply_message
        from coordinator.protocol import input_required_msg, InvalidTransition
        q=TaskQueue(); a=q.add("A","p"); dep=q.add("B","p",depends_on=[a.id])
        apply_message(q,claim_msg(a.id,"w")); q.cancel_task(a.id)
        self.assertEqual(dep.status,TaskStatus.FAILED)
        with self.assertRaises(InvalidTransition):
            apply_message(q,result_msg(a.id,"w",True,result="late",claim_id=a.claim_id))
        with self.assertRaises(InvalidTransition):
            apply_message(q,input_required_msg(a.id,"w",{"question":"?"},claim_id=a.claim_id))
        self.assertEqual(a.status,TaskStatus.CANCELED)
        self.assertEqual(dep.status,TaskStatus.FAILED)
        srv,base=self._srv(q)
        code,err=self._post(base,"/api/message",
            {"type":"result","task_id":a.id,"worker":"w","ok":True,
             "result":"late"})
        self.assertEqual(code,409); self.assertIn("claim_id",err["error"])
        srv.shutdown(); srv.server_close()

    def test_result_and_input_require_current_claim(self):
        from coordinator import claim_msg, result_msg, apply_message
        from coordinator.protocol import input_required_msg, InvalidTransition
        q=TaskQueue(); a=q.add("A","p")
        with self.assertRaises(InvalidTransition):  # never claimed
            apply_message(q,result_msg(a.id,"w",True,result="x",claim_id=a.claim_id))
        apply_message(q,claim_msg(a.id,"w"))
        with self.assertRaises(InvalidTransition):  # wrong worker
            apply_message(q,result_msg(a.id,"other",True,result="x",claim_id=a.claim_id))
        with self.assertRaises(InvalidTransition):
            apply_message(q,input_required_msg(a.id,"other",{"question":"?"},claim_id=a.claim_id))
        self.assertEqual((a.status,a.claimed_by),(TaskStatus.RUNNING,"w"))
        apply_message(q,result_msg(a.id,"w",True,result="ok",
                                   idempotency_key="res-own",claim_id=a.claim_id))
        self.assertEqual(a.status,TaskStatus.DONE)
        # already-accepted key stays an idempotent no-op on the terminal task
        apply_message(q,result_msg(a.id,"w",False,error="boom",
                                   idempotency_key="res-own",claim_id=a.claim_id))
        self.assertEqual((a.status,a.retries),(TaskStatus.DONE,0))
        with self.assertRaises(InvalidTransition):  # new key, terminal task
            apply_message(q,result_msg(a.id,"w",True,result="again",claim_id=a.claim_id))

    def test_orchestrator_demo_canceled_dag_exits_1_with_summary(self):
        import os, subprocess, sys
        q=TaskQueue(); srv,base=self._srv(q)
        env={**os.environ,"MUSE_HUB_URL":base,"COORDINATOR_TOKEN":""}
        proc=subprocess.Popen([sys.executable,"orchestrator_demo.py",
                               "--wait","--timeout","60"],
                              stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                              text=True,env=env)
        try:
            deadline=time.time()+20
            while len(q.all())<3 and time.time()<deadline:
                time.sleep(0.05)
            self.assertEqual(len(q.all()),3)
            roots=[t for t in q.all() if not t.depends_on]
            for t in roots: q.cancel_task(t.id,reason="owner stop")
            out,err=proc.communicate(timeout=30)
        finally:
            if proc.poll() is None: proc.kill()
            srv.shutdown(); srv.server_close()
        self.assertEqual(proc.returncode,1,err)  # not 2 (timeout)
        self.assertIn("任务汇总",out)  # final summary printed
        self.assertIn("canceled=2",out)

    def test_worker_client_rejected_result_not_reported_as_success(self):
        import sys; sys.path.insert(0,".")
        from worker_client import run_once, ResultSubmissionError
        q=TaskQueue(); q.add("A","p")
        srv,base=self._srv(q)
        marker="SECRET-MARKER-"
        cmd=f"python3 -c \"print('{marker}'*4000)\""  # >50 KB output
        with self.assertRaises(ResultSubmissionError) as cm:
            run_once(base,"","muse-2",cmd)
        self.assertIn("422",str(cm.exception))
        self.assertIn("50 KB",str(cm.exception))  # hub reason reported
        self.assertNotIn(marker,str(cm.exception))  # raw output not echoed
        t=q.all()[0]
        self.assertNotEqual(t.status,TaskStatus.DONE)
        # sanitized failure was posted: retry counted, no raw output stored
        self.assertEqual((t.status,t.retries),(TaskStatus.PENDING,1))
        self.assertNotIn(marker,t.error); self.assertIn("422",t.error)
        srv.shutdown(); srv.server_close()

    def test_worker_client_once_exit_nonzero_on_rejection(self):
        import subprocess, sys
        q=TaskQueue(); q.add("A","p")
        srv,base=self._srv(q)
        marker="SECRET-MARKER-"
        out=subprocess.run([sys.executable,"worker_client.py","--hub",base,
            "--worker","muse-2","--once","--command",
            f"python3 -c \"print('{marker}'*4000)\""],
            capture_output=True,text=True,timeout=60)
        srv.shutdown(); srv.server_close()
        self.assertNotEqual(out.returncode,0)
        self.assertIn("422",out.stderr)
        self.assertNotIn(marker,out.stdout+out.stderr)

class TestCodeRabbitPR1Round2(unittest.TestCase):
    """Regressions for PR #1 second review (head b689f2e): dispatcher
    guardrails/cancel race/input_required deadlock, direct-claim
    dependency gate, legacy depends_on repair, notification snapshot +
    replay, claim_id stale attempts, owner token, body cap, and
    worker_client 413 + acceptance attestation."""
    def _srv(self, q, token="", notifier=None, owner_token=""):
        from http.server import ThreadingHTTPServer
        from coordinator.web import make_handler
        srv=ThreadingHTTPServer(("127.0.0.1",0),
            make_handler(q,token=token,notifier=notifier,
                         owner_token=owner_token,allow_no_auth=True))
        threading.Thread(target=srv.serve_forever,daemon=True).start()
        return srv, f"http://127.0.0.1:{srv.server_address[1]}"
    def _post(self, base, path, obj, token=""):
        import json, urllib.request, urllib.error
        headers={"Content-Type":"application/json"}
        if token: headers["Authorization"]=f"Bearer {token}"
        req=urllib.request.Request(base+path,data=json.dumps(obj).encode(),
                                   headers=headers)
        try:
            with urllib.request.urlopen(req) as r:
                body=r.read(); return r.status,json.loads(body) if body else None
        except urllib.error.HTTPError as e:
            body=e.read(); return e.code,json.loads(body) if body else None

    def test_dispatcher_result_guardrails_before_store(self):
        secret="Bearer "+"A"*24
        q=TaskQueue(); a=q.add("A","p")
        Dispatcher(q,lambda t:{"result":"ok","artifacts":[
            {"name":"r","url":"https://example.com/"+secret}]}).run_all()
        self.assertEqual(a.status,TaskStatus.FAILED)  # bounded retries
        self.assertEqual(a.artifacts,[])  # credential artifact never stored
        self.assertNotIn(secret,a.result+a.error)
        # clean artifacts still save; acceptance needs explicit attestation
        q=TaskQueue(); b=q.add("B","p",acceptance="tests pass")
        Dispatcher(q,lambda t:"plain stdout").run_all()
        self.assertEqual(b.status,TaskStatus.FAILED)
        self.assertIn("acceptance_passed",b.error)
        q=TaskQueue(); c=q.add("C","p",acceptance="tests pass")
        Dispatcher(q,lambda t:{"result":"ok","acceptance_passed":True,
            "artifacts":[{"name":"r","url":"https://example.com/r"}]}).run_all()
        self.assertEqual(c.status,TaskStatus.DONE)
        self.assertEqual(c.artifacts[0]["url"],"https://example.com/r")
        # credential-shaped exception text is redacted before storing
        q=TaskQueue(); d=q.add("D","p")
        def boom(t): raise RuntimeError("failed with "+secret)
        Dispatcher(q,boom).run_all()
        self.assertEqual(d.status,TaskStatus.FAILED)
        self.assertNotIn(secret,d.error); self.assertIn("redacted",d.error)

    def test_dispatcher_late_outcome_cannot_overwrite_cancel(self):
        for mode in ("success","exception"):
            q=TaskQueue(); a=q.add("A","p"); dep=q.add("B","p",depends_on=[a.id])
            notified=[]; canceled_at=[]
            class N:
                def task_finished(self,t): notified.append(t.id)
            def worker(t):
                q.cancel_task(t.id,reason="owner stop")
                canceled_at.append(a.finished_at)
                if mode=="exception": raise RuntimeError("late boom")
                return "late success"
            Dispatcher(q,worker,notifier=N()).run_all()
            self.assertEqual(a.status,TaskStatus.CANCELED,mode)
            self.assertEqual(dep.status,TaskStatus.FAILED,mode)
            self.assertEqual(a.finished_at,canceled_at[0],mode)
            self.assertEqual(a.retries,0,mode)  # no requeue from late failure
            self.assertEqual(notified,[],mode)

    def test_dispatcher_waits_for_input_required_dependency(self):
        from coordinator import claim_msg, apply_message
        from coordinator.protocol import input_required_msg
        q=TaskQueue(); a=q.add("A","p"); b=q.add("B","p",depends_on=[a.id])
        apply_message(q,claim_msg(a.id,"w"))
        apply_message(q,input_required_msg(a.id,"w",{"question":"?"},claim_id=a.claim_id))
        counts=Dispatcher(q,lambda t:"ok-"+t.title).run_all(timeout=5)
        self.assertEqual(counts["input_required"],1)
        self.assertEqual(b.status,TaskStatus.PENDING)  # not failed
        q.approve_task(a.id,"yes")
        counts=Dispatcher(q,lambda t:"ok-"+t.title).run_all(timeout=5)
        self.assertEqual(counts["done"],2)
        # genuine deadlocks still fail explicitly: cycle and missing parent
        q=TaskQueue(); x=q.add("X","p"); y=q.add("Y","p",depends_on=[x.id])
        x.depends_on=[y.id]
        self.assertEqual(Dispatcher(q,lambda t:"ok").run_all(timeout=5)["failed"],2)
        self.assertIn("cycle",x.error)
        q=TaskQueue(); m=q.add("M","p",depends_on=["missing-id"])
        self.assertEqual(Dispatcher(q,lambda t:"ok").run_all(timeout=5)["failed"],1)

    def test_direct_claim_waits_for_dependencies(self):
        from coordinator import claim_msg, result_msg, apply_message
        q=TaskQueue(); q.register_worker("w",max_concurrency=4)
        a=q.add("A","p"); b=q.add("B","p",depends_on=[a.id])
        apply_message(q,claim_msg(b.id,"w"))  # direct claim, parent pending
        self.assertEqual(b.status,TaskStatus.PENDING)
        rejected=[e for e in q.events(task_id=b.id)
                  if e["type"]=="task_claim_rejected"]
        self.assertEqual(rejected[0]["detail"]["reason"],"dependencies_unmet")
        apply_message(q,claim_msg(a.id,""))  # anonymous claim holds nothing
        self.assertEqual(a.status,TaskStatus.PENDING)
        apply_message(q,claim_msg(a.id,"w"))
        apply_message(q,result_msg(a.id,"w",True,result="ok",claim_id=a.claim_id))
        apply_message(q,claim_msg(b.id,"w"))  # parent done: claimable
        self.assertEqual((b.status,b.claimed_by),(TaskStatus.RUNNING,"w"))

    def test_store_legacy_depends_on_keeps_valid_parent(self):
        import json, os, sqlite3, tempfile
        from coordinator import SQLiteStore
        path=tempfile.mktemp(suffix=".db")
        store=SQLiteStore(path); q=TaskQueue()
        parent=q.add("P","p"); child=q.add("C","p",depends_on=[parent.id])
        store.save(q); store.close()
        db=sqlite3.connect(path)
        db.execute("UPDATE tasks SET depends_on=? WHERE id=?",
                   (json.dumps([parent.id,1,None]),child.id))
        db.commit(); db.close()
        q2=SQLiteStore(path).load()
        self.assertEqual(q2.get(child.id).depends_on,[parent.id])
        self.assertEqual([t.title for t in q2.ready()],["P"])  # still gated
        repairs=[e for e in q2.events(task_id=child.id)
                  if e["type"]=="depends_on_repaired"]
        self.assertEqual(repairs[0]["detail"],
                         {"kept":[parent.id],"dropped":2})
        os.unlink(path)
        # dedup is order-preserving and linear-time (seen set)
        from coordinator import normalize_depends_on
        ids=[f"id-{i}" for i in range(5000)]
        self.assertEqual(normalize_depends_on(ids+ids[:100]),ids)

    def test_notification_snapshot_and_replay_after_crash(self):
        from coordinator import claim_msg, result_msg, apply_message
        from coordinator.protocol import apply_message_outcome
        q=TaskQueue(); a=q.add("A","p")
        apply_message(q,claim_msg(a.id,"w"))
        out=apply_message_outcome(q,result_msg(a.id,"w",False,error="boom",
                                               idempotency_key="r1",claim_id=a.claim_id))
        self.assertEqual(out["snapshot"].status,TaskStatus.PENDING)
        apply_message(q,claim_msg(a.id,"w"))
        apply_message(q,result_msg(a.id,"w",True,result="ok",
                                   idempotency_key="r2",claim_id=a.claim_id))
        # the retry handler's snapshot still says pending: no double notify
        self.assertEqual(out["snapshot"].status,TaskStatus.PENDING)
        self.assertEqual(a.status,TaskStatus.DONE)
        # crash-before-notify: done + notified flag clear; a deduplicated
        # replay through the web layer delivers exactly one notification
        notified=[]
        class N:
            def task_finished(self,t): notified.append((t.id,t.status.value))
        srv,base=self._srv(q,notifier=N())
        replay={"type":"result","task_id":a.id,"worker":"w","ok":True,
                "result":"ok","idempotency_key":"r2"}
        code,body=self._post(base,"/api/message",replay)
        self.assertEqual((code,body["deduplicated"],body["status"]),
                         (200,True,"done"))
        self.assertEqual(notified,[(a.id,"done")])
        self._post(base,"/api/message",replay)
        self.assertEqual(len(notified),1)  # second replay: no resend
        srv.shutdown(); srv.server_close()

    def test_stale_claim_id_cannot_move_reclaimed_task(self):
        from coordinator import claim_msg, heartbeat_msg, result_msg, apply_message
        from coordinator.protocol import InvalidTransition
        q=TaskQueue(); a=q.add("A","p")
        apply_message(q,claim_msg(a.id,"w")); first=a.claim_id
        self.assertTrue(first)
        a.heartbeat_at=time.time()-1000
        self.assertEqual(q.reap_stale(1),[a.id])
        apply_message(q,claim_msg(a.id,"w"))  # same worker name re-claims
        self.assertNotEqual(a.claim_id,first)
        with self.assertRaises(InvalidTransition):
            apply_message(q,result_msg(a.id,"w",True,result="stale",
                                       claim_id=first))
        apply_message(q,heartbeat_msg(a.id,"w",claim_id=first))
        self.assertEqual(a.status,TaskStatus.RUNNING)  # stale ping: no-op
        apply_message(q,result_msg(a.id,"w",True,result="fresh",
                                   claim_id=a.claim_id))
        self.assertEqual((a.status,a.result),(TaskStatus.DONE,"fresh"))

    def test_owner_token_guards_owner_routes_and_body_cap(self):
        q=TaskQueue(); a=q.add("A","p")
        srv,base=self._srv(q,token="shared-token-0123456789abcdef0123",owner_token="owner-token-0123456789abcdef01234")
        code,_=self._post(base,"/api/claim",{"worker":"w"},token="shared-token-0123456789abcdef0123")
        self.assertEqual(code,200)  # collaborator route: shared token ok
        code,_=self._post(base,f"/api/tasks/{a.id}/cancel",{},token="shared-token-0123456789abcdef0123")
        self.assertEqual(code,403)
        code,_=self._post(base,f"/api/tasks/{a.id}/ledger",
                          {"task_ledger":{"plan":["x"]}},token="shared-token-0123456789abcdef0123")
        self.assertEqual(code,403)
        self.assertEqual(a.status,TaskStatus.RUNNING)  # untouched
        code,_=self._post(base,f"/api/tasks/{a.id}/cancel",{},token="owner-token-0123456789abcdef01234")
        self.assertEqual(code,200)
        code,_=self._post(base,"/api/tasks",
                          {"title":"x"*(1024*1024),"prompt":"p"},token="owner-token-0123456789abcdef01234")
        self.assertEqual(code,413)
        srv.shutdown(); srv.server_close()

    def test_worker_client_oversized_posts_sanitized_failure(self):
        import sys; sys.path.insert(0,".")
        from worker_client import run_once, ResultSubmissionError
        q=TaskQueue(); q.add("A","p")
        srv,base=self._srv(q)
        marker="BIG-OUTPUT-"
        cmd=f"python3 -c \"print('{marker}'*200000)\""  # ~2.2 MB stdout
        # stdout beyond the 256KB cap is drained/discarded and raised
        # as failure in the client (never returned truncated as
        # success), so run_once posts a sanitized failure -- cap
        # reason only, marker never leaks -- and the hub accepts it.
        self.assertTrue(run_once(base,"","muse-2",cmd))
        t=q.all()[0]
        self.assertEqual((t.status,t.retries),(TaskStatus.PENDING,1))
        self.assertIn("exceeded the output cap",t.error)
        self.assertNotIn(marker,t.error); self.assertNotIn(marker,t.result)
        srv.shutdown(); srv.server_close()

    def test_worker_client_compensation_rejection_is_reported(self):
        import worker_client
        calls=[]
        def fake_call(hub,token,path,obj,**kw):
            calls.append((path,obj.get("type")))
            if path=="/api/claim":
                return 200,{"task":{"id":"t1","claim_id":"c1"}}
            if obj.get("ok"): return 413,{"error":"request body exceeds 1 MiB"}
            return 409,{"error":"task is not running under this worker"}
        orig=worker_client.call; worker_client.call=fake_call
        try:
            with self.assertRaises(worker_client.ResultSubmissionError) as cm:
                worker_client.run_once("http://hub","","w","echo hi")
        finally:
            worker_client.call=orig
        self.assertIn("413",str(cm.exception))
        self.assertIn("sanitized failure submission also rejected (HTTP 409)",
                      str(cm.exception))

    def test_worker_client_acceptance_needs_declaration_or_flag(self):
        import sys; sys.path.insert(0,".")
        from worker_client import run_once, ResultSubmissionError
        q=TaskQueue(); a=q.add("A","p",acceptance="tests pass")
        srv,base=self._srv(q)
        with self.assertRaises(ResultSubmissionError):  # plain stdout, exit 0
            run_once(base,"","muse-2","echo done-ok")
        self.assertEqual((a.status,a.retries),(TaskStatus.PENDING,1))
        # command JSON declaring acceptance_passed completes the task
        cmd=("python3 -c \"import json;print(json.dumps("
             "{'result':'verified','acceptance_passed':True}))\"")
        self.assertTrue(run_once(base,"","muse-2",cmd))
        self.assertEqual((a.status,a.result),(TaskStatus.DONE,"verified"))
        srv.shutdown(); srv.server_close()


class TestNoAuthDeniedByDefault(unittest.TestCase):
    def test_no_token_denied_by_default(self):
        import urllib.request, urllib.error, json
        from http.server import ThreadingHTTPServer
        from coordinator.web import make_handler
        q=TaskQueue()
        srv=ThreadingHTTPServer(("127.0.0.1",0),make_handler(q))
        import threading; threading.Thread(target=srv.serve_forever,daemon=True).start()
        base=f"http://127.0.0.1:{srv.server_address[1]}"
        try:
            with self.assertRaises(urllib.error.HTTPError) as cm:
                urllib.request.urlopen(base+"/api/tasks",timeout=5)
            self.assertEqual(cm.exception.code,401)
            self.assertEqual(urllib.request.urlopen(base+"/health",timeout=5).status,200)
        finally:
            srv.shutdown(); srv.server_close()


class TestSecurityAudit(unittest.TestCase):
    def _srv(self, q, **kw):
        import threading
        from http.server import ThreadingHTTPServer
        from coordinator.web import make_handler
        srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(q, **kw))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        return srv, f"http://127.0.0.1:{srv.server_address[1]}"
    def _req(self, base, path, obj=None, token=""):
        import json, urllib.request, urllib.error
        req = urllib.request.Request(base + path,
            data=json.dumps(obj).encode() if obj is not None else None,
            headers={"Content-Type": "application/json",
                     **({"Authorization": f"Bearer {token}"} if token else {})},
            method="POST" if obj is not None else "GET")
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read() or b"{}"), r.headers
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}"), e.headers
    def test_owner_token_least_privilege_and_claim_nonce(self):
        q = TaskQueue(); a = q.add("A", "p")
        srv, base = self._srv(q, token="shared-token-0123456789abcdef0123",
                              owner_token="owner-token-0123456789abcdef01234")
        try:
            shared = "shared-token-0123456789abcdef0123"
            owner = "owner-token-0123456789abcdef01234"
            # collaborator cannot inject tasks, read, or run maintenance
            self.assertEqual(self._req(base, "/api/tasks", {"title": "x"}, shared)[0], 403)
            self.assertEqual(self._req(base, "/api/tasks", None, shared)[0], 403)
            self.assertEqual(self._req(base, "/api/state", None, shared)[0], 403)
            self.assertEqual(self._req(base, "/", None, shared)[0], 403)
            self.assertEqual(self._req(base, "/api/maintenance/stalls", {}, shared)[0], 403)
            self.assertEqual(self._req(base, "/api/templates", None, shared)[0], 200)
            code, me, _ = self._req(base, "/api/whoami", None, shared)
            self.assertEqual(code, 200)
            self.assertEqual(me["role"], "shared")
            self.assertIsNone(me["token_expires"])  # legacy/shared: no expiry (v0.7.62)
            # owner can create/read; list never exposes claim/idempotency
            code, env, _ = self._req(base, "/api/tasks",
                {"title": "B", "prompt": "p", "idempotency_key": "k-secret"}, owner)
            self.assertEqual(code, 201); self.assertEqual(env["task"]["claim_id"], "")
            code, listing, headers = self._req(base, "/api/tasks", None, owner)
            self.assertEqual(code, 200)
            for t in listing["tasks"]:
                self.assertNotIn("claim_id", t)
                self.assertNotIn("idempotency_key", t)
            self.assertEqual(headers.get("Cache-Control"), "no-store")
            self.assertEqual(headers.get("X-Content-Type-Options"), "nosniff")
            # collaborator claims; forged result without nonce is rejected
            code, env, _ = self._req(base, "/api/claim", {"worker": "w"}, shared)
            self.assertEqual(code, 200)
            tid, cid = env["task"]["id"], env["task"]["claim_id"]
            self.assertTrue(cid)
            code, _, _ = self._req(base, "/api/message",
                {"type": "result", "task_id": tid, "worker": "w",
                 "ok": True, "result": "forged"}, shared)
            self.assertEqual(code, 409)
            code, _, _ = self._req(base, "/api/message",
                {"type": "result", "task_id": tid, "worker": "w",
                 "ok": True, "result": "real", "claim_id": cid}, shared)
            self.assertEqual(code, 200)
        finally:
            srv.shutdown(); srv.server_close()
    def test_plaintext_hub_and_db_permissions(self):
        import os, stat, tempfile
        from worker_client import check_hub_url
        with self.assertRaises(ValueError):
            check_hub_url("http://hub.example.com")
        self.assertTrue(check_hub_url("http://127.0.0.1:9529"))
        self.assertTrue(check_hub_url("https://hub.example.com"))
        from coordinator import SQLiteStore
        fd, path = tempfile.mkstemp(suffix=".db"); os.close(fd)
        os.chmod(path, 0o644)
        store = SQLiteStore(path); store.close()
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        os.unlink(path)


class TestV070Identity(unittest.TestCase):
    """v0.7: independent worker identities, forced claim in protocol,
    scoped idempotency, CSRF/content-type, type validation."""
    OWNER = "owner-token-0123456789abcdef01234"
    SHARED = "shared-token-0123456789abcdef0123"
    W2 = "worker2-token-0123456789abcdef012"
    W3 = "worker3-token-0123456789abcdef012"
    def _srv(self, q, **kw):
        import threading
        from http.server import ThreadingHTTPServer
        from coordinator.web import make_handler
        srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(q, **kw))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        return srv, f"http://127.0.0.1:{srv.server_address[1]}"
    def _req(self, base, path, obj=None, token="", headers=None, raw=None):
        import json, urllib.request, urllib.error
        data = raw if raw is not None else (
            json.dumps(obj).encode() if obj is not None else None)
        req = urllib.request.Request(base + path, data=data,
            headers={"Content-Type": "application/json",
                     **({"Authorization": f"Bearer {token}"} if token else {}),
                     **(headers or {})},
            method="POST" if data is not None else "GET")
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                body = r.read()
                return r.status, json.loads(body) if body else None
        except urllib.error.HTTPError as e:
            body = e.read()
            return e.code, json.loads(body) if body else None
    def _identities(self):
        return {"muse-2": {"token": self.W2, "capabilities": ["research"],
                           "max_concurrency": 1},
                "muse-3": self.W3}
    def test_worker_identity_binding_and_caps_ceiling(self):
        q = TaskQueue()
        a = q.add("A", "p", required_capabilities=["research"])
        b = q.add("B", "p", required_capabilities=["coding"])
        srv, base = self._srv(q, token=self.SHARED, owner_token=self.OWNER,
                              worker_tokens=self._identities())
        try:
            # legacy shared token is dead once identities are configured
            self.assertEqual(self._req(base, "/api/claim",
                {"worker": "muse-2"}, self.SHARED)[0], 401)
            # cannot act as another worker, cannot read/create
            self.assertEqual(self._req(base, "/api/claim",
                {"worker": "muse-3"}, self.W2)[0], 403)
            self.assertEqual(self._req(base, "/api/workers",
                {"worker": "muse-3", "capabilities": []}, self.W2)[0], 403)
            self.assertEqual(self._req(base, "/api/tasks", None, self.W2)[0], 403)
            self.assertEqual(self._req(base, "/api/tasks",
                {"title": "x"}, self.W2)[0], 403)
            # self-declared coding cap is clamped to assigned [research]:
            # claims A (research), never B (coding)
            code, env = self._req(base, "/api/claim",
                {"capabilities": ["research", "coding"],
                 "max_concurrency": 32}, self.W2)
            self.assertEqual((code, env["task"]["id"]), (200, a.id))
            self.assertEqual(q.get_worker("muse-2")["capabilities"], ["research"])
            # card default is 5; identity ceiling 1 is enforced
            # per claim (folded into the request), not stored
            self.assertEqual(q.get_worker("muse-2")["max_concurrency"], 10)
            # forged result: muse-2 token naming muse-3 -> identity gate;
            # muse-3 token with stolen claim_id -> claim check
            code, _ = self._req(base, "/api/message",
                {"type": "result", "task_id": a.id, "worker": "muse-3",
                 "ok": True, "result": "forged",
                 "claim_id": env["task"]["claim_id"]}, self.W2)
            self.assertEqual(code, 403)
            code, _ = self._req(base, "/api/message",
                {"type": "result", "task_id": a.id, "worker": "muse-3",
                 "ok": True, "result": "forged",
                 "claim_id": env["task"]["claim_id"]}, self.W3)
            self.assertEqual(code, 409)
            self.assertEqual(a.status, TaskStatus.RUNNING)
            # owner of the claim reports fine (worker omitted -> bound name)
            code, _ = self._req(base, "/api/message",
                {"type": "result", "task_id": a.id, "ok": True,
                 "result": "real", "claim_id": env["task"]["claim_id"]}, self.W2)
            self.assertEqual(code, 200)
            self.assertEqual(a.status, TaskStatus.DONE)
            # muse-3 (no assigned ceiling) can claim the coding task
            code, env = self._req(base, "/api/claim",
                {"capabilities": ["coding"]}, self.W3)
            self.assertEqual((code, env["task"]["id"]), (200, b.id))
        finally:
            srv.shutdown(); srv.server_close()
    def test_identity_config_fail_closed(self):
        from coordinator.identity import parse_worker_tokens
        from coordinator.web import make_handler
        with self.assertRaises(ValueError):  # duplicate token = one identity
            parse_worker_tokens({"a": self.W2, "b": self.W2})
        with self.assertRaises(ValueError):  # weak
            parse_worker_tokens({"a": "short"})
        with self.assertRaises(ValueError):  # proto-polluting name
            parse_worker_tokens({"__proto__": self.W2})
        with self.assertRaises(ValueError):  # worker token == owner token
            make_handler(TaskQueue(), owner_token=self.W2,
                         worker_tokens={"muse-2": self.W2})
        with self.assertRaises(ValueError):  # weak shared token
            make_handler(TaskQueue(), token="short")
    def test_forced_claim_and_scoped_result_idempotency(self):
        from coordinator import claim_msg, result_msg, apply_message
        from coordinator.protocol import InvalidTransition
        q = TaskQueue(); q.register_worker("w", max_concurrency=4)
        a = q.add("A", "p"); b = q.add("B", "p")
        apply_message(q, claim_msg(a.id, "w"))
        apply_message(q, claim_msg(b.id, "w"))
        with self.assertRaises(InvalidTransition):  # no claim_id: rejected
            apply_message(q, result_msg(a.id, "w", True, result="x"))
        apply_message(q, result_msg(a.id, "w", True, result="ok",
                      idempotency_key="same", claim_id=a.claim_id))
        # same raw key on another task is NOT swallowed
        apply_message(q, result_msg(b.id, "w", True, result="ok2",
                      idempotency_key="same", claim_id=b.claim_id))
        self.assertEqual((a.status, b.status),
                         (TaskStatus.DONE, TaskStatus.DONE))
        # scoped create idempotency: another creator, same key, own task
        q2 = TaskQueue()
        t1 = q2.add("A", "p", idempotency_key="k", created_by="owner")
        t2 = q2.add("A", "p", idempotency_key="k", created_by="other")
        self.assertNotEqual(t1.id, t2.id)
        self.assertEqual(q2.add("A", "p", idempotency_key="k",
                                created_by="owner").id, t1.id)
    def test_csrf_content_type_and_type_validation(self):
        q = TaskQueue()
        srv, base = self._srv(q, owner_token=self.OWNER)
        try:
            # text/plain simple request (CSRF shape) refused
            code, _ = self._req(base, "/api/tasks", raw=b'{"title":"x"}',
                token=self.OWNER, headers={"Content-Type": "text/plain"})
            self.assertEqual(code, 415)
            # cross-origin browser POST refused
            code, _ = self._req(base, "/api/tasks", {"title": "x"},
                token=self.OWNER,
                headers={"Origin": "https://evil.example.com"})
            self.assertEqual(code, 403)
            # numeric title / infinite priority / secret context refused
            self.assertEqual(self._req(base, "/api/tasks",
                {"title": 123}, self.OWNER)[0], 400)
            self.assertEqual(self._req(base, "/api/tasks",
                {"title": "x", "priority": "high"}, self.OWNER)[0], 400)
            code, env = self._req(base, "/api/tasks",
                {"title": "x", "prompt": "p", "priority": 10 ** 9}, self.OWNER)
            self.assertEqual(code, 201)
            self.assertEqual(env["task"]["priority"], 1000)  # clamped
            self.assertEqual(self._req(base, "/api/tasks",
                {"title": "x", "context": "api_key=abcdefgh12345678"},
                self.OWNER)[0], 422)
            # negative maintenance timeout refused
            self.assertEqual(self._req(base, "/api/maintenance/stalls",
                {"timeout_sec": -5}, self.OWNER)[0], 400)
        finally:
            srv.shutdown(); srv.server_close()
    def test_child_env_has_no_hub_credentials(self):
        import os
        from coordinator.procutil import run_capped
        os.environ["COORDINATOR_TOKEN"] = "should-not-leak"
        try:
            rc, out, _ = run_capped(
                "python3 -c \"import os;print(os.environ.get("
                "'COORDINATOR_TOKEN','absent'))\"", "")
        finally:
            del os.environ["COORDINATOR_TOKEN"]
        self.assertEqual((rc, out.strip()), (0, "absent"))

class TestCodeRabbitPR4(unittest.TestCase):
    """PR #4 (Python hub): deep-nesting credential scan refusal, empty
    identity map vs unconfigured, direct-claim identity concurrency,
    legacy created_by migration, artifact dedup-before-cap + legacy
    recovery, create-scan coverage of every envelope field.
    Round 2: dispatcher merge-before-store, touch_worker quota,
    required-capability preservation, created_by empty round-trip,
    ordered processed-key window, stored-input hub-token scan.
    Round 3: invalid worker name on direct claim vs quota, atomic
    created_by migration, pre-upgrade bare result-key notification
    recovery scoped to task+executor.
    Round 4: legacy result-key migration only on same-record
    task+executor+key evidence (unattributed terminal state recovers
    its notification independently), shared-mode legacy create
    migration by the currently authorized operator, legacy artifact
    URL preservation, server unset-vs-{} worker tokens, non-text
    legacy question 400.
    Round 5: pending-notification marker separate from
    created_by_legacy, question 400 keeps the claim lease / null
    stores "", stored over-long create key matched before the
    new-key limit, recoverable terminal archive at the task quota,
    101 legacy artifacts preserved complete, ordinary-claim
    capabilities/caps unified under the identity gate.
    Round 6: failed notification never marked delivered (unconfigured
    settles), unarchive quota order by dependency round, cascade
    failures archivable, create depending on archived refused,
    store heartbeat does not rewrite the archive / no giant NOT IN,
    web archive persist-failure rollback + same-snapshot counts.
    Round 7: terminal-cycle archive is a limit-atomic unit (a cycle
    that does not fit is skipped whole, never truncated), archived
    cycles restore atomically when the complete cycle is in one
    batch (archived dependencies outside the batch still block),
    owner maintenance retry-notifications resends undelivered
    terminal notifications without client replay or state change.
    Round 8 (Python): JWT scan linear + result size checked before
    the credential scan, huge quota integers are 400 not a dropped
    connection, direct-claim replay refreshes the quota report, a
    fresh percent is not discarded by the old reset passing, quota
    yielding only defers to currently-eligible identity workers
    with running counts computed once, archive blocking propagates
    once and limit-skipped units are not permanently blocked,
    notification retry skips already-delivered channels per task,
    and a save-failed completion is re-saved by the next retry
    with recovery reported only after the commit.
    Round 9 (Python): legacy Notifier task_finished/notify entries
    still called (explicit detailed keeps per-channel retry),
    install.sh checks the ExecStart interpreter is Python 3.12+
    before overwriting, credential patterns keep trailing-hyphen
    detection with a bounded scan, quota resets_at upper bound
    pinned for Worker parity, archive over-limit roots judged
    from a precomputed closure bitset instead of quadratic
    re-walks, and partial channel acks tracked as
    persistence_pending until a save commits.
    Round 15 (Python #1/#5/#6): non-string idempotency keys
    refused on create/result (queue, protocol, web) instead of
    str()-coerced into a stored identity; store saves are
    change-scoped (heartbeat processes only changed rows, never
    scans/hashes the archive bodies, moves stay atomic);
    legacy lone-surrogate capability labels keep their exact
    identity through recovery/persistence and block claiming
    pending owner migration instead of merging into U+FFFD."""
    OWNER = "owner-token-0123456789abcdef01234"
    SHARED = "shared-token-0123456789abcdef0123"
    W2 = "worker2-token-0123456789abcdef012"
    SECRET = "api_key=abcdefgh12345678"
    def _srv(self, q, **kw):
        import threading
        from http.server import ThreadingHTTPServer
        from coordinator.web import make_handler
        srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(q, **kw))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        return srv, f"http://127.0.0.1:{srv.server_address[1]}"
    def _req(self, base, path, obj=None, token=""):
        import json, urllib.request, urllib.error
        data = json.dumps(obj).encode() if obj is not None else None
        req = urllib.request.Request(base + path, data=data,
            headers={"Content-Type": "application/json",
                     **({"Authorization": f"Bearer {token}"} if token else {})},
            method="POST" if data is not None else "GET")
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                body = r.read()
                return r.status, json.loads(body) if body else None
        except urllib.error.HTTPError as e:
            body = e.read()
            return e.code, json.loads(body) if body else None
    @staticmethod
    def _nest(depth, leaf):
        v = leaf
        for _ in range(depth):
            v = [v]
        return v

    def test_deep_nesting_refused_not_skipped(self):
        from coordinator import claim_msg, result_msg, apply_message
        from coordinator.protocol import input_required_msg
        from coordinator.protocol import contains_secret, ResultRejected
        # shallow secret still detected; clean payload still clean
        self.assertTrue(contains_secret(self._nest(5, self.SECRET)))
        self.assertFalse(contains_secret({"a": ["hello"]}))
        # past the scan depth: explicit refusal, secret or not -- the
        # deep strings are never silently skipped
        with self.assertRaises(ValueError):
            contains_secret(self._nest(40, self.SECRET))
        with self.assertRaises(ValueError):
            contains_secret(self._nest(40, "hello"))
        q = TaskQueue(); q.register_worker("w", max_concurrency=4)
        a = q.add("A", "p"); apply_message(q, claim_msg(a.id, "w"))
        with self.assertRaises(ResultRejected):
            apply_message(q, result_msg(
                a.id, "w", True, result=self._nest(40, self.SECRET),
                idempotency_key="deep-1", claim_id=a.claim_id))
        self.assertEqual(a.status, TaskStatus.RUNNING)  # left for resubmit
        with self.assertRaises(ResultRejected):
            apply_message(q, input_required_msg(
                a.id, "w", {"q": self._nest(40, self.SECRET)},
                claim_id=a.claim_id))
        self.assertEqual(a.status, TaskStatus.RUNNING)
        # rejection did not consume the idempotency key
        apply_message(q, result_msg(a.id, "w", True, result="ok",
                      idempotency_key="deep-1", claim_id=a.claim_id))
        self.assertEqual(a.status, TaskStatus.DONE)
        # web create with an over-deep ledger: 422, nothing stored
        q2 = TaskQueue()
        srv, base = self._srv(q2, owner_token=self.OWNER)
        try:
            deep = leaf = {}
            for _ in range(40):
                leaf["x"] = {}; leaf = leaf["x"]
            leaf["x"] = self.SECRET
            code, _ = self._req(base, "/api/tasks",
                {"title": "x", "prompt": "p", "task_ledger": deep},
                self.OWNER)
            self.assertEqual(code, 422)
            self.assertEqual(q2.all(), [])
        finally:
            srv.shutdown(); srv.server_close()

    def test_empty_identity_map_disables_shared_token(self):
        # configured-but-empty ({}, "{}"): shared token stays dead,
        # owner still works -- revoking all workers must not
        # resurrect legacy shared access
        for wt in ({}, "{}"):
            with self.subTest(worker_tokens=wt):
                q = TaskQueue(); q.add("A", "p")
                srv, base = self._srv(q, token=self.SHARED,
                                      owner_token=self.OWNER,
                                      worker_tokens=wt)
                try:
                    self.assertEqual(self._req(
                        base, "/api/claim", {"worker": "w"},
                        self.SHARED)[0], 401)
                    self.assertEqual(self._req(
                        base, "/api/tasks", None, self.OWNER)[0], 200)
                finally:
                    srv.shutdown(); srv.server_close()
        # never configured (absent / ""): legacy shared mode alive
        for kw in ({}, {"worker_tokens": ""}):
            with self.subTest(kw=kw):
                q = TaskQueue(); q.add("A", "p")
                srv, base = self._srv(q, token=self.SHARED,
                                      owner_token=self.OWNER, **kw)
                try:
                    self.assertEqual(self._req(
                        base, "/api/claim", {"worker": "w"},
                        self.SHARED)[0], 200)
                finally:
                    srv.shutdown(); srv.server_close()

    def test_direct_claim_message_enforces_identity_concurrency(self):
        from coordinator import claim_msg, apply_message
        # identity ceiling 1 raised to floor 5 vs card 32: direct
        # claims obey min(card, identity), even asking for 32
        q = TaskQueue()
        q.register_worker("muse-2", ["research"], max_concurrency=32)
        for i in range(4):
            t = q.add(f"X{i}", "p", required_capabilities=["research"])
            t.status = TaskStatus.RUNNING; t.claimed_by = "muse-2"
        a = q.add("A", "p", required_capabilities=["research"])
        b = q.add("B", "p", required_capabilities=["research"])
        srv, base = self._srv(
            q, token=self.SHARED, owner_token=self.OWNER,
            worker_tokens={"muse-2": {"token": self.W2,
                                      "capabilities": ["research"],
                                      "max_concurrency": 1}})
        try:
            code, out = self._req(base, "/api/message",
                {"type": "claim", "task_id": a.id}, self.W2)
            self.assertEqual((code, out["status"]), (200, "running"))
            self.assertTrue(out["claim_id"])
            code, out = self._req(base, "/api/message",
                {"type": "claim", "task_id": b.id,
                 "max_concurrency": 32}, self.W2)
            self.assertEqual((code, out["status"]), (200, "pending"))
            self.assertNotIn("claim_id", out)
            self.assertEqual(b.status, TaskStatus.PENDING)
        finally:
            srv.shutdown(); srv.server_close()
        # protocol level: caller 1 raised to floor 5; card 1 raised
        # to 5 and caller 32 cannot raise it past 5
        for card, caller in ((32, 1), (1, 32)):
            with self.subTest(card=card, caller=caller):
                q = TaskQueue()
                q.register_worker("w", max_concurrency=card)
                for i in range(4):
                    t = q.add(f"X{i}", "p")
                    t.status = TaskStatus.RUNNING; t.claimed_by = "w"
                x = q.add("X", "p"); y = q.add("Y", "p")
                apply_message(q, claim_msg(x.id, "w",
                                           max_concurrency=caller))
                apply_message(q, claim_msg(y.id, "w",
                                           max_concurrency=caller))
                self.assertEqual(x.status, TaskStatus.RUNNING)
                self.assertEqual(y.status, TaskStatus.PENDING)
        q = TaskQueue(); q.register_worker("w", max_concurrency=4)
        x = q.add("X", "p")
        with self.assertRaises(ValueError):  # strict int, like register
            apply_message(q, claim_msg(x.id, "w", max_concurrency="2"))

    def test_claim_next_request_ceiling_never_raises_card(self):
        import threading
        # queue level, concurrent: card 1 raised to floor 5 +
        # request 32 claims exactly five, card never rewritten
        q = TaskQueue(); q.register_worker("w", max_concurrency=1)
        for i in range(8):
            q.add(f"T{i}", "p")
        claimed = []
        def claim():
            t = q.claim_next("w", max_concurrency=32)
            if t is not None:
                claimed.append(t.id)
        threads = [threading.Thread(target=claim) for _ in range(8)]
        for th in threads: th.start()
        for th in threads: th.join()
        self.assertEqual(len(claimed), 5)
        self.assertEqual(q.get_worker("w")["max_concurrency"], 5)
        # request 1 raised to 5; card 7 binds after the request cap
        q = TaskQueue(); q.register_worker("w", max_concurrency=7)
        for i in range(8):
            q.add(f"T{i}", "p")
        for _ in range(5):
            self.assertIsNotNone(q.claim_next("w", max_concurrency=1))
        self.assertIsNone(q.claim_next("w", max_concurrency=1))
        self.assertIsNotNone(q.claim_next("w"))
        self.assertEqual(q.get_worker("w")["max_concurrency"], 7)
        for bad in (0, 33, 1.5, True, "2"):
            with self.assertRaises(ValueError):
                q.claim_next("w", max_concurrency=bad)
        # web /api/claim, concurrent: request 32 cannot raise card 1->5
        q = TaskQueue(); q.register_worker("w", max_concurrency=1)
        for i in range(8):
            q.add(f"T{i}", "p")
        srv, base = self._srv(q, token=self.SHARED,
                              owner_token=self.OWNER)
        try:
            codes = []
            def web_claim():
                codes.append(self._req(
                    base, "/api/claim",
                    {"worker": "w", "max_concurrency": 32},
                    self.SHARED)[0])
            threads = [threading.Thread(target=web_claim)
                       for _ in range(8)]
            for th in threads: th.start()
            for th in threads: th.join()
            self.assertEqual(sorted(codes), [200] * 5 + [204] * 3)
            self.assertEqual(q.get_worker("w")["max_concurrency"], 5)
            # invalid request ceiling: 400, card untouched
            self.assertEqual(self._req(
                base, "/api/claim",
                {"worker": "w", "max_concurrency": "32"},
                self.SHARED)[0], 400)
            self.assertEqual(q.get_worker("w")["max_concurrency"], 5)
        finally:
            srv.shutdown(); srv.server_close()
        # identity ceiling and card both bind /api/claim, floored at 5
        for card, identity_cap in ((32, 1), (1, 4)):
            with self.subTest(card=card, identity_cap=identity_cap):
                q = TaskQueue()
                q.register_worker("muse-2", max_concurrency=card)
                for i in range(6):
                    q.add(f"T{i}", "p")
                srv, base = self._srv(
                    q, token=self.SHARED, owner_token=self.OWNER,
                    worker_tokens={"muse-2": {
                        "token": self.W2,
                        "max_concurrency": identity_cap}})
                try:
                    for _ in range(5):
                        self.assertEqual(self._req(
                            base, "/api/claim", {"max_concurrency": 32},
                            self.W2)[0], 200)
                    self.assertEqual(self._req(
                        base, "/api/claim", {"max_concurrency": 32},
                        self.W2)[0], 204)
                    self.assertEqual(
                        q.get_worker("muse-2")["max_concurrency"],
                        max(5, card))
                finally:
                    srv.shutdown(); srv.server_close()

    def _legacy_db(self, artifacts="[]", caps="[]", idem=""):
        import os, sqlite3, tempfile, time as _t
        path = tempfile.mktemp(suffix=".db")
        db = sqlite3.connect(path)  # pre-identity schema: no created_by
        db.execute("""CREATE TABLE tasks(id TEXT PRIMARY KEY, title TEXT,
            prompt TEXT, status TEXT, result TEXT, error TEXT,
            retries INTEGER, created_at REAL, finished_at REAL,
            depends_on TEXT, context TEXT, claimed_by TEXT,
            heartbeat_at REAL, priority INTEGER DEFAULT 0,
            idempotency_key TEXT DEFAULT '', artifacts TEXT DEFAULT '[]',
            required_capabilities TEXT DEFAULT '[]')""")
        db.execute("INSERT INTO tasks VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   ("old1", "Old", "p", "pending", "", "", 0, _t.time(), 0,
                    "[]", "", "", 0, 0, idem, artifacts, caps))
        db.commit(); db.close()
        return path

    def test_legacy_task_idempotency_migrates_to_owner(self):
        import os
        from coordinator import SQLiteStore
        path = self._legacy_db(idem="legacy-k")
        try:
            q = SQLiteStore(path).load()
            old = q.get("old1")
            # the legacy marker is preserved, not stamped to a scope
            # at load: migration waits for an authorized replay
            self.assertEqual(old.created_by, "")
            self.assertTrue(old.created_by_legacy)
            # owner replaying the same key gets the original task
            # and migrates it to the owner scope
            self.assertEqual(q.add("Old", "p", idempotency_key="legacy-k",
                                   created_by="owner").id, "old1")
            self.assertEqual(old.created_by, "owner")
            self.assertFalse(old.created_by_legacy)
            # no unscoped fallback: another creator gets its own task
            self.assertNotEqual(q.add("Old", "p",
                                      idempotency_key="legacy-k",
                                      created_by="other").id, "old1")
            # web owner replay reports deduplicated with the old id
            srv, base = self._srv(q, owner_token=self.OWNER)
            try:
                code, env = self._req(base, "/api/tasks",
                    {"title": "Old", "prompt": "p",
                     "idempotency_key": "legacy-k"}, self.OWNER)
                self.assertEqual(code, 200)
                self.assertTrue(env["deduplicated"])
                self.assertEqual(env["task"]["id"], "old1")
            finally:
                srv.shutdown(); srv.server_close()
        finally:
            os.unlink(path)

    def test_merge_dedup_before_cap_and_legacy_recovery(self):
        import json, os
        from coordinator import SQLiteStore
        from coordinator.queue import merge_artifacts
        existing = [{"name": f"a{i}", "url": f"https://example.com/{i}"}
                    for i in range(60)]
        new = list(existing) + [{"name": f"b{i}",
                                 "url": f"https://example.com/b{i}"}
                                for i in range(40)]
        # 160 raw entries dedupe to exactly the 100 cap: allowed
        self.assertEqual(len(merge_artifacts(existing, new)), 100)
        with self.assertRaises(ValueError):  # 101 unique: still capped
            merge_artifacts(existing, new + [
                {"name": "x", "url": "https://example.com/x"}])
        # legacy rows predating the caps load, not crashed: all 101
        # artifacts are preserved COMPLETE, the first entry's
        # over-long name AND url in full (the cap and length limits
        # apply to new references only -- a clipped URL is a broken
        # link and a dropped 101st reference is lost data); the 65
        # required-capability labels (first over-long) and the
        # worker card's 65 capabilities are gate labels and are
        # preserved exactly; only descriptive tools truncate
        long_url = "https://example.com/" + "u" * 5000
        arts = [{"name": "n" * 600, "url": long_url}] + [
            {"name": f"a{i}", "url": f"https://example.com/{i}"}
            for i in range(1, 101)]
        caps = ["c" * 200] + [f"cap{i}" for i in range(1, 65)]
        path = self._legacy_db(artifacts=json.dumps(arts),
                               caps=json.dumps(caps))
        try:
            store = SQLiteStore(path)
            store._db.execute("INSERT INTO workers VALUES (?,?)", ("w1",
                json.dumps({"name": "w1", "capabilities": caps,
                            "tools": [f"t{i}" for i in range(65)],
                            "max_concurrency": 2})))
            store._db.commit()
            q = store.load(); store.close()
            t = q.get("old1")
            self.assertEqual(len(t.artifacts), 101)
            self.assertEqual(t.artifacts[0]["name"], "n" * 600)
            self.assertEqual(t.artifacts[0]["url"], long_url)
            self.assertEqual(t.artifacts[-1]["name"], "a100")
            self.assertEqual(t.required_capabilities, caps)
            card = q.get_worker("w1")
            self.assertEqual(card["capabilities"], caps)
            self.assertEqual(len(card["tools"]), 64)
            fields = {e["detail"]["field"] for e in q.events()
                      if e["type"] == "legacy_limits_repaired"}
            self.assertEqual(fields, {"worker_tools"})
            # merging a new clean reference keeps the legacy URL in
            # full; every incoming reference is length-validated
            # (Worker parity), even one duplicating the stored
            # legacy reference
            merged = merge_artifacts(t.artifacts[:1],
                                     [{"name": "new",
                                       "url": "https://example.com/new"}])
            self.assertEqual(len(merged), 2)
            self.assertEqual(merged[0]["url"], long_url)
            with self.assertRaises(ValueError):
                merge_artifacts(t.artifacts, [t.artifacts[0]])
            with self.assertRaises(ValueError):
                merge_artifacts([], [{"name": "new", "url": long_url}])
            # the cap binds growth, not the stored set: a result
            # adding no new reference to the 101 merges fine, a
            # genuinely new 102nd reference is refused
            self.assertEqual(
                len(merge_artifacts(t.artifacts, [t.artifacts[1]])),
                101)
            self.assertEqual(len(merge_artifacts(t.artifacts, [])), 101)
            with self.assertRaises(ValueError):
                merge_artifacts(t.artifacts, [
                    {"name": "new", "url": "https://example.com/new"}])
            # new requests keep the strict caps
            with self.assertRaises(ValueError):
                q.add("X", "p", artifacts=arts)
            with self.assertRaises(ValueError):
                q.add("X", "p", required_capabilities=caps)
        finally:
            os.unlink(path)

    def test_create_secret_scan_covers_all_envelope_fields(self):
        q = TaskQueue()
        srv, base = self._srv(q, owner_token=self.OWNER)
        try:
            for field, value in (
                    ("role", self.SECRET),
                    ("expected_output", f"send {self.SECRET}"),
                    ("acceptance", f"check {self.SECRET}"),
                    ("required_capabilities", [self.SECRET]),
                    ("caps", [self.SECRET]),
                    ("depends_on", [self.SECRET]),
                    ("acceptance", f"hub token is {self.OWNER}")):
                with self.subTest(field=field):
                    code, _ = self._req(base, "/api/tasks",
                        {"title": "x", "prompt": "p", field: value},
                        self.OWNER)
                    self.assertEqual(code, 422)
            self.assertEqual(q.all(), [])  # nothing was stored
            code, env = self._req(base, "/api/tasks",
                {"title": "x", "prompt": "p", "role": "research",
                 "expected_output": "report", "acceptance": "tests pass",
                 "required_capabilities": ["research"]}, self.OWNER)
            self.assertEqual(code, 201)
        finally:
            srv.shutdown(); srv.server_close()

    def test_dispatcher_merge_failure_stores_no_rejected_result(self):
        # Merged artifacts are computed before result/status are
        # written: a merge rejection (101st unique artifact) is a
        # bounded failure and the rejected result is never stored.
        q = TaskQueue(); t = q.add("A", "p")
        t.result = "previous"
        t.artifacts = [{"name": f"a{i}", "url": f"https://example.com/{i}"}
                       for i in range(100)]
        calls = []
        def worker(task):
            calls.append(task.id)
            return {"result": "rejected-result",
                    "artifacts": [{"name": "new",
                                   "url": "https://example.com/new"}]}
        counts = Dispatcher(q, worker).run_all()
        self.assertEqual(counts["failed"], 1)
        self.assertEqual(len(calls), 3)  # initial + MAX_RETRIES retries
        self.assertEqual(t.status, TaskStatus.FAILED)
        self.assertEqual(t.result, "previous")  # rejected result not stored
        self.assertEqual(len(t.artifacts), 100)
        self.assertNotIn("new", [a["name"] for a in t.artifacts])
        self.assertIn("capped at 100", t.error)

    def test_touch_worker_quota_and_missing_task(self):
        from coordinator import claim_msg, heartbeat_msg, apply_message
        from coordinator.queue import MAX_WORKERS
        q = TaskQueue()
        for i in range(MAX_WORKERS):
            q.register_worker(f"w{i}")
        self.assertEqual(len(q.workers()), MAX_WORKERS)
        # existing worker heartbeat still updates, even for a
        # nonexistent task; no card is created or lost
        q._workers["w0"]["last_seen"] = 0
        self.assertIsNone(apply_message(
            q, heartbeat_msg("missing-task", "w0")))
        self.assertGreater(q.get_worker("w0")["last_seen"], 0)
        self.assertEqual(len(q.workers()), MAX_WORKERS)
        # nonexistent task never mints a card for a new name
        self.assertIsNone(apply_message(
            q, heartbeat_msg("missing-task", "ghost")))
        self.assertIsNone(q.get_worker("ghost"))
        self.assertEqual(len(q.workers()), MAX_WORKERS)
        # at quota a new name on a real task gets no card and its
        # direct claim is refused (no quota bypass vs /api/claim)
        t = q.add("A", "p")
        apply_message(q, claim_msg(t.id, "ghost"))
        self.assertIsNone(q.get_worker("ghost"))
        self.assertEqual(len(q.workers()), MAX_WORKERS)
        self.assertEqual(t.status, TaskStatus.PENDING)
        rejected = [e for e in q.events(task_id=t.id)
                    if e["type"] == "task_claim_rejected"]
        self.assertEqual(rejected[-1]["detail"]["reason"],
                         "worker_quota")
        # but continuation from an already-claiming worker whose card
        # is absent is not blocked by the full registry
        t.status = TaskStatus.RUNNING; t.claimed_by = "ghost"
        t.claim_id = "claim-1"; t.heartbeat_at = 0
        apply_message(q, heartbeat_msg(t.id, "ghost",
                                       claim_id="claim-1"))
        self.assertGreater(t.heartbeat_at, 0)
        self.assertIsNone(q.get_worker("ghost"))
        # under quota: missing task still creates nothing, a real
        # task auto-creates the bare card as before
        q2 = TaskQueue(); t2 = q2.add("A", "p")
        self.assertIsNone(apply_message(
            q2, heartbeat_msg("missing-task", "new-1")))
        self.assertIsNone(q2.get_worker("new-1"))
        apply_message(q2, claim_msg(t2.id, "new-1"))
        self.assertIsNotNone(q2.get_worker("new-1"))
        # direct touch obeys the same quota / create=False contract
        self.assertFalse(q.touch_worker("another-ghost"))
        self.assertTrue(q.touch_worker("w1"))
        self.assertFalse(q2.touch_worker("new-2", create=False))
        self.assertIsNone(q2.get_worker("new-2"))

    def test_legacy_required_capabilities_preserved_and_gated(self):
        import json, os
        from coordinator import SQLiteStore
        caps = [f"cap{i}" for i in range(65)]
        # full legacy card: all 65 labels preserved, claim succeeds
        path = self._legacy_db(caps=json.dumps(caps))
        try:
            store = SQLiteStore(path)
            store._db.execute("INSERT INTO workers VALUES (?,?)", ("w1",
                json.dumps({"name": "w1", "capabilities": caps,
                            "max_concurrency": 1})))
            store._db.commit()
            q = store.load(); store.close()
            self.assertEqual(q.get("old1").required_capabilities, caps)
            claimed = q.claim_next("w1")
            self.assertIsNotNone(claimed)
            self.assertEqual(claimed.id, "old1")
            # new requests keep the 64-label cap on every path
            with self.assertRaises(ValueError):
                q.add("X", "p", required_capabilities=caps)
            with self.assertRaises(ValueError):
                q.register_worker("w2", caps)
            with self.assertRaises(ValueError):
                q.claim_task("old1", "w2", capabilities=caps)
        finally:
            os.unlink(path)
        # worker missing the 65th label cannot claim: the dropped
        # label is not silently waived by recovery
        path = self._legacy_db(caps=json.dumps(caps))
        try:
            q = SQLiteStore(path).load()
            q.register_worker("w-short", caps[:64], max_concurrency=1)
            self.assertIsNone(q.claim_next("w-short"))
            _t, holds, reason = q.claim_task("old1", "w-short")
            self.assertFalse(holds)
            self.assertEqual(reason, "capabilities")
            self.assertEqual(q.get("old1").status, TaskStatus.PENDING)
        finally:
            os.unlink(path)

    def test_created_by_missing_column_vs_explicit_empty(self):
        import os
        from coordinator import SQLiteStore
        path = self._legacy_db(idem="legacy-k")  # no created_by column
        try:
            store = SQLiteStore(path)
            q = store.load()
            # missing column -> legacy marker preserved (NULL), not
            # stamped to any scope at load/save time
            self.assertEqual(q.get("old1").created_by, "")
            self.assertTrue(q.get("old1").created_by_legacy)
            # a new task with an explicitly empty creator in the same
            # (now migrated) DB must stay empty and non-legacy across
            # save/load, while the legacy marker survives the save
            new = q.add("New", "p", idempotency_key="new-k",
                        created_by="")
            store.save(q); store.close()
            q2 = SQLiteStore(path).load()
            self.assertEqual(q2.get("old1").created_by, "")
            self.assertTrue(q2.get("old1").created_by_legacy)
            self.assertEqual(q2.get(new.id).created_by, "")
            self.assertFalse(q2.get(new.id).created_by_legacy)
            # explicit-empty scope dedups only against itself: an
            # operator replaying its key gets its own task (empty is
            # not the legacy marker and never migrates)
            self.assertEqual(q2.add("New", "p",
                                    idempotency_key="new-k",
                                    created_by="").id, new.id)
            self.assertNotEqual(q2.add("New", "p",
                                       idempotency_key="new-k",
                                       created_by="owner").id, new.id)
            self.assertEqual(q2.get(new.id).created_by, "")
            # the legacy marker migrates on the operator replay
            self.assertEqual(q2.add("Old", "p",
                                    idempotency_key="legacy-k",
                                    created_by="owner").id, "old1")
            self.assertEqual(q2.get("old1").created_by, "owner")
            self.assertFalse(q2.get("old1").created_by_legacy)
        finally:
            os.unlink(path)

    def test_processed_keys_ordered_window_survives_restart(self):
        import os, tempfile
        import coordinator.queue as queue_mod
        import coordinator.store as store_mod
        from coordinator import SQLiteStore
        path = tempfile.mktemp(suffix=".db")
        old_q = queue_mod.MAX_PROCESSED_KEYS
        old_s = store_mod.MAX_PROCESSED_KEYS
        queue_mod.MAX_PROCESSED_KEYS = 3
        store_mod.MAX_PROCESSED_KEYS = 3
        try:
            store = SQLiteStore(path); q = TaskQueue()
            for k in ("k1", "k2", "k3"):
                self.assertTrue(q.mark_processed(k))
            store.save(q)
            self.assertTrue(q.mark_processed("k4"))  # evicts k1
            store.save(q)  # same transaction deletes k1 from the DB
            # Order lives in the side table; processed_keys
            # itself stays one-column (old-hub INSERT compat).
            rows = store._db.execute(
                "SELECT key, seq FROM processed_key_meta ORDER BY seq"
            ).fetchall()
            self.assertEqual(rows, [("k2", 0), ("k3", 1), ("k4", 2)])
            self.assertEqual(
                [r[1] for r in store._db.execute(
                    "PRAGMA table_info(processed_keys)")], ["key"])
            store.close()
            q2 = SQLiteStore(path).load()
            self.assertEqual(list(q2._processed), ["k2", "k3", "k4"])
            self.assertFalse(q2.was_processed("k1"))  # not resurrected
            # restored order drives the next eviction: k2 goes first
            self.assertTrue(q2.mark_processed("k5"))
            store2 = SQLiteStore(path); store2.save(q2); store2.close()
            q3 = SQLiteStore(path).load()
            self.assertEqual(list(q3._processed), ["k3", "k4", "k5"])
            self.assertFalse(q3.was_processed("k1"))
            self.assertFalse(q3.was_processed("k2"))
            # the eviction cleanup is in the save transaction: a
            # failure mid-save rolls the delete back with everything
            import sqlite3
            q3._processed[object()] = True  # unbindable key
            store3 = SQLiteStore(path)
            with self.assertRaises(sqlite3.Error):
                store3.save(q3)
            store3.close()
            q4 = SQLiteStore(path).load()
            self.assertEqual(list(q4._processed), ["k3", "k4", "k5"])
        finally:
            queue_mod.MAX_PROCESSED_KEYS = old_q
            store_mod.MAX_PROCESSED_KEYS = old_s
            os.unlink(path)

    def test_processed_keys_legacy_table_order_migrates(self):
        import os, sqlite3, tempfile
        from coordinator import SQLiteStore
        path = tempfile.mktemp(suffix=".db")
        db = sqlite3.connect(path)  # legacy: no seq column
        db.execute("CREATE TABLE processed_keys(key TEXT PRIMARY KEY)")
        for k in ("b-key", "a-key", "c-key"):  # insertion order != sorted
            db.execute("INSERT INTO processed_keys VALUES (?)", (k,))
        db.commit(); db.close()
        try:
            store = SQLiteStore(path)
            q = store.load()
            self.assertEqual(list(q._processed),
                             ["b-key", "a-key", "c-key"])
            store.save(q); store.close()
            q2 = SQLiteStore(path).load()
            self.assertEqual(list(q2._processed),
                             ["b-key", "a-key", "c-key"])
        finally:
            os.unlink(path)

    def test_web_input_question_hub_token_scan(self):
        from coordinator import claim_msg, apply_message
        q = TaskQueue()
        q.register_worker("w", max_concurrency=32)
        srv, base = self._srv(q, token=self.SHARED,
                              owner_token=self.OWNER)
        def claimed_task(title):
            t = q.add(title, "p")
            apply_message(q, claim_msg(t.id, "w"))
            return t
        try:
            # legacy top-level question carrying a hub token: 422,
            # nothing stored, task still running under the worker
            t = claimed_task("legacy-token")
            code, _ = self._req(base, "/api/message",
                {"type": "input_required", "task_id": t.id,
                 "worker": "w", "claim_id": t.claim_id,
                 "question": f"token is {self.OWNER}"}, self.SHARED)
            self.assertEqual(code, 422)
            self.assertEqual(t.status, TaskStatus.RUNNING)
            self.assertIsNone(t.input_request)
            # clean legacy top-level question still passes and is
            # stored normalized
            t = claimed_task("legacy-clean")
            code, out = self._req(base, "/api/message",
                {"type": "input_required", "task_id": t.id,
                 "worker": "w", "claim_id": t.claim_id,
                 "question": "which region?"}, self.SHARED)
            self.assertEqual((code, out["status"]),
                             (200, "input_required"))
            self.assertEqual(t.input_request,
                             {"question": "which region?"})
            # bare-string input_request: clean passes, token refused
            t = claimed_task("string-clean")
            code, _ = self._req(base, "/api/message",
                {"type": "input_required", "task_id": t.id,
                 "worker": "w", "claim_id": t.claim_id,
                 "input_request": "which region?"}, self.SHARED)
            self.assertEqual(code, 200)
            self.assertEqual(t.input_request,
                             {"question": "which region?"})
            t = claimed_task("string-token")
            code, _ = self._req(base, "/api/message",
                {"type": "input_required", "task_id": t.id,
                 "worker": "w", "claim_id": t.claim_id,
                 "input_request": f"see {self.OWNER}"}, self.SHARED)
            self.assertEqual(code, 422)
            self.assertEqual(t.status, TaskStatus.RUNNING)
            self.assertIsNone(t.input_request)
            # dict input_request with a nested hub token: refused
            t = claimed_task("dict-token")
            code, _ = self._req(base, "/api/message",
                {"type": "input_required", "task_id": t.id,
                 "worker": "w", "claim_id": t.claim_id,
                 "input_request": {"question": "q?",
                                   "detail": {"x": self.OWNER}}},
                self.SHARED)
            self.assertEqual(code, 422)
            self.assertIsNone(t.input_request)
            # discarded raw values are not stored, hence not scanned:
            # a non-dict input_request falls back to the clean
            # top-level question; a dict input_request wins over a
            # top-level question that is never stored
            t = claimed_task("discarded-list")
            code, _ = self._req(base, "/api/message",
                {"type": "input_required", "task_id": t.id,
                 "worker": "w", "claim_id": t.claim_id,
                 "input_request": [self.OWNER],
                 "question": "which region?"}, self.SHARED)
            self.assertEqual(code, 200)
            self.assertEqual(t.input_request,
                             {"question": "which region?"})
            t = claimed_task("dict-wins")
            code, _ = self._req(base, "/api/message",
                {"type": "input_required", "task_id": t.id,
                 "worker": "w", "claim_id": t.claim_id,
                 "input_request": {"question": "which region?"},
                 "question": f"see {self.OWNER}"}, self.SHARED)
            self.assertEqual(code, 200)
            self.assertEqual(t.input_request,
                             {"question": "which region?"})
        finally:
            srv.shutdown(); srv.server_close()

    def test_direct_claim_invalid_worker_name_rejected_not_quota(self):
        from coordinator import claim_msg, heartbeat_msg, result_msg
        from coordinator import apply_message
        from coordinator.queue import MAX_WORKERS
        # under quota: an unregistrable name must not claim (it would
        # hold the task with no card and no quota accounting)
        for bad in ("", "bad name", "-lead", "a/b", "x" * 65, 123,
                    "wörker"):
            with self.subTest(worker=bad):
                q = TaskQueue(); t = q.add("A", "p")
                apply_message(q, claim_msg(t.id, bad))
                self.assertEqual(t.status, TaskStatus.PENDING)
                self.assertEqual(t.claimed_by, "")
                self.assertEqual(q.workers(), [])
                want = ("worker_required" if not bad
                        else "invalid_worker_name")
                rejected = [e for e in q.events(task_id=t.id)
                            if e["type"] == "task_claim_rejected"]
                self.assertEqual(rejected[-1]["detail"]["reason"], want)
                # queue-level direct claim refuses it the same way
                _t, holds, reason = q.claim_task(t.id, bad)
                self.assertFalse(holds)
                self.assertEqual(reason, want)
                self.assertIsNone(q.claim_next(bad))
        # at quota the reason stays invalid_worker_name, never
        # misreported as worker_quota; a valid new name at quota
        # still gets worker_quota
        q = TaskQueue()
        for i in range(MAX_WORKERS):
            q.register_worker(f"w{i}")
        t = q.add("A", "p")
        apply_message(q, claim_msg(t.id, "bad name"))
        apply_message(q, claim_msg(t.id, "ghost"))
        reasons = [e["detail"]["reason"] for e in q.events(task_id=t.id)
                   if e["type"] == "task_claim_rejected"]
        self.assertEqual(reasons,
                         ["invalid_worker_name", "worker_quota"])
        self.assertEqual(t.status, TaskStatus.PENDING)
        # but the legitimate current claimant (claimed_by + claim_id)
        # keeps heartbeat/result even with no card and a full
        # registry -- continuation is never quota-blocked
        t.status = TaskStatus.RUNNING; t.claimed_by = "ghost"
        t.claim_id = "claim-1"; t.heartbeat_at = 0
        apply_message(q, heartbeat_msg(t.id, "ghost",
                                       claim_id="claim-1"))
        self.assertGreater(t.heartbeat_at, 0)
        apply_message(q, result_msg(t.id, "ghost", True, result="ok",
                                    idempotency_key="ghost-1",
                                    claim_id="claim-1"))
        self.assertEqual(t.status, TaskStatus.DONE)
        self.assertIsNone(q.get_worker("ghost"))
        # web direct claim with an invalid name: refused, and the
        # claim nonce is never handed out for it -- not even when a
        # legacy task is already running under that invalid name
        q3 = TaskQueue(); t3 = q3.add("A", "p")
        t3.status = TaskStatus.RUNNING; t3.claimed_by = "bad name"
        t3.claim_id = "claim-secret"
        srv, base = self._srv(q3, token=self.SHARED,
                              owner_token=self.OWNER)
        try:
            code, out = self._req(base, "/api/message",
                {"type": "claim", "task_id": t3.id,
                 "worker": "bad name"}, self.SHARED)
            self.assertEqual(code, 200)
            self.assertNotIn("claim_id", out)
            t4 = q3.add("B", "p")
            code, out = self._req(base, "/api/message",
                {"type": "claim", "task_id": t4.id,
                 "worker": "bad name"}, self.SHARED)
            self.assertEqual((code, out["status"]), (200, "pending"))
            self.assertNotIn("claim_id", out)
        finally:
            srv.shutdown(); srv.server_close()

    def test_schema_migration_atomic_and_marker_preserved(self):
        import os, sqlite3
        from coordinator import SQLiteStore
        path = self._legacy_db(idem="legacy-k")  # no created_by column
        try:
            # fail a late migration step (the processed_key_meta
            # backfill INSERT): every ALTER must roll back with
            # it, leaving the pre-migration shape for the next
            # open
            db = sqlite3.connect(path)
            db.execute("CREATE TABLE processed_keys"
                       "(key TEXT PRIMARY KEY)")
            db.execute("INSERT INTO processed_keys VALUES ('k1')")
            db.execute("CREATE TABLE processed_key_meta"
                       "(key TEXT PRIMARY KEY, seq INTEGER, "
                       "task_id TEXT DEFAULT '', "
                       "worker TEXT DEFAULT '')")
            db.execute("CREATE TRIGGER fail_backfill BEFORE INSERT "
                       "ON processed_key_meta BEGIN SELECT "
                       "RAISE(ABORT, 'backfill boom'); END")
            db.commit(); db.close()
            with self.assertRaises(sqlite3.Error):
                SQLiteStore(path)
            db = sqlite3.connect(path)
            cols = [r[1] for r in db.execute(
                "PRAGMA table_info(tasks)")]
            self.assertNotIn("created_by", cols)
            self.assertNotIn("role", cols)  # whole migration rolled back
            pcols = [r[1] for r in db.execute(
                "PRAGMA table_info(processed_keys)")]
            self.assertEqual(pcols, ["key"])
            self.assertEqual(db.execute(
                "SELECT COUNT(*) FROM tasks").fetchone()[0], 1)
            db.execute("DROP TRIGGER fail_backfill")
            db.commit(); db.close()
            # retry migrates; the legacy row keeps its marker (not
            # stamped to a scope), while an explicitly empty creator
            # stays empty and non-legacy across save/load
            store = SQLiteStore(path)
            q = store.load()
            self.assertEqual(q.get("old1").created_by, "")
            self.assertTrue(q.get("old1").created_by_legacy)
            self.assertTrue(q.was_processed("k1"))
            self.assertIsNone(q.processed_attribution("k1"))
            new = q.add("New", "p", idempotency_key="new-k",
                        created_by="")
            store.save(q); store.close()
            q2 = SQLiteStore(path).load()
            self.assertEqual(q2.get("old1").created_by, "")
            self.assertTrue(q2.get("old1").created_by_legacy)
            self.assertEqual(q2.get(new.id).created_by, "")
            self.assertFalse(q2.get(new.id).created_by_legacy)
        finally:
            os.unlink(path)

    def _legacy_result_db(self):
        # Pre-scoping SQLite state: result committed, bare global
        # processed key, terminal task still naming its executor,
        # notification never delivered (notified=0), no created_by,
        # processed_keys without seq.
        import sqlite3, tempfile, time as _t
        path = tempfile.mktemp(suffix=".db")
        db = sqlite3.connect(path)
        db.execute("""CREATE TABLE tasks(id TEXT PRIMARY KEY, title TEXT,
            prompt TEXT, status TEXT, result TEXT, error TEXT,
            retries INTEGER, created_at REAL, finished_at REAL,
            depends_on TEXT, context TEXT, claimed_by TEXT,
            heartbeat_at REAL, priority INTEGER DEFAULT 0,
            idempotency_key TEXT DEFAULT '', artifacts TEXT DEFAULT '[]',
            required_capabilities TEXT DEFAULT '[]',
            role TEXT DEFAULT 'general', expected_output TEXT DEFAULT '',
            acceptance TEXT DEFAULT '', budget TEXT DEFAULT '{}',
            task_ledger TEXT DEFAULT '{}',
            progress_ledger TEXT DEFAULT '{}',
            stall_count INTEGER DEFAULT 0, input_request TEXT,
            updated_at REAL DEFAULT 0, claim_id TEXT DEFAULT '',
            notified INTEGER DEFAULT 0)""")
        now = _t.time()
        cols = ("id,title,prompt,status,result,error,retries,created_at,"
                "finished_at,depends_on,context,claimed_by,heartbeat_at,"
                "priority,idempotency_key,artifacts,"
                "required_capabilities,role,expected_output,acceptance,"
                "budget,task_ledger,progress_ledger,stall_count,"
                "input_request,updated_at,claim_id,notified")
        for row in (("old-done", "done", "stored-result", "", "w1",
                     "claim-old"),
                    ("old-failed", "failed", "", "stored-error", "w3",
                     "claim-old-3")):
            tid, status, result, error, worker, cid = row
            db.execute(
                f"INSERT INTO tasks({cols}) VALUES "
                f"({','.join('?' * 28)})",
                (tid, "Old", "p", status, result, error, 0, now, now,
                 "[]", "", worker, now, 0, "", "[]", "[]", "general",
                 "", "", "{}", "{}", "{}", 0, None, now, cid, 0))
        db.execute("CREATE TABLE processed_keys(key TEXT PRIMARY KEY)")
        db.execute("INSERT INTO processed_keys VALUES ('res-legacy')")
        db.execute("INSERT INTO processed_keys VALUES ('res-failed')")
        db.commit(); db.close()
        return path

    def test_legacy_bare_result_key_recovers_notification(self):
        import os
        from coordinator import SQLiteStore, claim_msg, apply_message
        from coordinator.protocol import apply_message_detailed
        path = self._legacy_result_db()
        notified = []
        class Notifier:
            def task_finished(self, t):
                notified.append((t.id, t.status.value, t.result))
        try:
            store = SQLiteStore(path)
            q = store.load()
            self.assertTrue(q.was_processed("res-legacy"))  # bare record
            self.assertFalse(q.get("old-done").notified)
            # the pending-notification marker is set at recovery,
            # separate from the created_by legacy marker
            self.assertTrue(
                q.get("old-done").notification_recovery_pending)
            self.assertTrue(
                q.get("old-failed").notification_recovery_pending)
            srv, base = self._srv(q, store=store, token=self.SHARED,
                                  owner_token=self.OWNER,
                                  notifier=Notifier())
            try:
                def replay(worker, key, task_id="old-done",
                           token=None, **extra):
                    return self._req(base, "/api/message",
                        {"type": "result", "task_id": task_id,
                         "worker": worker, "ok": True,
                         "result": "replayed-result",
                         "idempotency_key": key, **extra},
                        token or self.SHARED)
                # wrong worker: the unattributed bare key is not a
                # global dedup, does not waive claim_id, and does
                # not recover someone else's notification
                code, _ = replay("mallory", "res-legacy")
                self.assertEqual(code, 409)
                code, _ = replay("mallory", "res-legacy",
                                 claim_id="claim-old")
                self.assertEqual(code, 409)
                self.assertEqual(notified, [])
                self.assertTrue(q.was_processed("res-legacy"))
                self.assertIsNone(q.processed_attribution("res-legacy"))
                # same bare key on another worker's running task is a
                # new result, not swallowed by the global record
                other = q.add("Other", "p")
                apply_message(q, claim_msg(other.id, "w2"))
                code, out = replay("w2", "res-legacy",
                                   task_id=other.id,
                                   claim_id=other.claim_id)
                self.assertEqual(code, 200)
                self.assertFalse(out["deduplicated"])
                self.assertEqual(other.status, TaskStatus.DONE)
                self.assertTrue(q.was_processed("res-legacy"))
                self.assertEqual(notified, [(other.id, "done",
                                             "replayed-result")])
                # A shared collaborator naming the executor does
                # NOT recover it while a separate owner token
                # exists (round-12 architecture #2): the name
                # proves nothing, delivery stays pending.
                code, _ = replay("w1", "res-legacy")
                self.assertEqual(code, 409)
                self.assertEqual(
                    [n for n in notified if n[0] == "old-done"], [])
                self.assertTrue(
                    q.get("old-done").notification_recovery_pending)
                # Owner replay of the unattributed legacy terminal
                # state, no claim_id: the undelivered notification
                # recovers independently -- stored result kept,
                # payload not applied -- WITHOUT borrowing the
                # global bare key for dedup and without migrating
                # it (it may be another task's record; separate
                # facts never bind it here). Legacy migration
                # recovery itself is unharmed; only the presenting
                # principal is now authorized.
                code, out = replay("w1", "res-legacy",
                                   token=self.OWNER)
                self.assertEqual(code, 200)
                self.assertTrue(out["deduplicated"])
                self.assertEqual(out["status"], "done")
                self.assertEqual(q.get("old-done").result,
                                 "stored-result")
                self.assertEqual(notified[-1],
                                 ("old-done", "done", "stored-result"))
                self.assertTrue(q.was_processed("res-legacy"))
                self.assertIsNone(q.processed_attribution("res-legacy"))
                self.assertFalse(q.was_processed(
                    "old-done\0w1\0res-legacy"))
                # confirmed delivery cleared the recovery marker
                self.assertTrue(q.get("old-done").notified)
                self.assertFalse(
                    q.get("old-done").notification_recovery_pending)
                # second replay: notification already delivered and
                # no same-record evidence binds the bare key, so it
                # is a plain late result again -- 409, no resend,
                # key still untouched
                code, _ = replay("w1", "res-legacy",
                                 token=self.OWNER)
                self.assertEqual(code, 409)
                self.assertEqual(
                    [n for n in notified if n[0] == "old-done"],
                    [("old-done", "done", "stored-result")])
                self.assertTrue(q.was_processed("res-legacy"))
            finally:
                srv.shutdown(); srv.server_close()
            # protocol-level twin: failed legacy terminal state
            # recovers the same way, bare key left as-is
            _t, dedup = apply_message_detailed(q, {
                "type": "result", "task_id": "old-failed",
                "worker": "w3", "ok": False, "error": "again",
                "idempotency_key": "res-failed"})
            self.assertTrue(dedup)
            self.assertTrue(q.was_processed("res-failed"))
            self.assertFalse(q.was_processed(
                "old-failed\0w3\0res-failed"))
            # no delivery confirmed for old-failed: marker stands
            self.assertTrue(
                q.get("old-failed").notification_recovery_pending)
            # bare records + notified flag + markers persist
            store.save(q); store.close()
            q2 = SQLiteStore(path).load()
            self.assertTrue(q2.was_processed("res-legacy"))
            self.assertIsNone(q2.processed_attribution("res-legacy"))
            self.assertFalse(q2.was_processed("old-done\0w1\0res-legacy"))
            self.assertTrue(q2.get("old-done").notified)
            self.assertFalse(
                q2.get("old-done").notification_recovery_pending)
            self.assertTrue(
                q2.get("old-failed").notification_recovery_pending)
        finally:
            os.unlink(path)

    def test_legacy_result_key_migrates_only_on_same_record_evidence(self):
        import os, tempfile
        from coordinator import SQLiteStore, claim_msg, apply_message
        from coordinator.protocol import (apply_message_detailed,
                                          InvalidTransition)
        def terminal(notified=False):
            q = TaskQueue()
            t = q.add("Old", "p", created_by="owner")
            t.status = TaskStatus.DONE; t.claimed_by = "w1"
            t.result = "stored"; t.notified = notified
            return q, t
        def replay(q, t, worker, key, **extra):
            return apply_message_detailed(q, {
                "type": "result", "task_id": t.id, "worker": worker,
                "ok": True, "result": "replayed",
                "idempotency_key": key, **extra})
        # same record binds task+executor+key: migrates to scoped
        # form, attribution rides along, payload not re-applied
        q, t = terminal()
        q._processed["bound-k"] = (t.id, "w1")
        _t, dedup = replay(q, t, "w1", "bound-k")
        self.assertTrue(dedup)
        self.assertEqual(t.result, "stored")
        self.assertFalse(q.was_processed("bound-k"))
        self.assertEqual(q.processed_attribution(f"{t.id}\0w1\0bound-k"),
                         (t.id, "w1"))
        # bound record, wrong executor: no dedup, no migration
        q, t = terminal(notified=True)
        q._processed["bound-k"] = (t.id, "w1")
        with self.assertRaises(InvalidTransition):
            replay(q, t, "other", "bound-k")
        self.assertEqual(q.processed_attribution("bound-k"), (t.id, "w1"))
        # record bound to a DIFFERENT task never dedups or migrates
        # here, even with the executor bound in the same record
        q, t = terminal(notified=True)
        q._processed["other-k"] = ("someone-else", "w1")
        with self.assertRaises(InvalidTransition):
            replay(q, t, "w1", "other-k")
        self.assertEqual(q.processed_attribution("other-k"),
                         ("someone-else", "w1"))
        self.assertFalse(q.was_processed(f"{t.id}\0w1\0other-k"))
        # unattributed bare key + already-notified terminal state:
        # separate facts (terminal + claimed_by + bare key exists)
        # never combine into a dedup
        q, t = terminal(notified=True)
        q._processed["bare-k"] = None
        with self.assertRaises(InvalidTransition):
            replay(q, t, "w1", "bare-k")
        self.assertTrue(q.was_processed("bare-k"))
        # a current claim is never swallowed by an earlier worker's
        # key (bound or unattributed): B's result applies normally
        # and A's record is left untouched
        for record in ("bound", "bare"):
            with self.subTest(record=record):
                q = TaskQueue(); t = q.add("A", "p", created_by="owner")
                apply_message(q, claim_msg(t.id, "b"))
                q._processed["old-k"] = (t.id, "a") \
                    if record == "bound" else None
                _t, dedup = replay(q, t, "b", "old-k",
                                   claim_id=t.claim_id)
                self.assertFalse(dedup)
                self.assertEqual(t.status, TaskStatus.DONE)
                self.assertEqual(t.result, "replayed")
                self.assertTrue(q.was_processed("old-k"))
                self.assertTrue(q.was_processed(f"{t.id}\0b\0old-k"))
        # attribution persists in the same record across restart,
        # so the bound migration still works after a reload
        path = tempfile.mktemp(suffix=".db")
        try:
            q, t = terminal()
            q._processed["bound-k"] = (t.id, "w1")
            store = SQLiteStore(path); store.save(q); store.close()
            q2 = SQLiteStore(path).load()
            self.assertEqual(q2.processed_attribution("bound-k"),
                             (t.id, "w1"))
            _t, dedup = replay(q2, q2.get(t.id), "w1", "bound-k")
            self.assertTrue(dedup)
            self.assertFalse(q2.was_processed("bound-k"))
            self.assertTrue(q2.was_processed(f"{t.id}\0w1\0bound-k"))
        finally:
            os.unlink(path)

    def test_unattributed_terminal_notification_recovery_independent(self):
        from coordinator.protocol import (apply_message_detailed,
                                          InvalidTransition)
        # pending-notification marker (separate from the
        # created_by legacy marker): executor replay recovers the
        # notification with no key or an unknown key -- independent
        # of any global bare key -- payload never applied. The
        # created_by legacy marker ALONE no longer evidences it.
        q = TaskQueue(); t = q.add("Old", "p")
        t.status = TaskStatus.DONE; t.claimed_by = "w1"
        t.result = "stored"; t.created_by_legacy = True
        with self.assertRaises(InvalidTransition):
            apply_message_detailed(q, {
                "type": "result", "task_id": t.id, "worker": "w1",
                "ok": True, "result": "x", "idempotency_key": ""})
        t.notification_recovery_pending = True
        for key in ("", "res-unknown"):
            _t, dedup = apply_message_detailed(q, {
                "type": "result", "task_id": t.id, "worker": "w1",
                "ok": True, "result": "replayed",
                "idempotency_key": key})
            self.assertTrue(dedup)
            self.assertEqual(t.result, "stored")
            # replay alone does not clear the marker; only
            # confirmed delivery does
            self.assertTrue(t.notification_recovery_pending)
        with self.assertRaises(InvalidTransition):  # wrong executor
            apply_message_detailed(q, {
                "type": "result", "task_id": t.id, "worker": "other",
                "ok": True, "result": "x", "idempotency_key": ""})
        snap = q.claim_notification(t.id)
        self.assertIsNotNone(snap)
        self.assertTrue(t.notification_recovery_pending)
        q.complete_notification(t.id)  # delivery confirmed
        self.assertTrue(t.notified)
        self.assertFalse(t.notification_recovery_pending)
        with self.assertRaises(InvalidTransition):
            apply_message_detailed(q, {
                "type": "result", "task_id": t.id, "worker": "w1",
                "ok": True, "result": "x", "idempotency_key": ""})
        # interim-stamped DB (no marker left): presenting a bare
        # pre-scoping key still recovers, key left untouched; an
        # unknown key does not
        q = TaskQueue(); t = q.add("Old", "p", created_by="owner")
        t.status = TaskStatus.FAILED; t.claimed_by = "w1"
        t.error = "stored-error"
        q._processed["res-bare"] = None
        with self.assertRaises(InvalidTransition):
            apply_message_detailed(q, {
                "type": "result", "task_id": t.id, "worker": "w1",
                "ok": False, "error": "x",
                "idempotency_key": "res-unknown"})
        _t, dedup = apply_message_detailed(q, {
            "type": "result", "task_id": t.id, "worker": "w1",
            "ok": False, "error": "again",
            "idempotency_key": "res-bare"})
        self.assertTrue(dedup)
        self.assertEqual(t.error, "stored-error")
        self.assertTrue(q.was_processed("res-bare"))
        self.assertFalse(q.was_processed(f"{t.id}\0w1\0res-bare"))

    def test_shared_mode_legacy_create_migrates_by_current_operator(self):
        import os
        from coordinator import SQLiteStore
        # still in shared-token mode after the upgrade: the shared
        # operator replay migrates the legacy key, no duplicate;
        # then upgrading to owner+identity mode, the owner replay
        # still hits the same task; a worker identity cannot create
        # and never migrates anything
        path = self._legacy_db(idem="legacy-k")
        try:
            store = SQLiteStore(path); q = store.load()
            srv, base = self._srv(q, token=self.SHARED)
            try:
                code, env = self._req(base, "/api/tasks",
                    {"title": "Old", "prompt": "p",
                     "idempotency_key": "legacy-k"}, self.SHARED)
                self.assertEqual(code, 200)
                self.assertTrue(env["deduplicated"])
                self.assertEqual(env["task"]["id"], "old1")
            finally:
                srv.shutdown(); srv.server_close()
            self.assertEqual(len(q.all()), 1)
            self.assertEqual(q.get("old1").created_by, "shared")
            self.assertFalse(q.get("old1").created_by_legacy)
            srv, base = self._srv(
                q, owner_token=self.OWNER,
                worker_tokens={"muse-2": self.W2})
            try:
                code, _ = self._req(base, "/api/tasks",
                    {"title": "Old", "prompt": "p",
                     "idempotency_key": "legacy-k"}, self.W2)
                self.assertEqual(code, 403)
                self.assertEqual(q.get("old1").created_by, "shared")
                code, env = self._req(base, "/api/tasks",
                    {"title": "Old", "prompt": "p",
                     "idempotency_key": "legacy-k"}, self.OWNER)
                self.assertEqual(code, 200)
                self.assertTrue(env["deduplicated"])
                self.assertEqual(env["task"]["id"], "old1")
            finally:
                srv.shutdown(); srv.server_close()
            self.assertEqual(len(q.all()), 1)
            self.assertEqual(q.get("old1").created_by, "owner")
            store.save(q); store.close()
            q2 = SQLiteStore(path).load()
            self.assertEqual(q2.get("old1").created_by, "owner")
            self.assertFalse(q2.get("old1").created_by_legacy)
        finally:
            os.unlink(path)
        # explicitly shared-created task migrates on owner replay
        q = TaskQueue()
        old = q.add("Old", "p", idempotency_key="k2", created_by="shared")
        srv, base = self._srv(q, owner_token=self.OWNER)
        try:
            code, env = self._req(base, "/api/tasks",
                {"title": "Old", "prompt": "p", "idempotency_key": "k2"},
                self.OWNER)
            self.assertEqual((code, env["task"]["id"]), (200, old.id))
            self.assertTrue(env["deduplicated"])
        finally:
            srv.shutdown(); srv.server_close()
        self.assertEqual(old.created_by, "owner")
        # explicitly empty creator is not the legacy marker: neither
        # operator deduplicates against it or migrates it
        for kw, tok in (({"token": self.SHARED}, self.SHARED),
                        ({"owner_token": self.OWNER}, self.OWNER)):
            q = TaskQueue()
            old = q.add("Old", "p", idempotency_key="k3", created_by="")
            srv, base = self._srv(q, **kw)
            try:
                code, env = self._req(base, "/api/tasks",
                    {"title": "Mine", "prompt": "p",
                     "idempotency_key": "k3"}, tok)
                self.assertEqual(code, 201)
                self.assertFalse(env["deduplicated"])
                self.assertNotEqual(env["task"]["id"], old.id)
            finally:
                srv.shutdown(); srv.server_close()
            self.assertEqual(old.created_by, "")
            self.assertFalse(old.created_by_legacy)
        # anon is the authorized creator in loopback no-auth mode:
        # its replay migrates the legacy key instead of duplicating
        path = self._legacy_db(idem="legacy-k")
        try:
            q = SQLiteStore(path).load()
            srv, base = self._srv(q, allow_no_auth=True)
            try:
                code, env = self._req(base, "/api/tasks",
                    {"title": "Old", "prompt": "p",
                     "idempotency_key": "legacy-k"})
                self.assertEqual(code, 200)
                self.assertTrue(env["deduplicated"])
                self.assertEqual(env["task"]["id"], "old1")
            finally:
                srv.shutdown(); srv.server_close()
            self.assertEqual(len(q.all()), 1)
            self.assertEqual(q.get("old1").created_by, "anon")
            self.assertFalse(q.get("old1").created_by_legacy)
        finally:
            os.unlink(path)

    def test_server_worker_tokens_unset_vs_configured_empty(self):
        import contextlib, io, json, os
        from unittest import mock
        import coordinator.server as server_mod
        cases = [
            # unset/empty: None into serve(), shared token stays
            # alive, no no-token warning
            ({"COORDINATOR_TOKEN": self.SHARED}, None, False),
            ({"COORDINATOR_TOKEN": self.SHARED,
              "COORDINATOR_WORKER_TOKENS": ""}, None, False),
            # configured {}: parsed map into serve(), shared token
            # dead -- with nothing else usable the warning fires
            ({"COORDINATOR_TOKEN": self.SHARED,
              "COORDINATOR_WORKER_TOKENS": "{}"}, {}, True),
            ({"COORDINATOR_OWNER_TOKEN": self.OWNER,
              "COORDINATOR_WORKER_TOKENS": "{}"}, {}, False),
            ({"COORDINATOR_OWNER_TOKEN": self.OWNER,
              "COORDINATOR_WORKER_TOKENS":
                  json.dumps({"muse-2": self.W2})},
             {"muse-2": {"token": self.W2, "capabilities": None,
                         "max_concurrency": 10}}, False),
            ({}, None, True),
            ({"ALLOW_NO_AUTH": "1"}, None, False),
            ({"ALLOW_NO_AUTH": "1",
              "COORDINATOR_WORKER_TOKENS": "{}"}, {}, True),
        ]
        for extra, want_tokens, want_warning in cases:
            with self.subTest(env=extra):
                env = {"HOST": "127.0.0.1", "PORT": "9529",
                       "DB_PATH": "unused.db", **extra}
                captured = {}
                fake_store = mock.Mock()
                fake_store.load.return_value = TaskQueue()
                err = io.StringIO()
                with mock.patch.dict(os.environ, env, clear=True), \
                        mock.patch.object(
                            server_mod, "SQLiteStore",
                            return_value=fake_store), \
                        mock.patch.object(
                            server_mod, "Notifier",
                            return_value=mock.Mock()), \
                        mock.patch.object(
                            server_mod, "serve",
                            side_effect=lambda q, **kw:
                                captured.update(kw)), \
                        contextlib.redirect_stderr(err):
                    server_mod.main()
                self.assertEqual(captured["worker_tokens"], want_tokens)
                self.assertEqual("warning: no token" in err.getvalue(),
                                 want_warning)

    def test_server_entry_auth_paths_end_to_end(self):
        # Production entry (server.main) -> serve kwargs -> handler:
        # unset/empty keeps shared + ALLOW_NO_AUTH alive, explicit {}
        # revokes workers and disables the shared token.
        import os
        from unittest import mock
        import coordinator.server as server_mod
        def entry_kwargs(extra, q):
            captured = {}
            fake_store = mock.Mock()
            fake_store.load.return_value = q
            env = {"HOST": "127.0.0.1", "PORT": "9529",
                   "DB_PATH": "unused.db", **extra}
            with mock.patch.dict(os.environ, env, clear=True), \
                    mock.patch.object(server_mod, "SQLiteStore",
                                      return_value=fake_store), \
                    mock.patch.object(server_mod, "Notifier",
                                      return_value=mock.Mock()), \
                    mock.patch.object(
                        server_mod, "serve",
                        side_effect=lambda queue, **kw:
                            captured.update(kw)):
                server_mod.main()
            captured.pop("store"); captured.pop("notifier")
            captured.pop("host"); captured.pop("port")
            return captured
        # unset: shared token claims through the real handler
        q = TaskQueue(); q.add("A", "p")
        kw = entry_kwargs({"COORDINATOR_TOKEN": self.SHARED}, q)
        self.assertIsNone(kw["worker_tokens"])
        srv, base = self._srv(q, **kw)
        try:
            self.assertEqual(self._req(
                base, "/api/claim", {"worker": "w"}, self.SHARED)[0],
                200)
        finally:
            srv.shutdown(); srv.server_close()
        # empty string + ALLOW_NO_AUTH: anon creates
        q = TaskQueue()
        kw = entry_kwargs({"ALLOW_NO_AUTH": "1",
                           "COORDINATOR_WORKER_TOKENS": ""}, q)
        self.assertIsNone(kw["worker_tokens"])
        srv, base = self._srv(q, **kw)
        try:
            self.assertEqual(self._req(
                base, "/api/tasks", {"title": "A", "prompt": "p"})[0],
                201)
        finally:
            srv.shutdown(); srv.server_close()
        # explicit {}: shared dead, owner still works
        q = TaskQueue(); q.add("A", "p")
        kw = entry_kwargs({"COORDINATOR_TOKEN": self.SHARED,
                           "COORDINATOR_OWNER_TOKEN": self.OWNER,
                           "COORDINATOR_WORKER_TOKENS": "{}"}, q)
        self.assertEqual(kw["worker_tokens"], {})
        srv, base = self._srv(q, **kw)
        try:
            self.assertEqual(self._req(
                base, "/api/claim", {"worker": "w"}, self.SHARED)[0],
                401)
            self.assertEqual(self._req(
                base, "/api/tasks", None, self.OWNER)[0], 200)
        finally:
            srv.shutdown(); srv.server_close()

    def test_non_text_legacy_question_400(self):
        from coordinator import claim_msg, apply_message
        from coordinator.protocol import normalize_input_request
        q = TaskQueue(); q.register_worker("w", max_concurrency=32)
        srv, base = self._srv(q, token=self.SHARED,
                              owner_token=self.OWNER)
        def claimed(title):
            t = q.add(title, "p")
            apply_message(q, claim_msg(t.id, "w"))
            return t
        try:
            # non-text legacy top-level question (incl. falsy 0/False):
            # 400, never stringified/stored, and the claim lease is
            # kept intact (same claimant, same claim_id) so the
            # worker can resubmit a corrected question
            for bad in (123, 0, True, False, ["x"], {"x": 1}):
                with self.subTest(question=bad):
                    t = claimed("bad-question")
                    lease = t.claim_id
                    code, _ = self._req(base, "/api/message",
                        {"type": "input_required", "task_id": t.id,
                         "worker": "w", "claim_id": lease,
                         "question": bad}, self.SHARED)
                    self.assertEqual(code, 400)
                    self.assertEqual(t.status, TaskStatus.RUNNING)
                    self.assertEqual((t.claimed_by, t.claim_id),
                                     ("w", lease))
                    self.assertIsNone(t.input_request)
                    code, out = self._req(base, "/api/message",
                        {"type": "input_required", "task_id": t.id,
                         "worker": "w", "claim_id": lease,
                         "question": "which region?"}, self.SHARED)
                    self.assertEqual((code, out["status"]),
                                     (200, "input_required"))
            # a dict input_request's own question is text-validated
            # too, lease likewise preserved
            for bad in (123, 0, False, ["x"], {"x": 1}):
                with self.subTest(dict_question=bad):
                    t = claimed("bad-dict-question")
                    lease = t.claim_id
                    code, _ = self._req(base, "/api/message",
                        {"type": "input_required", "task_id": t.id,
                         "worker": "w", "claim_id": lease,
                         "input_request": {"question": bad}}, self.SHARED)
                    self.assertEqual(code, 400)
                    self.assertEqual(t.status, TaskStatus.RUNNING)
                    self.assertEqual((t.claimed_by, t.claim_id),
                                     ("w", lease))
                    self.assertIsNone(t.input_request)
            t = claimed("dict-question")
            code, _ = self._req(base, "/api/message",
                {"type": "input_required", "task_id": t.id,
                 "worker": "w", "claim_id": t.claim_id,
                 "input_request": {"question": "which region?",
                                   "detail": {"n": 123}}}, self.SHARED)
            self.assertEqual(code, 200)
            self.assertEqual(t.input_request["question"],
                             "which region?")
            # discarded top-level question is not stored/validated
            t = claimed("discarded-bad-question")
            code, _ = self._req(base, "/api/message",
                {"type": "input_required", "task_id": t.id,
                 "worker": "w", "claim_id": t.claim_id,
                 "input_request": {"question": "which region?"},
                 "question": 123}, self.SHARED)
            self.assertEqual(code, 200)
            self.assertEqual(t.input_request,
                             {"question": "which region?"})
            # missing/null legacy question still normalizes to ""
            t = claimed("null-question")
            code, _ = self._req(base, "/api/message",
                {"type": "input_required", "task_id": t.id,
                 "worker": "w", "claim_id": t.claim_id,
                 "question": None}, self.SHARED)
            self.assertEqual(code, 200)
            self.assertEqual(t.input_request, {"question": ""})
            # null dict question likewise stores "" (not null),
            # other dict fields ride along
            t = claimed("null-dict-question")
            code, _ = self._req(base, "/api/message",
                {"type": "input_required", "task_id": t.id,
                 "worker": "w", "claim_id": t.claim_id,
                 "input_request": {"question": None,
                                   "detail": "ctx"}}, self.SHARED)
            self.assertEqual(code, 200)
            self.assertEqual(t.input_request,
                             {"question": "", "detail": "ctx"})
        finally:
            srv.shutdown(); srv.server_close()
        # protocol level: same rejection, no state change
        with self.assertRaises(ValueError):
            normalize_input_request({"question": 123})
        with self.assertRaises(ValueError):
            normalize_input_request(
                {"input_request": {"question": 123}})
        self.assertEqual(
            normalize_input_request(
                {"input_request": {"question": None}}),
            {"question": ""})
        self.assertEqual(
            normalize_input_request(
                {"input_request": {"question": "q?"}, "question": 123}),
            {"question": "q?"})
        q2 = TaskQueue(); t = q2.add("A", "p")
        apply_message(q2, claim_msg(t.id, "w"))
        lease = t.claim_id
        with self.assertRaises(ValueError):
            apply_message(q2, {"type": "input_required",
                               "task_id": t.id, "worker": "w",
                               "claim_id": lease, "question": 123})
        self.assertEqual(t.status, TaskStatus.RUNNING)
        self.assertEqual((t.claimed_by, t.claim_id), ("w", lease))
        self.assertIsNone(t.input_request)
        # null question at protocol level stores "" too
        apply_message(q2, {"type": "input_required",
                           "task_id": t.id, "worker": "w",
                           "claim_id": lease,
                           "input_request": {"question": None}})
        self.assertEqual(t.input_request, {"question": ""})

    def test_legacy_artifact_url_preserved_new_reference_limits(self):
        from coordinator import claim_msg, result_msg, apply_message
        from coordinator.protocol import ResultRejected
        from coordinator.queue import (recover_artifacts,
                                       normalize_artifacts)
        long_url = "https://example.com/" + "u" * 5000
        # recovery branch: stored name/url preserved in full
        kept, dropped = recover_artifacts(
            [{"name": "n" * 600, "url": long_url}])
        self.assertEqual((kept, dropped),
                         ([{"name": "n" * 600, "url": long_url}], 0))
        # new references keep the length limits
        with self.assertRaises(ValueError):
            normalize_artifacts([{"name": "x", "url": long_url}])
        # a rejected result merge neither stores the result nor
        # consumes the idempotency key; the rejection is a
        # ResultRejected (web 422), not a bare ValueError (400)
        q = TaskQueue(); t = q.add("A", "p")
        apply_message(q, claim_msg(t.id, "w"))
        with self.assertRaises(ResultRejected):
            apply_message(q, result_msg(
                t.id, "w", True, result="done",
                artifacts=[{"name": "new", "url": long_url}],
                idempotency_key="res-art", claim_id=t.claim_id))
        self.assertEqual(t.status, TaskStatus.RUNNING)
        self.assertEqual(t.result, "")
        self.assertFalse(q.was_processed(f"{t.id}\0w\0res-art"))
        apply_message(q, result_msg(
            t.id, "w", True, result="done",
            artifacts=[{"name": "new",
                        "url": "https://example.com/new"}],
            idempotency_key="res-art", claim_id=t.claim_id))
        self.assertEqual(t.status, TaskStatus.DONE)
        # merging a new clean reference onto a recovered legacy
        # artifact keeps the legacy URL in full
        q = TaskQueue(); t = q.add("B", "p")
        t.artifacts = [{"name": "legacy", "url": long_url}]
        apply_message(q, claim_msg(t.id, "w"))
        apply_message(q, result_msg(
            t.id, "w", True, result="done",
            artifacts=[{"name": "new",
                        "url": "https://example.com/new"}],
            idempotency_key="res-art-2", claim_id=t.claim_id))
        self.assertEqual(t.status, TaskStatus.DONE)
        self.assertEqual(t.artifacts[0]["url"], long_url)
        self.assertEqual(len(t.artifacts), 2)

    def test_legacy_101_artifacts_result_without_growth_submits(self):
        from coordinator import claim_msg, result_msg, apply_message
        from coordinator.protocol import ResultRejected
        from coordinator.queue import normalize_artifacts
        legacy = [{"name": f"a{i}", "url": f"https://example.com/{i}"}
                  for i in range(101)]
        # creating with 101 NEW references still hits the cap
        q = TaskQueue()
        with self.assertRaises(ValueError):
            q.add("New", "p", artifacts=legacy)
        # a stored-101 task: result with no artifacts submits,
        # all 101 references retained complete
        t = q.add("Old", "p"); t.artifacts = list(legacy)
        apply_message(q, claim_msg(t.id, "w"))
        apply_message(q, result_msg(
            t.id, "w", True, result="done",
            idempotency_key="res-101-a", claim_id=t.claim_id))
        self.assertEqual(t.status, TaskStatus.DONE)
        self.assertEqual(t.artifacts, legacy)
        # result repeating only stored references (no growth)
        # submits too
        t = q.add("Old2", "p"); t.artifacts = list(legacy)
        apply_message(q, claim_msg(t.id, "w"))
        apply_message(q, result_msg(
            t.id, "w", True, result="done",
            artifacts=[legacy[0], legacy[100]],
            idempotency_key="res-101-b", claim_id=t.claim_id))
        self.assertEqual(t.status, TaskStatus.DONE)
        self.assertEqual(t.artifacts, legacy)
        # a genuinely new 102nd reference is a ResultRejected:
        # task stays running, key not consumed, corrected
        # resubmission under the same key applies
        t = q.add("Old3", "p"); t.artifacts = list(legacy)
        apply_message(q, claim_msg(t.id, "w"))
        with self.assertRaises(ResultRejected):
            apply_message(q, result_msg(
                t.id, "w", True, result="done",
                artifacts=[{"name": "new",
                            "url": "https://example.com/new"}],
                idempotency_key="res-101-c", claim_id=t.claim_id))
        self.assertEqual(t.status, TaskStatus.RUNNING)
        self.assertEqual(t.artifacts, legacy)
        self.assertFalse(q.was_processed(f"{t.id}\0w\0res-101-c"))
        apply_message(q, result_msg(
            t.id, "w", True, result="done", artifacts=[legacy[5]],
            idempotency_key="res-101-c", claim_id=t.claim_id))
        self.assertEqual(t.status, TaskStatus.DONE)
        self.assertEqual(t.artifacts, legacy)
        # dispatcher path: duplicate-only artifacts on a 101 task
        # complete instead of failing the merge
        q = TaskQueue(); t = q.add("Old4", "p")
        t.artifacts = list(legacy)
        counts = Dispatcher(q, lambda task: {
            "result": "ok", "artifacts": [legacy[0]]}).run_all()
        self.assertEqual(counts["done"], 1)
        self.assertEqual(t.artifacts, legacy)
        self.assertEqual(len(normalize_artifacts(legacy[:100])), 100)

    def test_notification_marker_survives_create_replay_migration(self):
        import os
        from coordinator import SQLiteStore
        # pre-identity terminal task, notification undelivered,
        # carrying a create idempotency key
        path = self._legacy_result_db()
        notified = []
        class Notifier:
            def task_finished(self, t):
                notified.append((t.id, t.status.value, t.result))
        try:
            store = SQLiteStore(path); q = store.load()
            old = q.get("old-done")
            old.idempotency_key = "create-k"
            self.assertTrue(old.created_by_legacy)
            self.assertTrue(old.notification_recovery_pending)
            # owner create replay migrates the creator and clears
            # ONLY the legacy marker; the pending notification
            # marker must survive it (and a save/restart)
            srv, base = self._srv(q, store=store, owner_token=self.OWNER,
                                  notifier=Notifier())
            try:
                code, env = self._req(base, "/api/tasks",
                    {"title": "Old", "prompt": "p",
                     "idempotency_key": "create-k"}, self.OWNER)
                self.assertEqual((code, env["task"]["id"]),
                                 (200, "old-done"))
                self.assertTrue(env["deduplicated"])
                self.assertEqual(old.created_by, "owner")
                self.assertFalse(old.created_by_legacy)
                self.assertTrue(old.notification_recovery_pending)
                self.assertEqual(notified, [])
            finally:
                srv.shutdown(); srv.server_close()
            store.save(q); store.close()
            store = SQLiteStore(path); q = store.load()
            old = q.get("old-done")
            self.assertEqual(old.created_by, "owner")
            self.assertFalse(old.created_by_legacy)
            self.assertTrue(old.notification_recovery_pending)
            # A shared collaborator naming the executor no longer
            # recovers it while a separate owner token exists
            # (round-12 architecture #2); the owner's replay (no
            # claim_id, no key) still recovers the notification
            # exactly once -- legacy migration recovery unharmed,
            # only the presenting principal is authorized now.
            # Confirmed delivery clears the marker, persisted
            # across restart.
            srv, base = self._srv(q, store=store, token=self.SHARED,
                                  owner_token=self.OWNER,
                                  notifier=Notifier())
            try:
                code, _ = self._req(base, "/api/message",
                    {"type": "result", "task_id": "old-done",
                     "worker": "w1", "ok": True,
                     "result": "replayed-result"}, self.SHARED)
                self.assertEqual(code, 409)
                self.assertEqual(notified, [])
                self.assertTrue(old.notification_recovery_pending)
                code, out = self._req(base, "/api/message",
                    {"type": "result", "task_id": "old-done",
                     "worker": "w1", "ok": True,
                     "result": "replayed-result"}, self.OWNER)
                self.assertEqual((code, out["status"]), (200, "done"))
                self.assertTrue(out["deduplicated"])
                self.assertEqual(notified,
                                 [("old-done", "done", "stored-result")])
                self.assertTrue(old.notified)
                self.assertFalse(old.notification_recovery_pending)
                code, _ = self._req(base, "/api/message",
                    {"type": "result", "task_id": "old-done",
                     "worker": "w1", "ok": True,
                     "result": "replayed-result"}, self.OWNER)
                self.assertEqual(code, 409)
                self.assertEqual(len(notified), 1)
            finally:
                srv.shutdown(); srv.server_close()
            store.save(q); store.close()
            q2 = SQLiteStore(path).load()
            self.assertTrue(q2.get("old-done").notified)
            self.assertFalse(
                q2.get("old-done").notification_recovery_pending)
        finally:
            os.unlink(path)

    def test_stored_overlong_create_key_matched_before_limit(self):
        import os
        from coordinator import SQLiteStore
        key = "k" * 257  # stored before the 256-char limit existed
        path = self._legacy_db(idem=key)
        try:
            store = SQLiteStore(path); q = store.load()
            self.assertEqual(q.get("old1").idempotency_key, key)
            srv, base = self._srv(
                q, store=store, owner_token=self.OWNER,
                worker_tokens={"muse-2": self.W2})
            try:
                # authorization first: a worker identity cannot
                # create, so it cannot replay/migrate the old key
                code, _ = self._req(base, "/api/tasks",
                    {"title": "Old", "prompt": "p",
                     "idempotency_key": key}, self.W2)
                self.assertEqual(code, 403)
                self.assertTrue(q.get("old1").created_by_legacy)
                # credential scan retained: a secret-bearing replay
                # is refused before any dedup match is returned
                code, _ = self._req(base, "/api/tasks",
                    {"title": "Old", "prompt": self.SECRET,
                     "idempotency_key": key}, self.OWNER)
                self.assertEqual(code, 422)
                self.assertTrue(q.get("old1").created_by_legacy)
                # authorized replay of the stored 257-char key
                # returns the original task, no duplicate
                code, env = self._req(base, "/api/tasks",
                    {"title": "Old", "prompt": "p",
                     "idempotency_key": key}, self.OWNER)
                self.assertEqual((code, env["task"]["id"]),
                                 (200, "old1"))
                self.assertTrue(env["deduplicated"])
                self.assertEqual(len(q.all()), 1)
                self.assertEqual(q.get("old1").created_by, "owner")
                # an unmatched over-long key is a new key: 400,
                # nothing stored
                code, _ = self._req(base, "/api/tasks",
                    {"title": "New", "prompt": "p",
                     "idempotency_key": "z" * 257}, self.OWNER)
                self.assertEqual(code, 400)
                self.assertEqual(len(q.all()), 1)
            finally:
                srv.shutdown(); srv.server_close()
            # queue level: another creator matching nothing stored
            # under its scope gets the limit, not the original;
            # the migrated owner scope replays fine
            with self.assertRaises(ValueError):
                q.add("Old", "p", idempotency_key=key,
                      created_by="other")
            self.assertEqual(q.add("Old", "p", idempotency_key=key,
                                   created_by="owner").id, "old1")
            store.save(q); store.close()
            q2 = SQLiteStore(path).load()
            self.assertEqual(q2.add("Old", "p", idempotency_key=key,
                                    created_by="owner").id, "old1")
            self.assertEqual(len(q2.all()), 1)
        finally:
            os.unlink(path)

    def test_terminal_archive_recovers_task_quota(self):
        import os, tempfile
        import coordinator.queue as queue_mod
        from coordinator import SQLiteStore
        old_max = queue_mod.MAX_TASKS
        queue_mod.MAX_TASKS = 4
        path = tempfile.mktemp(suffix=".db")
        try:
            q = TaskQueue()
            parent = q.add("Parent", "p", idempotency_key="parent-k",
                           created_by="owner")
            parent.status = TaskStatus.DONE; parent.notified = True
            child = q.add("Child", "p", depends_on=[parent.id])
            pending = q.add("Pending", "p")
            unnotified = q.add("Unnotified", "p")
            unnotified.status = TaskStatus.DONE  # notified still clear
            # at quota: creation is refused
            with self.assertRaises(ValueError):
                q.add("Overflow", "p")
            srv, base = self._srv(
                q, owner_token=self.OWNER,
                worker_tokens={"muse-2": self.W2})
            try:
                # maintenance is owner-only
                code, _ = self._req(base, "/api/maintenance/archive",
                                    {}, self.W2)
                self.assertEqual(code, 403)
                # explicit archive: depended-on parent, pending and
                # notification-pending tasks are all preserved
                code, out = self._req(
                    base, "/api/maintenance/archive",
                    {"task_ids": [parent.id, pending.id,
                                  unnotified.id, "missing"]},
                    self.OWNER)
                self.assertEqual(code, 200)
                self.assertEqual(out["archived"], [])
                self.assertEqual(out["skipped"][parent.id],
                                 "depended_on")
                self.assertEqual(out["skipped"][pending.id],
                                 "not_terminal")
                self.assertEqual(out["skipped"][unnotified.id],
                                 "notification_pending")
                self.assertEqual(out["skipped"]["missing"], "not_found")
                # child finishes + notified: one bulk archive now
                # retires child then parent, quota recovers
                child.status = TaskStatus.DONE; child.notified = True
                code, out = self._req(base, "/api/maintenance/archive",
                                      {"limit": 4}, self.OWNER)
                self.assertEqual(code, 200)
                self.assertEqual(set(out["archived"]),
                                 {parent.id, child.id})
                self.assertEqual((out["active_count"],
                                  out["archived_count"]), (2, 2))
                # archived tasks leave board/counts but stay
                # addressable; their idempotency record still
                # dedups a replay instead of creating a duplicate
                self.assertEqual(q.counts()["done"], 1)  # unnotified
                code, env = self._req(base, "/api/tasks",
                    {"title": "Parent", "prompt": "p",
                     "idempotency_key": "parent-k"}, self.OWNER)
                self.assertEqual((code, env["task"]["id"]),
                                 (200, parent.id))
                self.assertTrue(env["deduplicated"])
                self.assertTrue(env["archived"])
                self.assertEqual(len(q.all()), 2)
                # creation works again after archiving
                code, env = self._req(base, "/api/tasks",
                    {"title": "Fresh", "prompt": "p"}, self.OWNER)
                self.assertEqual(code, 201)
                fresh_id = env["task"]["id"]
                # restore is dependency-ordered and quota-bound:
                # child alone cannot restore over its archived
                # parent; both together can (one slot free: fresh
                # filled one of the two) -- second is quota-skipped
                code, out = self._req(
                    base, "/api/maintenance/unarchive",
                    {"task_ids": [child.id]}, self.OWNER)
                self.assertEqual(out["restored"], [])
                self.assertEqual(out["skipped"][child.id],
                                 "dependency_archived")
                code, out = self._req(
                    base, "/api/maintenance/unarchive",
                    {"task_ids": [child.id, parent.id]}, self.OWNER)
                self.assertEqual(out["restored"], [parent.id])
                self.assertEqual(out["skipped"][child.id], "quota")
                self.assertIsNotNone(q.get_archived(child.id))
                # bad maintenance payloads are 400, nothing moves
                for bad in ({"limit": 0}, {"limit": "10"},
                            {"task_ids": "x"}, {"task_ids": [123]}):
                    code, _ = self._req(
                        base, "/api/maintenance/archive", bad,
                        self.OWNER)
                    self.assertEqual(code, 400, bad)
                code, _ = self._req(base, "/api/maintenance/unarchive",
                                    {}, self.OWNER)
                self.assertEqual(code, 400)
            finally:
                srv.shutdown(); srv.server_close()
            # persistence: archived stays archived (not resurrected
            # active), active stays active, idempotency survives
            store = SQLiteStore(path); store.save(q); store.close()
            q2 = SQLiteStore(path).load()
            self.assertEqual({t.id for t in q2.all()},
                             {parent.id, pending.id, unnotified.id,
                              fresh_id})
            self.assertEqual({t.id for t in q2.archived()},
                             {child.id})
            self.assertEqual(q2.add("Parent", "p",
                                    idempotency_key="parent-k",
                                    created_by="owner").id, parent.id)
            # canceled tasks archive without a notification
            canceled = q2.get(pending.id)
            canceled.status = TaskStatus.CANCELED
            out = q2.archive_terminal(task_ids=[pending.id])
            self.assertEqual(out["archived"], [pending.id])
            out = q2.unarchive_tasks([pending.id])
            self.assertEqual(out["restored"], [pending.id])
        finally:
            queue_mod.MAX_TASKS = old_max
            if os.path.exists(path):
                os.unlink(path)

    def test_ordinary_claim_capabilities_caps_unified_identity_gate(self):
        # /api/claim: capabilities/caps are one declaration under
        # the identity gate; explicit [] never falls back to the
        # registered card or the ceiling; the ceiling-filtered
        # list is what the claim actually uses
        def scenario(body, token, tasks, card=None, identities=None):
            q = TaskQueue()
            if card is not None:
                q.register_worker("muse-2", card, max_concurrency=4)
            made = {}
            for title, req, prio in tasks:
                made[title] = q.add(title, "p",
                                    required_capabilities=req,
                                    priority=prio)
            kw = {"owner_token": self.OWNER}
            if identities:
                kw["worker_tokens"] = identities
            else:
                kw["token"] = self.SHARED
            srv, base = self._srv(q, **kw)
            try:
                code, env = self._req(base, "/api/claim", body, token)
                claimed = env["task"]["title"] if code == 200 else None
                return code, claimed
            finally:
                srv.shutdown(); srv.server_close()
        identity = {"muse-2": {"token": self.W2,
                               "capabilities": ["research"],
                               "max_concurrency": 4}}
        research = [("R", ["research"], 0)]
        # explicit empty via caps: no fallback to old card/ceiling
        self.assertEqual(
            scenario({"caps": []}, self.W2, research,
                     card=["research"], identities=identity),
            (204, None))
        # explicit empty capabilities wins over a caps alias
        self.assertEqual(
            scenario({"capabilities": [], "caps": ["research"]},
                     self.W2, research, card=["research"],
                     identities=identity),
            (204, None))
        # null capabilities + caps alias: filtered caps are used
        # (coding filtered out by the ceiling, research claims
        # despite the higher-priority coding task)
        self.assertEqual(
            scenario({"capabilities": None,
                      "caps": ["research", "coding"]},
                     self.W2,
                     [("C", ["coding"], 10), ("R", ["research"], 0)],
                     card=["coding"], identities=identity),
            (200, "R"))
        # caps entirely outside the ceiling filters to empty:
        # no card fallback
        self.assertEqual(
            scenario({"caps": ["coding"]}, self.W2, research,
                     card=["research"], identities=identity),
            (204, None))
        # omitted declaration takes the ceiling itself
        self.assertEqual(
            scenario({}, self.W2, research, card=["coding"],
                     identities=identity),
            (200, "R"))
        # shared mode (no identity): alias unified the same way,
        # explicit empty does not fall back to the old card
        self.assertEqual(
            scenario({"worker": "muse-2", "capabilities": None,
                      "caps": ["research"]},
                     self.SHARED, research, card=["coding"]),
            (200, "R"))
        self.assertEqual(
            scenario({"worker": "muse-2", "caps": []},
                     self.SHARED, research, card=["research"]),
            (204, None))
        self.assertEqual(
            scenario({"worker": "muse-2"}, self.SHARED, research,
                     card=["research"]),
            (200, "R"))  # both absent: registered card

    def test_failed_notification_not_marked_delivered_and_recovers(self):
        from coordinator import Notifier
        from coordinator.notify import deliver_task_finished
        q = TaskQueue(); t = q.add("T", "p"); t.status = TaskStatus.DONE
        # nothing configured: empty sent list is settled, not failed
        self.assertEqual(Notifier().task_finished_detailed(t),
                         {"configured": [], "sent": [], "failed": [],
                          "skipped": [], "delivered_channels": []})
        self.assertTrue(deliver_task_finished(Notifier(), t))
        # configured channel failing: empty sent list is a failure
        def boom(url, payload, headers=None):
            raise OSError("503")
        bad = Notifier(webhook_url="https://example.com/hook", sender=boom)
        self.assertEqual(bad.task_finished(t), [])
        self.assertEqual(bad.task_finished_detailed(t)["failed"],
                         ["webhook"])
        self.assertFalse(deliver_task_finished(bad, t))
        # partial failure is not confirmed either
        def partial(url, payload, headers=None):
            if "example.com" in url:
                raise OSError("503")
        mixed = Notifier(bark_key="k", webhook_url="https://example.com/h",
                         sender=partial)
        outcome = mixed.task_finished_detailed(t)
        self.assertEqual((outcome["sent"], outcome["failed"]),
                         (["bark"], ["webhook"]))
        self.assertFalse(deliver_task_finished(mixed, t))
        # a custom notifier returning an empty sent list: failure
        class Empty:
            def task_finished(self, task):
                return []
        self.assertFalse(deliver_task_finished(Empty(), t))

        # web flow: failing webhook -> done but un-notified,
        # archive refused, executor replay re-sends once it works
        state = {"fail": True, "attempts": 0}
        def sender(url, payload, headers=None):
            state["attempts"] += 1
            if state["fail"]:
                raise OSError("503")
        q = TaskQueue()
        srv, base = self._srv(q, owner_token=self.OWNER, notifier=Notifier(
            webhook_url="https://example.com/hook", sender=sender))
        try:
            code, env = self._req(base, "/api/tasks",
                                  {"title": "A", "prompt": "p"}, self.OWNER)
            self.assertEqual(code, 201)
            tid = env["task"]["id"]
            code, env = self._req(base, "/api/claim", {"worker": "w"},
                                  self.OWNER)
            self.assertEqual(code, 200)
            msg = {"type": "result", "task_id": tid, "worker": "w",
                   "ok": True, "result": "ok", "idempotency_key": "r1",
                   "claim_id": env["task"]["claim_id"]}
            code, out = self._req(base, "/api/message", msg, self.OWNER)
            self.assertEqual((code, out["status"]), (200, "done"))
            task = q.get(tid)
            self.assertFalse(task.notified)  # failure != delivered
            self.assertTrue(task.notification_recovery_pending)
            code, out = self._req(base, "/api/maintenance/archive",
                                  {"task_ids": [tid]}, self.OWNER)
            self.assertEqual(out["skipped"][tid], "notification_pending")
            # keyed replay while still failing: re-attempts, still
            # un-notified (the old code recorded delivery here)
            replay = {k: v for k, v in msg.items() if k != "claim_id"}
            code, out = self._req(base, "/api/message", replay, self.OWNER)
            self.assertEqual((code, out["deduplicated"]), (200, True))
            self.assertEqual(state["attempts"], 2)
            self.assertFalse(task.notified)
            # channel recovers: claim_id-less, key-less executor
            # replay recovers delivery via the recovery marker
            state["fail"] = False
            code, out = self._req(base, "/api/message",
                                  {"type": "result", "task_id": tid,
                                   "worker": "w", "ok": True,
                                   "result": "ok"}, self.OWNER)
            self.assertEqual(code, 200)
            self.assertTrue(task.notified)
            self.assertFalse(task.notification_recovery_pending)
            code, out = self._req(base, "/api/maintenance/archive",
                                  {"task_ids": [tid]}, self.OWNER)
            self.assertEqual(out["archived"], [tid])
        finally:
            srv.shutdown(); srv.server_close()
        # unconfigured notifier and no notifier at all both settle:
        # archivable straight after the result
        for notifier in (Notifier(), None):
            q = TaskQueue()
            srv, base = self._srv(q, owner_token=self.OWNER,
                                  notifier=notifier)
            try:
                code, env = self._req(base, "/api/tasks",
                                      {"title": "A", "prompt": "p"},
                                      self.OWNER)
                tid = env["task"]["id"]
                code, env = self._req(base, "/api/claim", {"worker": "w"},
                                      self.OWNER)
                code, out = self._req(base, "/api/message",
                    {"type": "result", "task_id": tid, "worker": "w",
                     "ok": True, "result": "ok",
                     "claim_id": env["task"]["claim_id"]}, self.OWNER)
                self.assertEqual(code, 200)
                self.assertTrue(q.get(tid).notified, notifier)
                code, out = self._req(base, "/api/maintenance/archive",
                                      {"task_ids": [tid]}, self.OWNER)
                self.assertEqual(out["archived"], [tid], notifier)
            finally:
                srv.shutdown(); srv.server_close()
        # dispatcher: same rule
        q = TaskQueue(); a = q.add("A", "p")
        Dispatcher(q, lambda task: "ok", notifier=bad).run_all()
        self.assertEqual(a.status, TaskStatus.DONE)
        self.assertFalse(a.notified)
        self.assertTrue(a.notification_recovery_pending)
        q = TaskQueue(); a = q.add("A", "p")
        Dispatcher(q, lambda task: "ok").run_all()
        self.assertTrue(a.notified)  # no channel: settled

    def test_unarchive_quota_order_by_dependency_round(self):
        import coordinator.queue as queue_mod
        # [A, B, C], B depends on A, two slots: the shared rule
        # restores round 1 (A, C) and quota-skips B -- both hubs
        q = TaskQueue()
        a = q.add("A", "p"); b = q.add("B", "p", depends_on=[a.id])
        c = q.add("C", "p")
        for task in (a, b, c):
            task.status = TaskStatus.DONE; task.notified = True
        q.archive_terminal()
        self.assertEqual(len(q.archived()), 3)
        q.add("F1", "p"); q.add("F2", "p")
        old_max = queue_mod.MAX_TASKS
        queue_mod.MAX_TASKS = 4  # exactly two free slots
        try:
            out = q.unarchive_tasks([a.id, b.id, c.id])
        finally:
            queue_mod.MAX_TASKS = old_max
        self.assertEqual(out["restored"], [a.id, c.id])
        self.assertEqual(out["skipped"], {b.id: "quota"})
        self.assertEqual((out["active_count"], out["archived_count"]),
                         (4, 1))
        # deeper chain: D depends on B; three slots restore
        # A, C (round 1) then B (round 2), D quota-skipped
        q = TaskQueue()
        a = q.add("A", "p"); b = q.add("B", "p", depends_on=[a.id])
        c = q.add("C", "p"); d = q.add("D", "p", depends_on=[b.id])
        for task in (a, b, c, d):
            task.status = TaskStatus.DONE; task.notified = True
        q.archive_terminal()
        q.add("F1", "p")
        queue_mod.MAX_TASKS = 4  # three free slots
        try:
            out = q.unarchive_tasks([a.id, b.id, c.id, d.id])
        finally:
            queue_mod.MAX_TASKS = old_max
        self.assertEqual(out["restored"], [a.id, c.id, b.id])
        self.assertEqual(out["skipped"], {d.id: "quota"})

    def test_cascade_failed_archivable_undelivered_still_blocked(self):
        from coordinator import SQLiteStore
        q = TaskQueue()
        a = q.add("A", "p"); b = q.add("B", "p", depends_on=[a.id])
        c = q.add("C", "p", depends_on=[b.id])
        q.cancel_task(a.id, reason="owner stop")
        self.assertEqual((b.status, c.status),
                         (TaskStatus.FAILED, TaskStatus.FAILED))
        # explicitly no notification owed: settled, archivable,
        # and no longer blocking the parent either
        self.assertTrue(b.notified and c.notified)
        self.assertFalse(b.notification_recovery_pending)
        out = q.archive_terminal(task_ids=[a.id, b.id, c.id])
        self.assertEqual(set(out["archived"]), {a.id, b.id, c.id})
        self.assertEqual(out["skipped"], {})
        # genuinely undelivered executor notifications still block
        q = TaskQueue()
        done = q.add("Done", "p"); done.status = TaskStatus.DONE
        done.claimed_by = "w"  # notified clear
        failed = q.add("Failed", "p"); failed.status = TaskStatus.FAILED
        failed.claimed_by = "w"; failed.error = "boom"
        out = q.archive_terminal(task_ids=[done.id, failed.id])
        self.assertEqual(out["archived"], [])
        self.assertEqual(out["skipped"],
                         {done.id: "notification_pending",
                          failed.id: "notification_pending"})
        # stored pre-fix cascade row settles on load; a stored
        # executor failure (claimed_by kept) does not
        store = SQLiteStore(":memory:")
        q = TaskQueue()
        old = q.add("OldCascade", "p"); old.status = TaskStatus.FAILED
        old.error = "dependency abc canceled"; old.claimed_by = ""
        old.notified = False
        exec_failed = q.add("ExecFailed", "p")
        exec_failed.status = TaskStatus.FAILED
        exec_failed.error = "dependency abc canceled"
        exec_failed.claimed_by = "w"; exec_failed.notified = False
        store.save(q)
        q2 = store.load()
        self.assertTrue(q2.get(old.id).notified)
        self.assertEqual(q2.archive_terminal(
            task_ids=[old.id])["archived"], [old.id])
        self.assertFalse(q2.get(exec_failed.id).notified)
        self.assertEqual(q2.archive_terminal(
            task_ids=[exec_failed.id])["skipped"],
            {exec_failed.id: "notification_pending"})
        store.close()
        # dispatcher deadlocks (missing dep / cycle) settle too
        q = TaskQueue(); orphan = q.add("Orphan", "p",
                                        depends_on=["missing"])
        Dispatcher(q, lambda task: "ok").run_all()
        self.assertEqual(orphan.status, TaskStatus.FAILED)
        self.assertTrue(orphan.notified)
        q = TaskQueue()
        y = q.add("Y", "p"); x = q.add("X", "p", depends_on=[y.id])
        y.depends_on = [x.id]
        Dispatcher(q, lambda task: "ok").run_all()
        self.assertEqual((x.status, y.status),
                         (TaskStatus.FAILED, TaskStatus.FAILED))
        self.assertTrue(x.notified and y.notified)
        self.assertEqual(set(q.archive_terminal()["archived"]),
                         {x.id, y.id})

    def test_create_depending_on_archived_refused_until_restored(self):
        q = TaskQueue()
        a = q.add("A", "p", idempotency_key="a-k", created_by="owner")
        a.status = TaskStatus.DONE; a.notified = True
        q.archive_terminal(task_ids=[a.id])
        # create replay of the archived original still dedups
        self.assertEqual(q.add("A", "p", idempotency_key="a-k",
                               created_by="owner").id, a.id)
        # new dependent on the archived parent: refused, with the
        # remedy named; nothing stored, key not consumed
        with self.assertRaises(ValueError) as ctx:
            q.add("B", "p", depends_on=[a.id], idempotency_key="b-k",
                  created_by="owner")
        self.assertIn("archived", str(ctx.exception))
        self.assertIn("restore", str(ctx.exception))
        self.assertEqual(len(q.all()), 0)
        q.unarchive_tasks([a.id])
        b = q.add("B", "p", depends_on=[a.id], idempotency_key="b-k",
                  created_by="owner")
        self.assertEqual(b.status, TaskStatus.PENDING)
        self.assertEqual(q.claim_next("w").id, b.id)  # gate satisfied
        # web: 400 with the same remedy, 201 after restore
        q = TaskQueue()
        a = q.add("A", "p"); a.status = TaskStatus.DONE; a.notified = True
        q.archive_terminal(task_ids=[a.id])
        srv, base = self._srv(q, owner_token=self.OWNER)
        try:
            code, out = self._req(base, "/api/tasks",
                {"title": "B", "prompt": "p", "depends_on": [a.id]},
                self.OWNER)
            self.assertEqual(code, 400)
            self.assertIn("archived", out["error"])
            self.assertIn("restore", out["error"])
            self.assertEqual(len(q.all()), 0)
            code, out = self._req(base, "/api/maintenance/unarchive",
                                  {"task_ids": [a.id]}, self.OWNER)
            self.assertEqual(out["restored"], [a.id])
            code, env = self._req(base, "/api/tasks",
                {"title": "B", "prompt": "p", "depends_on": [a.id]},
                self.OWNER)
            self.assertEqual(code, 201)
        finally:
            srv.shutdown(); srv.server_close()

    def test_store_heartbeat_skips_archive_and_no_giant_sql(self):
        import os, sqlite3, tempfile
        from coordinator import SQLiteStore
        from coordinator.queue import Task
        path = tempfile.mktemp(suffix=".db")
        try:
            store = SQLiteStore(path)
            if hasattr(store._db, "setlimit"):
                # far below the archive size: one NOT IN (all ids)
                # statement would now fail outright
                store._db.setlimit(
                    sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 100)
            q = TaskQueue()
            archived_ids = []
            for i in range(30):
                task = q.add(f"Old{i}", "p")
                task.status = TaskStatus.DONE; task.notified = True
                task.result = "x" * 4000
                archived_ids.append(task.id)
            q.archive_terminal(limit=30)
            active = q.add("Active", "p")
            q.register_worker("w")
            store.save(q)
            statements = []
            store._db.set_trace_callback(statements.append)
            # heartbeat-only save: active task + worker move on,
            # the archive must not be rewritten at all
            active.heartbeat_at = time.time()
            q.touch_worker("w")
            store.save(q)
            archived_writes = [s for s in statements
                               if "archived_tasks" in s
                               and not s.lstrip().upper().startswith(
                                   "SELECT")]
            self.assertEqual(archived_writes, [])
            self.assertFalse(any("NOT IN" in s.upper()
                                 for s in statements))
            # one modified archived row: exactly one upsert
            statements.clear()
            q.get_archived(archived_ids[0]).created_by = "owner"
            store.save(q)
            inserts = [s for s in statements
                       if "INSERT" in s.upper()
                       and "archived_tasks" in s]
            self.assertEqual(len(inserts), 1)
            # moves persist both ways in the same transaction
            statements.clear()
            q.unarchive_tasks([archived_ids[1]])
            store.save(q)
            q2 = store.load()
            self.assertIsNotNone(q2.get(archived_ids[1]))
            self.assertIsNone(q2.get_archived(archived_ids[1]))
            self.assertEqual(len(q2.archived()), 29)
            q.archive_terminal(task_ids=[archived_ids[1]])
            store.save(q)
            q2 = store.load()
            self.assertIsNotNone(q2.get_archived(archived_ids[1]))
            self.assertEqual(len(q2.archived()), 30)
            # archive far past the variable limit: saves and
            # difference-set deletes keep working
            for i in range(1500):
                task = Task(title=f"Bulk{i}", prompt="p",
                            status=TaskStatus.DONE, notified=True,
                            result="y" * 200)
                q._archived[task.id] = task
            statements.clear()
            store.save(q)   # 1530 archived ids, limit is 100 vars
            store.save(q)   # heartbeat again: still no archive writes
            archived_writes = [s for s in statements
                               if "archived_tasks" in s
                               and not s.lstrip().upper().startswith(
                                   "SELECT")]
            # first save inserts the 1500 new rows; second adds none
            self.assertEqual(len(archived_writes), 1500)
            self.assertFalse(any("NOT IN" in s.upper()
                                 for s in statements))
            bulk_ids = [tid for tid in q._archived
                        if tid not in archived_ids]
            for tid in bulk_ids[:750]:
                del q._archived[tid]
            store.save(q)
            q2 = store.load()
            self.assertEqual(len(q2.archived()), 30 + 750)
            store._db.set_trace_callback(None)
            store.close()
        finally:
            if os.path.exists(path):
                os.unlink(path)

    def test_web_archive_persist_failure_rolls_back_counts_snapshot(self):
        class FlakyStore:
            def __init__(self):
                self.fail_next = False
                self.saves = 0
            def save(self, queue):
                self.saves += 1
                if self.fail_next:
                    self.fail_next = False
                    raise OSError("disk full")
        q = TaskQueue()
        a = q.add("A", "p"); a.status = TaskStatus.DONE; a.notified = True
        store = FlakyStore()
        srv, base = self._srv(q, owner_token=self.OWNER, store=store)
        # counts must come from the move's critical section, not
        # separate all()/archived() reads after it
        reads = []
        real_all, real_archived = q.all, q.archived
        q.all = lambda: reads.append("all") or real_all()
        q.archived = lambda: reads.append("archived") or real_archived()
        try:
            store.fail_next = True
            code, out = self._req(base, "/api/maintenance/archive",
                                  {"task_ids": [a.id]}, self.OWNER)
            self.assertEqual(code, 500)
            # memory move rolled back exactly: still active, no
            # archive event recorded
            self.assertIsNone(q.get_archived(a.id))
            self.assertIn(a.id, {t.id for t in real_all()})
            self.assertEqual([e for e in q.events(task_id=a.id)
                              if e["type"] == "task_archived"], [])
            # retry after recovery performs AND reports the move
            code, out = self._req(base, "/api/maintenance/archive",
                                  {"task_ids": [a.id]}, self.OWNER)
            self.assertEqual(code, 200)
            self.assertEqual(out["archived"], [a.id])
            self.assertEqual((out["active_count"], out["archived_count"]),
                             (0, 1))
            # repeat after success: already_archived, same counts
            code, out = self._req(base, "/api/maintenance/archive",
                                  {"task_ids": [a.id]}, self.OWNER)
            self.assertEqual(out["archived"], [])
            self.assertEqual(out["skipped"], {a.id: "already_archived"})
            self.assertEqual((out["active_count"], out["archived_count"]),
                             (0, 1))
            # unarchive failure rolls back the same way
            store.fail_next = True
            code, out = self._req(base, "/api/maintenance/unarchive",
                                  {"task_ids": [a.id]}, self.OWNER)
            self.assertEqual(code, 500)
            self.assertIsNotNone(q.get_archived(a.id))
            self.assertEqual([e for e in q.events(task_id=a.id)
                              if e["type"] == "task_unarchived"], [])
            code, out = self._req(base, "/api/maintenance/unarchive",
                                  {"task_ids": [a.id]}, self.OWNER)
            self.assertEqual(code, 200)
            self.assertEqual(out["restored"], [a.id])
            self.assertEqual((out["active_count"], out["archived_count"]),
                             (1, 0))
            self.assertEqual(reads, [])  # no post-move list reads
        finally:
            del q.all, q.archived
            srv.shutdown(); srv.server_close()

    def test_store_failed_save_rolls_back_archive_move_and_cache(self):
        import os, sqlite3, tempfile
        from coordinator import SQLiteStore
        path = tempfile.mktemp(suffix=".db")
        try:
            store = SQLiteStore(path)
            q = TaskQueue()
            a = q.add("A", "p"); a.status = TaskStatus.DONE
            a.notified = True
            store.save(q)
            # fail the save AFTER the archive move is written, at
            # the workers upsert: the whole transaction (move
            # included) must roll back, and the hash cache must
            # still describe the rolled-back DB so the retry
            # writes the move instead of believing it landed
            store._db.execute(
                "CREATE TRIGGER fail_workers BEFORE INSERT ON workers "
                "BEGIN SELECT RAISE(ABORT, 'boom'); END")
            q.register_worker("w")
            q.archive_terminal(task_ids=[a.id])
            with self.assertRaises(sqlite3.Error):
                store.save(q)
            # verify via a separate store so this store's hash
            # cache is exactly what the retry below exercises
            verify = SQLiteStore(path)
            q2 = verify.load()
            self.assertIsNone(q2.get_archived(a.id))  # move not on disk
            self.assertIn(a.id, {t.id for t in q2.all()})
            verify.close()
            store._db.execute("DROP TRIGGER fail_workers")
            store.save(q)  # retry: move + worker land together
            q2 = store.load()
            self.assertIsNotNone(q2.get_archived(a.id))
            self.assertEqual([w["name"] for w in q2.workers()], ["w"])
            store.close()
        finally:
            if os.path.exists(path):
                os.unlink(path)

    @staticmethod
    def _terminal_cycle(q, names=("A", "B")):
        tasks = [q.add(names[0], "p")]
        for name in names[1:]:
            tasks.append(q.add(name, "p", depends_on=[tasks[-1].id]))
        tasks[0].depends_on = [tasks[-1].id]
        for task in tasks:
            task.status = TaskStatus.FAILED
            task.error = "dependency cycle"
            task.notified = True
        return tasks

    def test_archive_cycle_limit_atomic_unit(self):
        # a cycle that does not fit the limit is skipped WHOLE:
        # truncating it would strand the remaining member(s)
        # depending on an archived task
        q = TaskQueue()
        a, b = self._terminal_cycle(q)
        out = q.archive_terminal(limit=1, task_ids=[a.id, b.id])
        self.assertEqual(out["archived"], [])
        self.assertEqual(out["skipped"],
                         {a.id: "limit", b.id: "limit"})
        self.assertEqual({t.id for t in q.all()}, {a.id, b.id})
        self.assertEqual(q.archived(), [])
        out = q.archive_terminal(limit=2, task_ids=[a.id, b.id])
        self.assertEqual(out["archived"], [a.id, b.id])
        self.assertEqual(out["skipped"], {})

        # the cycle is one unit in candidate order: a later
        # independent task must not steal the quota the earlier
        # cycle needs (explicit order and bulk oldest-first)
        q = TaskQueue()
        a, b = self._terminal_cycle(q)
        d = q.add("D", "p"); d.status = TaskStatus.DONE
        d.notified = True
        out = q.archive_terminal(limit=2, task_ids=[a.id, b.id, d.id])
        self.assertEqual(out["archived"], [a.id, b.id])
        self.assertEqual(out["skipped"], {d.id: "limit"})
        q = TaskQueue()
        a, b = self._terminal_cycle(q)
        d = q.add("D", "p"); d.status = TaskStatus.DONE
        d.notified = True
        a.finished_at, b.finished_at, d.finished_at = 100.0, 101.0, 200.0
        out = q.archive_terminal(limit=2)
        self.assertEqual(out["archived"], [a.id, b.id])
        self.assertIsNone(q.get_archived(d.id))

        # two cycles: the oversized first cycle is skipped whole
        # and the smaller later cycle still archives
        q = TaskQueue()
        big = self._terminal_cycle(q, ("A", "B", "C"))
        small = self._terminal_cycle(q, ("X", "Y"))
        out = q.archive_terminal(
            limit=2, task_ids=[t.id for t in big + small])
        self.assertEqual(out["archived"], [t.id for t in small])
        self.assertEqual(out["skipped"],
                         {t.id: "limit" for t in big})

        # a downstream dependent must archive before the cycle,
        # so cycle+dependent is the closure that must fit; when
        # it does not, the dependent alone may still archive and
        # the cycle stays whole
        q = TaskQueue()
        a, b = self._terminal_cycle(q)
        c = q.add("C", "p", depends_on=[a.id])
        c.status = TaskStatus.DONE; c.notified = True
        out = q.archive_terminal(limit=2, task_ids=[a.id, b.id, c.id])
        self.assertEqual(out["archived"], [c.id])
        self.assertEqual(out["skipped"],
                         {a.id: "limit", b.id: "limit"})
        out = q.archive_terminal(limit=1, task_ids=[a.id, b.id])
        self.assertEqual(out["archived"], [])
        out = q.archive_terminal(limit=2, task_ids=[a.id, b.id])
        self.assertEqual(out["archived"], [a.id, b.id])

        # an active dependent outside the cycle still blocks it
        # however large the limit, and a self-loop is a unit of 1
        q = TaskQueue()
        a, b = self._terminal_cycle(q)
        q.add("Pending", "p", depends_on=[a.id])
        out = q.archive_terminal(limit=10, task_ids=[a.id, b.id])
        self.assertEqual(out["archived"], [])
        self.assertEqual(out["skipped"],
                         {a.id: "depended_on", b.id: "depended_on"})
        q = TaskQueue()
        s = q.add("S", "p"); s.depends_on = [s.id]
        s.status = TaskStatus.FAILED; s.notified = True
        out = q.archive_terminal(limit=1, task_ids=[s.id])
        self.assertEqual(out["archived"], [s.id])

        # a parent of a cycle archives only with/after the whole
        # cycle: limit 2 takes the cycle, limit 3 takes all three
        def parent_cycle():
            q = TaskQueue()
            p = q.add("P", "p")
            a = q.add("A", "p", depends_on=[p.id])
            b = q.add("B", "p", depends_on=[a.id])
            a.depends_on = [p.id, b.id]
            for task in (p, a, b):
                task.status = TaskStatus.FAILED; task.notified = True
            return q, p, a, b
        q, p, a, b = parent_cycle()
        out = q.archive_terminal(limit=2, task_ids=[p.id, a.id, b.id])
        self.assertEqual(out["archived"], [a.id, b.id])
        self.assertEqual(out["skipped"], {p.id: "limit"})
        q, p, a, b = parent_cycle()
        out = q.archive_terminal(limit=3, task_ids=[p.id, a.id, b.id])
        self.assertEqual(out["archived"], [a.id, b.id, p.id])

    def test_unarchive_cycle_atomic_same_batch(self):
        import coordinator.queue as queue_mod
        # the complete cycle in one batch restores atomically;
        # half a cycle stays blocked by its archived partner
        q = TaskQueue()
        a, b = self._terminal_cycle(q)
        q.archive_terminal(task_ids=[a.id, b.id])
        out = q.unarchive_tasks([a.id])
        self.assertEqual(out["restored"], [])
        self.assertEqual(out["skipped"], {a.id: "dependency_archived"})
        out = q.unarchive_tasks([b.id, a.id])
        self.assertEqual(out["restored"], [b.id, a.id])
        self.assertEqual(out["skipped"], {})

        # an archived dependency OUTSIDE the batch still blocks
        # the whole cycle; including it restores it first (round 1)
        # and the cycle after it (round 2)
        q = TaskQueue()
        x = q.add("X", "p")
        a = q.add("A", "p", depends_on=[x.id])
        b = q.add("B", "p", depends_on=[a.id])
        a.depends_on = [x.id, b.id]
        for task in (x, a, b):
            task.status = TaskStatus.FAILED; task.notified = True
        q.archive_terminal(task_ids=[x.id, a.id, b.id])
        self.assertEqual(len(q.archived()), 3)
        out = q.unarchive_tasks([a.id, b.id])
        self.assertEqual(out["restored"], [])
        self.assertEqual(out["skipped"],
                         {a.id: "dependency_archived",
                          b.id: "dependency_archived"})
        out = q.unarchive_tasks([a.id, b.id, x.id])
        self.assertEqual(out["restored"], [x.id, a.id, b.id])
        self.assertEqual(out["skipped"], {})

        # quota is atomic for the cycle too: one free slot skips
        # the whole 2-cycle (reason quota, not dependency_archived)
        # and restores the independent task instead; a dependent
        # of the skipped cycle stays dependency_archived
        q = TaskQueue()
        a, b = self._terminal_cycle(q)
        c = q.add("C", "p"); c.status = TaskStatus.DONE
        c.notified = True
        d = q.add("D", "p", depends_on=[a.id])
        d.status = TaskStatus.DONE; d.notified = True
        q.archive_terminal()
        self.assertEqual(len(q.archived()), 4)
        for name in ("F1", "F2", "F3"):
            q.add(name, "p")
        old_max = queue_mod.MAX_TASKS
        queue_mod.MAX_TASKS = 4  # exactly one free slot
        try:
            out = q.unarchive_tasks([d.id, a.id, b.id, c.id])
        finally:
            queue_mod.MAX_TASKS = old_max
        self.assertEqual(out["restored"], [c.id])
        self.assertEqual(out["skipped"],
                         {a.id: "quota", b.id: "quota",
                          d.id: "dependency_archived"})
        # two slots take the cycle as one unit, dependent quota-
        # skipped in the next round
        q = TaskQueue()
        a, b = self._terminal_cycle(q)
        d = q.add("D", "p", depends_on=[a.id])
        d.status = TaskStatus.DONE; d.notified = True
        q.archive_terminal()
        q.add("Filler", "p")
        queue_mod.MAX_TASKS = 3  # exactly two free slots
        try:
            out = q.unarchive_tasks([d.id, a.id, b.id])
        finally:
            queue_mod.MAX_TASKS = old_max
        self.assertEqual(out["restored"], [a.id, b.id])
        self.assertEqual(out["skipped"], {d.id: "quota"})

        # self-loop restores as a unit of one
        q = TaskQueue()
        s = q.add("S", "p"); s.depends_on = [s.id]
        s.status = TaskStatus.FAILED; s.notified = True
        q.archive_terminal(task_ids=[s.id])
        out = q.unarchive_tasks([s.id])
        self.assertEqual(out["restored"], [s.id])

    def test_owner_retry_notifications_without_client_replay(self):
        import os, tempfile
        from coordinator import Notifier, SQLiteStore
        state = {"fail": True, "attempts": 0}
        def sender(url, payload, headers=None):
            state["attempts"] += 1
            if state["fail"]:
                raise OSError("503")
        q = TaskQueue()
        done = q.add("Done", "p"); done.status = TaskStatus.DONE
        done.result = "ok"; done.claimed_by = "w"
        done.finished_at = 100.0
        failed = q.add("Failed", "p"); failed.status = TaskStatus.FAILED
        failed.error = "boom"; failed.claimed_by = "w"
        failed.finished_at = 200.0
        settled = q.add("Settled", "p")
        settled.status = TaskStatus.DONE; settled.notified = True
        pending = q.add("Pending", "p")
        canceled = q.add("Canceled", "p")
        canceled.status = TaskStatus.CANCELED
        before = {t.id: (t.status, t.result, t.error, t.finished_at,
                         t.retries, t.claimed_by)
                  for t in (done, failed)}
        path = tempfile.mktemp(suffix=".db")
        store = SQLiteStore(path)
        srv, base = self._srv(
            q, store=store, owner_token=self.OWNER,
            worker_tokens={"muse-2": self.W2},
            notifier=Notifier(webhook_url="https://example.com/hook",
                              sender=sender))
        try:
            # owner-only: a worker token cannot trigger resends
            code, _ = self._req(
                base, "/api/maintenance/retry-notifications",
                {}, self.W2)
            self.assertEqual(code, 403)
            self.assertEqual(state["attempts"], 0)
            # explicit retry while the channel is down: only the
            # undelivered terminal tasks are attempted, failures
            # stay pending, terminal state is untouched
            code, out = self._req(
                base, "/api/maintenance/retry-notifications",
                {"task_ids": [done.id, failed.id, settled.id,
                              pending.id, canceled.id, "missing"]},
                self.OWNER)
            self.assertEqual(code, 200)
            self.assertEqual(out["delivered"], [])
            self.assertEqual(out["failed"], [done.id, failed.id])
            self.assertEqual(out["retried"], [done.id, failed.id])
            self.assertEqual(out["skipped"],
                             {settled.id: "already_notified",
                              pending.id: "not_terminal",
                              canceled.id: "notification_not_required",
                              "missing": "not_found"})
            self.assertEqual(out["pending_count"], 2)
            self.assertFalse(done.notified)
            self.assertTrue(done.notification_recovery_pending)
            # channel recovers: bulk retry (no task_ids, no client
            # replay, no claim_id/key) delivers oldest first
            state["fail"] = False
            code, out = self._req(
                base, "/api/maintenance/retry-notifications",
                {}, self.OWNER)
            self.assertEqual(code, 200)
            self.assertEqual(out["delivered"], [done.id, failed.id])
            self.assertEqual(out["failed"], [])
            self.assertEqual(out["pending_count"], 0)
            self.assertTrue(done.notified and failed.notified)
            self.assertFalse(done.notification_recovery_pending)
            for task in (done, failed):
                self.assertEqual(
                    (task.status, task.result, task.error,
                     task.finished_at, task.retries, task.claimed_by),
                    before[task.id])  # retry changed no terminal state
            # delivered notifications are never resent, bulk or explicit
            attempts = state["attempts"]
            code, out = self._req(
                base, "/api/maintenance/retry-notifications",
                {}, self.OWNER)
            self.assertEqual((out["delivered"], out["failed"]), ([], []))
            code, out = self._req(
                base, "/api/maintenance/retry-notifications",
                {"task_ids": [done.id]}, self.OWNER)
            self.assertEqual(out["skipped"],
                             {done.id: "already_notified"})
            self.assertEqual(state["attempts"], attempts)
            # now archivable, and the delivered flag persisted
            code, out = self._req(base, "/api/maintenance/archive",
                                  {"task_ids": [done.id, failed.id]},
                                  self.OWNER)
            self.assertEqual(set(out["archived"]), {done.id, failed.id})
            q2 = store.load()
            self.assertTrue(q2.get(done.id).notified)
            code, out = self._req(
                base, "/api/maintenance/retry-notifications",
                {"task_ids": [done.id]}, self.OWNER)
            self.assertEqual(out["skipped"], {done.id: "archived"})
            # bad payloads are 400 and attempt nothing
            for bad in ({"task_ids": "x"}, {"task_ids": [123]},
                        {"limit": 0}, {"limit": "2"}):
                code, _ = self._req(
                    base, "/api/maintenance/retry-notifications",
                    bad, self.OWNER)
                self.assertEqual(code, 400, bad)
            self.assertEqual(state["attempts"], attempts)
        finally:
            srv.shutdown(); srv.server_close(); store.close()
            if os.path.exists(path):
                os.unlink(path)

        # limit caps a bulk retry oldest-first; an in-flight
        # notification is skipped, not double-sent
        sent = []
        q = TaskQueue()
        first = q.add("First", "p"); first.status = TaskStatus.DONE
        first.finished_at = 100.0
        second = q.add("Second", "p"); second.status = TaskStatus.DONE
        second.finished_at = 200.0
        srv, base = self._srv(
            q, owner_token=self.OWNER,
            notifier=Notifier(
                webhook_url="https://example.com/hook",
                sender=lambda url, payload, headers=None:
                    sent.append(payload["task_id"])))
        try:
            snap = q.claim_notification(second.id)
            self.assertIsNotNone(snap)
            code, out = self._req(
                base, "/api/maintenance/retry-notifications",
                {"task_ids": [second.id]}, self.OWNER)
            self.assertEqual(out["skipped"], {second.id: "in_progress"})
            self.assertEqual(sent, [])
            q.release_notification(second.id)
            code, out = self._req(
                base, "/api/maintenance/retry-notifications",
                {"limit": 1}, self.OWNER)
            self.assertEqual(out["delivered"], [first.id])
            self.assertEqual(out["pending_count"], 1)
            code, out = self._req(
                base, "/api/maintenance/retry-notifications",
                {}, self.OWNER)
            self.assertEqual(out["delivered"], [second.id])
            self.assertEqual(sent, [first.id, second.id])
        finally:
            srv.shutdown(); srv.server_close()

        # no channel configured: retry settles (nothing sent, not
        # reported as delivered) so archiving unblocks
        q = TaskQueue()
        task = q.add("T", "p"); task.status = TaskStatus.DONE
        srv, base = self._srv(q, owner_token=self.OWNER)
        try:
            code, out = self._req(
                base, "/api/maintenance/retry-notifications",
                {}, self.OWNER)
            self.assertEqual(code, 200)
            self.assertEqual(out["settled"], [task.id])
            self.assertEqual(out["delivered"], [])
            self.assertTrue(task.notified)
            code, out = self._req(base, "/api/maintenance/archive",
                                  {"task_ids": [task.id]}, self.OWNER)
            self.assertEqual(out["archived"], [task.id])
        finally:
            srv.shutdown(); srv.server_close()

        # persistence failure after a real send: the send cannot
        # be rolled back, so the response is 500 with the outcome
        # (never a clean success the disk does not have); the
        # in-memory flag still prevents a same-process resend.
        # The next retry RE-SAVES the completion instead of
        # skipping it as already_notified, and reports the
        # recovery only once that commit succeeds.
        class FailingStore:
            fail = True
            saves = 0
            def save(self, queue):
                FailingStore.saves += 1
                if FailingStore.fail:
                    raise OSError("disk full")
        sent = []
        q = TaskQueue()
        task = q.add("T", "p"); task.status = TaskStatus.DONE
        srv, base = self._srv(
            q, store=FailingStore(), owner_token=self.OWNER,
            notifier=Notifier(
                webhook_url="https://example.com/hook",
                sender=lambda url, payload, headers=None:
                    sent.append(payload["task_id"])))
        try:
            code, out = self._req(
                base, "/api/maintenance/retry-notifications",
                {}, self.OWNER)
            self.assertEqual(code, 500)
            self.assertFalse(out["ok"])
            self.assertEqual(out["delivered"], [task.id])
            self.assertEqual(out["persistence_pending"], [task.id])
            self.assertIn("persistence failed", out["error"])
            self.assertEqual(sent, [task.id])
            # still failing: the retry attempts the re-save (not a
            # resend, not an already_notified skip) and withholds
            # the recovered report until the commit lands
            saves = FailingStore.saves
            code, out = self._req(
                base, "/api/maintenance/retry-notifications",
                {"task_ids": [task.id]}, self.OWNER)
            self.assertEqual(code, 500)
            self.assertFalse(out["ok"])
            self.assertEqual(out["retried"], [task.id])
            self.assertEqual(out["delivered"], [])
            self.assertEqual(out["skipped"], {})
            self.assertEqual(out["persistence_pending"], [task.id])
            self.assertGreater(FailingStore.saves, saves)
            self.assertEqual(sent, [task.id])  # no same-process resend
            # disk recovers: bulk retry re-saves and only now
            # reports the recovery; still no resend
            FailingStore.fail = False
            code, out = self._req(
                base, "/api/maintenance/retry-notifications",
                {}, self.OWNER)
            self.assertEqual(code, 200)
            self.assertTrue(out["ok"])
            self.assertEqual(out["retried"], [task.id])
            self.assertEqual(out["delivered"], [task.id])
            self.assertEqual(out["persistence_pending"], [])
            self.assertEqual(sent, [task.id])
            # committed at last: further retries are plain skips
            code, out = self._req(
                base, "/api/maintenance/retry-notifications",
                {"task_ids": [task.id]}, self.OWNER)
            self.assertEqual(out["skipped"],
                             {task.id: "already_notified"})
            self.assertEqual(sent, [task.id])
        finally:
            srv.shutdown(); srv.server_close()

    def test_jwt_scan_linear_and_size_before_scan(self):
        import time as _time
        from coordinator.protocol import contains_secret, validate_result
        # a real JWT shape is still caught
        jwt = "eyJ" + "a" * 20 + "." + "b" * 20 + "." + "c" * 20
        self.assertTrue(contains_secret("leaked " + jwt))
        # crafted near-miss: long eyJ segment run, no third segment.
        # The old backtracking pattern retried segment lengths
        # quadratically; possessive segments scan linearly.
        evil = "eyJ" + "a" * 200000 + "." + "b" * 200000 + "!"
        start = _time.monotonic()
        self.assertFalse(contains_secret(evil))
        self.assertLess(_time.monotonic() - start, 2.0)
        # size before scan: an oversize payload is refused by the
        # size bound even when it also carries a credential. A
        # huge int is never stringified to measure it: under the
        # shared JS metering rule (round 17 #2) it is past the
        # double range and meters as "null", exactly as the
        # Worker's JSON.parse + JSON.stringify sees it, so it
        # is not an oversize payload on either hub.
        q = TaskQueue(); t = q.add("T", "p")
        reason = validate_result(t, {"ok": True,
                                     "result": jwt + "x" * 60000})
        self.assertIn("50 KB", reason)
        reason = validate_result(t, {"ok": True,
                                     "result": 10 ** 60000})
        self.assertIsNone(reason)
        # in-cap credential still gets the credential reason
        reason = validate_result(t, {"ok": True, "result": jwt})
        self.assertIn("credential", reason)

    def test_huge_quota_integers_are_400_not_dropped(self):
        q = TaskQueue()
        huge = 10 ** 400
        for kwargs in ({"weekly_free_quota_percent": huge},
                       {"weekly_free_quota_percent": -huge},
                       {"weekly_free_quota_resets_at": huge},
                       {"weekly_free_quota_percent": 50,
                        "weekly_free_quota_resets_at": huge}):
            with self.assertRaises(ValueError, msg=str(kwargs)[:40]):
                q.register_worker("w", **kwargs)
            with self.assertRaises(ValueError, msg=str(kwargs)[:40]):
                q.claim_next("w", **kwargs)
            with self.assertRaises(ValueError, msg=str(kwargs)[:40]):
                q.claim_task("x", "w", **kwargs)
        # web: 400 response, connection intact, nothing registered
        srv, base = self._srv(q, owner_token=self.OWNER)
        try:
            code, _ = self._req(base, "/api/workers",
                {"worker": "w", "weekly_free_quota_percent": huge},
                self.OWNER)
            self.assertEqual(code, 400)
            code, _ = self._req(base, "/api/claim",
                {"worker": "w", "weekly_free_quota_resets_at": huge},
                self.OWNER)
            self.assertEqual(code, 400)
            self.assertIsNone(q.get_worker("w"))
        finally:
            srv.shutdown(); srv.server_close()

    def test_notification_retry_skips_delivered_channels(self):
        import os, tempfile
        from coordinator import Notifier, SQLiteStore
        attempts = []
        state = {"webhook_down": True}
        def sender(url, payload, headers=None):
            channel = "webhook" if "example.com" in url else "bark"
            attempts.append(channel)
            if channel == "webhook" and state["webhook_down"]:
                raise OSError("503")
        q = TaskQueue()
        task = q.add("T", "p"); task.status = TaskStatus.DONE
        task.result = "ok"; task.claimed_by = "w"
        path = tempfile.mktemp(suffix=".db")
        store = SQLiteStore(path)
        srv, base = self._srv(
            q, store=store, owner_token=self.OWNER,
            notifier=Notifier(bark_key="k",
                              webhook_url="https://example.com/hook",
                              sender=sender))
        try:
            # partial failure: bark delivered, webhook owed;
            # not notified until every channel settles
            code, out = self._req(
                base, "/api/maintenance/retry-notifications",
                {}, self.OWNER)
            self.assertEqual((code, out["failed"]), (200, [task.id]))
            self.assertEqual(attempts, ["bark", "webhook"])
            self.assertFalse(task.notified)
            self.assertEqual(task.notification_delivered_channels,
                             ["bark"])
            # channel record persists across a reload
            q2 = store.load()
            self.assertEqual(
                q2.get(task.id).notification_delivered_channels,
                ["bark"])
            self.assertFalse(q2.get(task.id).notified)
            # retry while still down: bark is NOT re-sent
            code, out = self._req(
                base, "/api/maintenance/retry-notifications",
                {}, self.OWNER)
            self.assertEqual(out["failed"], [task.id])
            self.assertEqual(attempts, ["bark", "webhook", "webhook"])
            self.assertFalse(task.notified)
            # webhook recovers: only webhook is sent, now notified
            state["webhook_down"] = False
            code, out = self._req(
                base, "/api/maintenance/retry-notifications",
                {}, self.OWNER)
            self.assertEqual(out["delivered"], [task.id])
            self.assertEqual(attempts,
                             ["bark", "webhook", "webhook", "webhook"])
            self.assertTrue(task.notified)
            self.assertEqual(task.notification_delivered_channels,
                             ["bark", "webhook"])
            q2 = store.load()
            self.assertTrue(q2.get(task.id).notified)
            self.assertEqual(
                q2.get(task.id).notification_delivered_channels,
                ["bark", "webhook"])
        finally:
            srv.shutdown(); srv.server_close(); store.close()
            if os.path.exists(path):
                os.unlink(path)

    def test_archive_blocked_propagates_limit_not_permanent(self):
        # chain P <- A <- B (B depends on A depends on P), pending
        # dependent on B blocks the whole chain in one propagation;
        # an independent terminal task still archives
        q = TaskQueue()
        p = q.add("P", "p")
        a = q.add("A", "p", depends_on=[p.id])
        b = q.add("B", "p", depends_on=[a.id])
        q.add("Pending", "p", depends_on=[b.id])
        d = q.add("D", "p")
        for task in (p, a, b, d):
            task.status = TaskStatus.DONE; task.notified = True
        out = q.archive_terminal(
            limit=10, task_ids=[p.id, a.id, b.id, d.id])
        self.assertEqual(out["archived"], [d.id])
        self.assertEqual(out["skipped"],
                         {p.id: "depended_on", a.id: "depended_on",
                          b.id: "depended_on"})
        # limit-skipped closure members are not permanently
        # blocked: P's closure (P+A) exceeds limit 1, but A alone
        # archives in the same call, and P archives next call
        q = TaskQueue()
        p = q.add("P", "p")
        a = q.add("A", "p", depends_on=[p.id])
        for task in (p, a):
            task.status = TaskStatus.DONE; task.notified = True
        out = q.archive_terminal(limit=1, task_ids=[p.id, a.id])
        self.assertEqual(out["archived"], [a.id])
        self.assertEqual(out["skipped"], {p.id: "limit"})
        out = q.archive_terminal(limit=1, task_ids=[p.id])
        self.assertEqual(out["archived"], [p.id])

    def test_yield_only_to_currently_eligible_identity(self):
        # high card registered, then identity config revokes it /
        # clamps its capabilities / caps its concurrency: low must
        # not yield to a worker who cannot actually take the task
        def scenario(identity_limits, high_running=0):
            q = TaskQueue()
            q.register_worker("low", ["coding"],
                              weekly_free_quota_percent=10)
            q.register_worker("high", ["coding"], max_concurrency=32,
                              weekly_free_quota_percent=90)
            for i in range(high_running):
                t = q.add(f"R{i}", "p",
                          required_capabilities=["coding"])
                t.status = TaskStatus.RUNNING; t.claimed_by = "high"
            task = q.add("A", "p", required_capabilities=["coding"])
            claimed = q.claim_next(
                "low", identity_limits=identity_limits)
            return claimed.id if claimed else None, task.id
        both = {"low": {"capabilities": ["coding"],
                        "max_concurrency": 1},
                "high": {"capabilities": ["coding"],
                         "max_concurrency": 32}}
        # eligible high: low yields
        self.assertEqual(scenario(both)[0], None)
        # high revoked from identity config: no yield
        revoked = {"low": both["low"]}
        claimed, task_id = scenario(revoked)
        self.assertEqual(claimed, task_id)
        # identity capability ceiling excludes the task
        clamped = {"low": both["low"],
                   "high": {"capabilities": ["review"],
                            "max_concurrency": 32}}
        claimed, task_id = scenario(clamped)
        self.assertEqual(claimed, task_id)
        # identity cap 1 raised to floor 5, all 5 running, card 32
        capped = {"low": both["low"],
                  "high": {"capabilities": ["coding"],
                           "max_concurrency": 1}}
        claimed, task_id = scenario(capped, high_running=5)
        self.assertEqual(claimed, task_id)
        # no identity configuration: registered card still attracts
        self.assertEqual(scenario(None)[0], None)
        # web path: identity config is what claim_next defers to --
        # a high card whose identity was revoked does not block low
        q = TaskQueue()
        q.register_worker("low", ["coding"],
                          weekly_free_quota_percent=10)
        q.register_worker("high", ["coding"],
                          weekly_free_quota_percent=90)
        task = q.add("A", "p", required_capabilities=["coding"])
        srv, base = self._srv(
            q, owner_token=self.OWNER,
            worker_tokens={"low": self.W2})
        try:
            code, env = self._req(base, "/api/claim", {}, self.W2)
            self.assertEqual(code, 200)
            self.assertEqual(env["task"]["id"], task.id)
            self.assertEqual(task.claimed_by, "low")
        finally:
            srv.shutdown(); srv.server_close()

    def test_yield_counts_running_once_per_claim(self):
        # many ready tasks + capability-mismatched high workers:
        # one claim scans running counts once, not per candidate
        # per task
        q = TaskQueue()
        q.register_worker("low", ["coding"],
                          weekly_free_quota_percent=10)
        for i in range(8):
            q.register_worker(f"high{i}", ["review"],
                              weekly_free_quota_percent=90)
        for i in range(20):
            q.add(f"T{i}", "p", required_capabilities=["coding"])
        scans = []
        original = q._active_counts_locked
        def counting():
            scans.append(1)
            return original()
        q._active_counts_locked = counting
        claimed = q.claim_next("low")
        self.assertIsNotNone(claimed)  # highs cannot take coding
        self.assertEqual(len(scans), 1)

    def test_retry_resave_settled_outcome_and_deconfigured_channel(self):
        from coordinator import Notifier
        from coordinator.notify import deliver_task_finished_detailed
        # bark delivered, webhook owed; webhook then deconfigured:
        # the remaining configured set is fully delivered, so the
        # next attempt settles without sending anything
        sent = []
        def sender(url, payload, headers=None):
            sent.append(url)
            if "example.com" in url:
                raise OSError("503")
        q = TaskQueue(); task = q.add("T", "p")
        task.status = TaskStatus.DONE
        mixed = Notifier(bark_key="k",
                         webhook_url="https://example.com/hook",
                         sender=sender)
        outcome = deliver_task_finished_detailed(mixed, task)
        self.assertFalse(outcome["settled"])
        self.assertEqual(outcome["delivered_channels"], ["bark"])
        outcome = deliver_task_finished_detailed(
            Notifier(bark_key="k", sender=sender), task)
        self.assertTrue(outcome["settled"])
        self.assertEqual(outcome["sent"], [])
        self.assertEqual(len(sent), 2)  # bark once, webhook once
        # settled (no channel) completion whose save fails: the
        # re-save reports settled, never delivered, after commit
        class FlakyStore:
            fail = True
            def save(self, queue):
                if FlakyStore.fail:
                    raise OSError("disk full")
        q = TaskQueue(); task = q.add("T", "p")
        task.status = TaskStatus.DONE
        srv, base = self._srv(q, store=FlakyStore(),
                              owner_token=self.OWNER)
        try:
            code, out = self._req(
                base, "/api/maintenance/retry-notifications",
                {}, self.OWNER)
            self.assertEqual(code, 500)
            self.assertEqual(out["settled"], [task.id])
            self.assertEqual(out["persistence_pending"], [task.id])
            FlakyStore.fail = False
            code, out = self._req(
                base, "/api/maintenance/retry-notifications",
                {}, self.OWNER)
            self.assertEqual(code, 200)
            self.assertEqual(out["settled"], [task.id])
            self.assertEqual(out["delivered"], [])
            self.assertEqual(out["persistence_pending"], [])
        finally:
            srv.shutdown(); srv.server_close()

    def test_legacy_notifier_entries_still_called(self):
        # Round 9 #6: a Notifier subclass overriding only
        # task_finished() or only notify() keeps that entry; the
        # inherited detailed path must not bypass it, and an empty
        # built-in channel list must not settle it sight unseen.
        from coordinator import Notifier
        from coordinator.notify import deliver_task_finished_detailed
        q = TaskQueue(); task = q.add("T", "p")
        task.status = TaskStatus.DONE; task.result = "ok"

        class LegacyFinished(Notifier):
            def __init__(self, **kw):
                super().__init__(**kw); self.calls = []
            def task_finished(self, t):
                self.calls.append(t.id); return ["custom"]
        legacy = LegacyFinished()  # no built-in channel configured
        outcome = deliver_task_finished_detailed(legacy, task)
        self.assertTrue(outcome["settled"])
        self.assertEqual(outcome["sent"], ["custom"])
        self.assertEqual(legacy.calls, [task.id])
        # already delivered on record: not called again
        outcome = deliver_task_finished_detailed(legacy, task)
        self.assertTrue(outcome["settled"])
        self.assertEqual(legacy.calls, [task.id])

        # legacy entry reporting no send is a failure, not settled
        class LegacyEmpty(Notifier):
            def task_finished(self, t):
                return []
        task2 = q.add("T2", "p"); task2.status = TaskStatus.DONE
        self.assertFalse(
            deliver_task_finished_detailed(LegacyEmpty(), task2)["settled"])

        # built-in channel configured: the override still wins and
        # the built-in sender is never invoked
        def boom(url, payload, headers=None):
            raise AssertionError("built-in sender must not run")
        legacy = LegacyFinished(
            webhook_url="https://example.com/hook", sender=boom)
        legacy.task_finished = lambda t: ["webhook"]
        task3 = q.add("T3", "p"); task3.status = TaskStatus.DONE
        outcome = deliver_task_finished_detailed(legacy, task3)
        self.assertTrue(outcome["settled"])
        self.assertEqual(outcome["delivered_channels"], ["webhook"])

        # notify()-only override, current and older signatures
        class LegacyNotify(Notifier):
            def __init__(self):
                super().__init__(); self.calls = []
            def notify(self, title, body, event="task", task_id=""):
                self.calls.append((title, body, event, task_id))
                return ["custom"]
        notifier = LegacyNotify()
        task4 = q.add("T4", "p"); task4.status = TaskStatus.DONE
        task4.result = "done-body"
        outcome = deliver_task_finished_detailed(notifier, task4)
        self.assertTrue(outcome["settled"])
        self.assertEqual(notifier.calls[0][1:], ("done-body", "task_done",
                                                 task4.id))
        class LegacyNotifyOld(Notifier):
            def notify(self, title, body):
                return ["custom"]
        task5 = q.add("T5", "p"); task5.status = TaskStatus.DONE
        self.assertTrue(deliver_task_finished_detailed(
            LegacyNotifyOld(), task5)["settled"])

        # explicit detailed override keeps per-channel retry: the
        # second call sees the first call's delivered record
        class Detailed(Notifier):
            def __init__(self):
                super().__init__(); self.seen = []
            def task_finished_detailed(self, t):
                self.seen.append(
                    list(t.notification_delivered_channels))
                if not self.seen[-1]:
                    return {"configured": ["bark", "webhook"],
                            "sent": ["bark"], "failed": ["webhook"],
                            "skipped": []}
                return {"configured": ["bark", "webhook"],
                        "sent": ["webhook"], "failed": [],
                        "skipped": ["bark"]}
        detailed = Detailed()
        task6 = q.add("T6", "p"); task6.status = TaskStatus.DONE
        self.assertFalse(
            deliver_task_finished_detailed(detailed, task6)["settled"])
        self.assertTrue(
            deliver_task_finished_detailed(detailed, task6)["settled"])
        self.assertEqual(detailed.seen, [[], ["bark"]])

        # owner retry route: legacy entry with no built-in channel
        # is called and reported delivered, never settled unseen
        q = TaskQueue(); task = q.add("T", "p")
        task.status = TaskStatus.DONE
        legacy = LegacyFinished()
        srv, base = self._srv(q, owner_token=self.OWNER, notifier=legacy)
        try:
            code, out = self._req(
                base, "/api/maintenance/retry-notifications",
                {}, self.OWNER)
            self.assertEqual(code, 200)
            self.assertEqual(out["delivered"], [task.id])
            self.assertEqual(out["settled"], [])
            self.assertTrue(task.notified)
            self.assertEqual(legacy.calls, [task.id])
        finally:
            srv.shutdown(); srv.server_close()

    def test_heartbeat_next_action_shared_truncation(self):
        # Round 10 #4: next_action keeps the first 500 Unicode
        # code points, then the longest prefix whose JSON
        # serialization fits 512 bytes -- the same rule (and the
        # same stored prefix) as the Worker. 200 CJK characters
        # are 602 JSON bytes, so both ends keep 170.
        import json as _json
        from coordinator import claim_msg, heartbeat_msg, apply_message
        cases = [
            ("汉" * 200, "汉" * 170),
            ("汉" * 170, "汉" * 170),          # exactly 512 bytes
            ("汉" * 170 + "a", "汉" * 170),    # one byte over
            ("a" * 600, "a" * 500),            # code-point cap
            ('"' * 300, '"' * 255),            # JSON escape cost
            ("\U0001F600" * 200, "\U0001F600" * 127),
            ("next: run tests", "next: run tests"),
        ]
        for raw, expected in cases:
            q = TaskQueue(); task = q.add("T", "p")
            apply_message(q, claim_msg(task.id, "w"))
            apply_message(q, heartbeat_msg(
                task.id, "w", progress={"next_action": raw},
                claim_id=task.claim_id))
            stored = task.progress_ledger["next_action"]
            self.assertEqual(stored, expected, repr(raw[:12]))
            self.assertLessEqual(
                len(_json.dumps(stored, ensure_ascii=False)
                    .encode("utf-8")), 512)

    def test_heartbeat_next_action_lone_surrogate_normalized(self):
        # Round 13 #4: a lone surrogate in next_action normalizes
        # to U+FFFD BEFORE the shared truncation caps, so the
        # ledger value, its SQLite row and the claim envelope all
        # carry the same encodable text. Before this, the value
        # poisoned the ledger: the save failed, the lease expired
        # and requeued, and the next claim's envelope encoding
        # failed with the task stranded running and no claim_id
        # delivered.
        import json as _json, os, tempfile
        from coordinator import (SQLiteStore, claim_msg, heartbeat_msg,
                                 apply_message, task_envelope)
        cases = [
            ("a\ud800b", "a\ufffdb"),
            ("\udfff" * 200, "\ufffd" * 170),   # 3-byte FFFD, byte cap
            ("\ud800" * 600, "\ufffd" * 170),   # normalize, then caps
            ("a" * 499 + "\ud800" + "b" * 10,
             "a" * 499 + "\ufffd"),             # code-point cap edge
            # A valid high+low pair is one astral character, not
            # two replacements (JSON.parse parity).
            ("\ud83d\ude00" * 200, "\U0001F600" * 127),
        ]
        for raw, expected in cases:
            q = TaskQueue(); task = q.add("T", "p")
            apply_message(q, claim_msg(task.id, "w"))
            apply_message(q, heartbeat_msg(
                task.id, "w", progress={"next_action": raw},
                claim_id=task.claim_id))
            stored = task.progress_ledger["next_action"]
            self.assertEqual(stored, expected, repr(raw[:12]))
            _json.dumps(task_envelope(task, q),
                        ensure_ascii=False).encode("utf-8")
        # Full poisoning scenario: heartbeat, save, lease expiry,
        # re-claim by another worker, envelope delivered.
        q = TaskQueue(); task = q.add("T", "p")
        apply_message(q, claim_msg(task.id, "w1"))
        apply_message(q, heartbeat_msg(
            task.id, "w1", progress={"next_action": "next \ud800 step"},
            claim_id=task.claim_id))
        self.assertEqual(task.progress_ledger["next_action"],
                         "next \ufffd step")
        with tempfile.TemporaryDirectory() as d:
            store = SQLiteStore(os.path.join(d, "hub.db"))
            store.save(q)  # used to raise UnicodeEncodeError
            loaded = store.load().get(task.id)
            self.assertEqual(loaded.progress_ledger["next_action"],
                             "next \ufffd step")
            store.close()
        task.heartbeat_at = 1.0  # long expired
        self.assertEqual(q.reap_stale(300), [task.id])
        claimed = q.claim_next("w2")
        self.assertEqual(claimed.id, task.id)
        self.assertTrue(claimed.claim_id)
        payload = _json.dumps(task_envelope(claimed, q),
                              ensure_ascii=False).encode("utf-8")
        self.assertIn("next \ufffd step".encode("utf-8"), payload)
        self.assertIn(claimed.claim_id.encode(), payload)

    def test_lone_surrogate_other_envelope_ledger_fields(self):
        # Round 13 #4 audit: every other text field entering the
        # envelope/ledger had the same lone-surrogate risk via a
        # crafted JSON escape -- create fields, artifacts,
        # capabilities, budget/ledgers (keys too), input_request,
        # result/error, owner approve/cancel/ledger writes, worker
        # cards, event detail, and legacy JSON columns on load.
        # All normalize to U+FFFD before storage, so SQLite
        # save/load and envelope encoding agree. Idempotency keys
        # are the round-14 exception (an identity, never
        # normalized into another key): the U+FFFD keys below are
        # ordinary valid keys and replay as themselves; a
        # lone-surrogate key is refused outright -- see
        # test_lone_surrogate_idempotency_keys_refused. A stored
        # legacy capability label is the round-15 exception
        # (exact old identity, blocked pending migration); a NEW
        # declared label still normalizes, as below.
        import json as _json, os, sqlite3, tempfile
        from coordinator import (SQLiteStore, claim_msg, result_msg,
                                 apply_message, apply_message_detailed,
                                 task_envelope)
        from coordinator.protocol import input_required_msg
        def encodable(value):
            return _json.dumps(value, ensure_ascii=False) \
                .encode("utf-8")
        q = TaskQueue()
        task = q.add(
            "title\ud800", "prompt\udfff", context="ctx\ud800",
            role="role\ud800", expected_output="exp\ud800",
            acceptance="acc\ud800",
            artifacts=[{"name": "a\ud800", "url": "https://x/\ud800",
                        "kind": "k\ud800"}],
            required_capabilities=["cap\ud800"],
            budget={"tok\ud800ens": ["v\ud800"]},
            task_ledger={"plan": ["p\ud800"], "note\ud800": "n"},
            progress_ledger={"next_action": "na\ud800"},
            input_request={"question": "q\ud800"},
            depends_on=["dep\ud800"],
            idempotency_key="create\ufffdkey")
        self.assertEqual(task.title, "title\ufffd")
        self.assertEqual(task.prompt, "prompt\ufffd")
        self.assertEqual(task.context, "ctx\ufffd")
        self.assertEqual(task.role, "role\ufffd")
        self.assertEqual(task.artifacts,
                         [{"name": "a\ufffd", "url": "https://x/\ufffd",
                           "kind": "k\ufffd"}])
        self.assertEqual(task.required_capabilities, ["cap\ufffd"])
        self.assertEqual(task.budget, {"tok\ufffdens": ["v\ufffd"]})
        self.assertEqual(task.task_ledger["plan"], ["p\ufffd"])
        self.assertIn("note\ufffd", task.task_ledger)
        self.assertEqual(task.progress_ledger["next_action"],
                         "na\ufffd")
        self.assertEqual(task.input_request, {"question": "q\ufffd"})
        self.assertEqual(task.depends_on, ["dep\ufffd"])
        self.assertEqual(task.idempotency_key, "create\ufffdkey")
        encodable(task_envelope(task, q))
        # Create-key replay with the same valid key deduplicates.
        again = q.add("other", "p",
                      idempotency_key="create\ufffdkey")
        self.assertEqual(again.id, task.id)
        with tempfile.TemporaryDirectory() as d:
            store = SQLiteStore(os.path.join(d, "hub.db"))
            store.save(q)
            loaded = store.load().get(task.id)
            self.assertEqual(loaded.title, "title\ufffd")
            self.assertEqual(loaded.progress_ledger["next_action"],
                             "na\ufffd")
            encodable(task_envelope(loaded))
            store.close()
        # Capability gate: both sides normalize, matching holds.
        q2 = TaskQueue()
        gated = q2.add("G", "p", required_capabilities=["cap\ud800"])
        card = q2.register_worker(
            "w", ["cap\ud800"], tools=["tool\ud800"],
            model_tier="tier\ud800", meta={"m\ud800": "v\ud800"})
        self.assertEqual(card["capabilities"], ["cap\ufffd"])
        self.assertEqual(card["tools"], ["tool\ufffd"])
        self.assertEqual(card["model_tier"], "tier\ufffd")
        self.assertEqual(card["meta"], {"m\ufffd": "v\ufffd"})
        encodable(card)
        self.assertEqual(q2.claim_next("w").id, gated.id)
        # input_required -> approve -> result, plus upstream ship.
        q3 = TaskQueue(); parent = q3.add("P", "p")
        apply_message(q3, claim_msg(parent.id, "w"))
        apply_message(q3, input_required_msg(
            parent.id, "w", {"question": "which \ud800?"},
            claim_id=parent.claim_id))
        self.assertEqual(parent.input_request,
                         {"question": "which \ufffd?"})
        q3.approve_task(parent.id, "use \ud800 this")
        self.assertIn("use \ufffd this", parent.context)
        apply_message(q3, claim_msg(parent.id, "w"))
        apply_message(q3, result_msg(
            parent.id, "w", True, result="done \ud800",
            artifacts=[{"name": "r\ud800", "url": "https://x/r"}],
            idempotency_key="res\ufffdkey",
            claim_id=parent.claim_id))
        self.assertEqual(parent.result, "done \ufffd")
        self.assertEqual(parent.artifacts[0]["name"], "r\ufffd")
        _t, dedup = apply_message_detailed(q3, result_msg(
            parent.id, "w", True, result="done \ud800",
            idempotency_key="res\ufffdkey"))
        self.assertTrue(dedup)  # same valid key replays as dedup
        child = q3.add("C", "p", depends_on=[parent.id])
        claimed = q3.claim_next("w2")
        self.assertEqual(claimed.id, child.id)
        env = task_envelope(child, q3)
        self.assertEqual(
            env["upstream_results"][parent.id]["result"],
            "done \ufffd")
        encodable(env)
        # Error text and owner ledger/cancel writes.
        q4 = TaskQueue(); failing = q4.add("F", "p")
        apply_message(q4, claim_msg(failing.id, "w"))
        apply_message(q4, result_msg(
            failing.id, "w", False, error="boom \ud800",
            claim_id=failing.claim_id))
        self.assertEqual(failing.error, "boom \ufffd")
        q4.update_ledger(failing.id,
                         task_ledger={"plan": ["x\ud800"]},
                         progress_ledger={"next_action": "y\ud800"})
        self.assertEqual(failing.task_ledger["plan"], ["x\ufffd"])
        self.assertEqual(failing.progress_ledger["next_action"],
                         "y\ufffd")
        q4.cancel_task(failing.id, reason="stop \ud800")
        self.assertEqual(failing.error, "stop \ufffd")
        encodable(q4.events())
        # Event detail is preserved normalized, not dropped.
        q4.record_event("probe", failing.id, worker="w\ud800",
                        detail={"note": "d\ud800"})
        probe = [e for e in q4.events() if e["type"] == "probe"][0]
        self.assertEqual(probe["detail"], {"note": "d\ufffd"})
        self.assertEqual(probe["worker"], "w\ufffd")
        # Pattern enqueue idempotency digest / retry seed with a
        # lone surrogate: deterministic, no encoding crash, and a
        # rerun still deduplicates to the same task.
        from coordinator.patterns import enqueue, retry_delay
        q7 = TaskQueue()
        specs = [{"name": "s\ud800", "title": "t\ud800",
                  "prompt": "p"}]
        first = enqueue(q7, specs, run_id="run\ud800")
        self.assertEqual(enqueue(q7, specs, run_id="run\ud800"),
                         first)
        self.assertEqual(len(q7.all()), 1)
        self.assertEqual(retry_delay(1, seed="s\ud800"),
                         retry_delay(1, seed="s\ud800"))
        # Legacy JSON columns carrying \ud800 escapes repair on
        # load, then re-save and ship identically.
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "legacy.db")
            q5 = TaskQueue(); legacy = q5.add("L", "p")
            store = SQLiteStore(path); store.save(q5); store.close()
            db = sqlite3.connect(path)
            db.execute(
                "UPDATE tasks SET progress_ledger=?, task_ledger=?,"
                " budget=?, artifacts=?, required_capabilities=?,"
                " depends_on=?, input_request=? WHERE id=?",
                (_json.dumps({"next_action": "a\ud800b"}),
                 _json.dumps({"plan": ["p\ud800"]}),
                 _json.dumps({"k\ud800": 1}),
                 _json.dumps([{"name": "n\ud800", "url": "u"}]),
                 _json.dumps(["cap\ud800"]),
                 _json.dumps(["dep\ud800"]),
                 _json.dumps({"question": "q\ud800"}),
                 legacy.id))
            db.commit(); db.close()
            store = SQLiteStore(path)
            loaded = store.load().get(legacy.id)
            self.assertEqual(loaded.progress_ledger["next_action"],
                             "a\ufffdb")
            self.assertEqual(loaded.task_ledger["plan"], ["p\ufffd"])
            self.assertEqual(loaded.budget, {"k\ufffd": 1})
            self.assertEqual(loaded.artifacts[0]["name"], "n\ufffd")
            # Required capabilities are the round-15 exception: a
            # stored legacy lone-surrogate label keeps its exact
            # old identity (blocked pending owner migration),
            # never merged into the distinct U+FFFD label. See
            # test_legacy_capability_label_blocked_not_merged.
            self.assertEqual(loaded.required_capabilities,
                             ["cap\ud800"])
            self.assertEqual(loaded.depends_on, ["dep\ufffd"])
            self.assertEqual(loaded.input_request,
                             {"question": "q\ufffd"})
            encodable(task_envelope(loaded))
            store.save(store.load())  # repaired row re-saves
            store.close()
        # Persistence boundary: even a directly-mutated task
        # object cannot brick the save; the row lands normalized.
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "mutated.db")
            q8 = TaskQueue(); mutated = q8.add("M", "p")
            mutated.title = "m\ud800"
            mutated.progress_ledger = {"next_action": "n\ud800"}
            mutated.result = "r\ud800"
            store = SQLiteStore(path); store.save(q8)
            loaded = store.load().get(mutated.id)
            self.assertEqual(loaded.title, "m\ufffd")
            self.assertEqual(loaded.progress_ledger["next_action"],
                             "n\ufffd")
            self.assertEqual(loaded.result, "r\ufffd")
            store.close()
        # Web create with a crafted escape in the JSON body.
        q6 = TaskQueue()
        srv, base = self._srv(q6, owner_token=self.OWNER)
        try:
            code, out = self._req(
                base, "/api/tasks",
                {"title": "web\ud800", "prompt": "p\ud800"},
                self.OWNER)
            self.assertEqual(code, 201)
            self.assertEqual(out["task"]["title"], "web\ufffd")
            self.assertEqual(out["task"]["prompt"], "p\ufffd")
        finally:
            srv.shutdown(); srv.server_close()

    def test_lone_surrogate_idempotency_keys_refused(self):
        # Round 14 #6/#8: an idempotency key is an identity, not
        # text. Normalizing a lone surrogate to U+FFFD merged the
        # lone-surrogate key into the distinct U+FFFD key: a second
        # create returned the first task as deduplicated, and a
        # success result after a keyed failure was swallowed as a
        # replay while the task stayed running. Both hubs now
        # refuse a lone-surrogate key outright (ValueError in the
        # queue/protocol, 400 on the web), before any dedup lookup;
        # ordinary Unicode keys, the U+FFFD key itself, a valid
        # surrogate pair, and same-key replay keep working.
        from coordinator import (claim_msg, result_msg, apply_message,
                                 apply_message_detailed)
        # Create: U+FFFD key stored, lone variant refused, no
        # second task, stored key still replays as itself.
        q = TaskQueue()
        first = q.add("A", "p", idempotency_key="create\ufffdkey")
        with self.assertRaises(ValueError):
            q.add("B", "p", idempotency_key="create\ud800key")
        self.assertEqual(len(q.all()), 1)
        self.assertEqual(
            q.add("A2", "p", idempotency_key="create\ufffdkey").id,
            first.id)
        # Lone key first: refused, nothing stored or consumed, so
        # the U+FFFD key then creates normally.
        q = TaskQueue()
        with self.assertRaises(ValueError):
            q.add("A", "p", idempotency_key="k\udfff")
        self.assertEqual(q.all(), [])
        self.assertEqual(
            q.add("A", "p", idempotency_key="k\ufffd").title, "A")
        # Ordinary Unicode and valid-pair keys: pair normalizes to
        # its astral character and replays against it.
        uni = q.add("U", "p", idempotency_key="键\U0001f600")
        self.assertEqual(
            q.add("U2", "p", idempotency_key="键\U0001f600").id,
            uni.id)
        pair = q.add("P", "p", idempotency_key="\ud83d\ude00key")
        self.assertEqual(pair.idempotency_key, "\U0001f600key")
        self.assertEqual(
            q.add("P2", "p", idempotency_key="\U0001f600key").id,
            pair.id)
        # Result, the #6 sequence: keyed failure under the U+FFFD
        # key, re-claim, success under the lone-surrogate key is
        # refused with the lease intact and nothing applied; a
        # corrected key then applies, and its replay dedups.
        q = TaskQueue(); task = q.add("A", "p")
        apply_message(q, claim_msg(task.id, "w"))
        apply_message(q, result_msg(
            task.id, "w", False, error="boom",
            idempotency_key="res\ufffdkey", claim_id=task.claim_id))
        self.assertEqual(task.status, TaskStatus.PENDING)
        apply_message(q, claim_msg(task.id, "w"))
        claim_id = task.claim_id
        with self.assertRaises(ValueError):
            apply_message(q, result_msg(
                task.id, "w", True, result="ok",
                idempotency_key="res\ud800key", claim_id=claim_id))
        self.assertEqual(task.status, TaskStatus.RUNNING)
        self.assertEqual(task.result, "")
        self.assertEqual(task.claim_id, claim_id)
        apply_message(q, result_msg(
            task.id, "w", True, result="ok",
            idempotency_key="res-ok", claim_id=claim_id))
        self.assertEqual(task.status, TaskStatus.DONE)
        _t, dedup = apply_message_detailed(q, result_msg(
            task.id, "w", True, result="ok",
            idempotency_key="res-ok"))
        self.assertTrue(dedup)
        # Queue key records: writing a lone-surrogate key raises;
        # looking one up matches nothing, never the U+FFFD record.
        q = TaskQueue()
        self.assertTrue(q.mark_processed("k\ufffd"))
        self.assertTrue(q.was_processed("k\ufffd"))
        self.assertFalse(q.was_processed("k\ud800"))
        self.assertIsNone(q.processed_attribution("k\ud800"))
        with self.assertRaises(ValueError):
            q.mark_processed("k\ud800")
        with self.assertRaises(ValueError):
            q.migrate_processed_key("k\ufffd", "k\ud800")
        self.assertTrue(q.was_processed("k\ufffd"))
        # Web: create and result both 400, including a claim-less
        # result (never the claim gate's 409, never a dedup 200).
        q = TaskQueue()
        srv, base = self._srv(q, owner_token=self.OWNER)
        try:
            code, out = self._req(
                base, "/api/tasks",
                {"title": "A", "prompt": "p",
                 "idempotency_key": "web\ufffdkey"}, self.OWNER)
            self.assertEqual(code, 201)
            task_id = out["task"]["id"]
            code, _out = self._req(
                base, "/api/tasks",
                {"title": "B", "prompt": "p",
                 "idempotency_key": "web\ud800key"}, self.OWNER)
            self.assertEqual(code, 400)
            self.assertEqual(len(q.all()), 1)
            code, out = self._req(
                base, "/api/tasks",
                {"title": "A", "prompt": "p",
                 "idempotency_key": "web\ufffdkey"}, self.OWNER)
            self.assertEqual(code, 200)
            self.assertTrue(out["deduplicated"])
            self.assertEqual(out["task"]["id"], task_id)
            task = q.get(task_id)
            apply_message(q, claim_msg(task.id, "w"))
            for extra in ({"claim_id": task.claim_id}, {}):
                code, _out = self._req(
                    base, "/api/message",
                    {"type": "result", "task_id": task.id,
                     "worker": "w", "ok": True, "result": "ok",
                     "idempotency_key": "web-res\ud800", **extra},
                    self.OWNER)
                self.assertEqual(code, 400)
                self.assertEqual(task.status, TaskStatus.RUNNING)
            code, out = self._req(
                base, "/api/message",
                {"type": "result", "task_id": task.id, "worker": "w",
                 "ok": True, "result": "ok",
                 "idempotency_key": "web-res",
                 "claim_id": task.claim_id}, self.OWNER)
            self.assertEqual(code, 200)
            self.assertEqual(task.status, TaskStatus.DONE)
            code, out = self._req(
                base, "/api/message",
                {"type": "result", "task_id": task.id, "worker": "w",
                 "ok": True, "result": "ok",
                 "idempotency_key": "web-res"}, self.OWNER)
            self.assertEqual(code, 200)
            self.assertTrue(out["deduplicated"])
        finally:
            srv.shutdown(); srv.server_close()

    def test_non_string_idempotency_keys_refused(self):
        # Round 15 #1 (Python): a non-string idempotency key was
        # str()-coerced into an identity -- ["res\ud800"] became
        # the stored string key "res\ufffd" form, so a success
        # result after a keyed failure returned deduplicated
        # while the task stayed running. Create and result now
        # refuse array/object/number/boolean keys outright
        # (ValueError in queue/protocol, 400 on the web, before
        # dedup/claim gates); missing/null is no key and a valid
        # string key keeps its replay behaviour.
        from coordinator import (claim_msg, result_msg, apply_message,
                                 apply_message_detailed)
        bad_keys = [["res\ud800"], ["res\ufffd"],
                    {"key": "res\ufffd"}, 123, 0, True, False,
                    [], {}]
        # Queue create: every bad type refused, nothing stored,
        # no key consumed; null/missing create distinct tasks.
        q = TaskQueue()
        for bad in bad_keys:
            with self.assertRaises(ValueError):
                q.add("A", "p", idempotency_key=bad)
            self.assertEqual(q.all(), [])
            self.assertIsNone(q.get_by_idempotency_key(bad))
        first = q.add("A", "p", idempotency_key="create\ufffdkey")
        self.assertEqual(
            q.add("A2", "p", idempotency_key="create\ufffdkey").id,
            first.id)
        self.assertNotEqual(
            q.add("B", "p", idempotency_key=None).id, first.id)
        self.assertNotEqual(q.add("C", "p").id, first.id)
        self.assertEqual(len(q.all()), 3)
        # Queue key records: writing a non-string key raises,
        # looking one up matches nothing.
        for bad in bad_keys:
            with self.assertRaises(ValueError):
                q.mark_processed(bad)
            self.assertFalse(q.was_processed(bad))
            self.assertIsNone(q.processed_attribution(bad))
        # Result, the opinion sequence: keyed failure under the
        # U+FFFD string key, re-claim, success under a non-string
        # key is refused with lease intact and nothing applied
        # (never a deduplicated replay); corrected key applies.
        q = TaskQueue(); task = q.add("A", "p")
        apply_message(q, claim_msg(task.id, "w"))
        apply_message(q, result_msg(
            task.id, "w", False, error="boom",
            idempotency_key="res\ufffd", claim_id=task.claim_id))
        self.assertEqual(task.status, TaskStatus.PENDING)
        apply_message(q, claim_msg(task.id, "w"))
        claim_id = task.claim_id
        for bad in bad_keys:
            with self.assertRaises(ValueError):
                apply_message(q, result_msg(
                    task.id, "w", True, result="ok",
                    idempotency_key=bad, claim_id=claim_id))
            self.assertEqual(task.status, TaskStatus.RUNNING)
            self.assertEqual(task.result, "")
            self.assertEqual(task.claim_id, claim_id)
        # Raw protocol dict (no builder) refuses identically, and
        # a null key applies as no key at all.
        with self.assertRaises(ValueError):
            apply_message(q, {"type": "result", "task_id": task.id,
                              "worker": "w", "ok": True,
                              "result": "ok", "claim_id": claim_id,
                              "idempotency_key": ["res\ud800"]})
        self.assertEqual(task.status, TaskStatus.RUNNING)
        apply_message(q, result_msg(
            task.id, "w", True, result="ok",
            idempotency_key="res-ok", claim_id=claim_id))
        self.assertEqual(task.status, TaskStatus.DONE)
        _t, dedup = apply_message_detailed(q, result_msg(
            task.id, "w", True, result="ok",
            idempotency_key="res-ok"))
        self.assertTrue(dedup)
        # Web create/result: 400 for every bad type (including a
        # claim-less result, never the claim gate's 409 and never
        # a dedup 200); null/missing and valid strings unchanged.
        q = TaskQueue()
        srv, base = self._srv(q, owner_token=self.OWNER)
        try:
            for bad in bad_keys:
                code, out = self._req(
                    base, "/api/tasks",
                    {"title": "A", "prompt": "p",
                     "idempotency_key": bad}, self.OWNER)
                self.assertEqual(code, 400, repr(bad))
                self.assertIn("must be a string", out["error"])
            self.assertEqual(q.all(), [])
            code, out = self._req(
                base, "/api/tasks",
                {"title": "A", "prompt": "p",
                 "idempotency_key": None}, self.OWNER)
            self.assertEqual(code, 201)
            code, out2 = self._req(
                base, "/api/tasks",
                {"title": "A", "prompt": "p"}, self.OWNER)
            self.assertEqual(code, 201)
            self.assertNotEqual(out["task"]["id"],
                                out2["task"]["id"])
            code, out = self._req(
                base, "/api/tasks",
                {"title": "B", "prompt": "p",
                 "idempotency_key": "web\ufffdkey"}, self.OWNER)
            self.assertEqual(code, 201)
            task_id = out["task"]["id"]
            code, out = self._req(
                base, "/api/tasks",
                {"title": "B", "prompt": "p",
                 "idempotency_key": "web\ufffdkey"}, self.OWNER)
            self.assertEqual(code, 200)
            self.assertTrue(out["deduplicated"])
            task = q.get(task_id)
            apply_message(q, claim_msg(task.id, "w"))
            # Keyed failure under the string key, re-claim, then
            # the array spelling must not dedup the success away.
            code, _out = self._req(
                base, "/api/message",
                {"type": "result", "task_id": task_id,
                 "worker": "w", "ok": False, "error": "boom",
                 "idempotency_key": "res\ufffd",
                 "claim_id": task.claim_id}, self.OWNER)
            self.assertEqual(code, 200)
            self.assertEqual(task.status, TaskStatus.PENDING)
            apply_message(q, claim_msg(task.id, "w"))
            for bad in bad_keys:
                for extra in ({"claim_id": task.claim_id}, {}):
                    code, out = self._req(
                        base, "/api/message",
                        {"type": "result", "task_id": task_id,
                         "worker": "w", "ok": True, "result": "ok",
                         "idempotency_key": bad, **extra},
                        self.OWNER)
                    self.assertEqual(code, 400, repr(bad))
                    self.assertIn("must be a string", out["error"])
                    self.assertEqual(task.status,
                                     TaskStatus.RUNNING)
            code, out = self._req(
                base, "/api/message",
                {"type": "result", "task_id": task_id,
                 "worker": "w", "ok": True, "result": "ok",
                 "idempotency_key": None,
                 "claim_id": task.claim_id}, self.OWNER)
            self.assertEqual(code, 200)
            self.assertFalse(out["deduplicated"])
            self.assertEqual(task.status, TaskStatus.DONE)
            # Key type refusal precedes the credential scan: a
            # secret-shaped result under an array key is the
            # key's 400, not the scan's 422.
            code, out = self._req(
                base, "/api/message",
                {"type": "result", "task_id": task_id,
                 "worker": "w", "ok": True, "result": self.SECRET,
                 "idempotency_key": ["res\ud800"]}, self.OWNER)
            self.assertEqual(code, 400)
            self.assertIn("must be a string", out["error"])
        finally:
            srv.shutdown(); srv.server_close()
        # ...and precedes the create owner gate: a worker token
        # with a bad key gets the key's 400, with a valid key
        # the owner gate's 403.
        q = TaskQueue()
        srv, base = self._srv(
            q, owner_token=self.OWNER,
            worker_tokens={"muse-2": {"token": self.W2}})
        try:
            code, _out = self._req(
                base, "/api/tasks",
                {"title": "A", "prompt": "p",
                 "idempotency_key": ["k"]}, self.W2)
            self.assertEqual(code, 400)
            code, _out = self._req(
                base, "/api/tasks",
                {"title": "A", "prompt": "p",
                 "idempotency_key": "k"}, self.W2)
            self.assertEqual(code, 403)
            self.assertEqual(q.all(), [])
        finally:
            srv.shutdown(); srv.server_close()

    def test_legacy_capability_label_blocked_not_merged(self):
        # Round 15 #6: a pre-normalization stored required label
        # "cap\ud800" used to recover/persist as "cap\ufffd", so a
        # collaborator whose ceiling held only the originally
        # distinct U+FFFD spelling could claim the old task. The
        # exact old identity now survives recovery and persistence,
        # claiming is blocked with an explicit reason/event pending
        # owner migration (U+FFFD ceiling, fresh lone declaration,
        # and even a recovered exact-spelling card alike), normal
        # labels match as before, and explicitly migrating the
        # stored label to the U+FFFD spelling unblocks it.
        import json as _json, os, sqlite3, tempfile
        from coordinator import (SQLiteStore, claim_msg, apply_message,
                                 task_envelope,
                                 LEGACY_CAPABILITY_REASON)
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "legacy.db")
            q0 = TaskQueue()
            legacy = q0.add("Legacy", "p")
            normal = q0.add(
                "Normal", "p",
                required_capabilities=["cap\ufffd", "normal"])
            q0.register_worker("w-fffd", ["cap\ufffd", "normal"],
                               max_concurrency=4)
            store = SQLiteStore(path); store.save(q0); store.close()
            db = sqlite3.connect(path)
            db.execute(
                "UPDATE tasks SET required_capabilities=? WHERE id=?",
                (_json.dumps(["cap\ud800", "normal"]), legacy.id))
            db.execute(
                "INSERT INTO workers VALUES (?,?)",
                ("w-old", _json.dumps(
                    {"name": "w-old",
                     "capabilities": ["cap\ud800", "normal"],
                     "max_concurrency": 4})))
            db.commit(); db.close()
            store = SQLiteStore(path); q = store.load()
            task = q.get(legacy.id)
            # Exact identity recovered, not merged; the envelope
            # display ships sanitized (encodable) while claiming
            # stays blocked on the exact label, below.
            self.assertEqual(task.required_capabilities,
                             ["cap\ud800", "normal"])
            env = task_envelope(task, q)
            self.assertEqual(env["task"]["required_capabilities"],
                             ["cap\ufffd", "normal"])
            self.assertEqual(
                q.get_worker("w-old")["capabilities"],
                ["cap\ud800", "normal"])
            self.assertNotIn(legacy.id,
                             [t.id for t in q.ready()])
            self.assertNotIn(
                legacy.id,
                [t.id for t in q.ready(["cap\ufffd", "normal"])])
            # Ordinary claim: U+FFFD worker skips the legacy task
            # (aggregated event) and claims the normal one.
            claimed = q.claim_next("w-fffd")
            self.assertEqual(claimed.id, normal.id)
            skipped = [e for e in q.events(task_id=legacy.id)
                       if e["type"] == "task_claim_skipped"]
            self.assertEqual(len(skipped), 1)
            self.assertEqual(skipped[0]["detail"]["reason"],
                             LEGACY_CAPABILITY_REASON)
            self.assertTrue(skipped[0]["detail"]
                            ["migration_required"])
            # Nothing else claimable: one warned rejection event,
            # not one per poll; task stays pending, no lease.
            self.assertIsNone(q.claim_next("w-fffd"))
            self.assertIsNone(q.claim_next("w-fffd"))
            rejected = [e for e in q.events(task_id=legacy.id)
                        if e["type"] == "task_claim_rejected"]
            self.assertEqual(len(rejected), 1)
            self.assertEqual(rejected[0]["detail"]["reason"],
                             LEGACY_CAPABILITY_REASON)
            self.assertEqual(task.status, TaskStatus.PENDING)
            self.assertEqual(task.claim_id, "")
            # Direct claim: explicit reason for the U+FFFD
            # declaration, a fresh lone declaration (normalizes
            # to U+FFFD), and the recovered exact-spelling card.
            for worker, caps in (
                    ("w-fffd", ["cap\ufffd", "normal"]),
                    ("w-new", ["cap\ud800", "normal"]),
                    ("w-old", None)):
                _t, holds, reason = q.claim_task(
                    legacy.id, worker, capabilities=caps)
                self.assertFalse(holds)
                self.assertEqual(reason, LEGACY_CAPABILITY_REASON)
                self.assertEqual(task.status, TaskStatus.PENDING)
            # Normal labels unchanged: the exact old card cannot
            # claim a U+FFFD task, a fresh lone declaration
            # (normalized to U+FFFD) can.
            normal2 = q.add("Normal2", "p",
                            required_capabilities=["cap\ufffd"])
            _t, holds, reason = q.claim_task(normal2.id, "w-old")
            self.assertFalse(holds)
            self.assertEqual(reason, "capabilities")
            card = q.register_worker("w-declared", ["cap\ud800"])
            self.assertEqual(card["capabilities"], ["cap\ufffd"])
            self.assertEqual(q.claim_next("w-declared").id,
                             normal2.id)
            # Persistence: a heartbeat-style save of another row
            # leaves the exact spelling in both tables' JSON, and
            # a reload is still blocked.
            normal2.heartbeat_at = time.time()
            store.save(q)
            raw_caps = store._db.execute(
                "SELECT required_capabilities FROM tasks "
                "WHERE id=?", (legacy.id,)).fetchone()[0]
            self.assertIn("\\ud800", raw_caps)
            self.assertNotIn("cap\\ufffd", raw_caps)
            raw_worker = store._db.execute(
                "SELECT data FROM workers WHERE name='w-old'"
            ).fetchone()[0]
            self.assertIn("\\ud800", raw_worker)
            q2 = store.load()
            self.assertEqual(q2.get(legacy.id).required_capabilities,
                             ["cap\ud800", "normal"])
            self.assertEqual(
                q2.get_worker("w-old")["capabilities"],
                ["cap\ud800", "normal"])
            _t, holds, reason = q2.claim_task(
                legacy.id, "w-fffd",
                capabilities=["cap\ufffd", "normal"])
            self.assertFalse(holds)
            self.assertEqual(reason, LEGACY_CAPABILITY_REASON)
            # Archive/restore moves preserve the exact identity.
            moved = q2.get(legacy.id)
            moved.status = TaskStatus.DONE; moved.notified = True
            self.assertEqual(
                q2.archive_terminal(task_ids=[legacy.id])["archived"],
                [legacy.id])
            store.save(q2)
            q3 = store.load()
            self.assertEqual(
                q3.get_archived(legacy.id).required_capabilities,
                ["cap\ud800", "normal"])
            self.assertEqual(
                q3.unarchive_tasks([legacy.id])["restored"],
                [legacy.id])
            store.save(q3)
            q4 = store.load()
            self.assertEqual(q4.get(legacy.id).required_capabilities,
                             ["cap\ud800", "normal"])
            store.close()
            # Owner migration: explicitly rewriting the stored
            # label to the U+FFFD spelling (and reopening the
            # task) unblocks claiming by the U+FFFD worker.
            db = sqlite3.connect(path)
            db.execute(
                "UPDATE tasks SET required_capabilities=?, "
                "status='pending', claimed_by='', claim_id='' "
                "WHERE id=?",
                (_json.dumps(["cap\ufffd", "normal"]), legacy.id))
            db.commit(); db.close()
            store = SQLiteStore(path); q5 = store.load()
            self.assertEqual(q5.claim_next("w-fffd").id, legacy.id)
            store.close()
        # Dispatcher: legacy task waits pending (never run, never
        # failed as a cycle); normal work still completes.
        q6 = TaskQueue()
        blocked = q6.add("Blocked", "p")
        blocked.required_capabilities = ["cap\ud800"]
        q6.add("Free", "p")
        counts = Dispatcher(q6, lambda t: "ok").run_all()
        self.assertEqual(counts["done"], 1)
        self.assertEqual(counts["pending"], 1)
        self.assertEqual(blocked.status, TaskStatus.PENDING)
        # Web identity ceiling: U+FFFD ceiling + lone declaration
        # claims the normal task, never the legacy one; the board
        # flags the blocked task.
        q7 = TaskQueue()
        blocked = q7.add("Blocked", "p")
        blocked.required_capabilities = ["cap\ud800", "normal"]
        free = q7.add("Free", "p",
                      required_capabilities=["cap\ufffd", "normal"])
        srv, base = self._srv(
            q7, owner_token=self.OWNER,
            worker_tokens={"muse-2": {
                "token": self.W2,
                "capabilities": ["cap\ufffd", "normal"],
                "max_concurrency": 4}})
        try:
            code, out = self._req(
                base, "/api/claim",
                {"worker": "muse-2",
                 "capabilities": ["cap\ud800", "normal"]}, self.W2)
            self.assertEqual(code, 200)
            self.assertEqual(out["task"]["id"], free.id)
            code, _out = self._req(
                base, "/api/claim",
                {"worker": "muse-2",
                 "capabilities": ["cap\ud800", "normal"]}, self.W2)
            self.assertEqual(code, 204)
            self.assertEqual(blocked.status, TaskStatus.PENDING)
            reasons = [e["detail"].get("reason")
                       for e in q7.events(task_id=blocked.id)]
            self.assertIn(LEGACY_CAPABILITY_REASON, reasons)
            # Even a lease already running under this name does
            # not hand its claim_id to a same-name successor via a
            # refused legacy direct claim.
            blocked.status = TaskStatus.RUNNING
            blocked.claimed_by = "muse-2"
            blocked.claim_id = "lease-nonce"
            code, out = self._req(
                base, "/api/message",
                {"type": "claim", "task_id": blocked.id,
                 "worker": "muse-2"}, self.W2)
            self.assertEqual(code, 200)
            self.assertEqual(out["status"], "running")
            self.assertNotIn("claim_id", out)
        finally:
            srv.shutdown(); srv.server_close()

    def test_store_save_change_scoped_archive_not_scanned(self):
        # Round 15 #5: every save used to deep-copy, Unicode-scan,
        # encode and hash EVERY archived result before comparing
        # row hashes, so a heartbeat save held the store lock for
        # O(archive bodies) -- 10000 x 40 KiB results meant ~391
        # MiB of text processed per heartbeat. Saves are now
        # change-scoped: unchanged archived rows contribute only
        # id/revision, bodies are processed on archive/restore/
        # body update, moves stay in one transaction, and
        # workers/events/processed keys write only when changed.
        import os, tempfile
        import coordinator.store as store_mod
        from coordinator import SQLiteStore
        from coordinator.queue import Task
        with tempfile.TemporaryDirectory() as d:
            store = SQLiteStore(os.path.join(d, "hub.db"))
            q = TaskQueue()
            archived_ids = []
            for i in range(400):
                task = Task(title=f"Old{i}", prompt="p",
                            status=TaskStatus.DONE, notified=True,
                            result="x" * 40960)
                q._archived[task.id] = task
                archived_ids.append(task.id)
            active = q.add("Active", "p")
            q.register_worker("w")
            q.mark_processed("seed-key", active.id, "w")
            store.save(q)  # initial full write of the archive
            archive_bytes = 400 * 40960
            # Count body scanning on the heartbeat save: text
            # handed to the surrogate normalizer/sanitizer and
            # rows hashed must stay bounded by the one changed
            # active row, independent of archive size.
            scanned = {"chars": 0, "rows": 0, "row_chars": 0}
            orig_norm = store_mod.normalize_lone_surrogates
            orig_sanitize = store_mod.sanitize_text_value
            orig_hash = store_mod._row_hash
            def counting_norm(text):
                if isinstance(text, str):
                    scanned["chars"] += len(text)
                return orig_norm(text)
            def counting_sanitize(value):
                stack = [value]
                while stack:
                    item = stack.pop()
                    if isinstance(item, str):
                        scanned["chars"] += len(item)
                    elif isinstance(item, dict):
                        stack.extend(item.keys())
                        stack.extend(item.values())
                    elif isinstance(item, (list, tuple, set)):
                        stack.extend(item)
                return orig_sanitize(value)
            def counting_hash(row):
                scanned["rows"] += 1
                scanned["row_chars"] += sum(
                    len(v) for v in row if isinstance(v, str))
                return orig_hash(row)
            statements = []
            store._db.set_trace_callback(statements.append)
            store_mod.normalize_lone_surrogates = counting_norm
            store_mod.sanitize_text_value = counting_sanitize
            store_mod._row_hash = counting_hash
            try:
                active.heartbeat_at = time.time()
                started = time.perf_counter()
                store.save(q)
                elapsed = time.perf_counter() - started
            finally:
                store_mod.normalize_lone_surrogates = orig_norm
                store_mod.sanitize_text_value = orig_sanitize
                store_mod._row_hash = orig_hash
                store._db.set_trace_callback(None)
            self.assertLess(scanned["chars"], archive_bytes // 100)
            self.assertEqual(scanned["rows"], 1)  # active row only
            self.assertLess(scanned["row_chars"],
                            archive_bytes // 100)
            self.assertLess(elapsed, 1.0)
            writes = [s for s in statements
                      if s.lstrip().upper().startswith(
                          ("INSERT", "DELETE", "UPDATE"))]
            self.assertEqual(
                [s for s in writes if "archived_tasks" in s], [])
            self.assertEqual(
                [s for s in writes if "workers" in s
                 or "events" in s or "processed_key" in s], [])
            self.assertEqual(
                len([s for s in writes if "INTO tasks" in s]), 1)
            # Archived body update: exactly that row is processed
            # and written; in-place container edits are caught by
            # the container fingerprint too.
            statements.clear()
            store._db.set_trace_callback(statements.append)
            q.get_archived(archived_ids[0]).result = "y" * 40960
            store.save(q)
            store._db.set_trace_callback(None)
            writes = [s for s in statements
                      if s.lstrip().upper().startswith(
                          ("INSERT", "DELETE", "UPDATE"))]
            self.assertEqual(
                len([s for s in writes
                     if "INTO archived_tasks" in s]), 1)
            self.assertEqual(
                [s for s in writes if "INTO tasks" in s], [])
            edited = q.get_archived(archived_ids[1])
            edited.artifacts.append(
                {"name": "ref", "url": "https://example.invalid/r"})
            edited.required_capabilities.append("normal")
            edited.task_ledger["plan"].append("nested-step")
            store.save(q)
            q2 = store.load()
            self.assertEqual(
                q2.get_archived(archived_ids[0]).result,
                "y" * 40960)
            self.assertEqual(
                q2.get_archived(archived_ids[1]).artifacts,
                [{"name": "ref",
                  "url": "https://example.invalid/r"}])
            self.assertEqual(
                q2.get_archived(
                    archived_ids[1]).required_capabilities,
                ["normal"])
            self.assertEqual(
                q2.get_archived(archived_ids[1])
                .task_ledger["plan"], ["nested-step"])
            self.assertEqual(len(q2.archived()), 400)
            # Archive/restore moves: both tables change in the
            # same save transaction, body intact either way.
            self.assertEqual(
                q2.unarchive_tasks([archived_ids[2]])["restored"],
                [archived_ids[2]])
            store.save(q2)
            q3 = store.load()
            self.assertIsNotNone(q3.get(archived_ids[2]))
            self.assertIsNone(q3.get_archived(archived_ids[2]))
            self.assertEqual(
                q3.archive_terminal(
                    task_ids=[archived_ids[2]])["archived"],
                [archived_ids[2]])
            store.save(q3)
            q4 = store.load()
            self.assertIsNotNone(q4.get_archived(archived_ids[2]))
            self.assertEqual(
                len(q4.get_archived(archived_ids[2]).result), 40960)
            # Events/processed keys: unchanged saves write none;
            # a new event inserts only its own row, a new key
            # syncs the retained window with order preserved.
            store.save(q4)  # steady state after load repair sync
            statements.clear()
            store._db.set_trace_callback(statements.append)
            q4.record_event("probe", active.id, worker="w")
            q4.mark_processed("new-key", active.id, "w")
            store.save(q4)
            store._db.set_trace_callback(None)
            writes = [s for s in statements
                      if s.lstrip().upper().startswith(
                          ("INSERT", "DELETE", "UPDATE"))]
            self.assertEqual(
                len([s for s in writes if "INTO events" in s]), 1)
            self.assertEqual(
                [s for s in writes if "archived_tasks" in s], [])
            q5 = store.load()
            self.assertIn("probe",
                          [e["type"] for e in q5.events()])
            self.assertEqual(list(q5._processed)[-1], "new-key")
            self.assertTrue(q5.was_processed("seed-key"))
            # Worker touch writes the card only.
            store.save(q5)
            statements.clear()
            store._db.set_trace_callback(statements.append)
            q5.touch_worker("w")
            store.save(q5)
            store._db.set_trace_callback(None)
            writes = [s for s in statements
                      if s.lstrip().upper().startswith(
                          ("INSERT", "DELETE", "UPDATE"))]
            self.assertEqual(
                len([s for s in writes if "INTO workers" in s]), 1)
            self.assertEqual(
                [s for s in writes if "archived_tasks" in s
                 or "INTO tasks" in s or "INTO events" in s
                 or "processed_key" in s], [])
            store.close()

    def test_object_key_normalization_collision_refused(self):
        # Round 14 #7: two distinct object keys that normalize to
        # the same key (U+FFFD vs a lone surrogate in the same
        # position, or an astral character vs its surrogate-pair
        # spelling) used to collapse silently, the later value
        # overwriting the earlier in the stored budget/ledger.
        # Every stored-object ingress now refuses the collision
        # (ValueError, 400 on the web) before anything is written;
        # a collision-free object still stores with its text
        # values (and lone-surrogate keys) normalized to U+FFFD.
        from coordinator import (claim_msg, result_msg, apply_message,
                                 sanitize_text_value)
        from coordinator.protocol import input_required_msg
        collide = {"x\ufffd": 1, "x\ud800": 2}
        with self.assertRaises(ValueError):
            sanitize_text_value(collide)
        with self.assertRaises(ValueError):
            sanitize_text_value({"outer": [collide]})
        with self.assertRaises(ValueError):
            sanitize_text_value(
                {"\U0001f600": 1, "\ud83d\ude00": 2})
        with self.assertRaises(ValueError):
            sanitize_text_value({("x\ufffd",): 1, ("x\ud800",): 2})
        self.assertEqual(
            sanitize_text_value({"x\ud800": "v\ud800", "y": 2}),
            {"x\ufffd": "v\ufffd", "y": 2})
        # Create ingresses: budget, ledgers, input_request. The
        # refusal stores no task and consumes no idempotency key.
        q = TaskQueue()
        for kwargs in ({"budget": collide},
                       {"budget": {"outer": collide}},
                       {"task_ledger": collide},
                       {"progress_ledger": collide},
                       {"input_request": {"question": "q", **collide}}):
            with self.assertRaises(ValueError):
                q.add("A", "p", idempotency_key="collide-k", **kwargs)
            self.assertEqual(q.all(), [])
        task = q.add("A", "p", idempotency_key="collide-k",
                     budget={"x\ud800": "v\ud800"})
        self.assertEqual(task.budget, {"x\ufffd": "v\ufffd"})
        # Result / input_required objects: refused with the lease
        # intact and the result key unconsumed.
        apply_message(q, claim_msg(task.id, "w"))
        claim_id = task.claim_id
        with self.assertRaises(ValueError):
            apply_message(q, result_msg(
                task.id, "w", True, result=dict(collide),
                idempotency_key="res-collide", claim_id=claim_id))
        self.assertEqual(task.status, TaskStatus.RUNNING)
        self.assertEqual(task.claim_id, claim_id)
        with self.assertRaises(ValueError):
            apply_message(q, input_required_msg(
                task.id, "w", {"question": "q", **collide},
                claim_id=claim_id))
        self.assertEqual(task.status, TaskStatus.RUNNING)
        apply_message(q, result_msg(
            task.id, "w", True, result={"x\ud800": "v\ud800"},
            idempotency_key="res-collide", claim_id=claim_id))
        self.assertEqual(task.status, TaskStatus.DONE)
        self.assertEqual(task.result, {"x\ufffd": "v\ufffd"})
        # Worker meta / owner ledger writes refuse before mutating.
        q = TaskQueue(); task = q.add("A", "p")
        card = q.register_worker("w", ["cap-a"], meta={"a": 1})
        with self.assertRaises(ValueError):
            q.register_worker("w", ["cap-b"], meta=dict(collide))
        card = q.get_worker("w")
        self.assertEqual(card["capabilities"], ["cap-a"])
        self.assertEqual(card["meta"], {"a": 1})
        with self.assertRaises(ValueError):
            q.update_ledger(task.id, task_ledger=dict(collide))
        self.assertNotIn("x\ufffd", task.task_ledger)
        # Web: create budget, ledger route and worker meta are 400
        # (the ledger route maps only "object" errors to 400), and
        # a collision-free budget still creates normalized.
        q = TaskQueue()
        srv, base = self._srv(q, owner_token=self.OWNER)
        try:
            code, _out = self._req(
                base, "/api/tasks",
                {"title": "A", "prompt": "p", "budget": collide},
                self.OWNER)
            self.assertEqual(code, 400)
            self.assertEqual(q.all(), [])
            code, out = self._req(
                base, "/api/tasks",
                {"title": "A", "prompt": "p",
                 "budget": {"x\ud800": "v\ud800"}}, self.OWNER)
            self.assertEqual(code, 201)
            self.assertEqual(out["task"]["budget"],
                             {"x\ufffd": "v\ufffd"})
            task_id = out["task"]["id"]
            code, _out = self._req(
                base, f"/api/tasks/{task_id}/ledger",
                {"task_ledger": collide}, self.OWNER)
            self.assertEqual(code, 400)
            code, _out = self._req(
                base, "/api/workers",
                {"worker": "w-meta", "meta": collide}, self.OWNER)
            self.assertEqual(code, 400)
            self.assertIsNone(q.get_worker("w-meta"))
            task = q.get(task_id)
            apply_message(q, claim_msg(task.id, "w"))
            code, _out = self._req(
                base, "/api/message",
                {"type": "result", "task_id": task_id, "worker": "w",
                 "ok": True, "result": collide,
                 "claim_id": task.claim_id}, self.OWNER)
            self.assertEqual(code, 400)
            self.assertEqual(task.status, TaskStatus.RUNNING)
        finally:
            srv.shutdown(); srv.server_close()

    def test_detailed_notifier_entry_wins_over_legacy(self):
        # Round 10 #5: a notifier providing BOTH a legacy entry
        # (task_finished / notify, sent list only) and an explicit
        # detailed entry (notify_detailed / task_finished_detailed)
        # must route through the detailed one -- the legacy return
        # would discard the detailed entry's failed channels and
        # settle a task whose custom channel never delivered.
        from coordinator import Notifier
        from coordinator.notify import deliver_task_finished_detailed
        def boom(url, payload, headers=None):
            raise AssertionError("built-in sender must not run")

        class BothFinishedAndNotifyDetailed(Notifier):
            def __init__(self, **kw):
                super().__init__(**kw)
                self.legacy_calls = 0; self.seen_skips = []
            def task_finished(self, t):
                self.legacy_calls += 1; return ["webhook"]
            def notify_detailed(self, title, body, event="task",
                                task_id="", skip_channels=()):
                self.seen_skips.append(list(skip_channels))
                if not skip_channels:
                    return {"configured": ["webhook", "custom"],
                            "sent": ["webhook"],
                            "failed": ["custom"], "skipped": []}
                return {"configured": ["webhook", "custom"],
                        "sent": ["custom"], "failed": [],
                        "skipped": ["webhook"]}
        q = TaskQueue(); task = q.add("T", "p")
        task.status = TaskStatus.DONE
        both = BothFinishedAndNotifyDetailed(
            webhook_url="https://example.com/hook", sender=boom)
        outcome = deliver_task_finished_detailed(both, task)
        self.assertFalse(outcome["settled"])
        self.assertEqual(outcome["configured"],
                         ["webhook", "custom"])
        self.assertEqual(outcome["failed"], ["custom"])
        self.assertEqual(both.legacy_calls, 0)
        # retry re-enters the detailed entry, skipping webhook
        outcome = deliver_task_finished_detailed(both, task)
        self.assertTrue(outcome["settled"])
        self.assertEqual(both.seen_skips, [[], ["webhook"]])
        self.assertEqual(both.legacy_calls, 0)

        class BothNotifyAndDetailed(Notifier):
            def __init__(self):
                super().__init__(); self.legacy_calls = 0
            def notify(self, title, body, event="task", task_id=""):
                self.legacy_calls += 1; return ["custom"]
            def task_finished_detailed(self, t):
                return {"configured": ["custom"], "sent": [],
                        "failed": ["custom"], "skipped": []}
        task2 = q.add("T2", "p"); task2.status = TaskStatus.DONE
        both2 = BothNotifyAndDetailed()
        outcome = deliver_task_finished_detailed(both2, task2)
        self.assertFalse(outcome["settled"])
        self.assertEqual(both2.legacy_calls, 0)

        class BothNotifyAndNotifyDetailed(Notifier):
            def __init__(self):
                super().__init__(); self.legacy_calls = 0
            def notify(self, title, body, event="task", task_id=""):
                self.legacy_calls += 1; return ["custom"]
            def notify_detailed(self, title, body, event="task",
                                task_id="", skip_channels=()):
                return {"configured": ["custom"], "sent": [],
                        "failed": ["custom"], "skipped": []}
        task3 = q.add("T3", "p"); task3.status = TaskStatus.DONE
        both3 = BothNotifyAndNotifyDetailed()
        self.assertFalse(
            deliver_task_finished_detailed(both3, task3)["settled"])
        self.assertEqual(both3.legacy_calls, 0)

        # duck-typed notifier: same priority
        class DuckBoth:
            def __init__(self):
                self.legacy_calls = 0
            def task_finished(self, t):
                self.legacy_calls += 1; return ["custom"]
            def notify_detailed(self, title, body, event="task",
                                task_id="", skip_channels=()):
                return {"configured": ["custom"], "sent": [],
                        "failed": ["custom"], "skipped": []}
        task4 = q.add("T4", "p"); task4.status = TaskStatus.DONE
        duck = DuckBoth()
        self.assertFalse(
            deliver_task_finished_detailed(duck, task4)["settled"])
        self.assertEqual(duck.legacy_calls, 0)

    def test_explicit_detailed_not_presettled_by_builtin_channels(self):
        # Round 10 #6: an explicit detailed entry that adds a
        # custom channel beside a built-in one must not be
        # pre-settled from configured_channels on retry -- the
        # built-in channel being delivered says nothing about the
        # custom one. Its outcome's configured set decides.
        from coordinator import Notifier
        from coordinator.notify import deliver_task_finished_detailed

        class CustomDetailed(Notifier):
            def __init__(self):
                super().__init__(bark_key="k"); self.calls = 0
            def task_finished_detailed(self, t):
                self.calls += 1
                if self.calls == 1:
                    return {"configured": ["bark", "custom"],
                            "sent": ["bark"], "failed": ["custom"],
                            "skipped": []}
                return {"configured": ["bark", "custom"],
                        "sent": ["custom"], "failed": [],
                        "skipped": ["bark"]}
        q = TaskQueue(); task = q.add("T", "p")
        task.status = TaskStatus.DONE
        notifier = CustomDetailed()
        outcome = deliver_task_finished_detailed(notifier, task)
        self.assertFalse(outcome["settled"])
        self.assertEqual(outcome["configured"], ["bark", "custom"])
        self.assertEqual(task.notification_delivered_channels,
                         ["bark"])
        # retry: built-in list is fully delivered, yet the entry
        # is called again and only its outcome settles the task
        outcome = deliver_task_finished_detailed(notifier, task)
        self.assertEqual(notifier.calls, 2)
        self.assertTrue(outcome["settled"])
        self.assertEqual(outcome["sent"], ["custom"])
        self.assertEqual(outcome["delivered_channels"],
                         ["bark", "custom"])

        # same through an explicit notify_detailed entry
        class CustomNotifyDetailed(Notifier):
            def __init__(self):
                super().__init__(bark_key="k")
                self.seen_skips = []
            def notify_detailed(self, title, body, event="task",
                                task_id="", skip_channels=()):
                self.seen_skips.append(list(skip_channels))
                if not skip_channels:
                    return {"configured": ["bark", "custom"],
                            "sent": ["bark"], "failed": ["custom"],
                            "skipped": []}
                return {"configured": ["bark", "custom"],
                        "sent": ["custom"], "failed": [],
                        "skipped": ["bark"]}
        task2 = q.add("T2", "p"); task2.status = TaskStatus.DONE
        notifier2 = CustomNotifyDetailed()
        self.assertFalse(
            deliver_task_finished_detailed(notifier2, task2)["settled"])
        outcome = deliver_task_finished_detailed(notifier2, task2)
        self.assertTrue(outcome["settled"])
        self.assertEqual(notifier2.seen_skips, [[], ["bark"]])

        # detailed entry reporting its custom channel deconfigured
        # settles by its outcome -- after being called, not before
        class DeconfiguredDetailed(Notifier):
            def __init__(self):
                super().__init__(bark_key="k"); self.calls = 0
            def task_finished_detailed(self, t):
                self.calls += 1
                return {"configured": ["bark"], "sent": [],
                        "failed": [], "skipped": ["bark"]}
        task3 = q.add("T3", "p"); task3.status = TaskStatus.DONE
        task3.notification_delivered_channels = ["bark"]
        notifier3 = DeconfiguredDetailed()
        outcome = deliver_task_finished_detailed(notifier3, task3)
        self.assertEqual(notifier3.calls, 1)
        self.assertTrue(outcome["settled"])

        # plain built-in notifier keeps deconfigured settlement:
        # every still-configured channel delivered settles without
        # sending anything again
        def boom(url, payload, headers=None):
            raise AssertionError("built-in sender must not run")
        task4 = q.add("T4", "p"); task4.status = TaskStatus.DONE
        task4.notification_delivered_channels = ["bark"]
        outcome = deliver_task_finished_detailed(
            Notifier(bark_key="k", sender=boom), task4)
        self.assertTrue(outcome["settled"])
        self.assertEqual(outcome["sent"], [])
        self.assertEqual(outcome["skipped"], ["bark"])

    def test_delivered_channels_round_trip_without_caps(self):
        # Round 10 #7: save and restore share one contract -- a
        # delivered 65-character channel name and a 17th channel
        # survive a restart exactly, so an acked channel is never
        # re-sent. (Restore used to cap at 64 chars / 16 channels
        # while save persisted the whole list.)
        import json as _json, os, sqlite3, tempfile
        from coordinator import SQLiteStore
        channels = ["c" * 65] + [f"ch{i}" for i in range(16)]
        self.assertEqual(len(channels), 17)
        path = tempfile.mktemp(suffix=".db")
        try:
            q = TaskQueue(); task = q.add("T", "p")
            task.status = TaskStatus.DONE
            task.notification_delivered_channels = list(channels)
            store = SQLiteStore(path); store.save(q)
            q2 = store.load()
            self.assertEqual(
                q2.get(task.id).notification_delivered_channels,
                channels)
            # a second save/load cycle is stable too
            store.save(q2)
            self.assertEqual(
                store.load().get(task.id)
                .notification_delivered_channels, channels)
            store.close()
            # already-saved record written by an older/other
            # writer: restore preserves it whole as well
            db = sqlite3.connect(path)
            db.execute(
                "UPDATE tasks SET "
                "notification_delivered_channels=? WHERE id=?",
                (_json.dumps(channels), task.id))
            db.commit(); db.close()
            store = SQLiteStore(path)
            self.assertEqual(
                store.load().get(task.id)
                .notification_delivered_channels, channels)
            store.close()
            # corrupt entries normalize the same way on save:
            # duplicates / empties / non-strings never round-trip
            q = TaskQueue(); task = q.add("T", "p")
            task.notification_delivered_channels = [
                "bark", "bark", "", None, 7, "c" * 65]
            store = SQLiteStore(path); store.save(q)
            self.assertEqual(
                store.load().get(task.id)
                .notification_delivered_channels,
                ["bark", "c" * 65])
            store.close()
        finally:
            if os.path.exists(path):
                os.unlink(path)

    def test_credential_trailing_hyphen_still_detected(self):
        # Round 9 #8: token bodies ending in "-" (a non-word char)
        # must still match; the possessive quantifier eats the
        # hyphen, so a trailing \b would never be found. Fake
        # credential shapes only.
        from coordinator.protocol import contains_secret, validate_result
        samples = [
            "ghp_" + "a" * 12 + "-",
            "github_pat_" + "a" * 12 + "-",
            "sk_live_" + "a" * 12 + "-",
            "sk-" + "a" * 20 + "-",
            "12345678:AA" + "a" * 30 + "-",
            "eyJ" + "a" * 10 + "." + "b" * 10 + "." + "c" * 10 + "-",
        ]
        for sample in samples:
            for suffix in ("", " ", ".", ")", "\nnext"):
                self.assertTrue(contains_secret(sample + suffix),
                                sample[:16] + repr(suffix))
        # below the body-length floor even counting the hyphen:
        # still clean
        self.assertFalse(contains_secret("ghp_" + "a" * 10 + "-"))
        self.assertFalse(contains_secret("sk-" + "a" * 18 + "-"))
        # result guard rejects the trailing-hyphen shape too
        q = TaskQueue(); t = q.add("T", "p")
        reason = validate_result(
            t, {"ok": True, "result": "leaked " + samples[0]})
        self.assertIn("credential", reason)

    def test_install_checks_execstart_python_before_overwriting(self):
        # Round 9 #7: install.sh checks the ExecStart interpreter
        # (not PATH python3) for Python >= 3.12 BEFORE touching
        # the install dir; a too-old interpreter leaves the old
        # program and env untouched.
        import os, shutil, subprocess, tempfile
        from pathlib import Path
        root = Path(__file__).resolve().parent.parent
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            src, dst, env_file = tmp / "src", tmp / "dst", tmp / "env"
            (src / "deploy").mkdir(parents=True)
            shutil.copytree(root / "coordinator", src / "coordinator",
                            ignore=shutil.ignore_patterns("__pycache__"))
            for name in ("worker_client.py", "app.py",
                         "orchestrator_demo.py", "VERSION"):
                shutil.copy(root / name, src / name)
            for name in ("install.sh", "muse-coordinator.service",
                         "muse-coordinator.env.example"):
                shutil.copy(root / "deploy" / name, src / "deploy" / name)
            (dst / "coordinator").mkdir(parents=True)
            sentinel = dst / "coordinator" / "old-program.txt"
            sentinel.write_text("old")
            fake = tmp / "fake-python"
            service = src / "deploy" / "muse-coordinator.service"
            service.write_text(service.read_text().replace(
                "ExecStart=/usr/bin/python3",
                f"ExecStart={fake}"))
            env = {**os.environ, "MUSE_SKIP_SYSTEMD": "1",
                   "MUSE_INSTALL_DIR": str(dst),
                   "MUSE_ENV_FILE": str(env_file),
                   "COORDINATOR_TOKEN": "t" * 40,
                   "COORDINATOR_OWNER_TOKEN": "o" * 40}
            # too-old interpreter: refuses, nothing overwritten
            fake.write_text("#!/bin/sh\n"
                            "if [ \"$1\" = \"--version\" ]; then\n"
                            "  echo 'Python 3.9.25'; exit 0; fi\n"
                            "exit 1\n")
            fake.chmod(0o755)
            run = subprocess.run(["sh", "deploy/install.sh"], cwd=src,
                                 env=env, capture_output=True, text=True)
            self.assertNotEqual(run.returncode, 0)
            self.assertIn("3.12", run.stderr)
            self.assertTrue(sentinel.exists())
            self.assertFalse(env_file.exists())
            # acceptable interpreter: install proceeds and replaces
            fake.write_text("#!/bin/sh\nexit 0\n")
            fake.chmod(0o755)
            run = subprocess.run(["sh", "deploy/install.sh"], cwd=src,
                                 env=env, capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertFalse(sentinel.exists())
            self.assertTrue((dst / "coordinator" / "notify.py").exists())
            self.assertEqual((dst / "VERSION").read_text().strip(),
                             (root / "VERSION").read_text().strip())

    def test_archive_long_chain_limit_not_quadratic(self):
        # Round 9 #10: 10000-task terminal chain, limit 5000.
        # Over-limit roots are judged from the precomputed closure
        # bitset, not by re-walking 5001 units per root under the
        # queue lock (the old walk took ~14s in isolation).
        import time as _time
        q = TaskQueue(); ids = []; prev = None
        for i in range(10000):
            t = q.add(f"T{i}", "p",
                      depends_on=[prev] if prev else None)
            t.status = TaskStatus.DONE; t.notified = True
            t.finished_at = 1000.0 + i
            ids.append(t.id); prev = t.id
        start = _time.monotonic()
        out = q.archive_terminal(limit=5000)
        self.assertLess(_time.monotonic() - start, 2.0)
        # downstream half archives whole; upstream half stays
        self.assertEqual(set(out["archived"]), set(ids[5000:]))
        self.assertEqual(out["active_count"], 5000)
        self.assertEqual(out["archived_count"], 5000)
        # smaller downstream unit still moves in the same call,
        # and a closure shrunk by an earlier archive re-judges
        q = TaskQueue()
        p = q.add("P", "p"); a = q.add("A", "p", depends_on=[p.id])
        b = q.add("B", "p", depends_on=[a.id])
        for t in (p, a, b):
            t.status = TaskStatus.DONE; t.notified = True
        out = q.archive_terminal(limit=1, task_ids=[p.id, a.id, b.id])
        self.assertEqual(out["archived"], [b.id])
        self.assertEqual(out["skipped"],
                         {p.id: "limit", a.id: "limit"})
        q = TaskQueue()
        v = q.add("V", "p"); a = q.add("A", "p", depends_on=[v.id])
        for t in (v, a):
            t.status = TaskStatus.DONE; t.notified = True
        out = q.archive_terminal(limit=2, task_ids=[a.id, v.id])
        self.assertEqual(out["archived"], [a.id, v.id])

    def test_partial_channel_ack_is_persistence_pending(self):
        # Round 9 #11: bark delivered, webhook failed, save fails
        # -> 500 with the task in persistence_pending (not []),
        # task still un-notified; tracking clears only after a
        # commit lands, and bark is never re-sent meanwhile.
        from coordinator import Notifier
        attempts = []; state = {"webhook_down": True}
        def sender(url, payload, headers=None):
            channel = "webhook" if "example.com" in url else "bark"
            attempts.append(channel)
            if channel == "webhook" and state["webhook_down"]:
                raise OSError("503")
        class FlakyStore:
            fail = True
            def save(self, queue):
                if FlakyStore.fail:
                    raise OSError("disk full")
        q = TaskQueue(); task = q.add("T", "p")
        task.status = TaskStatus.DONE; task.claimed_by = "w"
        srv, base = self._srv(
            q, store=FlakyStore(), owner_token=self.OWNER,
            notifier=Notifier(bark_key="k",
                              webhook_url="https://example.com/hook",
                              sender=sender))
        try:
            code, out = self._req(
                base, "/api/maintenance/retry-notifications",
                {}, self.OWNER)
            self.assertEqual(code, 500)
            self.assertEqual(out["failed"], [task.id])
            self.assertEqual(out["persistence_pending"], [task.id])
            self.assertFalse(task.notified)
            self.assertEqual(task.notification_delivered_channels,
                             ["bark"])
            self.assertEqual(q.notification_channel_unpersisted(),
                             {task.id: ["bark"]})
            self.assertEqual(attempts, ["bark", "webhook"])
            # save still failing, webhook still down: only webhook
            # is re-attempted, ack stays tracked and reported
            code, out = self._req(
                base, "/api/maintenance/retry-notifications",
                {}, self.OWNER)
            self.assertEqual(code, 500)
            self.assertEqual(out["persistence_pending"], [task.id])
            self.assertEqual(attempts, ["bark", "webhook", "webhook"])
            # disk recovers while webhook is still down: the ack
            # commits, tracking clears, task stays pending
            FlakyStore.fail = False
            code, out = self._req(
                base, "/api/maintenance/retry-notifications",
                {}, self.OWNER)
            self.assertEqual((code, out["failed"]), (200, [task.id]))
            self.assertEqual(out["persistence_pending"], [])
            self.assertEqual(q.notification_channel_unpersisted(), {})
            self.assertFalse(task.notified)
            # webhook recovers: only webhook sent, now settled
            state["webhook_down"] = False
            code, out = self._req(
                base, "/api/maintenance/retry-notifications",
                {}, self.OWNER)
            self.assertEqual((code, out["delivered"]), (200, [task.id]))
            self.assertTrue(task.notified)
            self.assertEqual(attempts.count("bark"), 1)
        finally:
            srv.shutdown(); srv.server_close()

    def test_notification_recovery_principal_authorization(self):
        # Round-12 architecture #2: lease-less notification
        # recovery (migration marker OR a new-version channel
        # failure) is triggered only by the executor under its
        # identity-bound token, the owner, or trusted-mode
        # shared/anon. A shared collaborator token beside a
        # separate owner token proves no executor identity --
        # naming the executor must not trigger their pending
        # delivery, by name alone or via a deduplicated replay.
        from coordinator import (Notifier, InvalidTransition,
                                 apply_message_detailed)
        def pending_queue():
            q = TaskQueue()
            t = q.add("Done", "p")
            t.status = TaskStatus.DONE; t.result = "ok"
            t.claimed_by = "exec-1"; t.notified = False
            t.notification_recovery_pending = True
            return q, t
        def counting_notifier(state):
            def sender(url, payload, headers=None):
                state["attempts"] += 1
            return Notifier(webhook_url="https://example.com/hook",
                            sender=sender)
        replay = lambda tid, **kw: {"type": "result", "task_id": tid,
                                    "worker": "exec-1", "ok": True,
                                    "result": "ok", **kw}
        # shared collaborator + separate owner: refused both ways,
        # then the owner recovers the same pending delivery
        q, task = pending_queue()
        q.mark_processed(f"{task.id}\0exec-1\0k1", task.id, "exec-1")
        state = {"attempts": 0}
        srv, base = self._srv(
            q, token=self.SHARED, owner_token=self.OWNER,
            notifier=counting_notifier(state))
        try:
            code, _ = self._req(base, "/api/message",
                                replay(task.id), self.SHARED)
            self.assertEqual(code, 409)  # claim_id required
            self.assertEqual(state["attempts"], 0)
            self.assertFalse(task.notified)
            self.assertTrue(task.notification_recovery_pending)
            # even a matching scoped key only deduplicates; it
            # does not let the collaborator trigger the resend
            code, out = self._req(
                base, "/api/message",
                replay(task.id, idempotency_key="k1"), self.SHARED)
            self.assertEqual((code, out["deduplicated"]), (200, True))
            self.assertEqual(state["attempts"], 0)
            self.assertFalse(task.notified)
            self.assertTrue(task.notification_recovery_pending)
            # owner naming the executor recovers it (legacy path
            # unharmed), exactly once
            code, out = self._req(base, "/api/message",
                                  replay(task.id), self.OWNER)
            self.assertEqual(code, 200)
            self.assertEqual(state["attempts"], 1)
            self.assertTrue(task.notified)
            self.assertFalse(task.notification_recovery_pending)
        finally:
            srv.shutdown(); srv.server_close()
        # identity-bound executor recovers its own; another bound
        # identity can neither name the executor nor recover as
        # itself
        q, task = pending_queue()
        state = {"attempts": 0}
        other = "worker9-token-0123456789abcdef012"
        srv, base = self._srv(
            q, owner_token=self.OWNER,
            worker_tokens={"exec-1": self.W2, "other-1": other},
            notifier=counting_notifier(state))
        try:
            code, _ = self._req(base, "/api/message",
                                replay(task.id), other)
            self.assertEqual(code, 403)  # bound to other-1
            code, _ = self._req(
                base, "/api/message",
                {**replay(task.id), "worker": "other-1"}, other)
            self.assertEqual(code, 409)
            self.assertEqual(state["attempts"], 0)
            self.assertTrue(task.notification_recovery_pending)
            code, out = self._req(base, "/api/message",
                                  replay(task.id), self.W2)
            self.assertEqual(code, 200)
            self.assertEqual(state["attempts"], 1)
            self.assertTrue(task.notified)
            self.assertFalse(task.notification_recovery_pending)
        finally:
            srv.shutdown(); srv.server_close()
        # trusted mode (shared token, no separate owner): the
        # legacy executor replay still recovers -- no migration
        # regression where shared is owner-equivalent
        q, task = pending_queue()
        state = {"attempts": 0}
        srv, base = self._srv(
            q, token=self.SHARED,
            notifier=counting_notifier(state))
        try:
            code, out = self._req(base, "/api/message",
                                  replay(task.id), self.SHARED)
            self.assertEqual(code, 200)
            self.assertEqual(state["attempts"], 1)
            self.assertTrue(task.notified)
        finally:
            srv.shutdown(); srv.server_close()
        # protocol layer enforces the same verdict when the hub
        # passes it; in-process default stays trusted
        q, task = pending_queue()
        with self.assertRaises(InvalidTransition):
            apply_message_detailed(
                q, replay(task.id),
                notification_recovery_authorized=False)
        self.assertTrue(task.notification_recovery_pending)
        _t, dedup = apply_message_detailed(q, replay(task.id))
        self.assertTrue(dedup)

    def test_dedup_resend_requires_terminal_executor(self):
        # Round 13 #7: A keyed failure -> retry, B re-claims and
        # finishes, B's notification still pending. A replaying
        # its OWN old key deduplicates (idempotent response kept,
        # B's result untouched) but must not trigger B's pending
        # delivery merely for having a bound identity: the resend
        # gate compares the bound identity with the terminal
        # claimed_by. The terminal executor, the owner, and
        # trusted-mode shared still trigger it.
        from coordinator import Notifier
        token_a = self.W2
        token_b = "worker3-token-0123456789abcdef012"
        def scenario():
            q = TaskQueue(); state = {"attempts": 0}
            def sender(url, payload, headers=None):
                state["attempts"] += 1
                if state["attempts"] == 1:
                    raise RuntimeError("channel down")
            srv, base = self._srv(
                q, owner_token=self.OWNER,
                worker_tokens={"exec-a": token_a, "exec-b": token_b},
                notifier=Notifier(
                    webhook_url="https://example.com/hook",
                    sender=sender))
            code, out = self._req(base, "/api/tasks",
                                  {"title": "T", "prompt": "p"},
                                  self.OWNER)
            assert code == 201, out
            tid = out["task"]["id"]
            code, env = self._req(base, "/api/claim", {}, token_a)
            assert code == 200, env
            claim_a = env["task"]["claim_id"]
            code, out = self._req(base, "/api/message", {
                "type": "result", "task_id": tid, "worker": "exec-a",
                "ok": False, "error": "try again",
                "idempotency_key": "a-old-key",
                "claim_id": claim_a}, token_a)
            assert (code, out["status"]) == (200, "pending"), out
            code, env = self._req(base, "/api/claim", {}, token_b)
            assert code == 200, env
            code, out = self._req(base, "/api/message", {
                "type": "result", "task_id": tid, "worker": "exec-b",
                "ok": True, "result": "b-result",
                "idempotency_key": "b-final-key",
                "claim_id": env["task"]["claim_id"]}, token_b)
            assert (code, out["status"]) == (200, "done"), out
            task = q.get(tid)
            # B's first delivery failed: still pending, B executor.
            assert state["attempts"] == 1, state
            assert not task.notified and task.claimed_by == "exec-b"
            return q, task, state, srv, base, claim_a
        replay_a = lambda task, claim_a="": {
            "type": "result", "task_id": task.id, "worker": "exec-a",
            "ok": False, "error": "try again",
            "idempotency_key": "a-old-key",
            **({"claim_id": claim_a} if claim_a else {})}
        for trigger in ("executor", "owner"):
            with self.subTest(trigger=trigger):
                q, task, state, srv, base, claim_a = scenario()
                try:
                    # A replays its old key (even echoing its old
                    # claim_id): deduplicated, no resend triggered.
                    code, out = self._req(
                        base, "/api/message",
                        replay_a(task, claim_a), token_a)
                    self.assertEqual(
                        (code, out["deduplicated"], out["status"]),
                        (200, True, "done"))
                    self.assertEqual(state["attempts"], 1)
                    self.assertFalse(task.notified)
                    self.assertEqual(task.result, "b-result")
                    self.assertEqual(task.claimed_by, "exec-b")
                    if trigger == "executor":
                        code, out = self._req(base, "/api/message", {
                            "type": "result", "task_id": task.id,
                            "worker": "exec-b", "ok": True,
                            "result": "b-result",
                            "idempotency_key": "b-final-key"}, token_b)
                    else:
                        # Owner replaying A's old key may still
                        # trigger B's pending delivery.
                        code, out = self._req(
                            base, "/api/message", replay_a(task),
                            self.OWNER)
                    self.assertEqual(
                        (code, out["deduplicated"]), (200, True))
                    self.assertEqual(state["attempts"], 2)
                    self.assertTrue(task.notified)
                finally:
                    srv.shutdown(); srv.server_close()
        # Trusted shared (no separate owner token) is retained:
        # it may trigger the pending delivery on a dedup replay.
        q = TaskQueue(); task = q.add("T", "p")
        task.status = TaskStatus.DONE; task.result = "b-result"
        task.claimed_by = "exec-b"; task.notified = False
        task.notification_recovery_pending = True
        q.mark_processed(f"{task.id}\0exec-a\0a-old-key",
                         task.id, "exec-a")
        state = {"attempts": 0}
        def sender(url, payload, headers=None):
            state["attempts"] += 1
        srv, base = self._srv(
            q, token=self.SHARED,
            notifier=Notifier(webhook_url="https://example.com/hook",
                              sender=sender))
        try:
            code, out = self._req(base, "/api/message",
                                  replay_a(task), self.SHARED)
            self.assertEqual((code, out["deduplicated"]), (200, True))
            self.assertEqual(state["attempts"], 1)
            self.assertTrue(task.notified)
        finally:
            srv.shutdown(); srv.server_close()

    def test_custom_channel_lone_surrogate_identity_preserved(self):
        # Round 16 #3: "custom\ud800" delivered and
        # "custom\ufffd" failed used to merge into one record
        # under the failed channel's name, so the retry skipped
        # the channel still owed, re-sent the delivered one,
        # and settled wrongly. Channel names are identities:
        # preserved exactly through notify/queue/store (JSON
        # escaped in the row), skip_channels matched by the
        # original spelling.
        import json, os, tempfile
        from coordinator import SQLiteStore
        from coordinator.notify import deliver_task_finished_detailed
        from coordinator.web import _task_dict
        lone = "custom\ud800"; fffd = "custom\ufffd"
        class Custom:
            configured_channels = []
            def __init__(self):
                self.skips = []
            def notify_detailed(self, title, body, event="",
                                task_id="", skip_channels=()):
                self.skips.append(list(skip_channels))
                if not skip_channels:
                    return {"configured": [lone, fffd],
                            "sent": [lone], "failed": [fffd],
                            "skipped": []}
                return {"configured": [lone, fffd],
                        "sent": [fffd], "failed": [],
                        "skipped": list(skip_channels)}
        q = TaskQueue()
        task = q.add("T", "p")
        task.status = TaskStatus.DONE; task.result = "ok"
        notifier = Custom()
        outcome = deliver_task_finished_detailed(notifier, task)
        self.assertFalse(outcome["settled"])
        self.assertEqual(outcome["delivered_channels"], [lone])
        self.assertEqual(outcome["failed"], [fffd])
        q.fail_notification(task.id, outcome["delivered_channels"])
        self.assertEqual(task.notification_delivered_channels,
                         [lone])
        # Web output keeps the identity, JSON-escaped.
        shown = _task_dict(task)["notification_delivered_channels"]
        self.assertEqual(shown, [lone])
        self.assertEqual(
            json.loads(json.dumps(shown)), [lone])
        path = tempfile.mktemp(suffix=".db")
        store = SQLiteStore(path)
        try:
            store.save(q)
            raw = store._db.execute(
                "SELECT notification_delivered_channels FROM tasks "
                "WHERE id=?", (task.id,)).fetchone()[0]
            self.assertIn(r'"custom\ud800"', raw)
            self.assertNotIn("custom\ufffd", raw)
            store.close()
            store = SQLiteStore(path)
            q2 = store.load()
            task2 = q2.get(task.id)
            self.assertEqual(
                task2.notification_delivered_channels, [lone])
            outcome = deliver_task_finished_detailed(
                notifier, task2)
            # The retry skipped exactly the delivered lone-
            # surrogate channel by its original name and sent
            # only the failed U+FFFD channel.
            self.assertEqual(notifier.skips[-1], [lone])
            self.assertTrue(outcome["settled"])
            self.assertEqual(outcome["sent"], [fffd])
            self.assertEqual(outcome["delivered_channels"],
                             [lone, fffd])
            q2.complete_notification(
                task.id, outcome["delivered_channels"])
            store.save(q2); store.close()
            store = SQLiteStore(path)
            q3 = store.load()
            self.assertEqual(
                q3.get(task.id).notification_delivered_channels,
                [lone, fffd])
            self.assertTrue(q3.get(task.id).notified)
        finally:
            store.close()
            if os.path.exists(path):
                os.unlink(path)

    def test_result_payload_compact_metering_exact_boundary(self):
        # Round 16 #4: Python metered with default JSON
        # separators, 5 bytes over the Worker's compact
        # JSON.stringify count, refusing payloads the Worker
        # accepted. Exactly 50,000 compact bytes accept,
        # 50,001 refuse -- string and object results alike
        # (result stays an arbitrary JSON value).
        import json
        from coordinator import claim_msg, result_msg, apply_message
        from coordinator.protocol import (validate_result,
                                          ResultRejected)
        from coordinator.queue import Task
        def compact_len(payload):
            return len(json.dumps(
                payload, ensure_ascii=False,
                separators=(",", ":")).encode("utf-8"))
        # The review's example: 49,957 ASCII chars, no error,
        # empty artifacts = 49,998 compact bytes.
        msg = {"result": "x" * 49957, "error": None,
               "artifacts": []}
        self.assertEqual(compact_len(msg), 49998)
        self.assertIsNone(validate_result(
            Task(title="t", prompt="p"), dict(msg)))
        for size, accepted in ((50000, True), (50001, False)):
            overhead = compact_len(
                {"result": "", "error": None, "artifacts": []})
            msg = {"result": "x" * (size - overhead),
                   "error": None, "artifacts": []}
            self.assertEqual(compact_len(msg), size)
            reason = validate_result(
                Task(title="t", prompt="p"), dict(msg))
            self.assertEqual(reason is None, accepted,
                             (size, reason))
            # Object result at the same exact boundary.
            overhead = compact_len(
                {"result": {"answer": ""}, "error": None,
                 "artifacts": []})
            msg = {"result": {"answer": "y" * (size - overhead)},
                   "error": None, "artifacts": []}
            self.assertEqual(compact_len(msg), size)
            reason = validate_result(
                Task(title="t", prompt="p"), dict(msg))
            self.assertEqual(reason is None, accepted,
                             (size, reason))
        # End to end: an exactly-at-cap object result applies
        # and stores as the object; one byte over is refused,
        # leaves the task running, and does not consume the key.
        q = TaskQueue(); q.register_worker("w", max_concurrency=4)
        task = q.add("T", "p")
        apply_message(q, claim_msg(task.id, "w"))
        overhead = compact_len(
            {"result": {"answer": ""}, "error": "",
             "artifacts": []})
        apply_message(q, result_msg(
            task.id, "w", True,
            result={"answer": "y" * (50000 - overhead)},
            idempotency_key="exact-cap",
            claim_id=task.claim_id))
        self.assertEqual(task.status, TaskStatus.DONE)
        self.assertEqual(len(task.result["answer"]),
                         50000 - overhead)
        task2 = q.add("T2", "p")
        apply_message(q, claim_msg(task2.id, "w"))
        with self.assertRaises(ResultRejected):
            apply_message(q, result_msg(
                task2.id, "w", True,
                result={"answer": "y" * (50001 - overhead)},
                idempotency_key="over-cap",
                claim_id=task2.claim_id))
        self.assertEqual(task2.status, TaskStatus.RUNNING)
        apply_message(q, result_msg(
            task2.id, "w", True, result="small",
            idempotency_key="over-cap",
            claim_id=task2.claim_id))
        self.assertEqual(task2.status, TaskStatus.DONE)

    def test_encode_result_lone_surrogate_key_refused(self):
        # Round 16 #5: encode() sanitized the whole message,
        # rewriting a lone-surrogate result key to U+FFFD, so
        # the decoded success matched an earlier failure's
        # U+FFFD key and was swallowed as a replay. Encoding
        # validates the key first and refuses it unrewritten;
        # a correct key round-trips and still replays.
        from coordinator import claim_msg, result_msg, apply_message
        from coordinator.protocol import (encode, decode,
                                          apply_message_detailed)
        q = TaskQueue(); q.register_worker("w", max_concurrency=4)
        task = q.add("T", "p")
        apply_message(q, claim_msg(task.id, "w"))
        apply_message(q, result_msg(
            task.id, "w", False, error="boom",
            idempotency_key="res\ufffd", claim_id=task.claim_id))
        self.assertEqual(task.status, TaskStatus.PENDING)
        apply_message(q, claim_msg(task.id, "w"))
        bad = result_msg(task.id, "w", True, result="ok",
                         idempotency_key="res\ud800",
                         claim_id=task.claim_id)
        with self.assertRaises(ValueError):
            encode(bad)
        self.assertEqual(bad["idempotency_key"], "res\ud800")
        self.assertEqual(task.status, TaskStatus.RUNNING)
        with self.assertRaises(ValueError):
            encode(result_msg(task.id, "w", True, result="ok",
                              idempotency_key=["res\ud800"],
                              claim_id=task.claim_id))
        # A corrected key applies; its exact replay dedups.
        good = result_msg(task.id, "w", True, result="ok",
                          idempotency_key="res-2\ufffd",
                          claim_id=task.claim_id)
        decoded = decode(encode(good))
        self.assertEqual(decoded["idempotency_key"], "res-2\ufffd")
        _t, dedup = apply_message_detailed(q, decoded)
        self.assertFalse(dedup)
        self.assertEqual(task.status, TaskStatus.DONE)
        _t, dedup = apply_message_detailed(
            q, decode(encode(good)))
        self.assertTrue(dedup)

    def test_worker_card_nested_meta_inplace_edit_persists(self):
        # Round 16 #6: the worker-card fingerprint shallow-
        # copied meta, sharing the nested dict with the live
        # card, so an in-place meta edit through get_worker()
        # updated the fingerprint too and the next save wrote
        # nothing (restart reverted it). The committed
        # fingerprint now holds an independent nested snapshot.
        import os, tempfile
        from coordinator import SQLiteStore
        path = tempfile.mktemp(suffix=".db")
        store = SQLiteStore(path)
        try:
            q = TaskQueue()
            q.register_worker("w", meta={"limits": {"daily": 1}})
            store.save(q)
            # Unchanged save writes no worker row.
            statements = []
            store._db.set_trace_callback(statements.append)
            store.save(q)
            store._db.set_trace_callback(None)
            self.assertEqual(
                [s for s in statements
                 if s.lstrip().upper().startswith(
                     ("INSERT", "DELETE", "UPDATE"))], [])
            q.get_worker("w")["meta"]["limits"]["daily"] = 2
            store.save(q); store.close()
            store = SQLiteStore(path)
            q2 = store.load()
            self.assertEqual(
                q2.get_worker("w")["meta"]["limits"]["daily"], 2)
            # Again after a load (primed fingerprint), and a
            # nested list edit beside it.
            store.save(q2)
            card = q2.get_worker("w")
            card["meta"]["limits"]["daily"] = 3
            card["capabilities"].append("normal")
            store.save(q2); store.close()
            store = SQLiteStore(path)
            q3 = store.load()
            self.assertEqual(
                q3.get_worker("w")["meta"]["limits"]["daily"], 3)
            self.assertIn("normal",
                          q3.get_worker("w")["capabilities"])
        finally:
            store.close()
            if os.path.exists(path):
                os.unlink(path)

    def test_archived_plan_edit_beyond_fingerprint_cap_persists(self):
        # Round 16 #7: with 256 plan items the container
        # fingerprint truncated before the last item, so
        # replacing it in place (same length, no revision
        # bump) saved as "unchanged" and a restart reverted
        # it. Past the cap the whole container now compares
        # against an independent snapshot; an unchanged
        # archived body is still skipped entirely.
        import os, tempfile
        from coordinator import SQLiteStore
        from coordinator.queue import Task
        path = tempfile.mktemp(suffix=".db")
        store = SQLiteStore(path)
        try:
            q = TaskQueue()
            archived = Task(title="A", prompt="p",
                            status=TaskStatus.DONE, notified=True,
                            result="x" * 40960)
            archived.task_ledger = {
                "known_facts": [], "unknowns": [],
                "assumptions": [],
                "plan": [f"step-{i}" for i in range(256)]}
            q._archived[archived.id] = archived
            store.save(q)
            # Unchanged: no archived row is rewritten.
            statements = []
            store._db.set_trace_callback(statements.append)
            store.save(q)
            store._db.set_trace_callback(None)
            self.assertEqual(
                [s for s in statements
                 if "archived_tasks" in s
                 and s.lstrip().upper().startswith(
                     ("INSERT", "DELETE", "UPDATE"))], [])
            q.get_archived(archived.id).task_ledger["plan"][-1] = \
                {"step": "edited"}
            store.save(q); store.close()
            store = SQLiteStore(path)
            q2 = store.load()
            self.assertEqual(
                q2.get_archived(archived.id)
                .task_ledger["plan"][-1], {"step": "edited"})
            self.assertEqual(
                len(q2.get_archived(archived.id).result), 40960)
            # Nested in-place edit past the cap, after a load.
            store.save(q2)
            q2.get_archived(archived.id) \
                .task_ledger["plan"][-1]["step"] = "edited-again"
            store.save(q2); store.close()
            store = SQLiteStore(path)
            q3 = store.load()
            self.assertEqual(
                q3.get_archived(archived.id)
                .task_ledger["plan"][-1],
                {"step": "edited-again"})
        finally:
            store.close()
            if os.path.exists(path):
                os.unlink(path)

    def test_processed_keys_downgrade_old_hub_insert_compatible(self):
        # Architecture (round 16): seq/task_id/worker used to
        # be added as columns ON processed_keys, so rolling
        # back to the pre-v0.7 hub -- whose save is a column-
        # list-free single-value INSERT INTO processed_keys
        # VALUES (?) -- failed every save transaction with a
        # column-count error. processed_keys keeps its
        # one-column shape; order/attribution live in the
        # processed_key_meta side table the old hub ignores,
        # and a database already migrated to the 4-column
        # shape is converted back on open.
        import os, sqlite3, tempfile
        from coordinator import SQLiteStore
        def old_hub_save(path, keys):
            # The old hub's processed-keys save statement,
            # verbatim shape, in its own transaction.
            db = sqlite3.connect(path)
            try:
                db.execute("BEGIN")
                for k in keys:
                    db.execute(
                        "INSERT OR IGNORE INTO processed_keys "
                        "VALUES (?)", (k,))
                db.commit()
            finally:
                db.close()
        path = tempfile.mktemp(suffix=".db")
        store = SQLiteStore(path)
        try:
            q = TaskQueue()
            task = q.add("T", "p")
            q.mark_processed("k1", task.id, "w")
            q.mark_processed("k2")
            store.save(q)
            self.assertEqual(
                [r[1] for r in store._db.execute(
                    "PRAGMA table_info(processed_keys)")], ["key"])
            store.close()
            # Rollback: the old hub saves against this database.
            old_hub_save(path, ["k1", "k2", "old-new"])
            store = SQLiteStore(path)
            q2 = store.load()
            self.assertEqual(list(q2._processed),
                             ["k1", "k2", "old-new"])
            self.assertEqual(q2.processed_attribution("k1"),
                             (task.id, "w"))
            self.assertIsNone(q2.processed_attribution("old-new"))
            store.close()
            # Interim 4-column database converts back on open,
            # order and attribution preserved, then the old
            # hub's insert works against it too.
            os.unlink(path)
            db = sqlite3.connect(path)
            db.execute("CREATE TABLE processed_keys(key TEXT "
                       "PRIMARY KEY, seq INTEGER, "
                       "task_id TEXT DEFAULT '', "
                       "worker TEXT DEFAULT '')")
            # seq carries an offset the rebuilt rowids will
            # not: a later old-hub insert must still sort
            # newest, after both preserved seq values.
            db.execute("INSERT INTO processed_keys VALUES "
                       "('b-key', 101, 'task-b', 'w-b')")
            db.execute("INSERT INTO processed_keys VALUES "
                       "('a-key', 100, '', '')")
            db.commit(); db.close()
            store = SQLiteStore(path)
            self.assertEqual(
                [r[1] for r in store._db.execute(
                    "PRAGMA table_info(processed_keys)")], ["key"])
            q3 = store.load()
            self.assertEqual(list(q3._processed),
                             ["a-key", "b-key"])
            self.assertEqual(q3.processed_attribution("b-key"),
                             ("task-b", "w-b"))
            store.close()
            old_hub_save(path, ["a-key", "b-key", "old-again"])
            store = SQLiteStore(path)
            q4 = store.load()
            self.assertEqual(list(q4._processed),
                             ["a-key", "b-key", "old-again"])
            self.assertEqual(q4.processed_attribution("b-key"),
                             ("task-b", "w-b"))
            self.assertIsNone(
                q4.processed_attribution("old-again"))
            store.close()
            # Orphan meta never resurrects a stale attribution
            # for a bare key inserted later.
            db = sqlite3.connect(path)
            db.execute("INSERT INTO processed_key_meta VALUES "
                       "('ghost', 99, 'task-g', 'w-g')")
            db.commit(); db.close()
            store = SQLiteStore(path); store.close()
            old_hub_save(path, ["ghost"])
            store = SQLiteStore(path)
            q5 = store.load()
            self.assertTrue(q5.was_processed("ghost"))
            self.assertIsNone(q5.processed_attribution("ghost"))
        finally:
            store.close()
            if os.path.exists(path):
                os.unlink(path)

    def test_result_number_metering_js_format_exact_boundary(self):
        # Round 17 #2: compact separators alone did not unify
        # metering -- Python json.dumps writes 1.0 where the
        # Worker's JSON.stringify writes 1, so an object result
        # metered 50,002 here and exactly 50,000 (accepted) on
        # the Worker. Shared rule: numbers meter as the JS
        # double JSON.parse yields, ECMAScript formatting,
        # non-finite as null. Exactly 50,000 accepts and
        # 50,001 refuses for every numeric shape.
        from coordinator import claim_msg, result_msg, apply_message
        from coordinator.protocol import validate_result
        from coordinator.queue import (
            Task, _js_json_number_string,
            check_upstream_envelope_size)
        cases = [
            (1.0, "1"), (-0.0, "0"), (0.1, "0.1"),
            (1e16, "10000000000000000"),
            (1e20, "100000000000000000000"), (1e21, "1e+21"),
            (1e-6, "0.000001"), (1e-7, "1e-7"),
            (2.5e-5, "0.000025"), (1.23456e-8, "1.23456e-8"),
            (12345678901234567890, "12345678901234567000"),
            (9007199254740993, "9007199254740992"),
            (5e-324, "5e-324"),
            (1.7976931348623157e308, "1.7976931348623157e+308"),
            (float("inf"), "null"), (float("-inf"), "null"),
            (float("nan"), "null"), (10 ** 400, "null"),
        ]
        for value, js in cases:
            self.assertEqual(_js_json_number_string(value), js,
                             repr(value))
        task = Task(title="t", prompt="p")
        # The review's example, error/artifacts omitted.
        self.assertIsNone(validate_result(task, {
            "ok": True,
            "result": {"x": "a" * 49947, "n": 1.0}}))
        reason = validate_result(task, {
            "ok": True,
            "result": {"x": "a" * 49948, "n": 1.0}})
        self.assertIn("50 KB", reason)
        # Object result with a numeric field at the exact cap,
        # per numeric shape (template is the metered payload:
        # result + error null + artifacts []).
        template = ('{"result":{"x":"%s","n":%s},'
                    '"error":null,"artifacts":[]}')
        for value, js in cases:
            pad = 50000 - len(template % ("", js))
            self.assertGreater(pad, 0, js)
            self.assertIsNone(validate_result(task, {
                "ok": True, "result": {"x": "a" * pad,
                                       "n": value}}),
                (value, js))
            reason = validate_result(task, {
                "ok": True, "result": {"x": "a" * (pad + 1),
                                       "n": value}})
            self.assertIn("50 KB", reason, (value, js))
        # End to end: the at-cap numeric object result applies.
        q = TaskQueue(); q.register_worker("w", max_concurrency=4)
        t = q.add("T", "p")
        apply_message(q, claim_msg(t.id, "w"))
        pad = 50000 - len(template % ("", "1"))
        # result_msg carries error "" instead of null: +2 bytes
        # of quotes, so two fewer pad characters.
        apply_message(q, result_msg(
            t.id, "w", True,
            result={"x": "a" * (pad - 2), "n": 1.0},
            idempotency_key="numeric-cap", claim_id=t.claim_id))
        self.assertEqual(t.status, TaskStatus.DONE)
        self.assertEqual(t.result["n"], 1.0)
        # The same shared rule meters the upstream envelope
        # and the event-detail cap (both Worker-parity guards):
        # 1.0 counts as "1" there too, never 2 bytes wider.
        entry = {"title": "t", "result": {"n": 1.0},
                 "artifacts": []}
        self.assertEqual(
            check_upstream_envelope_size({"d": entry}),
            len('{"d":{"title":"t","result":{"n":1},'
                '"artifacts":[]}}'))
        q2 = TaskQueue()
        detail_template = '{"x":"%s","n":1}'
        pad = 4096 - len(detail_template % "")
        ev = q2.record_event("probe", detail={
            "x": "a" * pad, "n": 1.0})
        self.assertNotIn("truncated", ev["detail"])
        ev = q2.record_event("probe", detail={
            "x": "a" * (pad + 1), "n": 1.0})
        self.assertTrue(ev["detail"]["truncated"])
        self.assertEqual(ev["detail"]["bytes"], 4097)

    def test_result_numbers_normalized_before_commit_sqlite(self):
        # Round 18 #2: metering a past-range integer as null
        # while storing it verbatim committed done + the
        # idempotency key in memory, then failed the SQLite
        # save (the integer cannot bind). Numbers now rewrite
        # to JS double form at ingress -- before the terminal
        # transition and key marking -- and the exact stored
        # form is proved serializable first.
        import os, tempfile
        from coordinator import (SQLiteStore, claim_msg, result_msg,
                                 apply_message)
        from coordinator.protocol import apply_message_detailed
        q = TaskQueue(); q.register_worker("w", max_concurrency=8)
        task = q.add("T", "p")
        apply_message(q, claim_msg(task.id, "w"))
        apply_message(q, result_msg(
            task.id, "w", True, result=10 ** 400,
            error="x" * 49700, idempotency_key="huge",
            claim_id=task.claim_id))
        self.assertEqual(task.status, TaskStatus.DONE)
        self.assertIsNone(task.result)  # past double range -> null
        path = tempfile.mktemp(suffix=".db")
        store = SQLiteStore(path)
        try:
            store.save(q); store.close()
            store = SQLiteStore(path)
            q2 = store.load()
            self.assertIsNone(q2.get(task.id).result)
            _t, dedup = apply_message_detailed(q2, result_msg(
                task.id, "w", True, result="replay",
                idempotency_key="huge"))
            self.assertTrue(dedup)  # key reached disk with done
        finally:
            store.close()
            if os.path.exists(path):
                os.unlink(path)
        # Every numeric shape stores in JS form, nested and
        # as object keys alike.
        task2 = q.add("T2", "p")
        apply_message(q, claim_msg(task2.id, "w"))
        apply_message(q, result_msg(
            task2.id, "w", True,
            result={"one": 1.0, "zero": -0.0,
                    "big": 12345678901234567890,
                    "exp": 1e21, "small": 1e-5,
                    "inf": float("inf"), "nan": float("nan"),
                    1.0: "numeric-key",
                    "list": [2.0, -0.0, 10 ** 400]},
            idempotency_key="shapes", claim_id=task2.claim_id))
        stored = task2.result
        self.assertIs(type(stored["one"]), int)
        self.assertEqual(stored["one"], 1)
        self.assertIs(type(stored["zero"]), int)
        self.assertEqual(stored["zero"], 0)
        self.assertEqual(stored["big"], 12345678901234567000)
        self.assertEqual(stored["exp"], 1e21)
        self.assertEqual(stored["small"], 1e-5)
        self.assertIsNone(stored["inf"])
        self.assertIsNone(stored["nan"])
        self.assertEqual(stored["1"], "numeric-key")
        self.assertEqual(stored["list"], [2, 0, None])
        # A structured error stores the same way and survives
        # SQLite with its type (result_json/error_json).
        task3 = q.add("T3", "p")
        apply_message(q, claim_msg(task3.id, "w"))
        apply_message(q, result_msg(
            task3.id, "w", False,
            error={"code": 1.0, "detail": [10 ** 400]},
            idempotency_key="err", claim_id=task3.claim_id))
        self.assertEqual(task3.error, {"code": 1, "detail": [None]})
        store = SQLiteStore(path)
        try:
            store.save(q); store.close()
            store = SQLiteStore(path)
            q3 = store.load()
            self.assertEqual(q3.get(task2.id).result, stored)
            self.assertEqual(q3.get(task3.id).error,
                             {"code": 1, "detail": [None]})
        finally:
            store.close()
            if os.path.exists(path):
                os.unlink(path)
        # A non-JSON / colliding payload is refused BEFORE
        # the key or the lease moves: corrected resubmission
        # under the same key still applies.
        task4 = q.add("T4", "p")
        apply_message(q, claim_msg(task4.id, "w"))
        for bad in ({"x": object()}, {1: "a", "1": "b"}):
            with self.assertRaises(ValueError):
                apply_message(q, result_msg(
                    task4.id, "w", True, result=bad,
                    idempotency_key="bad", claim_id=task4.claim_id))
            self.assertEqual(task4.status, TaskStatus.RUNNING)
            self.assertFalse(q.was_processed(
                f"{task4.id}\0w\0bad"))
        apply_message(q, result_msg(
            task4.id, "w", True, result="ok",
            idempotency_key="bad", claim_id=task4.claim_id))
        self.assertEqual(task4.status, TaskStatus.DONE)

    def test_store_migrates_yield_and_result_json_columns(self):
        # A pre-round-18 DB has none of the three columns:
        # opening it adds them, the legacy string result
        # loads as itself, and the yield stamp defaults 0.
        import os, sqlite3, tempfile
        from coordinator import SQLiteStore
        fd, path = tempfile.mkstemp(suffix=".db"); os.close(fd)
        try:
            store = SQLiteStore(path); q = TaskQueue()
            task = q.add("T", "p"); task.result = "legacy"
            task.status = TaskStatus.DONE
            store.save(q); store.close()
            conn = sqlite3.connect(path)
            for table in ("tasks", "archived_tasks"):
                for col in ("quota_yield_since", "result_json",
                            "error_json"):
                    conn.execute(
                        f"ALTER TABLE {table} DROP COLUMN {col}")
            conn.commit(); conn.close()
            store = SQLiteStore(path)
            try:
                cols = {row[1] for row in store._db.execute(
                    "PRAGMA table_info(tasks)")}
                self.assertTrue(
                    {"quota_yield_since", "result_json",
                     "error_json"} <= cols)
                loaded = store.load().get(task.id)
                self.assertEqual(loaded.result, "legacy")
                self.assertEqual(loaded.quota_yield_since, 0.0)
            finally:
                store.close()
        finally:
            if os.path.exists(path):
                os.unlink(path)

    def test_other_inbound_numbers_js_form(self):
        # Round 18 #2/#4 audit: every other inbound numeric
        # field takes the same JS double rule -- create
        # budget/ledgers/input_request, ledger updates,
        # worker meta/quota, heartbeat completion,
        # input_required extras, owner approve response, and
        # text-coerced artifact/capability/model fields.
        from coordinator import claim_msg, apply_message
        from coordinator.protocol import (heartbeat_msg,
                                          input_required_msg)
        q = TaskQueue()
        task = q.add(
            "T", "p", budget={"tokens": 1.0, "cap": 10 ** 400},
            task_ledger={"estimate": -0.0},
            progress_ledger={"completion": 50.0},
            input_request={"question": "q", "weight": 2.0},
            artifacts=[{"name": 1.0, "url": "https://x.invalid",
                        "kind": 2.0}],
            required_capabilities=[1.0])
        self.assertEqual(task.budget, {"tokens": 1, "cap": None})
        self.assertEqual(task.task_ledger["estimate"], 0)
        self.assertIs(type(task.progress_ledger["completion"]), int)
        self.assertEqual(task.input_request["weight"], 2)
        self.assertEqual(task.artifacts[0]["name"], "1")
        self.assertEqual(task.artifacts[0]["kind"], "2")
        self.assertEqual(task.required_capabilities, ["1"])
        q.update_ledger(task.id, task_ledger={"score": 3.0},
                        progress_ledger={"ratio": 10 ** 400})
        self.assertEqual(task.task_ledger["score"], 3)
        self.assertIsNone(task.progress_ledger["ratio"])
        card = q.register_worker(
            "w", ["1"], meta={"limits": {"daily": 1.0},
                              "cap": 10 ** 400},
            tools=[2.0], model_tier=1.0, cost_level=-0.0,
            weekly_free_quota_percent=80.0,
            weekly_free_quota_resets_at=1765684800.0)
        self.assertEqual(card["meta"],
                         {"limits": {"daily": 1}, "cap": None})
        self.assertEqual(card["tools"], ["2"])
        self.assertEqual(card["model_tier"], "1")
        self.assertEqual(card["cost_level"], "0")
        self.assertIs(type(card["weekly_free_quota_percent"]), int)
        self.assertIs(
            type(card["weekly_free_quota_resets_at"]), int)
        apply_message(q, claim_msg(task.id, "w"))
        apply_message(q, heartbeat_msg(
            task.id, "w", progress={"completion": 25.0},
            claim_id=task.claim_id))
        self.assertIs(type(task.progress_ledger["completion"]), int)
        self.assertEqual(task.progress_ledger["completion"], 25)
        apply_message(q, input_required_msg(
            task.id, "w",
            {"question": "which?", "weight": 1.0,
             "cap": 10 ** 400},
            claim_id=task.claim_id))
        self.assertEqual(task.input_request["weight"], 1)
        self.assertIsNone(task.input_request["cap"])
        q.approve_task(task.id, {"answer": 1.0, "cap": 10 ** 400})
        self.assertIn('"answer": 1', task.context)
        self.assertIn('"cap": null', task.context)

    def test_legacy_key_migrated_event_truthful_when_slot_occupied(self):
        # Round 18 #3: the bare record binds this task+worker
        # but the target scoped slot is already occupied by
        # another record, so nothing migrates. The dedup
        # response stands; the event must not claim a
        # migration that never happened.
        from coordinator import result_msg, apply_message
        from coordinator.protocol import apply_message_detailed
        q = TaskQueue(); q.register_worker("w", max_concurrency=4)
        task = q.add("T", "p")
        task.status = TaskStatus.DONE; task.claimed_by = "w"
        task.result = "ok"
        scoped = f"{task.id}\0w\0legacy"
        q._processed["legacy"] = (task.id, "w")
        q._processed[scoped] = ("other-task", "other-worker")
        _t, dedup = apply_message_detailed(q, result_msg(
            task.id, "w", True, result="ok",
            idempotency_key="legacy"))
        self.assertTrue(dedup)
        events = [e for e in q.events()
                  if e["type"] == "message_deduplicated"]
        self.assertEqual(len(events), 1)
        self.assertIs(events[0]["detail"]["legacy_key_migrated"],
                      False)
        self.assertEqual(list(q._processed), ["legacy", scoped])
        self.assertEqual(q.processed_attribution("legacy"),
                         (task.id, "w"))
        self.assertEqual(q.processed_attribution(scoped),
                         ("other-task", "other-worker"))
        # Success control: an unoccupied slot migrates and
        # the event reports true.
        task2 = q.add("T2", "p")
        task2.status = TaskStatus.DONE; task2.claimed_by = "w"
        q._processed["legacy-2"] = (task2.id, "w")
        _t, dedup = apply_message_detailed(q, result_msg(
            task2.id, "w", True, result="ok",
            idempotency_key="legacy-2"))
        self.assertTrue(dedup)
        events = [e for e in q.events()
                  if e["type"] == "message_deduplicated"]
        self.assertIs(events[-1]["detail"]["legacy_key_migrated"],
                      True)
        self.assertNotIn("legacy-2", q._processed)
        self.assertEqual(q.processed_attribution(
            f"{task2.id}\0w\0legacy-2"), (task2.id, "w"))

    def test_record_event_cycle_terminates_shared_container_ok(self):
        # Round 18 #5: a self-containing detail expanded
        # forever in event metering, holding the queue lock.
        # Path-cycle detection routes it to the existing
        # truncated summary; a merely shared acyclic
        # container is not a cycle and records in full.
        import threading as _threading
        from coordinator.queue import _metered_json_bytes
        q = TaskQueue()
        cyclic = []
        cyclic.append(cyclic)
        outcome = []
        worker = _threading.Thread(
            target=lambda: outcome.append(q.record_event(
                "probe", detail={"cyclic": cyclic})),
            daemon=True)
        worker.start(); worker.join(5)
        self.assertFalse(worker.is_alive(),
                         "record_event hung on a cyclic detail")
        self.assertTrue(outcome[0]["detail"]["truncated"])
        self.assertEqual(outcome[0]["detail"]["reason"],
                         "unserializable detail")
        # The lock is free and the trace keeps working.
        ev = q.record_event("probe", detail={"ok": True})
        self.assertEqual(ev["detail"], {"ok": True})
        # Dict and tuple-routed cycles likewise.
        loop = {}
        loop["self"] = loop
        ev = q.record_event("probe", detail={"loop": loop})
        self.assertTrue(ev["detail"]["truncated"])
        inner = []
        routed = (inner,)
        inner.append(routed)
        ev = q.record_event("probe", detail={"routed": routed})
        self.assertTrue(ev["detail"]["truncated"])
        with self.assertRaises(ValueError):
            _metered_json_bytes({"cyclic": cyclic}, float("inf"))
        # Shared but acyclic: recorded and metered per
        # occurrence, never refused as a cycle.
        shared = [1.0, {"n": 2.0}]
        ev = q.record_event(
            "probe", detail={"a": shared, "b": shared})
        self.assertNotIn("truncated", ev["detail"])
        self.assertEqual(ev["detail"],
                         {"a": [1, {"n": 2}],
                          "b": [1, {"n": 2}]})
        self.assertEqual(
            _metered_json_bytes({"a": shared, "b": shared},
                                float("inf")),
            len('{"a":[1,{"n":2}],"b":[1,{"n":2}]}'))

    def test_processed_window_replacement_moves_to_end(self):
        # Round 18 #6: at a full retained window, replacing
        # the mismatched oldest record kept its oldest slot,
        # so the next accepted result evicted the
        # just-acknowledged key and its replay met 409
        # instead of dedup. Replacement moves to the end;
        # only same-result legacy migration keeps its slot.
        import coordinator.queue as queue_mod
        from coordinator import claim_msg, result_msg, apply_message
        from coordinator.protocol import apply_message_detailed
        old = queue_mod.MAX_PROCESSED_KEYS
        queue_mod.MAX_PROCESSED_KEYS = 3
        try:
            q = TaskQueue()
            q.register_worker("w", max_concurrency=4)
            task = q.add("T", "p")
            apply_message(q, claim_msg(task.id, "w"))
            scoped = f"{task.id}\0w\0res-1"
            q._processed[scoped] = None  # baseline bare, oldest
            q._processed["k2"] = None
            q._processed["k3"] = None
            _t, dedup = apply_message_detailed(q, result_msg(
                task.id, "w", True, result="ok",
                idempotency_key="res-1", claim_id=task.claim_id))
            self.assertFalse(dedup)
            self.assertEqual(list(q._processed),
                             ["k2", "k3", scoped])
            q.mark_processed("k4")
            self.assertEqual(list(q._processed),
                             ["k3", scoped, "k4"])
            _t, dedup = apply_message_detailed(q, result_msg(
                task.id, "w", True, result="ok",
                idempotency_key="res-1"))
            self.assertTrue(dedup)  # replay still dedups
            # Migration of the same accepted result keeps
            # the original (oldest) slot instead.
            q2 = TaskQueue()
            q2._processed["bare"] = ("task-1", "w")
            q2._processed["k2"] = None
            q2._processed["k3"] = None
            self.assertTrue(
                q2.migrate_processed_key("bare", "scoped"))
            self.assertEqual(list(q2._processed),
                             ["scoped", "k2", "k3"])
            q2.mark_processed("k4")
            self.assertEqual(list(q2._processed),
                             ["k2", "k3", "k4"])
        finally:
            queue_mod.MAX_PROCESSED_KEYS = old

    def test_channel_mixed_surrogate_pair_lone_identity_restart(self):
        # Round 17 #3: "custom\ud83d\ude00\ud800" (valid pair +
        # lone surrogate) kept its pair spelling in memory but
        # JSON storage merged the pair on load, so the retry's
        # skip_channels named a different string than the
        # delivered channel and re-sent it. The pair merges at
        # first comparison/persistence; only the unpaired
        # surrogate stays exact, distinct from U+FFFD.
        import os, tempfile
        from coordinator import SQLiteStore
        from coordinator.notify import deliver_task_finished_detailed
        from coordinator.queue import channel_identity
        raw = "custom\ud83d\ude00\ud800"
        canonical = "custom\U0001f600\ud800"
        fffd = "custom\ufffd"
        self.assertEqual(channel_identity(raw), canonical)
        self.assertEqual(channel_identity("custom\ud83d\ude00"),
                         "custom\U0001f600")
        self.assertNotEqual(channel_identity("custom\ud800"),
                            channel_identity(fffd))
        class Custom:
            configured_channels = [raw, fffd]
            def __init__(self):
                self.skips = []
            def notify_detailed(self, title, body, event="",
                                task_id="", skip_channels=()):
                self.skips.append(list(skip_channels))
                if not skip_channels:
                    return {"configured": [raw, fffd],
                            "sent": [raw], "failed": [fffd],
                            "skipped": []}
                return {"configured": [raw, fffd],
                        "sent": [fffd], "failed": [],
                        "skipped": [raw]}
        path = tempfile.mktemp(suffix=".db")
        store = SQLiteStore(path)
        try:
            q = TaskQueue()
            task = q.add("T", "p")
            task.status = TaskStatus.DONE; task.result = "ok"
            notifier = Custom()
            outcome = deliver_task_finished_detailed(notifier, task)
            self.assertFalse(outcome["settled"])
            # Merged before persistence, not only after reload.
            self.assertEqual(outcome["delivered_channels"],
                             [canonical])
            q.fail_notification(task.id,
                                outcome["delivered_channels"])
            store.save(q); store.close()
            store = SQLiteStore(path)
            q2 = store.load()
            task2 = q2.get(task.id)
            # Same name before and after the restart.
            self.assertEqual(
                task2.notification_delivered_channels, [canonical])
            outcome = deliver_task_finished_detailed(notifier, task2)
            self.assertEqual(notifier.skips[-1], [canonical])
            self.assertTrue(outcome["settled"])
            # The lone-surrogate channel and its U+FFFD namesake
            # stay two distinct records.
            self.assertEqual(outcome["delivered_channels"],
                             [canonical, fffd])
            q2.complete_notification(
                task.id, outcome["delivered_channels"])
            store.save(q2); store.close()
            store = SQLiteStore(path)
            q3 = store.load()
            self.assertEqual(
                q3.get(task.id).notification_delivered_channels,
                [canonical, fffd])
            self.assertTrue(q3.get(task.id).notified)
        finally:
            store.close()
            if os.path.exists(path):
                os.unlink(path)

    def test_fingerprint_persisted_type_inplace_edits_persist(self):
        # Round 17 #4: the deep fingerprint compared with
        # ordinary equality, so meta.limits.daily 1 -> True
        # (get_worker shares the nested dict) read as unchanged,
        # the save wrote nothing, and a restart reverted to 1.
        # Fingerprints now compare by persisted type (1 vs True
        # vs 1.0, -0.0 vs 0.0, int vs bool dict keys), shallow
        # and past the node cap alike; an unchanged save still
        # writes nothing.
        import math, os, tempfile
        from coordinator import SQLiteStore
        from coordinator.queue import Task
        path = tempfile.mktemp(suffix=".db")
        store = SQLiteStore(path)
        def writes_during(q):
            statements = []
            store._db.set_trace_callback(statements.append)
            try:
                store.save(q)
            finally:
                store._db.set_trace_callback(None)
            return [s for s in statements
                    if s.lstrip().upper().startswith(
                        ("INSERT", "DELETE", "UPDATE"))]
        try:
            q = TaskQueue()
            q.register_worker("w", meta={"limits": {"daily": 1}})
            task = q.add("T", "p", budget={"limit": 1, 1: "x",
                                           "zero": 0.0})
            archived = Task(title="A", prompt="p",
                            status=TaskStatus.DONE, notified=True,
                            result="ok")
            archived.task_ledger = {
                "known_facts": [], "unknowns": [],
                "assumptions": [],
                "plan": [f"step-{i}" for i in range(255)]
                        + [{"daily": 1}]}
            q._archived[archived.id] = archived
            store.save(q)
            self.assertEqual(writes_during(q), [])  # unchanged
            # In-place type-only edits, no revision bump.
            q.get_worker("w")["meta"]["limits"]["daily"] = True
            task.budget["limit"] = 1.0
            q.get_archived(archived.id) \
                .task_ledger["plan"][-1]["daily"] = True
            store.save(q); store.close()
            store = SQLiteStore(path)
            q2 = store.load()
            self.assertIs(
                q2.get_worker("w")["meta"]["limits"]["daily"], True)
            self.assertIs(type(q2.get(task.id).budget["limit"]),
                          float)
            self.assertIs(q2.get_archived(archived.id)
                          .task_ledger["plan"][-1]["daily"], True)
            store.save(q2)  # one-time repair sync after load
            self.assertEqual(writes_during(q2), [])  # unchanged
            # Reverse edits plus dict-key type and -0.0.
            q2.get_worker("w")["meta"]["limits"]["daily"] = 1
            budget = q2.get(task.id).budget
            del budget["1"]; budget[True] = "x"
            budget["zero"] = -0.0
            store.save(q2); store.close()
            store = SQLiteStore(path)
            q3 = store.load()
            daily = q3.get_worker("w")["meta"]["limits"]["daily"]
            self.assertIs(type(daily), int); self.assertEqual(daily, 1)
            budget = q3.get(task.id).budget
            self.assertEqual(budget.get("true"), "x")
            self.assertNotIn("1", budget)
            self.assertLess(math.copysign(1.0, budget["zero"]), 0)
            store.save(q3)
            self.assertEqual(writes_during(q3), [])  # unchanged
        finally:
            store.close()
            if os.path.exists(path):
                os.unlink(path)

    def test_scoped_shaped_baseline_bare_key_not_deduped(self):
        # Architecture (round 17): the result-replay fast path
        # deduped on the scoped-shaped string alone. A baseline
        # bare key can have exactly that shape while binding
        # neither task nor worker; it must not dedup before the
        # lease/attribution check, and the genuine holder's
        # valid result applies and upgrades the record.
        from coordinator import claim_msg, result_msg, apply_message
        from coordinator.protocol import (
            apply_message_detailed, InvalidTransition,
            is_scoped_result_replay)
        q = TaskQueue(); q.register_worker("w", max_concurrency=4)
        task = q.add("T", "p")
        apply_message(q, claim_msg(task.id, "w"))
        q._processed[f"{task.id}\0w\0res-1"] = None  # baseline bare
        self.assertFalse(
            is_scoped_result_replay(q, task.id, "w", "res-1"))
        with self.assertRaises(InvalidTransition):
            apply_message(q, result_msg(
                task.id, "w", True, result="ok",
                idempotency_key="res-1"))  # no claim_id: no dedup
        self.assertEqual(task.status, TaskStatus.RUNNING)
        self.assertIsNone(q.processed_attribution(
            f"{task.id}\0w\0res-1"))
        _t, dedup = apply_message_detailed(q, result_msg(
            task.id, "w", True, result="ok",
            idempotency_key="res-1", claim_id=task.claim_id))
        self.assertFalse(dedup)  # genuine holder applies
        self.assertEqual(task.status, TaskStatus.DONE)
        self.assertEqual(q.processed_attribution(
            f"{task.id}\0w\0res-1"), (task.id, "w"))
        self.assertTrue(
            is_scoped_result_replay(q, task.id, "w", "res-1"))
        _t, dedup = apply_message_detailed(q, result_msg(
            task.id, "w", True, result="ok",
            idempotency_key="res-1"))  # verified replay dedups
        self.assertTrue(dedup)
        # A same-shape record attributed to someone else is
        # likewise unverified for this task+worker.
        task2 = q.add("T2", "p")
        apply_message(q, claim_msg(task2.id, "w"))
        q._processed[f"{task2.id}\0w\0res-2"] = ("other-task",
                                                "other-worker")
        with self.assertRaises(InvalidTransition):
            apply_message(q, result_msg(
                task2.id, "w", True, result="ok",
                idempotency_key="res-2"))
        _t, dedup = apply_message_detailed(q, result_msg(
            task2.id, "w", True, result="ok",
            idempotency_key="res-2", claim_id=task2.claim_id))
        self.assertFalse(dedup)
        self.assertEqual(task2.status, TaskStatus.DONE)
        self.assertEqual(q.processed_attribution(
            f"{task2.id}\0w\0res-2"), (task2.id, "w"))
        # Web gate: claim_id-less against the baseline record is
        # 409 (not a deduplicated 200); the holder with claim_id
        # applies; only then does the claim_id-less replay dedup.
        task3 = q.add("T3", "p")
        apply_message(q, claim_msg(task3.id, "w"))
        q._processed[f"{task3.id}\0w\0res-3"] = None
        srv, base = self._srv(q, token=self.SHARED,
                              owner_token=self.OWNER)
        try:
            body = {"type": "result", "task_id": task3.id,
                    "worker": "w", "ok": True, "result": "ok",
                    "idempotency_key": "res-3"}
            code, _out = self._req(base, "/api/message", body,
                                   self.SHARED)
            self.assertEqual(code, 409)
            self.assertEqual(task3.status, TaskStatus.RUNNING)
            code, out = self._req(
                base, "/api/message",
                {**body, "claim_id": task3.claim_id}, self.SHARED)
            self.assertEqual((code, out["deduplicated"],
                              out["status"]), (200, False, "done"))
            code, out = self._req(base, "/api/message", body,
                                   self.SHARED)
            self.assertEqual((code, out["deduplicated"]),
                             (200, True))
        finally:
            srv.shutdown(); srv.server_close()

    def test_delivered_channels_survive_old_hub_downgrade_save(self):
        # Architecture (round 17): notification_delivered_
        # channels is a column the old hub does not know; its
        # INSERT OR REPLACE with its own column list reset the
        # column to '[]', clearing every partial-delivery
        # acknowledgement. The record also lives in the
        # notification_delivered_channel_meta side table the
        # old hub ignores; load() merges it back on re-upgrade,
        # and a legitimately cleared record deletes its side
        # row so nothing resurrects.
        import json, os, sqlite3, tempfile
        from coordinator import SQLiteStore
        from coordinator.store import COLS
        lone = "custom\ud800"
        channels = ["bark", lone]
        def old_hub_save(path, task_id):
            # The old hub's task save: replace with its own
            # column list, which predates the channels column.
            old_cols = [c for c in COLS.split(",")
                        if c != "notification_delivered_channels"]
            db = sqlite3.connect(path)
            try:
                row = db.execute(
                    f"SELECT {','.join(old_cols)} FROM tasks "
                    "WHERE id=?", (task_id,)).fetchone()
                db.execute(
                    f"INSERT OR REPLACE INTO tasks"
                    f"({','.join(old_cols)}) VALUES "
                    f"({','.join('?' * len(old_cols))})", row)
                db.commit()
            finally:
                db.close()
        def side_row(path, task_id):
            db = sqlite3.connect(path)
            try:
                return db.execute(
                    "SELECT channels FROM "
                    "notification_delivered_channel_meta "
                    "WHERE task_id=?", (task_id,)).fetchone()
            finally:
                db.close()
        def column_value(path, task_id):
            db = sqlite3.connect(path)
            try:
                return db.execute(
                    "SELECT notification_delivered_channels "
                    "FROM tasks WHERE id=?",
                    (task_id,)).fetchone()[0]
            finally:
                db.close()
        path = tempfile.mktemp(suffix=".db")
        store = SQLiteStore(path)
        try:
            q = TaskQueue()
            task = q.add("T", "p")
            task.status = TaskStatus.DONE; task.result = "ok"
            task.claimed_by = "w"; task.notified = False
            task.notification_recovery_pending = True
            task.notification_delivered_channels = list(channels)
            store.save(q); store.close()
            self.assertEqual(json.loads(side_row(path, task.id)[0]),
                             channels)
            # A database written before the side table existed
            # backfills it from the column on open.
            db = sqlite3.connect(path)
            db.execute("DROP TABLE "
                       "notification_delivered_channel_meta")
            db.commit(); db.close()
            store = SQLiteStore(path); store.close()
            self.assertEqual(json.loads(side_row(path, task.id)[0]),
                             channels)
            # Downgrade: the old hub saves, clearing the column;
            # the side record it ignores keeps the confirmation.
            old_hub_save(path, task.id)
            self.assertEqual(column_value(path, task.id), "[]")
            self.assertEqual(json.loads(side_row(path, task.id)[0]),
                             channels)
            # Re-upgrade: load merges the side record back, the
            # first save rewrites the column.
            store = SQLiteStore(path)
            q2 = store.load()
            task2 = q2.get(task.id)
            self.assertEqual(
                task2.notification_delivered_channels, channels)
            self.assertFalse(task2.notified)
            store.save(q2)
            self.assertEqual(
                json.loads(column_value(path, task.id)), channels)
            # A legitimately cleared record (fresh-claim reset)
            # deletes its side row: a later downgrade/upgrade
            # cycle must not resurrect it.
            task2.notification_delivered_channels = []
            store.save(q2); store.close()
            self.assertIsNone(side_row(path, task.id))
            old_hub_save(path, task.id)
            store = SQLiteStore(path)
            q3 = store.load()
            self.assertEqual(
                q3.get(task.id).notification_delivered_channels, [])
        finally:
            store.close()
            if os.path.exists(path):
                os.unlink(path)


class TestUpstreamEnvelopeCap(unittest.TestCase):
    """Round-11 #4: upstream envelope cap (4 MiB, Worker parity).

    A claim whose upstream_results would exceed the cap is refused
    BEFORE any lease is saved -- 413 upstream_too_large at the web
    hub, task stays pending, no claim_id minted or leaked -- on
    both the ordinary /api/claim path and the direct message claim,
    and envelope construction enforces the same cap.
    """
    def _queue(self, parent_count=84, result_len=50000):
        # 84 x 50 KB results alone exceed 4 MiB before overhead.
        q = TaskQueue(); parents = []
        for i in range(parent_count):
            p = q.add(f"P{i}", "p")
            p.status = TaskStatus.DONE; p.result = "x" * result_len
            parents.append(p)
        child = q.add("child", "p", depends_on=[p.id for p in parents])
        return q, child
    def _srv(self, q, store=None):
        import threading
        from http.server import ThreadingHTTPServer
        from coordinator.web import make_handler
        srv = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            make_handler(q, store=store, allow_no_auth=True))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        return srv, f"http://127.0.0.1:{srv.server_address[1]}"
    def _req(self, base, path, obj):
        import json, urllib.request, urllib.error
        req = urllib.request.Request(
            base + path, data=json.dumps(obj).encode(),
            headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")
    def _assert_unleased(self, child):
        self.assertEqual(child.status, TaskStatus.PENDING)
        self.assertEqual(child.claimed_by, "")
        self.assertEqual(child.claim_id, "")
    def _exact_upstream_bytes(self, q, child):
        # Independent exact total: the whole upstream_results
        # object as compact JSON, not a prefix of it.
        import json
        upstream = {dep: {"title": q.get(dep).title,
                          "result": q.get(dep).result,
                          "artifacts": list(q.get(dep).artifacts)}
                    for dep in child.depends_on}
        return len(json.dumps(upstream, ensure_ascii=False,
                              separators=(",", ":")).encode("utf-8"))
    def _req_raw(self, base, path, obj):
        import json, urllib.request, urllib.error
        req = urllib.request.Request(
            base + path, data=json.dumps(obj).encode(),
            headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def test_claim_next_upstream_too_large_no_lease(self):
        from coordinator import (UpstreamTooLarge,
                                 MAX_UPSTREAM_ENVELOPE_BYTES)
        q, child = self._queue()
        with self.assertRaises(UpstreamTooLarge) as cm:
            q.claim_next("w")
        self.assertIn("upstream_too_large", str(cm.exception))
        self.assertEqual(cm.exception.code, "upstream_too_large")
        self.assertEqual(cm.exception.upstream_bytes,
                         self._exact_upstream_bytes(q, child))
        self.assertEqual(cm.exception.upstream_limit_bytes,
                         MAX_UPSTREAM_ENVELOPE_BYTES)
        self._assert_unleased(child)
        # Repeatable refusal, never a stranded running lease.
        with self.assertRaises(UpstreamTooLarge):
            q.claim_next("w")
        self._assert_unleased(child)
        reasons = [e["detail"].get("reason") for e in q.events()
                   if e["type"] == "task_claim_rejected"]
        self.assertEqual(reasons, ["upstream_too_large"] * 2)

    def test_claim_task_and_message_claim_upstream_too_large(self):
        from coordinator import UpstreamTooLarge, claim_msg, apply_message
        q, child = self._queue()
        with self.assertRaises(UpstreamTooLarge):
            q.claim_task(child.id, "w")
        self._assert_unleased(child)
        with self.assertRaises(UpstreamTooLarge):
            apply_message(q, claim_msg(child.id, "w"))
        self._assert_unleased(child)

    def test_claim_next_skips_oversize_for_later_ready_task(self):
        # Round-12 #3: an oversize head candidate must not starve
        # later ready work -- ordinary claim scans in the original
        # ready order and takes the first candidate that fits.
        from coordinator import UpstreamTooLarge
        q, child = self._queue()
        child.priority = 10  # oversize, first in ready order
        small = q.add("small", "p")
        claimed = q.claim_next("w")
        self.assertEqual(claimed.id, small.id)
        self.assertTrue(small.claim_id)
        self._assert_unleased(child)  # skipped: pending, no lease
        # One aggregated skip event, no per-candidate rejection
        # spam for a poll that successfully claimed other work.
        skipped = [e for e in q.events()
                   if e["type"] == "task_claim_skipped"]
        self.assertEqual(len(skipped), 1)
        self.assertEqual(skipped[0]["task_id"], child.id)
        self.assertEqual(skipped[0]["detail"]["reason"],
                         "upstream_too_large")
        self.assertEqual(skipped[0]["detail"]["skipped_candidates"], 1)
        self.assertEqual(skipped[0]["detail"]["claimed_task_id"],
                         small.id)
        self.assertEqual([e for e in q.events()
                          if e["type"] == "task_claim_rejected"], [])
        # Once only the oversize candidate remains, the next poll
        # is the explicit 413 refusal with the exact total.
        with self.assertRaises(UpstreamTooLarge) as cm:
            q.claim_next("w2")
        self.assertEqual(cm.exception.upstream_bytes,
                         self._exact_upstream_bytes(q, child))
        self._assert_unleased(child)
        # Direct claim of the named oversize task still refuses,
        # even while other claimable work exists.
        q2, child2 = self._queue()
        q2.add("small", "p")
        with self.assertRaises(UpstreamTooLarge):
            q2.claim_task(child2.id, "w")
        self._assert_unleased(child2)

    def test_claim_next_skip_respects_order_caps_and_yield(self):
        # Two oversize candidates ahead of two fitting ones: the
        # first FITTING task in ready order wins.
        q, child = self._queue()
        child.priority = 30
        q2_child_parents = [q.get(d) for d in child.depends_on]
        other = q.add("other-oversize", "p", priority=20,
                      depends_on=[p.id for p in q2_child_parents])
        first_fit = q.add("first-fit", "p", priority=10)
        second_fit = q.add("second-fit", "p", priority=0)
        self.assertEqual(q.claim_next("w").id, first_fit.id)
        self._assert_unleased(child)
        self._assert_unleased(other)
        self.assertEqual(second_fit.status, TaskStatus.PENDING)
        skipped = [e for e in q.events()
                   if e["type"] == "task_claim_skipped"]
        self.assertEqual(len(skipped), 1)
        self.assertEqual(skipped[0]["detail"]["skipped_candidates"], 2)
        # An oversize candidate the worker is not capable of is
        # not a candidate at all: no 413, just nothing ready.
        q, child = self._queue()
        child.required_capabilities = ["coding"]
        self.assertIsNone(q.claim_next("w", capabilities=[]))
        self._assert_unleased(child)
        # A quota-yielded oversize candidate likewise does not
        # turn this worker's poll into a 413: it is deferred to
        # the eligible high-quota worker, and work only this
        # worker can take still claims past it.
        q, child = self._queue()
        child.priority = 10
        child.required_capabilities = ["coding"]
        mine = q.add("mine", "p", required_capabilities=["review"])
        q.register_worker("low", ["coding", "review"],
                          weekly_free_quota_percent=10)
        q.register_worker("high", ["coding"], max_concurrency=32,
                          weekly_free_quota_percent=90)
        limits = {"low": {"capabilities": ["coding", "review"],
                          "max_concurrency": 1},
                  "high": {"capabilities": ["coding"],
                           "max_concurrency": 32}}
        self.assertEqual(
            q.claim_next("low", identity_limits=limits).id, mine.id)
        self._assert_unleased(child)
        q, child = self._queue()
        child.required_capabilities = ["coding"]
        q.register_worker("low", ["coding"],
                          weekly_free_quota_percent=10)
        q.register_worker("high", ["coding"], max_concurrency=32,
                          weekly_free_quota_percent=90)
        limits = {"low": {"capabilities": ["coding"],
                          "max_concurrency": 1},
                  "high": {"capabilities": ["coding"],
                           "max_concurrency": 32}}
        self.assertIsNone(q.claim_next("low", identity_limits=limits))
        self._assert_unleased(child)

    def test_web_claim_skips_oversize_then_413_when_all_oversize(self):
        from coordinator import MAX_UPSTREAM_ENVELOPE_BYTES
        q, child = self._queue()
        child.priority = 10
        small = q.add("small", "p")
        exact = self._exact_upstream_bytes(q, child)
        srv, base = self._srv(q)
        try:
            # Ordinary claim delivers the later fitting task.
            code, out = self._req(base, "/api/claim", {"worker": "w"})
            self.assertEqual(code, 200)
            self.assertEqual(out["task"]["id"], small.id)
            self.assertTrue(out["task"]["claim_id"])
            self._assert_unleased(child)
            # Nothing fitting remains: structured 413, exact bytes.
            code, out = self._req(base, "/api/claim", {"worker": "w2"})
            self.assertEqual(code, 413)
            self.assertEqual(out["code"], "upstream_too_large")
            self.assertEqual(out["upstream_bytes"], exact)
            self.assertEqual(out["upstream_limit_bytes"],
                             MAX_UPSTREAM_ENVELOPE_BYTES)
            self.assertNotIn("claim_id", out)
            self._assert_unleased(child)
        finally:
            srv.shutdown(); srv.server_close()

    def test_web_claim_exact_cap_body_is_compact(self):
        # Round-12 #5: upstream_results exactly at 4 MiB claims,
        # and the ACTUAL HTTP body carries it compactly -- default
        # separators would push the sent object past the cap the
        # check just approved.
        import json
        from coordinator import MAX_UPSTREAM_ENVELOPE_BYTES
        q = TaskQueue(); parent = q.add("P", "p")
        parent.status = TaskStatus.DONE
        empty = {"title": "P", "result": "", "artifacts": []}
        overhead = len(json.dumps(
            {parent.id: empty}, ensure_ascii=False,
            separators=(",", ":")).encode("utf-8"))
        parent.result = "x" * (MAX_UPSTREAM_ENVELOPE_BYTES - overhead)
        child = q.add("child", "p", depends_on=[parent.id])
        self.assertEqual(self._exact_upstream_bytes(q, child),
                         MAX_UPSTREAM_ENVELOPE_BYTES)
        srv, base = self._srv(q)
        try:
            code, raw = self._req_raw(base, "/api/claim",
                                      {"worker": "w"})
        finally:
            srv.shutdown(); srv.server_close()
        self.assertEqual(code, 200)
        out = json.loads(raw)
        self.assertEqual(out["task"]["id"], child.id)
        self.assertTrue(out["task"]["claim_id"])
        sent_upstream = len(json.dumps(
            out["upstream_results"], ensure_ascii=False,
            separators=(",", ":")).encode("utf-8"))
        self.assertEqual(sent_upstream, MAX_UPSTREAM_ENVELOPE_BYTES)
        # The raw body itself is the compact encoding: re-encoding
        # the parsed body compactly reproduces it byte for byte,
        # so no separator spaces inflated the sent upstream object.
        self.assertEqual(raw, json.dumps(
            out, ensure_ascii=False,
            separators=(",", ":")).encode("utf-8"))

    def test_web_claim_and_direct_claim_413_no_lease_saved(self):
        from coordinator import MAX_UPSTREAM_ENVELOPE_BYTES
        q, child = self._queue()
        exact = self._exact_upstream_bytes(q, child)
        self.assertGreater(exact, MAX_UPSTREAM_ENVELOPE_BYTES)
        saves = []
        class Store:
            def save(self, queue):
                saves.append({t.id: (t.status, t.claim_id)
                              for t in queue.all()})
        srv, base = self._srv(q, store=Store())
        try:
            code, out = self._req(base, "/api/claim", {"worker": "w"})
            self.assertEqual(code, 413)
            self.assertIn("upstream_too_large", out["error"])
            # Structured fields, Worker parity: upstream_bytes is
            # the EXACT total (full metering), never the partial
            # sum at the point the cap was first passed.
            self.assertEqual(out["code"], "upstream_too_large")
            self.assertEqual(out["upstream_bytes"], exact)
            self.assertEqual(out["upstream_limit_bytes"],
                             MAX_UPSTREAM_ENVELOPE_BYTES)
            self.assertNotIn("claim_id", out)
            self._assert_unleased(child)
            code, out = self._req(base, "/api/message", {
                "type": "claim", "task_id": child.id, "worker": "w"})
            self.assertEqual(code, 413)
            self.assertIn("upstream_too_large", out["error"])
            # Direct claim shares the same structured constructor.
            self.assertEqual(out["code"], "upstream_too_large")
            self.assertEqual(out["upstream_bytes"], exact)
            self.assertEqual(out["upstream_limit_bytes"],
                             MAX_UPSTREAM_ENVELOPE_BYTES)
            self.assertNotIn("claim_id", out)
            self._assert_unleased(child)
            # No persisted snapshot ever held a lease for the child.
            self.assertTrue(saves)
            for snap in saves:
                self.assertEqual(snap[child.id],
                                 (TaskStatus.PENDING, ""))
        finally:
            srv.shutdown(); srv.server_close()

    def test_task_envelope_upstream_too_large(self):
        from coordinator import UpstreamTooLarge, task_envelope
        q, child = self._queue()
        with self.assertRaises(UpstreamTooLarge):
            task_envelope(child, q)
        # Without a queue there is no upstream payload to cap.
        self.assertNotIn("upstream_results", task_envelope(child))
        self._assert_unleased(child)

    def test_under_cap_many_upstream_still_claimable(self):
        from coordinator import task_envelope
        q, child = self._queue(parent_count=80)  # 80 x 50 KB < 4 MiB
        claimed = q.claim_next("w")
        self.assertEqual(claimed.id, child.id)
        self.assertTrue(claimed.claim_id)
        env = task_envelope(child, q)
        self.assertEqual(len(env["upstream_results"]), 80)

    def test_upstream_cap_exact_boundary_and_utf8_measure(self):
        import json
        from coordinator import (UpstreamTooLarge,
                                 MAX_UPSTREAM_ENVELOPE_BYTES)
        from coordinator.queue import check_upstream_envelope_size
        # ensure_ascii=False measure: a CJK char costs its 3 UTF-8
        # bytes, not the 6-byte \uXXXX escape.
        entry = {"title": "t", "result": "界", "artifacts": []}
        compact = json.dumps({"d": entry}, ensure_ascii=False,
                             separators=(",", ":")).encode("utf-8")
        self.assertEqual(check_upstream_envelope_size({"d": entry}),
                         len(compact))
        for extra, claimable in ((0, True), (1, False)):
            q = TaskQueue(); parent = q.add("P", "p")
            parent.status = TaskStatus.DONE
            empty = {"title": "P", "result": "", "artifacts": []}
            overhead = len(json.dumps(
                {parent.id: empty}, ensure_ascii=False,
                separators=(",", ":")).encode("utf-8"))
            parent.result = "x" * (
                MAX_UPSTREAM_ENVELOPE_BYTES - overhead + extra)
            child = q.add("child", "p", depends_on=[parent.id])
            if claimable:  # exactly at the cap ships
                self.assertEqual(q.claim_next("w").id, child.id)
                self.assertTrue(child.claim_id)
            else:  # one byte over refuses before the lease
                with self.assertRaises(UpstreamTooLarge):
                    q.claim_next("w")
                self._assert_unleased(child)

    def test_web_claim_envelope_failure_rolls_back_lease(self):
        # Even if envelope encoding fails after claim_next returned
        # a lease, the lease is rolled back (pending, no claim_id)
        # and never persisted as running.
        import coordinator.web as web_mod
        from coordinator import UpstreamTooLarge
        q = TaskQueue(); task = q.add("A", "p")
        saves = []
        class Store:
            def save(self, queue):
                saves.append({t.id: (t.status, t.claim_id)
                              for t in queue.all()})
        srv, base = self._srv(q, store=Store())
        orig = web_mod.task_envelope
        def boom(t, queue=None):
            raise UpstreamTooLarge(4 * 1024 * 1024 + 7)
        web_mod.task_envelope = boom
        try:
            code, out = self._req(base, "/api/claim", {"worker": "w"})
        finally:
            web_mod.task_envelope = orig
            srv.shutdown(); srv.server_close()
        self.assertEqual(code, 413)
        self.assertIn("upstream_too_large", out["error"])
        self.assertEqual(out["code"], "upstream_too_large")
        self.assertEqual(out["upstream_bytes"], 4 * 1024 * 1024 + 7)
        self.assertEqual(out["upstream_limit_bytes"],
                         4 * 1024 * 1024)
        self.assertNotIn("claim_id", out)
        self._assert_unleased(task)
        self.assertTrue(saves)
        for snap in saves:
            self.assertEqual(snap[task.id], (TaskStatus.PENDING, ""))

    def test_claim_next_shared_upstream_metered_once_per_scan(self):
        # Round 13 #5: 200 ready candidates sharing 86 completed
        # parents (49,000-byte results) used to re-serialize the
        # shared upstream results for every candidate (~844 MB
        # metered under the queue lock). One claim scan now caches
        # each parent's exact contribution bytes by task id and
        # sums integers per candidate; the envelope is assembled
        # only for the selected task. All-oversize still reports
        # the FIRST candidate's exact total.
        import time
        import coordinator.queue as queue_mod
        from coordinator import UpstreamTooLarge
        q = TaskQueue(); parents = []
        for i in range(86):
            p = q.add(f"P{i}", "p")
            p.status = TaskStatus.DONE; p.result = "x" * 49000
            parents.append(p)
        dep_ids = [p.id for p in parents]
        candidates = [q.add(f"c{i}", "p", depends_on=dep_ids)
                      for i in range(200)]
        # A duplicated dep id counts once, as in the envelope
        # object (the exact-total helper dedupes the same way).
        candidates[0].depends_on = dep_ids + [dep_ids[0]]
        exact = self._exact_upstream_bytes(q, candidates[0])
        orig = queue_mod._upstream_dep_bytes
        calls = [0]
        def counting(dep, task):
            calls[0] += 1
            return orig(dep, task)
        queue_mod._upstream_dep_bytes = counting
        try:
            start = time.monotonic()
            with self.assertRaises(UpstreamTooLarge) as cm:
                q.claim_next("w")
            elapsed = time.monotonic() - start
            # Serialized once per distinct parent, not per
            # candidate (200 x 86), with a bounded scan time.
            self.assertEqual(calls[0], 86)
            self.assertLess(elapsed, 2.0)
            self.assertEqual(cm.exception.upstream_bytes, exact)
            for c in candidates:
                self._assert_unleased(c)
            # A later fitting task is still selected past the
            # oversize candidates, again metering each shared
            # parent at most once in that scan.
            small = q.add("small", "p")
            calls[0] = 0
            start = time.monotonic()
            claimed = q.claim_next("w2")
            elapsed = time.monotonic() - start
            self.assertEqual(claimed.id, small.id)
            self.assertTrue(small.claim_id)
            self.assertLessEqual(calls[0], 86)
            self.assertLess(elapsed, 2.0)
            for c in candidates:
                self._assert_unleased(c)
        finally:
            queue_mod._upstream_dep_bytes = orig

    def test_upstream_86_parents_float_ones_actual_bytes(self):
        # Round 18 #4: 86 parents each submitting 24,000
        # copies of 1.0 metered as "1" (under the 4 MiB cap)
        # but Python json.dumps shipped "1.0", doubling every
        # element and blowing the sent envelope past the cap
        # the check approved. Results now store as integer 1
        # and the claim body encodes with JS number spelling,
        # so metered bytes == sent bytes.
        import json, os, tempfile
        from coordinator import (SQLiteStore, claim_msg, result_msg,
                                 apply_message,
                                 MAX_UPSTREAM_ENVELOPE_BYTES)
        from coordinator.queue import check_upstream_envelope_size
        from coordinator.protocol import task_envelope
        q = TaskQueue()
        q.register_worker("w", max_concurrency=4)
        parents = []
        for i in range(86):
            parent = q.add(f"P{i}", "p")
            apply_message(q, claim_msg(parent.id, "w"))
            apply_message(q, result_msg(
                parent.id, "w", True, result=[1.0] * 24000,
                idempotency_key=f"p{i}",
                claim_id=parent.claim_id))
            self.assertEqual(parent.status, TaskStatus.DONE)
            self.assertIs(type(parent.result[0]), int)
            parents.append(parent)
        child = q.add("child", "p",
                      depends_on=[p.id for p in parents])
        expected_bytes = json.dumps(
            {p.id: {"title": p.title, "result": [1] * 24000,
                    "artifacts": []} for p in parents},
            ensure_ascii=False,
            separators=(",", ":")).encode("utf-8")
        expected = len(expected_bytes)
        self.assertLessEqual(expected, MAX_UPSTREAM_ENVELOPE_BYTES)
        env = task_envelope(child, q)
        self.assertEqual(
            check_upstream_envelope_size(env["upstream_results"]),
            expected)
        # The structured results also persist: save, reload,
        # then claim over HTTP and measure the actual body.
        path = tempfile.mktemp(suffix=".db")
        store = SQLiteStore(path)
        try:
            store.save(q); store.close()
            store = SQLiteStore(path)
            q2 = store.load()
            child2 = q2.get(child.id)
            self.assertEqual(q2.get(parents[0].id).result,
                             [1] * 24000)
            srv, base = self._srv(q2, store=store)
            try:
                code, raw = self._req_raw(
                    base, "/api/claim", {"worker": "w"})
            finally:
                srv.shutdown(); srv.server_close()
            self.assertEqual(code, 200)
            out = json.loads(raw)
            self.assertEqual(out["task"]["id"], child2.id)
            sent = len(json.dumps(
                out["upstream_results"], ensure_ascii=False,
                separators=(",", ":")).encode("utf-8"))
            self.assertEqual(sent, expected)
            self.assertLessEqual(sent, MAX_UPSTREAM_ENVELOPE_BYTES)
            # Only the upstream_results raw fragment is judged:
            # a legitimate envelope timestamp (created_at
            # 1710000001.01) contains b"1.0" without any upstream
            # 1 being sent as 1.0. upstream_results is the
            # envelope's last key, so the fragment runs to the
            # closing brace.
            marker = b'"upstream_results":'
            fragment = raw[raw.index(marker) + len(marker):-1]
            self.assertEqual(fragment, expected_bytes)
            self.assertNotIn(b"1.0", fragment)
            self.assertEqual(child2.status, TaskStatus.RUNNING)
        finally:
            store.close()
            if os.path.exists(path):
                os.unlink(path)

    def test_create_depends_on_over_8192_is_400(self):
        q = TaskQueue()
        srv, base = self._srv(q)
        try:
            code, out = self._req(base, "/api/tasks", {
                "title": "too many", "prompt": "p",
                "depends_on": [f"dep-{i}" for i in range(8193)]})
            self.assertEqual(code, 400)
            self.assertIn("8192", out["error"])
            self.assertEqual(q.all(), [])  # nothing stored
            code, out = self._req(base, "/api/tasks", {
                "title": "at cap", "prompt": "p",
                "depends_on": [f"dep-{i}" for i in range(8192)]})
            self.assertEqual(code, 201)
            self.assertEqual(len(out["task"]["depends_on"]), 8192)
        finally:
            srv.shutdown(); srv.server_close()


class SecurityHardeningTests(unittest.TestCase):
    def test_deep_meta_rejected_card_unchanged(self):
        q = TaskQueue()
        q.register_worker("w1", ["coding"], {"ok": 1})
        deep = cur = {}
        for _ in range(50):
            cur["a"] = {}; cur = cur["a"]
        with self.assertRaises(ValueError):
            q.register_worker("w1", ["coding"], deep)
        self.assertEqual(q.get_worker("w1")["meta"], {"ok": 1})
        with self.assertRaises(ValueError):
            q.register_worker("w1", ["coding"], {"x": "y" * 5000})
        with self.assertRaises(ValueError):
            q.register_worker("w1", ["coding"], None, model_tier="x" * 65)
        with self.assertRaises(ValueError):
            q.register_worker("w1", ["coding"], None,
                              model_tier={"tier": 1})
        # Text-coerced fields keep JS form (1.0 -> "1"); the cap
        # measures the coerced text, containers refuse above.
        card = q.register_worker("w1", ["coding"], None,
                                 model_tier=1.0, cost_level=-0.0)
        self.assertEqual(card["model_tier"], "1")
        self.assertEqual(card["cost_level"], "0")

    def test_artifact_markdown_injection_folded(self):
        from coordinator.summary import _artifact_line
        line = _artifact_line({"name": "n\n# evil",
                               "url": "https://e.com/a\n[x](javascript:1)"})
        self.assertNotIn("\n", line)
        self.assertIn("%0A", line)


class TestCodeRabbitPR4Round19(unittest.TestCase):
    """Round 19 (Python): CommandAdapter locale-default encoding,
    empty-container notification bodies, empty-error default,
    NaN position in normalize_json_value, structured result/error
    in the persistence fingerprint, structured-value type info
    surviving an old-hub downgrade via the side table, and the
    archived creation-key rollback precheck."""

    def test_command_adapter_default_and_configured_encoding(self):
        import sys
        from unittest.mock import patch
        import coordinator.adapters as adapters
        from coordinator import CommandAdapter
        cmd = (f"{sys.executable} -c \"import sys; "
               "sys.stdout.buffer.write(b'caf\\xe9\\n')\"")
        q = TaskQueue(); task = q.add("A", "p")
        # Configured encoding decodes CP1252 output.
        self.assertEqual(
            CommandAdapter(cmd, encoding="cp1252")(task), "café")
        # Default is the stdlib locale encoding, not fixed UTF-8:
        # a CP1252-default process reads the same bytes as café.
        with patch.object(adapters.locale, "getpreferredencoding",
                          return_value="cp1252"):
            adapter = CommandAdapter(cmd)
        self.assertEqual(adapter(task), "café")
        # Strict decoding is retained: pinning UTF-8 still fails.
        with self.assertRaises(UnicodeDecodeError):
            CommandAdapter(cmd, encoding="utf-8")(task)
        # The output cap is retained under a configured encoding.
        from coordinator.procutil import run_capped
        with self.assertRaises(RuntimeError):
            run_capped(cmd, "", cap=2, encoding="cp1252")

    def test_notify_empty_container_body_preserved(self):
        from coordinator.notify import Notifier
        sent = []
        notifier = Notifier(
            webhook_url="https://example.com/hook",
            sender=lambda url, payload: sent.append(payload))
        q = TaskQueue(); task = q.add("A", "p")
        task.status = TaskStatus.DONE
        for result, error, body in (
                ([], "", "[]"), ({}, "", "{}"),
                ("", "boom", "boom"), (0, "", ""),
                (None, [], "[]"), (False, {}, "{}"),
                ("text", "boom", "text")):
            task.result, task.error = result, error
            task.notification_delivered_channels = []
            notifier.task_finished_detailed(task)
            self.assertEqual(sent[-1]["body"], body,
                             (result, error))

    def test_empty_error_defaults_to_worker_failed(self):
        from coordinator.protocol import (apply_message, claim_msg,
                                          result_msg, ResultRejected)
        # owner rule: failure must report a reason (four elements);
        # missing/empty-string reason is refused, task stays running
        for error in (None, ""):
            q = TaskQueue(); task = q.add("A", "p")
            apply_message(q, claim_msg(task.id, "w"))
            with self.assertRaises(ResultRejected):
                apply_message(q, result_msg(
                    task.id, "w", False, error=error,
                    claim_id=task.claim_id))
            self.assertEqual(task.status, TaskStatus.RUNNING)
        for error in (0, False):
            q = TaskQueue(); task = q.add("A", "p")
            apply_message(q, claim_msg(task.id, "w"))
            apply_message(q, result_msg(
                task.id, "w", False, error=error,
                claim_id=task.claim_id))
            self.assertEqual(task.error, "worker failed", error)
        # Non-empty structured errors are kept verbatim, []/{} too.
        for error in ({"code": 7}, ["x"], [], {}):
            q = TaskQueue(); task = q.add("A", "p")
            apply_message(q, claim_msg(task.id, "w"))
            apply_message(q, result_msg(
                task.id, "w", False, error=error,
                claim_id=task.claim_id))
            self.assertEqual(task.error, error)

    def test_normalize_nan_position_does_not_decide(self):
        from coordinator.queue import normalize_json_value
        nan = float("nan")
        self.assertEqual(normalize_json_value([1.0, nan]), [1, None])
        self.assertEqual(normalize_json_value([nan, 1.0]), [None, 1])
        self.assertEqual(normalize_json_value({"a": [2.0, nan]}),
                         {"a": [2, None]})
        # Ordinary integral doubles keep the integer fast path.
        out = normalize_json_value([1.0, 2.0, 3.0])
        self.assertEqual(out, [1, 2, 3])
        self.assertTrue(all(type(v) is int for v in out))

    def _store(self):
        import os, tempfile
        from coordinator import SQLiteStore
        path = tempfile.mktemp(suffix=".db")
        self.addCleanup(lambda: os.path.exists(path)
                        and os.unlink(path))
        return SQLiteStore(path), path

    def test_structured_value_inplace_edit_persists(self):
        store, path = self._store()
        q = TaskQueue(); task = q.add("A", "p")
        task.result = {"answer": ["a"]}
        task.error = {"detail": ["x"]}
        task.status = TaskStatus.DONE
        store.save(q)
        # In-place edits through the live task bump no revision;
        # the fingerprint must still catch them on the next save.
        q.get(task.id).result["answer"].append("b")
        q.get(task.id).error["detail"].append("y")
        store.save(q); store.close()
        from coordinator import SQLiteStore
        q2 = SQLiteStore(path).load()
        self.assertEqual(q2.get(task.id).result,
                         {"answer": ["a", "b"]})
        self.assertEqual(q2.get(task.id).error,
                         {"detail": ["x", "y"]})

    def test_structured_type_survives_old_hub_downgrade(self):
        import sqlite3
        from coordinator import SQLiteStore
        from coordinator.store import COLS
        store, path = self._store()
        q = TaskQueue(); task = q.add("A", "p")
        task.result = {"answer": ["a"]}
        task.error = ["e1"]
        task.status = TaskStatus.DONE
        store.save(q); store.close()
        # Simulate the old hub's save: INSERT OR REPLACE with its
        # own column list (no result_json/error_json), which
        # resets both columns to NULL; the side table is ignored.
        db = sqlite3.connect(path)
        cols = [c for c in COLS.split(",")
                if c not in ("result_json", "error_json")]
        row = db.execute(
            f"SELECT {','.join(cols)} FROM tasks WHERE id=?",
            (task.id,)).fetchone()
        db.execute(
            f"INSERT OR REPLACE INTO tasks({','.join(cols)}) "
            f"VALUES ({','.join('?' * len(cols))})", row)
        db.commit()
        cleared = db.execute(
            "SELECT result, result_json, error_json FROM tasks "
            "WHERE id=?", (task.id,)).fetchone()
        db.close()
        self.assertEqual(cleared[1:], (None, None))
        # Re-upgrade: type info is restored from the side table,
        # and the first save rewrites the cleared columns.
        store = SQLiteStore(path); q2 = store.load()
        self.assertEqual(q2.get(task.id).result, {"answer": ["a"]})
        self.assertEqual(q2.get(task.id).error, ["e1"])
        store.save(q2); store.close()
        db = sqlite3.connect(path)
        restored = db.execute(
            "SELECT result_json, error_json FROM tasks WHERE id=?",
            (task.id,)).fetchone()
        db.close()
        self.assertIsNotNone(restored[0])
        self.assertIsNotNone(restored[1])
        # A value the old hub genuinely rewrote to a different
        # string is never overridden by the stale side record.
        db = sqlite3.connect(path)
        db.execute("UPDATE tasks SET result='plain new', "
                   "result_json=NULL WHERE id=?", (task.id,))
        db.commit(); db.close()
        store = SQLiteStore(path); q3 = store.load()
        self.assertEqual(q3.get(task.id).result, "plain new")
        # Legitimately clearing back to a string deletes the side
        # row: nothing resurrects on the next reload.
        q3.get(task.id).error = "plain error"
        store.save(q3); store.close()
        db = sqlite3.connect(path)
        side = db.execute(
            "SELECT result_json, error_json FROM task_value_meta "
            "WHERE task_id=?", (task.id,)).fetchone()
        db.close()
        self.assertIsNone(side)
        q4 = SQLiteStore(path).load()
        self.assertEqual(q4.get(task.id).error, "plain error")

    def test_archived_create_key_rollback_report(self):
        import json, threading, urllib.error, urllib.request
        from http.server import ThreadingHTTPServer
        from coordinator.web import make_handler
        q = TaskQueue()
        listed = q.add("listed", "p", idempotency_key="key-listed",
                       created_by="owner")
        carried = q.add("carried", "p", idempotency_key="key-carried",
                        created_by="owner")
        plain = q.add("plain", "p")
        for task in (listed, carried, plain):
            task.status = TaskStatus.DONE
            task.notified = True
        q.archive_terminal()
        self.assertEqual(len(q.archived()), 3)
        # An active task carrying the same bare key (another
        # creator's scope) is NOT an equivalent record: the old
        # bare-key index returns the carrier, not the archived
        # original, so that key is a conflict, not safe (round
        # 20). Both hazards are listed; only ids, never keys.
        carrier = q.add("carrier", "p",
                        idempotency_key="key-carried",
                        created_by="other")
        report = q.rollback_create_key_report()
        # Round 21 (Worker parity): archived_create_key_* lists
        # only the conflict-free archived key; the conflict
        # carrier is listed solely under create_key_conflict_*.
        self.assertEqual(report["archived_create_key_count"], 1)
        self.assertEqual(report["archived_create_key_task_ids"],
                         [listed.id])
        self.assertEqual(
            report["archived_create_key_missing_task_ids"],
            [listed.id])
        self.assertEqual(report["create_key_conflict_count"], 1)
        self.assertEqual(report["create_key_conflicts"], [{
            "archived_task_ids": [carried.id],
            "active_task_ids": [carrier.id]}])
        self.assertEqual(report["blockers"],
                         ["create_key_conflicts_present"])
        self.assertEqual(report["pending_notification_task_ids"],
                         [])
        self.assertEqual(
            report["archived_create_key_conflict_task_ids"],
            [carried.id])
        self.assertEqual(
            report["active_create_key_conflict_task_ids"],
            [carrier.id])
        self.assertEqual(report["rollback_warnings"],
                         ["archived_create_keys_present",
                          "create_key_conflicts_present",
                          "archived_dependency_parents_present"])
        self.assertEqual(
            set(report["archived_dependency_parent_task_ids"]),
            {listed.id, carried.id, plain.id})
        self.assertEqual(
            report["unpersisted_notification_task_ids"], [])
        self.assertEqual(
            report["unconfirmed_notification_task_ids"], [])
        self.assertFalse(report["safe_to_rollback"])
        owner = "owner-token-0123456789abcdef01234"
        shared = "shared-token-0123456789abcdef0123"
        srv = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            make_handler(q, token=shared, owner_token=owner))
        threading.Thread(target=srv.serve_forever,
                         daemon=True).start()
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        try:
            def post(token=""):
                req = urllib.request.Request(
                    base + "/api/maintenance/rollback-payloads",
                    data=b"{}", method="POST",
                    headers={"Content-Type": "application/json",
                             **({"Authorization": f"Bearer {token}"}
                                if token else {})})
                try:
                    with urllib.request.urlopen(req, timeout=5) as r:
                        return r.status, r.read()
                except urllib.error.HTTPError as e:
                    return e.code, e.read()
            code, _ = post()
            self.assertEqual(code, 401)  # no principal at all
            code, _ = post(shared)
            self.assertEqual(code, 403)  # owner-only
            code, raw = post(owner)
            self.assertEqual(code, 200)
            out = json.loads(raw)
            self.assertEqual(out["archived_create_key_count"], 1)
            self.assertEqual(out["archived_create_key_task_ids"],
                             [listed.id])
            self.assertEqual(out["create_key_conflict_count"], 1)
            self.assertEqual(out["create_key_conflicts"], [{
                "archived_task_ids": [carried.id],
                "active_task_ids": [carrier.id]}])
            self.assertEqual(
                out["pending_notification_task_ids"], [])
            self.assertFalse(out["safe_to_rollback"])
            self.assertNotIn(b"key-listed", raw)  # ids only
            self.assertNotIn(b"key-carried", raw)
        finally:
            srv.shutdown(); srv.server_close()

class TestCodeRabbitPR4Round20Python(unittest.TestCase):
    """Round 20 (Python): tracked result containers (no archived
    rescan per heartbeat), archived create-key conflicts, value
    type bound to a verifiable version, rollback precheck without
    reap, and Worker-parity convert validation."""

    def _store(self):
        import os, tempfile
        from coordinator import SQLiteStore
        path = tempfile.mktemp(suffix=".db")
        self.addCleanup(lambda: os.path.exists(path)
                        and os.unlink(path))
        return SQLiteStore(path), path

    def test_heartbeat_save_does_not_rescan_archived_results(self):
        from coordinator import SQLiteStore
        from coordinator.queue import Task
        store, path = self._store()
        q = TaskQueue()
        archived_ids = []
        for i in range(200):
            task = Task(title=f"Old{i}", prompt="p",
                        status=TaskStatus.DONE, notified=True,
                        result={"answer": list(range(2000))})
            q._archived[task.id] = task
            archived_ids.append(task.id)
        active = q.add("Active", "p")
        store.save(q)  # initial full write of the archive
        # Count container fingerprinting -- the per-task body
        # scan -- on a heartbeat save: bounded by the one changed
        # active task, independent of the 200 archived results.
        calls = {"n": 0}
        orig = TaskQueue._container_fingerprint
        def counting(task):
            calls["n"] += 1
            return orig(task)
        TaskQueue._container_fingerprint = staticmethod(counting)
        try:
            active.heartbeat_at = time.time()
            store.save(q)
            self.assertLessEqual(calls["n"], 1)
            # In-place edits through the live archived task mark
            # it (nested result, appended artifact, nested
            # ledger) and persist on the next save, still with
            # bounded scanning: only the edited task.
            calls["n"] = 0
            edited = q.get_archived(archived_ids[0])
            edited.result["answer"].append(9999)
            edited.artifacts.append(
                {"name": "ref", "url": "https://example.invalid/r"})
            edited.artifacts[0]["name"] = "renamed"
            edited.task_ledger["plan"].append("nested-step")
            store.save(q)
            self.assertLessEqual(calls["n"], 1)
        finally:
            TaskQueue._container_fingerprint = staticmethod(orig)
        store.close()
        q2 = SQLiteStore(path).load()
        restored = q2.get_archived(archived_ids[0])
        self.assertEqual(restored.result["answer"][-1], 9999)
        self.assertEqual(len(restored.result["answer"]), 2001)
        self.assertEqual(restored.artifacts[0]["name"], "renamed")
        self.assertEqual(restored.task_ledger["plan"],
                         ["nested-step"])
        # Assignment detaches the caller's container: editing the
        # original afterwards edits nothing the task holds, while
        # editing through the task is tracked (above).
        original = {"answer": ["a"]}
        active.result = original
        original["answer"].append("detached")
        self.assertEqual(active.result, {"answer": ["a"]})

    def test_create_key_conflict_restore_alone_not_safe(self):
        q = TaskQueue()
        archived = q.add("A", "p", idempotency_key="shared-key",
                         created_by="owner")
        archived.status = TaskStatus.DONE
        archived.notified = True
        q.archive_terminal()
        carrier = q.add("B", "p", idempotency_key="shared-key",
                        created_by="other")
        report = q.rollback_create_key_report()
        self.assertFalse(report["safe_to_rollback"])
        self.assertEqual(report["create_key_conflict_count"], 1)
        self.assertEqual(
            report["archived_create_key_conflict_task_ids"],
            [archived.id])
        self.assertEqual(
            report["active_create_key_conflict_task_ids"],
            [carrier.id])
        self.assertEqual(
            report["archived_create_key_missing_task_ids"], [])
        self.assertIn("create_key_conflicts_present",
                      report["rollback_warnings"])
        # Restoring A alone is not enough: both tasks are then
        # active under one bare key, still ambiguous to old code.
        self.assertEqual(q.unarchive_tasks([archived.id])
                         ["restored"], [archived.id])
        report = q.rollback_create_key_report()
        self.assertFalse(report["safe_to_rollback"])
        self.assertEqual(report["archived_create_key_count"], 0)
        self.assertEqual(report["create_key_conflict_count"], 1)
        self.assertEqual(
            set(report["create_key_conflict_task_ids"]),
            {archived.id, carrier.id})
        # Resolving the conflict itself clears the report.
        carrier.idempotency_key = ""
        report = q.rollback_create_key_report()
        self.assertTrue(report["safe_to_rollback"])
        self.assertEqual(report["rollback_warnings"], [])

    def test_value_type_bound_to_version_not_display_text(self):
        import sqlite3
        from coordinator import SQLiteStore
        from coordinator.store import COLS
        def build():
            store, path = self._store()
            q = TaskQueue(); task = q.add("A", "p")
            task.error = ["e1"]; task.retries = 1
            task.finished_at = 1000.0
            task.status = TaskStatus.PENDING
            store.save(q); store.close()
            return path, task.id
        def old_hub_save(path, tid, **changes):
            # The old hub's save: INSERT OR REPLACE with its own
            # column list (no result_json/error_json), resetting
            # both to NULL; the side table is ignored.
            db = sqlite3.connect(path)
            cols = [c for c in COLS.split(",")
                    if c not in ("result_json", "error_json")]
            row = dict(zip(cols, db.execute(
                f"SELECT {','.join(cols)} FROM tasks WHERE id=?",
                (tid,)).fetchone()))
            row.update(changes)
            db.execute(
                f"INSERT OR REPLACE INTO tasks({','.join(cols)}) "
                f"VALUES ({','.join('?' * len(cols))})",
                [row[c] for c in cols])
            db.commit(); db.close()
        # Path 1: the old hub re-saves the row as-is. The value
        # version still matches, so the structured type restores.
        path, tid = build()
        old_hub_save(path, tid)
        q2 = SQLiteStore(path).load()
        self.assertEqual(q2.get(tid).error, ["e1"])
        self.assertIsInstance(q2.get(tid).error, list)
        # Path 2: the old hub reclaims the task and submits a
        # NEW plain string whose content is exactly '["e1"]'.
        # Same display text, but retries/finished_at moved: the
        # version mismatches and the string is kept, then stays
        # a string across a save/reload (nothing resurrects).
        path, tid = build()
        old_hub_save(path, tid, retries=2, finished_at=2000.0,
                     updated_at=2000.0)
        store = SQLiteStore(path); q3 = store.load()
        self.assertEqual(q3.get(tid).error, '["e1"]')
        self.assertIsInstance(q3.get(tid).error, str)
        store.save(q3); store.close()
        q4 = SQLiteStore(path).load()
        self.assertEqual(q4.get(tid).error, '["e1"]')
        self.assertIsInstance(q4.get(tid).error, str)
        # No version, no proof: an unversioned side record never
        # restores a type from display text alone.
        path, tid = build()
        old_hub_save(path, tid)
        db = sqlite3.connect(path)
        db.execute("UPDATE task_value_meta SET "
                   "result_version=NULL, error_version=NULL "
                   "WHERE task_id=?", (tid,))
        db.commit(); db.close()
        q5 = SQLiteStore(path).load()
        self.assertEqual(q5.get(tid).error, '["e1"]')
        self.assertIsInstance(q5.get(tid).error, str)

    def test_rollback_payloads_no_reap_convert_validation(self):
        import json, threading, urllib.error, urllib.request
        from http.server import ThreadingHTTPServer
        from coordinator.web import make_handler
        q = TaskQueue()
        task = q.add("A", "p")
        task.status = TaskStatus.RUNNING
        task.claimed_by = "w"
        task.claim_id = "lease-nonce"
        task.heartbeat_at = time.time() - 10000  # long expired
        owner = "owner-token-0123456789abcdef01234"
        shared = "shared-token-0123456789abcdef0123"
        srv = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            make_handler(q, token=shared, owner_token=owner))
        threading.Thread(target=srv.serve_forever,
                         daemon=True).start()
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        def post(path, body, token):
            req = urllib.request.Request(
                base + path,
                data=json.dumps(body).encode(), method="POST",
                headers={"Content-Type": "application/json",
                         "Authorization": f"Bearer {token}"})
            try:
                with urllib.request.urlopen(req, timeout=5) as r:
                    return r.status, json.loads(r.read())
            except urllib.error.HTTPError as e:
                return e.code, json.loads(e.read())
        def assert_lease_intact():
            self.assertEqual(task.status, TaskStatus.RUNNING)
            self.assertEqual(task.claim_id, "lease-nonce")
            self.assertEqual(task.claimed_by, "w")
            self.assertNotIn(
                "task_requeued",
                [e["type"] for e in q.events(task_id=task.id)])
        try:
            # Non-owner: 403 and no in-memory mutation at all.
            code, _ = post("/api/maintenance/rollback-payloads",
                           {}, shared)
            self.assertEqual(code, 403)
            assert_lease_intact()
            # Non-boolean convert is refused (Worker parity),
            # still without reaping the expired lease.
            for bad in ("false", 0, 1, [], {}):
                code, out = post(
                    "/api/maintenance/rollback-payloads",
                    {"convert": bad}, owner)
                self.assertEqual(code, 400, bad)
                self.assertEqual(out["error"],
                                 "convert must be a boolean")
                assert_lease_intact()
            # Absent / null / false: check only. True: requested,
            # but Python has nothing to convert.
            for body, requested in (({}, False),
                                    ({"convert": None}, False),
                                    ({"convert": False}, False),
                                    ({"convert": True}, True)):
                code, out = post(
                    "/api/maintenance/rollback-payloads",
                    body, owner)
                self.assertEqual(code, 200, body)
                self.assertEqual(out["convert_requested"],
                                 requested)
                self.assertFalse(out["converted"])
                assert_lease_intact()
            # Other routes keep reaping expired leases.
            code, _ = post("/api/maintenance/archive", {}, owner)
            self.assertEqual(code, 200)
            self.assertEqual(task.status, TaskStatus.PENDING)
            self.assertEqual(task.claim_id, "")
            self.assertIn(
                "task_requeued",
                [e["type"] for e in q.events(task_id=task.id)])
        finally:
            srv.shutdown(); srv.server_close()

class TestCodeRabbitPR4Round21Python(unittest.TestCase):
    """Round 21 (Python): tracked-container partial failures,
    unified rollback-report fields, pending-notification
    inventory, and value versions distinguishing a field update
    from a termination-time update."""

    def _store(self):
        import os, tempfile
        from coordinator import SQLiteStore
        path = tempfile.mktemp(suffix=".db")
        self.addCleanup(lambda: os.path.exists(path)
                        and os.unlink(path))
        return SQLiteStore(path), path

    def test_sort_raising_still_marks_partial_reorder(self):
        from coordinator import SQLiteStore
        store, path = self._store()
        q = TaskQueue(); task = q.add("A", "p")
        task.result = [3, 2, 1, 4]
        store.save(q)
        calls = {"n": 0}
        class Key:
            def __init__(self, value): self.value = value
            def __lt__(self, other):
                calls["n"] += 1
                if calls["n"] >= 4:
                    raise RuntimeError("comparison failed")
                return self.value < other.value
        revision = task._revision
        with self.assertRaises(RuntimeError):
            task.result.sort(key=Key)
        # The partial reorder happened and the container was
        # marked in finally, original exception preserved.
        self.assertEqual(list(task.result), [1, 2, 3, 4])
        self.assertGreater(task._revision, revision)
        store.save(q); store.close()
        q2 = SQLiteStore(path).load()
        self.assertEqual(list(q2.get(task.id).result),
                         [1, 2, 3, 4])

    def test_dict_update_partial_write_marks_and_persists(self):
        from coordinator import SQLiteStore
        store, path = self._store()
        q = TaskQueue(); task = q.add("A", "p")
        task.result = {}
        store.save(q)
        revision = task._revision
        with self.assertRaises(TypeError):
            task.result.update([("x", 1), ([], 2)])
        # Partial-update semantics kept, and the landed write
        # was marked despite the later failure.
        self.assertEqual(dict(task.result), {"x": 1})
        self.assertGreater(task._revision, revision)
        store.save(q); store.close()
        q2 = SQLiteStore(path).load()
        self.assertEqual(dict(q2.get(task.id).result), {"x": 1})
        # A failure before any write marks nothing.
        task2 = q2.get(task.id)
        revision = task2._revision
        with self.assertRaises(TypeError):
            task2.result.update([([], 2)])
        self.assertEqual(task2._revision, revision)
        self.assertEqual(dict(task2.result), {"x": 1})

    def test_rollback_report_archived_only_is_safe_warning(self):
        q = TaskQueue()
        archived = q.add("A", "p", idempotency_key="key-a",
                         created_by="owner")
        archived.status = TaskStatus.DONE
        archived.notified = True
        q.archive_terminal()
        report = q.rollback_create_key_report()
        # Only a conflict-free archived key: restorable, so
        # safe with a warning and no blockers (Worker parity).
        self.assertTrue(report["safe_to_rollback"])
        self.assertEqual(report["blockers"], [])
        self.assertEqual(report["rollback_warnings"],
                         ["archived_create_keys_present",
                          "archived_dependency_parents_present"])
        self.assertEqual(
            report["archived_dependency_parent_task_ids"],
            [archived.id])
        self.assertEqual(report["archived_create_key_count"], 1)
        self.assertEqual(report["archived_create_key_task_ids"],
                         [archived.id])
        self.assertEqual(report["create_key_conflict_count"], 0)
        self.assertEqual(report["create_key_conflicts"], [])
        self.assertEqual(report["create_key_conflict_task_ids"],
                         [])

    def test_rollback_report_conflicts_not_double_listed(self):
        q = TaskQueue()
        # Archived vs archived conflict.
        a1 = q.add("A1", "p", idempotency_key="key-arch",
                   created_by="owner")
        a2 = q.add("A2", "p", idempotency_key="key-arch",
                   created_by="other")
        for task in (a1, a2):
            task.status = TaskStatus.DONE
            task.notified = True
        q.archive_terminal()
        # Active vs active conflict (no archived carrier).
        b1 = q.add("B1", "p", idempotency_key="key-live",
                   created_by="owner")
        b2 = q.add("B2", "p", idempotency_key="key-live",
                   created_by="other")
        report = q.rollback_create_key_report()
        self.assertFalse(report["safe_to_rollback"])
        self.assertEqual(report["blockers"],
                         ["create_key_conflicts_present"])
        self.assertEqual(report["rollback_warnings"],
                         ["create_key_conflicts_present",
                          "archived_dependency_parents_present"])
        # Conflict carriers appear only in the conflict fields.
        self.assertEqual(report["archived_create_key_count"], 0)
        self.assertEqual(report["archived_create_key_task_ids"],
                         [])
        self.assertEqual(report["create_key_conflict_count"], 2)
        self.assertEqual(
            {tuple(sorted(c["archived_task_ids"]))
             for c in report["create_key_conflicts"]},
            {tuple(sorted([a1.id, a2.id])), ()})
        self.assertEqual(
            {tuple(sorted(c["active_task_ids"]))
             for c in report["create_key_conflicts"]},
            {(), tuple(sorted([b1.id, b2.id]))})
        self.assertEqual(
            set(report["create_key_conflict_task_ids"]),
            {a1.id, a2.id, b1.id, b2.id})
        self.assertEqual(
            set(report["archived_create_key_conflict_task_ids"]),
            {a1.id, a2.id})
        self.assertEqual(
            set(report["active_create_key_conflict_task_ids"]),
            {b1.id, b2.id})

    def test_rollback_report_pending_notifications_read_only(self):
        q = TaskQueue()
        done = q.add("done", "p")
        done.status = TaskStatus.DONE
        done.finished_at = 200.0
        failed = q.add("failed", "p")
        failed.status = TaskStatus.FAILED
        failed.finished_at = 100.0
        notified = q.add("notified", "p")
        notified.status = TaskStatus.DONE
        notified.notified = True
        canceled = q.add("canceled", "p")
        canceled.status = TaskStatus.CANCELED
        running = q.add("running", "p")
        running.status = TaskStatus.RUNNING
        running.claimed_by = "w"
        running.claim_id = "lease-nonce"
        running.heartbeat_at = time.time() - 10000
        report = q.rollback_create_key_report()
        # Oldest finished first; notified/canceled/running are
        # not pending notifications.
        self.assertEqual(report["pending_notification_task_ids"],
                         [failed.id, done.id])
        # Read-only enumeration: the expired lease is not
        # reaped and no notification state changes.
        self.assertEqual(running.status, TaskStatus.RUNNING)
        self.assertEqual(running.claim_id, "lease-nonce")
        self.assertFalse(done.notified)
        self.assertNotIn(
            "task_requeued",
            [e["type"] for e in q.events(task_id=running.id)])

    def test_value_version_cancel_vs_new_submission(self):
        import sqlite3
        from coordinator import SQLiteStore
        from coordinator.store import COLS
        def build(field="error"):
            store, path = self._store()
            q = TaskQueue(); task = q.add("A", "p")
            setattr(task, field, ["e1"])
            task.retries = 1
            task.finished_at = 1000.0
            task.status = TaskStatus.PENDING
            store.save(q); store.close()
            return path, task.id
        def old_hub_save(path, tid, **changes):
            # The old hub's save: its own column list (no
            # result_json/error_json), side table ignored.
            db = sqlite3.connect(path)
            cols = [c for c in COLS.split(",")
                    if c not in ("result_json", "error_json")]
            row = dict(zip(cols, db.execute(
                f"SELECT {','.join(cols)} FROM tasks WHERE id=?",
                (tid,)).fetchone()))
            row.update(changes)
            db.execute(
                f"INSERT OR REPLACE INTO tasks({','.join(cols)}) "
                f"VALUES ({','.join('?' * len(cols))})",
                [row[c] for c in cols])
            db.commit(); db.close()
        # Path 1: downgrade, empty-reason cancel -- only
        # status/finished_at move, the error text is untouched,
        # and the recorded task_canceled event proves the empty
        # reason. Re-upgrade keeps the structured error, and
        # the next save does not delete its type record.
        path, tid = build()
        old_hub_save(path, tid, status="canceled",
                     finished_at=2000.0, updated_at=2000.0,
                     claimed_by="", claim_id="",
                     heartbeat_at=0.0)
        db = sqlite3.connect(path)
        db.execute(
            "INSERT INTO events(seq,ts,type,task_id,worker,"
            "detail) VALUES (?,?,?,?,?,?)",
            (999000, 2000.0, "task_canceled", tid, "",
             '{"reason": ""}'))
        db.commit(); db.close()
        store = SQLiteStore(path); q2 = store.load()
        self.assertEqual(q2.get(tid).status,
                         TaskStatus.CANCELED)
        self.assertEqual(q2.get(tid).error, ["e1"])
        self.assertIsInstance(q2.get(tid).error, list)
        store.save(q2); store.close()
        q3 = SQLiteStore(path).load()
        self.assertEqual(q3.get(tid).error, ["e1"])
        self.assertIsInstance(q3.get(tid).error, list)
        # Path 2: downgrade, a NEW plain-string submission with
        # the same text -- retries increments. The old type
        # must not resurrect, even after a later empty cancel.
        path, tid = build()
        old_hub_save(path, tid, retries=2, finished_at=2000.0,
                     updated_at=2000.0)
        q4 = SQLiteStore(path).load()
        self.assertEqual(q4.get(tid).error, '["e1"]')
        self.assertIsInstance(q4.get(tid).error, str)
        path, tid = build()
        old_hub_save(path, tid, retries=2, status="canceled",
                     finished_at=3000.0, updated_at=3000.0,
                     claimed_by="", claim_id="",
                     heartbeat_at=0.0)
        q5 = SQLiteStore(path).load()
        self.assertEqual(q5.get(tid).error, '["e1"]')
        self.assertIsInstance(q5.get(tid).error, str)
        # A cancel WITH a reason equal to the old JSON text is
        # a field update: the task_canceled event the old hub
        # recorded proves it, so the type does not restore.
        path, tid = build()
        old_hub_save(path, tid, status="canceled",
                     finished_at=2000.0, updated_at=2000.0,
                     claimed_by="", claim_id="",
                     heartbeat_at=0.0)
        db = sqlite3.connect(path)
        db.execute(
            "INSERT INTO events(seq,ts,type,task_id,worker,"
            "detail) VALUES (?,?,?,?,?,?)",
            (999001, 2000.0, "task_canceled", tid, "",
             '{"reason": "[\\"e1\\"]"}'))
        db.commit(); db.close()
        q8 = SQLiteStore(path).load()
        self.assertEqual(q8.get(tid).error, '["e1"]')
        self.assertIsInstance(q8.get(tid).error, str)
        # Same row with the cancel event evicted from the
        # retained window: a missing event is not an empty
        # reason -- the row cannot distinguish a reason cancel
        # that rewrote the error as this string, so the string
        # is kept and the old type does not resurrect.
        path, tid = build()
        old_hub_save(path, tid, status="canceled",
                     finished_at=2000.0, updated_at=2000.0,
                     claimed_by="", claim_id="",
                     heartbeat_at=0.0)
        q9 = SQLiteStore(path).load()
        self.assertEqual(q9.get(tid).error, '["e1"]')
        self.assertIsInstance(q9.get(tid).error, str)
        # Result side of the same distinction: a failure keeps
        # the structured result (retries/finished_at move, the
        # field does not), while a done submission of the same
        # text as a plain string stays a string.
        path, tid = build("result")
        old_hub_save(path, tid, retries=2, finished_at=2000.0,
                     updated_at=2000.0, error="boom")
        q6 = SQLiteStore(path).load()
        self.assertEqual(q6.get(tid).result, ["e1"])
        self.assertIsInstance(q6.get(tid).result, list)
        path, tid = build("result")
        old_hub_save(path, tid, status="done", error="",
                     finished_at=2000.0, updated_at=2000.0)
        q7 = SQLiteStore(path).load()
        self.assertEqual(q7.get(tid).result, '["e1"]')
        self.assertIsInstance(q7.get(tid).result, str)


class TestCodeRabbitPR4Round22Python(unittest.TestCase):
    """Round 22 (Python): rollback inventory lists delivered-
    but-unpersisted notifications, and notification retry does
    not reap leases (Worker parity)."""

    def test_rollback_report_lists_unpersisted_notifications(self):
        q = TaskQueue()
        delivered = q.add("delivered", "p")
        delivered.status = TaskStatus.DONE
        delivered.finished_at = 100.0
        pending = q.add("pending", "p")
        pending.status = TaskStatus.FAILED
        pending.finished_at = 200.0
        # Delivery confirmed in memory, save not yet landed.
        q.complete_notification(delivered.id)
        report = q.rollback_create_key_report()
        self.assertEqual(report["pending_notification_task_ids"],
                         [pending.id])
        self.assertEqual(
            report["unpersisted_notification_task_ids"],
            [delivered.id])

    def test_retry_notifications_does_not_reap_lease(self):
        import json, threading, urllib.request
        from http.server import ThreadingHTTPServer
        from coordinator.web import make_handler
        q = TaskQueue()
        pending = q.add("pending", "p")
        pending.status = TaskStatus.DONE
        pending.finished_at = 100.0
        running = q.add("running", "p")
        running.status = TaskStatus.RUNNING
        running.claimed_by = "w"
        running.claim_id = "lease-nonce"
        running.heartbeat_at = time.time() - 10000
        owner = "owner-token-0123456789abcdef01234"
        srv = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            make_handler(q, token="shared-token-0123456789abcdef0123",
                         owner_token=owner))
        threading.Thread(target=srv.serve_forever,
                         daemon=True).start()
        try:
            req = urllib.request.Request(
                f"http://127.0.0.1:{srv.server_address[1]}"
                "/api/maintenance/retry-notifications",
                data=json.dumps(
                    {"task_ids": [pending.id]}).encode(),
                method="POST",
                headers={"Content-Type": "application/json",
                         "Authorization": f"Bearer {owner}"})
            with urllib.request.urlopen(req, timeout=5) as r:
                out = json.loads(r.read())
            self.assertEqual(out["settled"], [pending.id])
            # The expired lease was not reaped by the retry.
            self.assertEqual(running.status, TaskStatus.RUNNING)
            self.assertEqual(running.claim_id, "lease-nonce")
        finally:
            srv.shutdown(); srv.server_close()

class TestCodeRabbitPR5Round1(unittest.TestCase):
    OWNER = "owner-token-0123456789abcdef01234"
    WIDE = "wide-token-0123456789abcdef012345"
    def _srv(self, q, **kw):
        import threading
        from http.server import ThreadingHTTPServer
        from coordinator.web import make_handler
        srv = ThreadingHTTPServer(("127.0.0.1", 0),
                                  make_handler(q, **kw))
        threading.Thread(target=srv.serve_forever,
                         daemon=True).start()
        return srv, f"http://127.0.0.1:{srv.server_address[1]}"
    def _req(self, base, path, obj=None, token=""):
        import json, urllib.request, urllib.error
        data = json.dumps(obj).encode() if obj is not None else None
        req = urllib.request.Request(base + path, data=data,
            headers={"Content-Type": "application/json",
                     **({"Authorization": f"Bearer {token}"}
                        if token else {})},
            method="POST" if data is not None else "GET")
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                body = r.read()
                return r.status, json.loads(body) if body else None
        except urllib.error.HTTPError as e:
            body = e.read()
            return e.code, json.loads(body) if body else None
    def test_meta_compact_json_byte_boundary(self):
        # {"k":"a"*4088} is exactly 4096 compact bytes (Worker
        # serializedBytes); default separators made it 4097.
        q = TaskQueue()
        w = q.register_worker("w", meta={"k": "a" * 4088})
        self.assertEqual(w["meta"], {"k": "a" * 4088})
        with self.assertRaises(ValueError):
            q.register_worker("w", meta={"k": "a" * 4089})
    def test_identity_ceiling_wider_than_card_caps(self):
        caps = [f"cap-{i}" for i in range(70)] + ["x" * 200]
        q = TaskQueue()
        q.add("T", "p", required_capabilities=["cap-69"])
        srv, base = self._srv(q, owner_token=self.OWNER,
            worker_tokens={"wide": {"token": self.WIDE,
                                    "capabilities": caps}})
        try:
            # maintenance reachable, absent declaration claims
            self.assertEqual(self._req(base,
                "/api/maintenance/rollback-payloads", {},
                self.OWNER)[0], 200)
            code, env = self._req(base, "/api/claim", {}, self.WIDE)
            self.assertEqual(code, 200)
            self.assertEqual(env["task"]["title"], "T")
            self.assertEqual(self._req(base, "/api/workers",
                {"capabilities": caps}, self.WIDE)[0], 201)
            # owner registering an over-cap card still refused
            self.assertEqual(self._req(base, "/api/workers",
                {"worker": "other", "capabilities": caps},
                self.OWNER)[0], 400)
        finally:
            srv.shutdown(); srv.server_close()
    def test_rate_limit_role_name_isolation(self):
        import coordinator.web as web
        q = TaskQueue()
        srv, base = self._srv(q, owner_token=self.OWNER,
            worker_tokens={"owner-2": self.WIDE,
                           "unauth": "unauth-token-0123456789abcdef012"})
        old = web.RATE_LIMIT_PER_MIN
        web.RATE_LIMIT_PER_MIN = 3
        try:
            for _ in range(3):
                self.assertEqual(self._req(base, "/api/tasks",
                    None, self.OWNER)[0], 200)
            self.assertEqual(self._req(base, "/api/tasks",
                None, self.OWNER)[0], 429)
            # a worker keeps its own quota (the name "owner"
            # itself is reserved and refused at parse time)
            self.assertEqual(self._req(base, "/api/workers",
                {}, self.WIDE)[0], 201)
            # exhaust the unauthenticated IP bucket
            for _ in range(4):
                self._req(base, "/api/tasks", None, "bad-token")
            self.assertEqual(self._req(base, "/api/workers", {},
                "unauth-token-0123456789abcdef012")[0], 201)
        finally:
            web.RATE_LIMIT_PER_MIN = old
            srv.shutdown(); srv.server_close()

class TestCodeRabbitPR5Round2(unittest.TestCase):
    OWNER = "owner-token-0123456789abcdef01234"
    W2 = "worker2-token-0123456789abcdef012"
    def _srv(self, q, **kw):
        import threading
        from http.server import ThreadingHTTPServer
        from coordinator.web import make_handler
        srv = ThreadingHTTPServer(("127.0.0.1", 0),
                                  make_handler(q, **kw))
        threading.Thread(target=srv.serve_forever,
                         daemon=True).start()
        return srv, f"http://127.0.0.1:{srv.server_address[1]}"
    def _req(self, base, path, obj=None, token=""):
        import json, urllib.request, urllib.error
        data = json.dumps(obj).encode() if obj is not None else None
        req = urllib.request.Request(base + path, data=data,
            headers={"Content-Type": "application/json",
                     **({"Authorization": f"Bearer {token}"}
                        if token else {})},
            method="POST" if data is not None else "GET")
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                body = r.read()
                return r.status, json.loads(body) if body else None
        except urllib.error.HTTPError as e:
            body = e.read()
            return e.code, json.loads(body) if body else None
    def test_card_secret_scan_claim_and_message_register(self):
        secret = "Bearer " + "a" * 32
        q = TaskQueue()
        srv, base = self._srv(q, owner_token=self.OWNER,
            worker_tokens={"muse-2": self.W2})
        try:
            for path, obj in (
                    ("/api/workers", {"model_tier": secret}),
                    ("/api/claim", {"model_tier": secret}),
                    ("/api/message", {"type": "register",
                                      "model_tier": secret})):
                code, _ = self._req(base, path, obj, self.W2)
                self.assertEqual(code, 422, path)
            self.assertIsNone(q.get_worker("muse-2"))
            # clean card still registers and claims (204: empty)
            # register message writes the card (no task: 404 ok:false)
            self.assertEqual(self._req(base, "/api/message",
                {"type": "register", "model_tier": "high"},
                self.W2)[0], 404)
            self.assertEqual(q.get_worker("muse-2")["model_tier"],
                             "high")
            self.assertEqual(self._req(base, "/api/claim",
                {"model_tier": "high"}, self.W2)[0], 204)
        finally:
            srv.shutdown(); srv.server_close()
    def test_archived_unsettled_inventory_retry_and_confirm(self):
        from coordinator import Notifier
        sent = []
        q = TaskQueue()
        arch = q.add("Arch", "p"); arch.status = TaskStatus.DONE
        arch.claimed_by = "w"; arch.finished_at = 100.0
        q._archived[arch.id] = q._tasks.pop(arch.id)
        legacy = q.add("Legacy", "p")
        legacy.status = TaskStatus.DONE; legacy.claimed_by = "w"
        report = q.rollback_create_key_report()
        self.assertEqual(report["pending_notification_task_ids"],
                         [arch.id, legacy.id])
        srv, base = self._srv(q, owner_token=self.OWNER,
            worker_tokens={"muse-2": self.W2},
            notifier=Notifier(
                webhook_url="https://example.com/hook",
                sender=lambda url, payload, headers=None:
                    sent.append(payload)))
        try:
            # bulk retry never touches archived; pending_count
            # counts active only
            code, out = self._req(base,
                "/api/maintenance/retry-notifications", {},
                self.OWNER)
            self.assertEqual(out["delivered"], [legacy.id])
            self.assertEqual(out["pending_count"], 0)
            self.assertEqual(len(sent), 1)
            # archived still inventoried, explicit by-id resends
            report = q.rollback_create_key_report()
            self.assertEqual(report["pending_notification_task_ids"],
                             [arch.id])
            code, out = self._req(base,
                "/api/maintenance/retry-notifications",
                {"task_ids": [arch.id]}, self.OWNER)
            self.assertEqual(out["delivered"], [arch.id])
            self.assertEqual(out["pending_count"], 0)
            self.assertTrue(q.get_archived(arch.id).notified)
            # confirm-notifications: no resend, releases archive
            owed = q.add("Owed", "p")
            owed.status = TaskStatus.FAILED; owed.claimed_by = "w"
            owed.notification_recovery_pending = True
            code, _ = self._req(base,
                "/api/maintenance/confirm-notifications",
                {"task_ids": [owed.id]}, self.W2)
            self.assertEqual(code, 403)
            self.assertEqual(self._req(base,
                "/api/maintenance/confirm-notifications", {},
                self.OWNER)[0], 400)
            attempts = len(sent)
            code, out = self._req(base,
                "/api/maintenance/confirm-notifications",
                {"task_ids": [owed.id, "missing"]}, self.OWNER)
            self.assertEqual(code, 200)
            self.assertEqual(out["confirmed"], [owed.id])
            self.assertEqual(out["skipped"], {"missing": "not_found"})
            self.assertEqual(len(sent), attempts)  # nothing resent
            code, out = self._req(base, "/api/maintenance/archive",
                {"task_ids": [owed.id]}, self.OWNER)
            self.assertEqual(out["archived"], [owed.id])
        finally:
            srv.shutdown(); srv.server_close()
    def test_settled_no_channel_distinct_and_resendable(self):
        import os, tempfile
        from coordinator import Notifier, SQLiteStore
        q = TaskQueue()
        done = q.add("Done", "p"); done.status = TaskStatus.DONE
        done.claimed_by = "w"
        srv, base = self._srv(q, owner_token=self.OWNER)
        try:
            code, out = self._req(base,
                "/api/maintenance/retry-notifications", {},
                self.OWNER)
            self.assertEqual(out["settled"], [done.id])
            self.assertEqual(out["delivered"], [])
            self.assertEqual(out["pending_count"], 0)
            self.assertTrue(done.notification_settled_no_channel)
            report = q.rollback_create_key_report()
            self.assertEqual(report["pending_notification_task_ids"],
                             [done.id])
            self.assertEqual(
                report["settled_no_channel_notification_task_ids"],
                [done.id])
            # archivable while settled, marker persists
            code, out = self._req(base, "/api/maintenance/archive",
                {"task_ids": [done.id]}, self.OWNER)
            self.assertEqual(out["archived"], [done.id])
        finally:
            srv.shutdown(); srv.server_close()
        path = tempfile.mktemp(suffix=".db")
        store = SQLiteStore(path); store.save(q); store.close()
        q2 = SQLiteStore(path).load()
        self.assertTrue(
            q2.get_archived(done.id).notification_settled_no_channel)
        os.unlink(path)
        # channel configured later: explicit resend delivers
        sent = []
        srv, base = self._srv(q, owner_token=self.OWNER,
            notifier=Notifier(
                webhook_url="https://example.com/hook",
                sender=lambda url, payload, headers=None:
                    sent.append(payload)))
        try:
            code, out = self._req(base,
                "/api/maintenance/retry-notifications",
                {"task_ids": [done.id]}, self.OWNER)
            self.assertEqual(out["delivered"], [done.id])
            self.assertEqual(len(sent), 1)
            self.assertFalse(
                q.get_archived(done.id)
                .notification_settled_no_channel)
            self.assertEqual(
                q.rollback_create_key_report()
                ["pending_notification_task_ids"], [])
        finally:
            srv.shutdown(); srv.server_close()

class TestCodeRabbitPR5Round3(unittest.TestCase):
    OWNER = "owner-token-0123456789abcdef01234"
    def _srv(self, q, **kw):
        import threading
        from http.server import ThreadingHTTPServer
        from coordinator.web import make_handler
        srv = ThreadingHTTPServer(("127.0.0.1", 0),
                                  make_handler(q, **kw))
        threading.Thread(target=srv.serve_forever,
                         daemon=True).start()
        return srv, f"http://127.0.0.1:{srv.server_address[1]}"
    def _req(self, base, path, obj=None, token=""):
        import json, urllib.request, urllib.error
        data = json.dumps(obj).encode() if obj is not None else None
        req = urllib.request.Request(base + path, data=data,
            headers={"Content-Type": "application/json",
                     **({"Authorization": f"Bearer {token}"}
                        if token else {})},
            method="POST" if data is not None else "GET")
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                body = r.read()
                return r.status, json.loads(body) if body else None
        except urllib.error.HTTPError as e:
            body = e.read()
            return e.code, json.loads(body) if body else None
    def test_delivered_channel_never_marked_settled_no_channel(self):
        q = TaskQueue()
        partial = q.add("Partial", "p")
        partial.status = TaskStatus.DONE; partial.claimed_by = "w"
        # Bark delivered earlier, webhook failed; then every
        # channel deconfigured and a retry settles it: the
        # delivered record stands, it was never "never sent"
        partial.notification_delivered_channels = ["bark"]
        q.complete_notification(partial.id,
                                outcome="settled_no_channel")
        self.assertTrue(partial.notified)
        self.assertFalse(partial.notification_settled_no_channel)
        self.assertEqual(
            partial.notification_delivered_channels, ["bark"])
        report = q.rollback_create_key_report()
        self.assertNotIn(
            partial.id,
            report["settled_no_channel_notification_task_ids"])
        self.assertNotIn(partial.id,
                         report["pending_notification_task_ids"])
        # nothing ever delivered: the mark still applies
        never = q.add("Never", "p")
        never.status = TaskStatus.DONE; never.claimed_by = "w"
        q.complete_notification(never.id,
                                outcome="settled_no_channel")
        self.assertTrue(never.notification_settled_no_channel)
    def test_summary_dict_settled_no_channel_field(self):
        from coordinator.summary import summary_dict
        q = TaskQueue()
        settled = q.add("Settled", "p")
        settled.status = TaskStatus.DONE
        settled.notification_settled_no_channel = True
        plain = q.add("Plain", "p")
        del plain.notification_settled_no_channel  # legacy row
        tasks = {t["id"]: t
                 for t in summary_dict(q)["tasks"]}
        self.assertIs(
            tasks[settled.id]["notification_settled_no_channel"],
            True)
        self.assertIs(
            tasks[plain.id]["notification_settled_no_channel"],
            False)
    def test_confirm_pending_count_counts_settled_with_channel(self):
        from coordinator import Notifier
        q = TaskQueue()
        settled = q.add("Settled", "p")
        settled.status = TaskStatus.DONE; settled.claimed_by = "w"
        settled.notified = True
        settled.notification_settled_no_channel = True
        delivered = q.add("Delivered", "p")
        delivered.status = TaskStatus.DONE
        delivered.claimed_by = "w"
        delivered.notification_recovery_pending = True
        sent = []
        srv, base = self._srv(q, owner_token=self.OWNER,
            notifier=Notifier(
                webhook_url="https://example.com/hook",
                sender=lambda url, payload, headers=None:
                    sent.append(payload)))
        try:
            code, out = self._req(base,
                "/api/maintenance/confirm-notifications",
                {"task_ids": [delivered.id]}, self.OWNER)
            self.assertEqual(out["confirmed"], [delivered.id])
            # channel configured: the active settled task is
            # genuinely pending (retry route / Worker parity)
            self.assertEqual(out["pending_count"], 1)
            self.assertEqual(sent, [])  # confirm never resends
            # archived settled tasks never count
            code, out = self._req(base,
                "/api/maintenance/archive",
                {"task_ids": [settled.id]}, self.OWNER)
            self.assertEqual(out["archived"], [settled.id])
            code, out = self._req(base,
                "/api/maintenance/confirm-notifications",
                {"task_ids": [delivered.id]}, self.OWNER)
            self.assertEqual(out["pending_count"], 0)
        finally:
            srv.shutdown(); srv.server_close()
    def test_keyless_replay_settled_no_channel_parity(self):
        from coordinator import Notifier
        q = TaskQueue()
        done = q.add("Done", "p"); done.status = TaskStatus.DONE
        done.claimed_by = "w"; done.result = "orig"
        done.notified = True
        done.notification_settled_no_channel = True
        replay = {"type": "result", "task_id": done.id,
                  "worker": "w", "ok": True, "result": "evil"}
        # no channel: ordinary claim_id semantics (409), no send
        srv, base = self._srv(q, owner_token=self.OWNER)
        try:
            code, _ = self._req(base, "/api/message", replay,
                                self.OWNER)
            self.assertEqual(code, 409)
            self.assertTrue(done.notification_settled_no_channel)
        finally:
            srv.shutdown(); srv.server_close()
        # channel configured: keyless executor replay recovers
        # delivery only -- payload never re-applied (Worker
        # parity)
        sent = []
        srv, base = self._srv(q, owner_token=self.OWNER,
            notifier=Notifier(
                webhook_url="https://example.com/hook",
                sender=lambda url, payload, headers=None:
                    sent.append(payload)))
        try:
            code, out = self._req(base, "/api/message", replay,
                                  self.OWNER)
            self.assertEqual(code, 200)
            self.assertTrue(out["deduplicated"])
            self.assertEqual(len(sent), 1)
            self.assertEqual(done.result, "orig")
            self.assertFalse(done.notification_settled_no_channel)
            # delivered now: a second keyless replay is a plain
            # claim_id refusal, never a second send
            code, _ = self._req(base, "/api/message", replay,
                                self.OWNER)
            self.assertEqual(code, 409)
            self.assertEqual(len(sent), 1)
        finally:
            srv.shutdown(); srv.server_close()

class TestAssignedWorker(unittest.TestCase):
    def test_only_assignee_claims_next(self):
        q = TaskQueue()
        t = q.add("directed", "p", assigned_worker="muse-4")
        self.assertIsNone(q.claim_next("muse-2"))
        self.assertEqual(t.status, TaskStatus.PENDING)
        claimed = q.claim_next("muse-4")
        self.assertEqual(claimed.id, t.id)
        self.assertEqual(claimed.claimed_by, "muse-4")

    def test_direct_claim_rejected_for_non_assignee(self):
        q = TaskQueue()
        t = q.add("directed", "p", assigned_worker="muse-4")
        _t, holds, reason = q.claim_task(t.id, "muse-2")
        self.assertFalse(holds)
        self.assertEqual(reason, "assigned_worker")
        self.assertEqual(t.status, TaskStatus.PENDING)
        _t, holds, reason = q.claim_task(t.id, "muse-4")
        self.assertTrue(holds)
        self.assertIsNone(reason)

    def test_unassigned_and_invalid(self):
        q = TaskQueue()
        t = q.add("open", "p")
        self.assertEqual(q.claim_next("muse-2").id, t.id)
        for bad in (123, "bad name!", "x" * 65, "-lead"):
            with self.assertRaises(ValueError):
                q.add("bad", "p", assigned_worker=bad,
                      idempotency_key="k-bad")
        # refused creates consumed no idempotency key
        ok = q.add("ok", "p", assigned_worker="muse-4",
                   idempotency_key="k-bad")
        self.assertEqual(ok.assigned_worker, "muse-4")

    def test_persistence_roundtrip(self):
        import os, tempfile
        from coordinator import SQLiteStore
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "hub.db")
            q = TaskQueue()
            q.add("directed", "p", assigned_worker="muse-4")
            SQLiteStore(path).save(q)
            q2 = SQLiteStore(path).load()
            tasks = q2.all()
            self.assertEqual(len(tasks), 1)
            self.assertEqual(tasks[0].assigned_worker, "muse-4")
            self.assertIsNone(q2.claim_next("muse-2"))

class AttachmentsStaleTest(unittest.TestCase):
    def test_target_worker_alias_and_attachments(self):
        q = TaskQueue()
        t = q.add("mat", "p", target_worker="muse-4",
                  attachments=[{"url": "https://example.com/a.jpg",
                                "description": "原图", "expires_at": 1797392383}])
        self.assertEqual(t.assigned_worker, "muse-4")
        self.assertEqual(t.attachments[0]["description"], "原图")
        self.assertIsNone(q.claim_next("muse-2"))
        self.assertEqual(q.claim_next("muse-4").id, t.id)
    def test_attachment_validation(self):
        q = TaskQueue()
        for bad in ([{"url": "http://x/a"}], [{"url": "notaurl"}], "x", [{}]):
            with self.assertRaises(ValueError):
                q.add("bad", "p", attachments=bad)
    def test_stale_marker(self):
        import time
        from coordinator.web import _task_dict
        q = TaskQueue(); t = q.add("old", "p")
        t.created_at = time.time() - 1000
        d = _task_dict(t)
        self.assertTrue(d["stale"]); self.assertGreaterEqual(d["pending_age_seconds"], 1000)

class InputSupplementTest(unittest.TestCase):
    def test_supplement_nudge(self):
        from coordinator.protocol import apply_message
        q = TaskQueue(); t = q.add("blocked", "p")
        c = q.claim_next("muse-4")
        apply_message(q, {"type": "input_required", "task_id": t.id,
                          "worker": "muse-4", "claim_id": c.claim_id,
                          "input_request": {"question": "?"}})
        apply_message(q, {"type": "supplement", "task_id": t.id,
                          "worker": "muse-4", "note": "催一下"})
        self.assertEqual(t.status.value, "input_required")
        self.assertEqual(t.input_request["supplements"][0]["note"], "催一下")

class V076Test(unittest.TestCase):
    def _srv2(self, q, notifier=None):
        import threading
        from http.server import ThreadingHTTPServer
        from coordinator.web import make_handler
        srv = ThreadingHTTPServer(("127.0.0.1", 0),
            make_handler(q, allow_no_auth=True, notifier=notifier))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        return srv, f"http://127.0.0.1:{srv.server_address[1]}"
    def _req(self, base, path, obj=None):
        import json, urllib.request
        req = urllib.request.Request(base + path,
            data=json.dumps(obj).encode() if obj is not None else None,
            headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                body = r.read()
                return r.status, json.loads(body) if body else None
        except Exception as e:
            body = e.read(); return e.code, json.loads(body) if body else None
    def test_default_concurrency_ten(self):
        q = TaskQueue()
        self.assertEqual(q.register_worker("w")["max_concurrency"], 10)
        from coordinator.identity import parse_worker_tokens
        spec = parse_worker_tokens({"muse-2": "x" * 40})
        self.assertEqual(spec["muse-2"]["max_concurrency"], 10)
        for i in range(6): q.add(f"T{i}", "p")
        got = [q.claim_next("w") for _ in range(6)]
        self.assertEqual(sum(1 for g in got if g), 6)  # all 6 claimable under cap 10
    def test_terminal_leaves_list_history_kept(self):
        q = TaskQueue(); a = q.add("A", "p"); b = q.add("B", "p")
        c = q.claim_next("w")
        from coordinator.protocol import apply_message
        apply_message(q, {"type": "result", "task_id": a.id, "worker": "w",
                          "ok": True, "result": "done", "claim_id": c.claim_id})
        srv, base = self._srv2(q)
        try:
            _, lst = self._req(base, "/api/tasks")
            self.assertEqual([t["id"] for t in lst["tasks"]
                              if not t["title"].startswith("版本更新")], [b.id])
            _, lst2 = self._req(base, "/api/tasks?archived=1")
            self.assertEqual([t["id"] for t in lst2["tasks"]], [a.id])
            code, one = self._req(base, f"/api/tasks/{a.id}")
            self.assertEqual((code, one["task"]["status"]), (200, "done"))
            _, evs = self._req(base, f"/api/events?task_id={a.id}")
            self.assertTrue(any(e["type"] == "task_done" for e in evs["events"]))
        finally: srv.shutdown(); srv.server_close()
    def test_webhook_events_and_long_poll(self):
        import threading, time
        sent = []
        class N:
            configured_channels = ["webhook"]
            def notify(self, title, body, event="task", task_id=""):
                sent.append((event, task_id)); return ["webhook"]
        q = TaskQueue(); srv, base = self._srv2(q, notifier=N())
        try:
            _, env = self._req(base, "/api/tasks",
                {"title": "D", "prompt": "p", "target_worker": "muse-4"})
            tid = env["task"]["id"]
            self.assertIn(("task_assigned", tid), sent)
            _, claim = self._req(base, "/api/claim", {"worker": "muse-4"})
            self._req(base, "/api/message",
                {"type": "input_required", "task_id": tid, "worker": "muse-4",
                 "claim_id": claim["task"]["claim_id"],
                 "input_request": {"question": "?"}})
            self.assertNotIn(("input_required", tid), sent)  # v0.7.23 hub-record only
            self._req(base, "/api/message",
                {"type": "supplement", "task_id": tid, "worker": "muse-4",
                 "note": "催"})
            self.assertNotIn(("input_supplement", tid), sent)
            # long poll returns as soon as a task appears
            out = {}
            def poll():
                out["r"] = self._req(base, "/api/claim",
                                     {"worker": "muse-2", "wait": 10})
            th = threading.Thread(target=poll); t0 = time.time(); th.start()
            time.sleep(0.7)
            self._req(base, "/api/tasks", {"title": "L", "prompt": "p"})
            th.join(5)
            self.assertEqual(out["r"][0], 200)
            self.assertLess(time.time() - t0, 5)
        finally: srv.shutdown(); srv.server_close()

class V076DeadlineBarkMailTest(unittest.TestCase):
    def test_deadline_overdue_and_auto_fail(self):
        import time
        q = TaskQueue()
        a = q.add("A", "p", deadline_seconds=-1)
        b = q.add("B", "p", deadline_seconds=-1, deadline_action="fail")
        srv_base = V076Test()._srv2(q); srv, base = srv_base
        try:
            _, lst = V076Test()._req(base, "/api/tasks?include_terminal=1")
            by = {t["id"]: t for t in lst["tasks"]}
            self.assertTrue(by[a.id]["overdue"]); self.assertTrue(by[a.id]["stale"])
            self.assertEqual(by[b.id]["status"], "failed")
        finally: srv.shutdown(); srv.server_close()
    def test_stale_email_once_and_urgent_bark(self):
        import os, time
        from unittest import mock
        from coordinator.notify import send_stale_email
        q = TaskQueue()
        t = q.add("urgent", "p", priority=950, assigned_worker="muse-9")
        t.created_at = time.time() - 120
        sent = []
        self.assertTrue(send_stale_email(t, sender=sent.append,
                                         to="rrp@muse.ai"))
        self.assertEqual(sent[0]["To"], "rrp@muse.ai")
        self.assertNotIn("OCID", sent[0].get_content())
        # urgent offline stale: bark via notifier + email once
        events = []
        class N:
            configured_channels = ["bark", "webhook"]
            def notify(self, title, body, event="task", task_id=""):
                events.append(event); return ["bark"]
        srv, base = V076Test()._srv2(q, notifier=N())
        try:
            with mock.patch.dict(os.environ, {"SMTP_HOST": ""}):
                V076Test()._req(base, "/api/tasks?stale=1")
                V076Test()._req(base, "/api/tasks?stale=1")
            self.assertEqual(events.count("task_stale_urgent"), 1)
            _, lst = V076Test()._req(base, "/api/tasks?stale=1")
            self.assertEqual([x["id"] for x in lst["tasks"]], [t.id])
            self.assertTrue(lst["tasks"][0]["urgent_offline"])
        finally: srv.shutdown(); srv.server_close()

class V076StaleRuleTest(unittest.TestCase):
    def test_stale_default_600_and_email_report_requirement(self):
        import time
        from coordinator.web import _stale_after, _task_dict
        from coordinator.notify import send_stale_email
        self.assertEqual(_stale_after(), 600)
        q = TaskQueue(); t = q.add("old", "p", assigned_worker="muse-4")
        t.created_at = time.time() - 601
        self.assertTrue(_task_dict(t)["stale"])
        sent = []
        send_stale_email(t, sender=sent.append, to="rrp@muse.ai",
                         hub_url="https://hub.example")
        body = sent[0].get_content()
        self.assertIn("report", body); self.assertIn("blocked", body)
        self.assertIn("hub.example", body)

class V077StaleRetryTest(unittest.TestCase):
    def test_unconfigured_channel_does_not_burn_stale_notice(self):
        import os, time
        from unittest import mock
        q = TaskQueue(); t = q.add("old", "p", priority=950, assigned_worker="muse-9")
        t.created_at = time.time() - 120
        srv, base = V076Test()._srv2(q, notifier=None)
        try:
            with mock.patch.dict(os.environ, {"SMTP_HOST": ""}):
                V076Test()._req(base, "/api/tasks?stale=1")
            self.assertFalse(t.stale_notified)  # retryable, not burned
            # channel appears later: throttle elapsed -> delivered -> marked
            t.stale_notify_last_attempt = 0
            events = []
            class N:
                configured_channels = ["bark"]
                def notify(self, title, body, event="task", task_id=""):
                    events.append(event); return ["bark"]
            srv2, base2 = V076Test()._srv2(q, notifier=N())
            try:
                with mock.patch.dict(os.environ, {"SMTP_HOST": ""}):
                    V076Test()._req(base2, "/api/tasks?stale=1")
                self.assertTrue(t.stale_notified)
                self.assertEqual(events.count("task_stale_urgent"), 1)
            finally: srv2.shutdown()
        finally: srv.shutdown(); srv.server_close()

class V0710LowFixTest(unittest.TestCase):
    def test_attachment_private_host_rejected(self):
        from coordinator.queue import normalize_attachments
        for good in ("https://example.com/a", "https://8.8.8.8/a",
                     "https://[2606:4700:4700::1111]/a"):
            self.assertEqual(normalize_attachments([{"url": good}])[0]["url"], good)
        for bad in ("https://127.0.0.1/a", "https://10.0.0.1/a",
                    "https://172.16.0.1/a", "https://192.168.1.1/a",
                    "https://169.254.169.254/latest", "https://100.64.0.1/a",
                    "https://[::1]/a", "https://[fe80::1]/a",
                    "https://[fd00::1]/a", "https://[::ffff:127.0.0.1]/a",
                    "https://localhost/a", "https://x.localhost/a",
                    "https://foo.local/a", "https://svc.internal/a",
                    "https://2130706433/a", "https://0x7f000001/a",
                    "https://0177.0.0.1/a", "https://intranet/a"):
            with self.subTest(url=bad):
                with self.assertRaises(ValueError):
                    normalize_attachments([{"url": bad}])
    def test_email_domain_needs_dot(self):
        from coordinator.queue import normalize_email
        self.assertEqual(normalize_email("a@example.com"), "a@example.com")
        self.assertEqual(normalize_email("a@[127.0.0.1]"), "a@[127.0.0.1]")
        for bad in ("a@localhost", "a@intranet"):
            with self.assertRaises(ValueError):
                normalize_email(bad)
    def test_supplement_secret_rejected(self):
        from coordinator.protocol import apply_message, ResultRejected
        q = TaskQueue(); t = q.add("blocked", "p")
        c = q.claim_next("muse-4")
        apply_message(q, {"type": "input_required", "task_id": t.id,
                          "worker": "muse-4", "claim_id": c.claim_id,
                          "input_request": {"question": "?"}})
        with self.assertRaises(ResultRejected):
            apply_message(q, {"type": "supplement", "task_id": t.id,
                              "worker": "muse-4",
                              "note": "password=supersecret123"})
        self.assertFalse(t.input_request.get("supplements"))

class V0712DescriptionAliasTest(unittest.TestCase):
    def test_description_folds_into_prompt(self):
        q = TaskQueue()
        t = q.add("desc-only", "", description="do the thing")
        self.assertEqual(t.prompt, "do the thing")
        self.assertEqual(q.claim_next("muse-3").prompt, "do the thing")
    def test_both_keeps_prompt_description_to_context(self):
        q = TaskQueue()
        t = q.add("both", "main", description="extra", context="bg")
        self.assertEqual(t.prompt, "main")
        self.assertEqual(t.context, "extra\n\nbg")
    def test_empty_prompt_refused(self):
        q = TaskQueue()
        for kwargs in ({}, {"description": "  "}):
            with self.assertRaisesRegex(ValueError, "prompt is required"):
                q.add("empty", "", **kwargs)
        with self.assertRaises(ValueError):
            q.add("typed", "", description=42)

class TestDesignatedWorkerRouting(unittest.TestCase):
    def test_designated_alias_and_worker_cap_fold(self):
        q = TaskQueue()
        t = q.add("desig", "p", designated_worker="muse-4")
        self.assertEqual(t.assigned_worker, "muse-4")
        self.assertIsNone(q.claim_next("muse-2"))
        q2 = TaskQueue()
        t2 = q2.add("legacy", "p",
                    required_capabilities=["worker:muse-4"])
        self.assertEqual(t2.assigned_worker, "muse-4")
        # declaring the label does not let a non-designee claim
        self.assertIsNone(q2.claim_next(
            "muse-2", capabilities=["worker:muse-4"]))
        _t, holds, reason = q2.claim_task(
            t2.id, "muse-2", capabilities=["worker:muse-4"])
        self.assertFalse(holds)
        self.assertEqual(reason, "assigned_worker")
        self.assertEqual(q2.claim_next("muse-4").id, t2.id)

    def test_routing_conflicts_refused(self):
        q = TaskQueue()
        with self.assertRaises(ValueError):
            q.add("x", "p", assigned_worker="muse-2",
                  required_capabilities=["worker:muse-4"])
        with self.assertRaises(ValueError):
            q.add("x", "p", required_capabilities=[
                "worker:muse-2", "worker:muse-4"])
        with self.assertRaises(ValueError):
            q.add("x", "p", designated_worker="bad name!")
        with self.assertRaises(ValueError):
            q.add("x", "p", assigned_worker="muse-2",
                  designated_worker="muse-4")

class TestAssigneeAlias(unittest.TestCase):
    def test_assignee_routes(self):
        q = TaskQueue()
        t = q.add("a", "p", assignee="muse-4")
        self.assertEqual(t.assigned_worker, "muse-4")
        self.assertIsNone(q.claim_next("muse-2"))
        with self.assertRaises(ValueError):
            q.add("x", "p", assigned_worker="muse-2", assignee="muse-4")

class TestEmptyPromptAndCooldown(unittest.TestCase):
    def test_empty_prompt_not_ready_or_claimable(self):
        q = TaskQueue()
        t = q.add("legacy", "p")
        t.prompt = ""  # legacy row
        self.assertIsNone(q.claim_next("muse-2"))
        _t, holds, reason = q.claim_task(t.id, "muse-2")
        self.assertFalse(holds)
        self.assertEqual(reason, "empty_prompt")

    def test_approve_empty_prompt_needs_prompt(self):
        from coordinator.protocol import apply_message
        q = TaskQueue()
        t = q.add("legacy", "p")
        c = q.claim_next("muse-4")
        t.prompt = ""
        apply_message(q, {"type": "input_required", "task_id": t.id,
                          "worker": "muse-4", "claim_id": c.claim_id,
                          "input_request": "empty"})
        with self.assertRaises(ValueError):
            q.approve_task(t.id, {})
        q.approve_task(t.id, {"prompt": "real work"})
        self.assertEqual(t.prompt, "real work")
        self.assertIsNotNone(t.approved_at)

class SupplementAuthzTest(unittest.TestCase):
    def test_other_worker_supplement_rejected(self):
        from coordinator.protocol import apply_message, InvalidTransition
        q = TaskQueue(); t = q.add("blocked", "p")
        c = q.claim_next("muse-4")
        apply_message(q, {"type": "input_required", "task_id": t.id,
                          "worker": "muse-4", "claim_id": c.claim_id,
                          "input_request": {"question": "?", "by": "muse-2"}})
        self.assertEqual(t.input_required_by, "muse-4")
        with self.assertRaises(InvalidTransition):
            apply_message(q, {"type": "supplement", "task_id": t.id,
                              "worker": "muse-2", "note": "inject"})
        self.assertFalse(t.input_request.get("supplements"))
        apply_message(q, {"type": "supplement", "task_id": t.id,
                          "worker": "muse-4", "note": "催一下"})
        self.assertEqual(t.input_request["supplements"][0]["note"], "催一下")


class V0723NoBarkInputTest(unittest.TestCase):
    def test_misclaim_auto_reassign(self):
        from coordinator.queue import TaskQueue
        from coordinator.protocol import apply_message
        q = TaskQueue(); t = q.add("muse-5 only", "only muse-5")
        c = q.claim_next("muse-3")
        apply_message(q, {"type": "input_required", "task_id": t.id,
                          "worker": "muse-3", "claim_id": c.claim_id,
                          "input_request": {"question":
                              "误领释放：仅 muse-5，请改派 muse-5"}})
        got = q.get(t.id)
        self.assertEqual(got.status.value, "pending")
        self.assertEqual(got.assigned_worker, "muse-5")
        self.assertIsNone(q.claim_next("muse-3"))
        self.assertIsNotNone(q.claim_next("muse-5"))


class V0725MemberSeqNamesTest(unittest.TestCase):
    def test_seq_custom_rename_unique_legacy(self):
        from coordinator.queue import TaskQueue
        q = TaskQueue()
        a = q.register_worker("alice")
        self.assertEqual((a["seq"], a["display_name"]), (1, "muse01"))
        b = q.register_worker("bob", display_name="阿强")
        self.assertEqual((b["seq"], b["display_name"]), (2, "阿强"))
        legacy = q.register_worker("muse-2")
        self.assertEqual(legacy["display_name"], "老二")
        a = q.register_worker("alice", display_name="小红")
        self.assertEqual((a["seq"], a["display_name"]), (1, "小红"))
        with self.assertRaises(ValueError):
            q.register_worker("carol", display_name="阿强")
        with self.assertRaises(ValueError):
            q.register_worker("carol", display_name="muse01")
        b = q.register_worker("bob", display_name="")
        self.assertEqual(b["display_name"], "muse02")

class TestBoardParity(unittest.TestCase):
    def test_python_board_matches_worker_sections(self):
        from coordinator.board import render_board
        html = render_board(
            version="0.7.49",
            tasks=[{"id": "a" * 32, "title": "唤醒老二", "status": "pending",
                    "claimed_by": "", "assigned_worker": "muse-2",
                    "result": "", "error": "", "artifacts": [],
                    "updated_at": 1}],
            counts={"pending": 1, "running": 0, "done": 0},
            workers=[{"name": "muse-2", "display_name": "",
                      "max_concurrency": 5, "online": True}],
            worker_names=["muse-2"], events=[],
            messages=[{"from": "owner", "to": "all", "text": "都过来",
                       "ts": 1700000000, "files": []}],
            threads=[], summary_md="# s")
        for needle in ("data-page=results", "data-page=chat",
                       "data-page=dispatch", "data-page=concurrency",
                       "data-page=tally", "class=stats", "待领取",
                       "wx-bubble", "chip on", "Deploy to Cloudflare",
                       "并发设置", "压测统计", "派活指挥"):
            self.assertIn(needle, html)
        self.assertNotIn("{'pending'", html)
        self.assertNotIn("worker:muse-2", html)

    def test_board_css_identical_to_worker(self):
        import pathlib, re
        from coordinator.board_css import BOARD_CSS
        src = pathlib.Path(
            "cloudflare-worker/src/worker.js").read_text()
        lines = src.splitlines()
        start = next(i for i, l in enumerate(lines)
                     if l.startswith("const BOARD_CSS ="))
        end = next(i for i in range(start, len(lines))
                   if lines[i].rstrip().endswith("`;"))
        css = "".join(re.findall(r"`([^`]*)`",
                                 "\n".join(lines[start:end + 1])))
        self.assertEqual(css, BOARD_CSS)
