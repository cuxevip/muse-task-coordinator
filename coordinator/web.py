"""Web dashboard + collaboration API (stdlib only).

GET  /              dashboard (queue board, auto-refresh)
GET  /api/tasks     list tasks + counts
POST /api/tasks     {"title":..,"prompt":..,"context":..,"depends_on":[..]}
POST /api/claim     {"worker":"name"} -> next ready task envelope (or 204)
POST /api/message   protocol message (heartbeat/result) from a collaborator
"""
import html, json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from .protocol import task_envelope, apply_message
from .summary import summarize

def make_handler(queue, store=None, token=""):
    def persist():
        if store: store.save(queue)
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def _send(self, code, body, ctype="application/json"):
            data = body.encode() if isinstance(body, str) else body
            self.send_response(code); self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data))); self.end_headers()
            self.wfile.write(data)
        def _json(self):
            n = int(self.headers.get("Content-Length", 0))
            return json.loads(self.rfile.read(n) or b"{}")
        def _authorized(self):
            return not token or self.headers.get("Authorization") == f"Bearer {token}"
        def do_GET(self):
            if not self._authorized(): return self._send(401, '{"error":"unauthorized"}')
            if self.path == "/api/tasks":
                self._send(200, json.dumps({"counts": queue.counts(), "tasks": [
                    {"id": t.id, "title": t.title, "status": t.status.value,
                     "claimed_by": t.claimed_by, "result": t.result, "error": t.error}
                    for t in queue.all()]}, ensure_ascii=False))
            elif self.path == "/":
                rows = "".join(f"<tr><td>{html.escape(t.title)}</td><td>{t.status.value}</td>"
                               f"<td>{html.escape(t.claimed_by)}</td><td>{html.escape((t.result or t.error)[:120])}</td></tr>"
                               for t in queue.all())
                self._send(200, f"""<!doctype html><meta charset=utf-8><meta http-equiv=refresh content=5>
<title>Muse Task Coordinator</title><h1>任务看板 {queue.counts()}</h1>
<table border=1 cellspacing=0 cellpadding=6><tr><th>任务<th>状态<th>执行者<th>结果{rows}</table>
<pre>{html.escape(summarize(queue))}</pre>""", "text/html; charset=utf-8")
            else: self._send(404, "{}")
        def do_POST(self):
            if not self._authorized(): return self._send(401, '{"error":"unauthorized"}')
            try: body = self._json()
            except Exception: return self._send(400, '{"error":"bad json"}')
            if self.path == "/api/tasks":
                t = queue.add(body.get("title", "task"), body.get("prompt", ""),
                              depends_on=body.get("depends_on"), context=body.get("context", ""))
                persist(); self._send(201, json.dumps(task_envelope(t), ensure_ascii=False))
            elif self.path == "/api/claim":
                ready = queue.ready()
                if not ready: return self._send(204, b"")
                msg = {"type": "claim", "task_id": ready[0].id, "worker": body.get("worker", "anon")}
                apply_message(queue, msg); persist()
                self._send(200, json.dumps(task_envelope(ready[0]), ensure_ascii=False))
            elif self.path == "/api/message":
                t = apply_message(queue, body); persist()
                self._send(200 if t else 404, json.dumps({"ok": bool(t)}))
            else: self._send(404, "{}")
    return H

def serve(queue, host="127.0.0.1", port=9529, store=None, token=""):
    ThreadingHTTPServer((host, port), make_handler(queue, store, token)).serve_forever()
