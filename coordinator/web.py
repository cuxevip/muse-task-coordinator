"""Web dashboard + collaboration API (stdlib only).

GET  /health        liveness, no auth, no task data: {ok,version}
GET  /              dashboard (queue board, auto-refresh)
GET  /api/tasks     list tasks + counts (owner-only when owner token set)
POST /api/tasks     {"title":..,"prompt":..,"context":..,"depends_on":[..],
                     "idempotency_key":..}  same key -> 200 + deduplicated
GET  /api/summary   counts + workers + tasks + Markdown summary
GET  /api/events    event trace; ?task_id=&type=&since=<seq>&limit=
GET  /api/state     one-shot board state {counts,tasks:{id:..},workers:{..},events}
GET  /api/export.md Markdown summary download (board export button)
POST /api/claim     {"worker":"name","capabilities":[..]} -> next ready task
                    whose required_capabilities the worker holds (or 204;
                    also 204 when the worker is at max_concurrency)
POST /api/message   protocol message (heartbeat/result/input_required,
                    artifacts, idempotency_key); guarded result -> 422,
                    result/input not from the claiming worker -> 409
POST /api/tasks/{id}/approve  input_required -> pending, owner response
                    ({"response":..} or the body itself) appended to context
POST /api/tasks/{id}/cancel   non-terminal -> canceled, dependents fail
POST /api/tasks/{id}/ledger   merge task_ledger / progress_ledger
GET  /api/templates role templates + SOPs
POST /api/maintenance/stalls  mark running tasks past the stall timeout

Auth: COORDINATOR_TOKEN is the shared collaborator token (claim/report
only). When an owner token is configured (COORDINATOR_OWNER_TOKEN),
task creation, maintenance, approve/cancel/ledger, the board and every
read route (tasks/summary/state/events/export/workers) require it, so a
collaborator token alone cannot inject tasks for other workers to run,
read other tasks' context/results, or cancel/rewrite them; without an
owner token the shared token can call every route (trusted-collaborator
deployment). Owner and collaborator tokens must differ. Result /
input_required / heartbeat messages must echo the claim_id from the
claim envelope (idempotent result replays excepted); claim_id and
idempotency keys are never exposed in list/read outputs. Request bodies
over 1 MiB get 413, matching the Worker hub.
"""
import hmac, html, json, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs
from . import __version__
from .protocol import (task_envelope, apply_message_outcome,
                       ResultRejected, InvalidTransition)

BODY_MAX_BYTES = 1024 * 1024  # request body cap, same as the Worker hub
from .queue import STALL_TIMEOUT_SEC
from .summary import summarize, summary_dict

TEMPLATES = {
    "roles": ["research", "implementation", "review", "synthesis", "general"],
    "role_descriptions": {
        "research": "Gather evidence, separate facts from hypotheses, cite sources, and list unknowns.",
        "implementation": "Implement only the assigned scope, add tests, and report changed files and commands run.",
        "review": "Independently inspect the output, verify claims, identify reproducible defects, and avoid reviewing your own work.",
        "synthesis": "Compress accepted results, reconcile disagreements, preserve evidence, and produce the final report.",
        "general": "Handle the task end to end and report the result with evidence.",
    },
    "sops": [
        {"id": "research-implement-review", "name": "Research → Implement → Review",
         "steps": ["research", "implementation", "review", "synthesis"]},
        {"id": "independent-proposals", "name": "Independent proposals → Review → Synthesis",
         "steps": ["research", "research", "review", "synthesis"]},
        {"id": "design-review", "name": "Independent proposals → Review → Synthesis",
         "steps": ["research", "review", "synthesis"]},
    ],
}

def _task_dict(t):
    return {"id": t.id, "title": t.title, "status": t.status.value,
            "claimed_by": t.claimed_by, "result": t.result, "error": t.error,
            "priority": t.priority, "retries": t.retries,
            "required_capabilities": list(getattr(t, "required_capabilities", []) or []),
            "depends_on": list(t.depends_on),
            "artifacts": list(getattr(t, "artifacts", []) or []),
            "role": getattr(t, "role", "general"),
            "expected_output": getattr(t, "expected_output", ""),
            "acceptance": getattr(t, "acceptance", ""),
            "budget": dict(getattr(t, "budget", {}) or {}),
            "task_ledger": dict(getattr(t, "task_ledger", {}) or {}),
            "progress_ledger": dict(getattr(t, "progress_ledger", {}) or {}),
            "stall_count": getattr(t, "stall_count", 0),
            "input_request": getattr(t, "input_request", None),
            "created_at": t.created_at, "finished_at": t.finished_at,
            "notified": bool(getattr(t, "notified", False)),
            "updated_at": getattr(t, "updated_at", t.created_at)}

def make_handler(queue, store=None, token="", notifier=None, heartbeat_timeout=300, allow_no_auth=False,
                 owner_token=""):
    def persist():
        if store: store.save(queue)
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def _send(self, code, body, ctype="application/json", headers=None):
            data = body.encode() if isinstance(body, str) else body
            self.send_response(code); self.send_header("Content-Type", ctype)
            # Task context/results are sensitive: never cache, sniff,
            # frame, or leak the hub URL via Referer.
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            if ctype.startswith("text/html"):
                self.send_header("Content-Security-Policy",
                    "default-src 'none'; script-src 'unsafe-inline'; "
                    "style-src 'unsafe-inline'; base-uri 'none'; "
                    "frame-ancestors 'none'; form-action 'none'")
            for k, v in (headers or {}).items(): self.send_header(k, v)
            self.send_header("Content-Length", str(len(data))); self.end_headers()
            self.wfile.write(data)
        def _json(self):
            n = int(self.headers.get("Content-Length", 0))
            return json.loads(self.rfile.read(n) or b"{}")
        def _bearer_ok(self, expected):
            auth = self.headers.get("Authorization") or ""
            return bool(expected) and auth.startswith("Bearer ") and \
                hmac.compare_digest(auth[7:], expected)
        def _authorized(self):
            if not token and not owner_token: return allow_no_auth  # deny by default; local dev opts in explicitly
            return self._bearer_ok(token) or self._bearer_ok(owner_token)
        def _owner_authorized(self):
            # Owner routes: shared token suffices only when no separate
            # owner token is configured (trusted collaborators).
            return not owner_token or self._bearer_ok(owner_token)
        def do_GET(self):
            parsed = urlparse(self.path); path = parsed.path
            qs = {k: v[0] for k, v in parse_qs(parsed.query).items()}
            if path == "/health":  # unauthenticated liveness, no task data
                return self._send(200, json.dumps(
                    {"ok": True, "status": "ok", "version": __version__, "ts": time.time()}))
            if not self._authorized(): return self._send(401, '{"error":"unauthorized"}')
            if owner_token and path != "/api/templates" and \
                    not self._owner_authorized():
                return self._send(403, '{"error":"owner token required"}')
            queue.reap_stale(heartbeat_timeout)
            if path == "/api/workers":
                self._send(200, json.dumps({"workers": queue.workers()}, ensure_ascii=False))
            elif path == "/api/tasks":
                self._send(200, json.dumps({"counts": queue.counts(),
                    "tasks": [_task_dict(t) for t in queue.all()]}, ensure_ascii=False))
            elif path == "/api/templates":
                self._send(200, json.dumps(TEMPLATES, ensure_ascii=False))
            elif path == "/api/summary":
                self._send(200, json.dumps(summary_dict(queue, __version__), ensure_ascii=False))
            elif path == "/api/state":
                self._send(200, json.dumps({
                    "version": __version__, "counts": queue.counts(),
                    "tasks": {t.id: _task_dict(t) for t in queue.all()},
                    "workers": {w["name"]: w for w in queue.workers()},
                    "events": queue.events(limit=100)}, ensure_ascii=False))
            elif path == "/api/export.md":
                self._send(200, summarize(queue), "text/markdown; charset=utf-8",
                    headers={"Content-Disposition":
                             'attachment; filename="muse-summary-report.md"'})
            elif path == "/api/events":
                try:
                    evs = queue.events(task_id=qs.get("task_id"), type=qs.get("type"),
                                       since=int(qs.get("since", 0)),
                                       limit=int(qs.get("limit", 100)))
                except ValueError:
                    return self._send(400, '{"error":"bad query"}')
                self._send(200, json.dumps({"events": evs}, ensure_ascii=False))
            elif path == "/":
                def art(t):
                    return " ".join(
                        f'<a href="{html.escape(a["url"], quote=True)}">{html.escape(a["name"])}</a>'
                        if a.get("url", "").startswith(("http://", "https://"))
                        else html.escape(a["name"])
                        for a in getattr(t, "artifacts", []) or [])
                rows = "".join(f"<tr><td>{html.escape(t.title)}</td><td>{t.status.value}</td>"
                               f"<td>{html.escape(t.claimed_by)}</td>"
                               f"<td>{html.escape((t.result or t.error)[:120])} {art(t)}</td></tr>"
                               for t in queue.all())
                evs = "\n".join(f"#{e['seq']} {e['type']} task={e['task_id']} worker={e['worker']}"
                                for e in queue.events(limit=30))
                self._send(200, f"""<!doctype html><meta charset=utf-8><meta http-equiv=refresh content=5>
<title>Muse Task Coordinator</title><h1>任务看板 {queue.counts()}</h1>
<p>协作者: {html.escape(", ".join(w["name"]+("●" if w["online"] else "○")+"["+",".join(w.get("capabilities") or [])+"]" for w in queue.workers()) or "无")}
<button onclick="exportMarkdown()">导出汇总报告</button></p>
<script>
async function exportMarkdown() {{
  // Export from the already-rendered summary: the bearer token is
  // never stored in localStorage, where any XSS could steal it.
  let md = document.getElementById("summary").textContent;
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([md], {{type: "text/markdown;charset=utf-8"}}));
  a.download = "muse-summary-report.md"; a.click();
}}
</script><table border=1 cellspacing=0 cellpadding=6><tr><th>任务<th>状态<th>执行者<th>结果/产物{rows}</table>
<h2>事件 Trace</h2><pre>{html.escape(evs)}</pre>
<pre id="summary">{html.escape(summarize(queue))}</pre>""", "text/html; charset=utf-8")
            else: self._send(404, "{}")
        def do_POST(self):
            path = urlparse(self.path).path
            if not self._authorized(): return self._send(401, '{"error":"unauthorized"}')
            try:
                if not 0 <= int(self.headers.get("Content-Length", 0)) <= BODY_MAX_BYTES:
                    return self._send(413, '{"error":"bad or oversized request body"}')
            except (TypeError, ValueError):
                return self._send(400, '{"error":"bad content-length"}')
            try: body = self._json()
            except Exception: return self._send(400, '{"error":"bad json"}')
            if not isinstance(body, dict): body = {"value": body}
            if path != "/api/maintenance/stalls":
                queue.reap_stale(heartbeat_timeout)
            if path == "/api/workers":
                try:
                    w = queue.register_worker(
                        body.get("worker", "anon"), body.get("capabilities"),
                        body.get("meta", body.get("metadata")),
                        tools=body.get("tools"), model_tier=body.get("model_tier"),
                        cost_level=body.get("cost_level"),
                        max_concurrency=body.get("max_concurrency"))
                except (ValueError, TypeError) as e:
                    return self._send(400, json.dumps({"error": str(e)}))
                persist(); self._send(201, json.dumps(w, ensure_ascii=False))
            elif path == "/api/tasks":
                if not self._owner_authorized():
                    return self._send(403, '{"error":"owner token required"}')
                key = str(body.get("idempotency_key") or "")
                try:
                    # Dedup flag read in the same critical section as the
                    # insert, so concurrent same-key posts report exactly
                    # one creation.
                    with queue._lock:
                        dedup = bool(key and queue.get_by_idempotency_key(key))
                        t = queue.add(body.get("title", "task"), body.get("prompt", ""),
                                      depends_on=body.get("depends_on"), context=body.get("context", ""),
                                      priority=body.get("priority", 0),
                                      idempotency_key=key, artifacts=body.get("artifacts"),
                                      required_capabilities=body.get(
                                          "required_capabilities", body.get("caps")),
                                      role=body.get("role", "general"),
                                      expected_output=body.get("expected_output", ""),
                                      acceptance=body.get("acceptance", ""),
                                      budget=body.get("budget"),
                                      task_ledger=body.get("task_ledger"),
                                      progress_ledger=body.get("progress_ledger"))
                except (ValueError, TypeError) as e:
                    return self._send(400, json.dumps({"error": str(e)}))
                persist()
                env = task_envelope(t); env["deduplicated"] = dedup
                # The claim nonce belongs only to the claiming worker;
                # a deduplicated create must not leak a live claim_id.
                env["task"]["claim_id"] = ""
                self._send(200 if dedup else 201, json.dumps(env, ensure_ascii=False))
            elif path == "/api/claim":
                worker = body.get("worker", "anon")
                caps = body.get("capabilities", body.get("caps"))
                try:
                    queue.register_worker(  # None keeps registered card fields
                        worker, caps, tools=body.get("tools"),
                        model_tier=body.get("model_tier"),
                        cost_level=body.get("cost_level"),
                        max_concurrency=body.get("max_concurrency"))
                except (ValueError, TypeError) as e:
                    return self._send(400, json.dumps({"error": str(e)}))
                # Capacity check + selection + claim are one atomic
                # queue operation: concurrent claims by this worker can
                # never both pass a stale active_count. caps=None inside
                # claim_next falls back to the registered card.
                t = queue.claim_next(worker, caps)
                persist()
                if t is None: return self._send(204, b"")  # at capacity / none ready
                self._send(200, json.dumps(task_envelope(t, queue),
                                           ensure_ascii=False))
            elif path == "/api/message":
                if body.get("type") in ("result", "input_required", "heartbeat") \
                        and not body.get("claim_id") and not (
                            body.get("type") == "result"
                            and body.get("idempotency_key")
                            and queue.was_processed(str(body["idempotency_key"]))):
                    # Worker names are visible to every token holder;
                    # without the per-claim nonce anyone could forge a
                    # result for another worker's running task.
                    return self._send(409, '{"error":"claim_id required"}')
                try: outcome = apply_message_outcome(queue, body)
                except ResultRejected as e:  # acceptance/size/secret guard
                    persist()
                    return self._send(422, json.dumps({"error": str(e)}))
                except InvalidTransition as e:  # late / wrong-worker result
                    return self._send(409, json.dumps({"error": str(e)}))
                except ValueError as e:
                    return self._send(400, json.dumps({"error": str(e)}))
                t, dedup, snap = (outcome["task"], outcome["deduplicated"],
                                  outcome["snapshot"])
                persist()
                # Notify from the snapshot taken under the queue lock when
                # THIS message applied -- never the live task, whose state
                # a concurrent re-claim may already have moved on. A
                # deduplicated replay also notifies when the terminal
                # notification was never delivered (crash before notify);
                # claim_notification keeps concurrent copies to one send.
                if t and notifier and body.get("type") == "result" and snap \
                        and snap.status.value in ("done", "failed"):
                    notify_snap = queue.claim_notification(t.id)
                    if notify_snap is not None:
                        try:
                            notifier.task_finished(notify_snap)
                        except Exception:
                            queue.release_notification(t.id)
                            raise
                        queue.complete_notification(t.id)
                        persist()
                out = {"ok": bool(t), "deduplicated": dedup,
                       "status": snap.status.value if snap else None}
                if body.get("type") == "claim" and snap is not None and \
                        snap.status.value == "running" and \
                        snap.claimed_by == body.get("worker"):
                    out["claim_id"] = snap.claim_id  # only to the claimer
                self._send(200 if t else 404, json.dumps(out))
            elif path == "/api/maintenance/stalls":
                if not self._owner_authorized():
                    return self._send(403, '{"error":"owner token required"}')
                timeout = body.get("timeout_sec", body.get(
                    "stall_timeout_sec", STALL_TIMEOUT_SEC))
                try: detected = queue.detect_stalls(float(timeout))
                except (ValueError, TypeError):
                    return self._send(400, '{"error":"bad timeout"}')
                persist()
                self._send(200, json.dumps({"ok": True, "detected": detected}))
            elif path.startswith("/api/tasks/") and path.rsplit("/", 1)[-1] in \
                    ("approve", "cancel", "ledger"):
                parts = path.strip("/").split("/")
                if len(parts) != 4: return self._send(404, "{}")
                if not self._owner_authorized():
                    return self._send(403, '{"error":"owner token required"}')
                tid, action = parts[2], parts[3]
                try:
                    if action == "approve":
                        response = body.get("response", body)
                        t = queue.approve_task(tid, response)
                    elif action == "cancel":
                        t = queue.cancel_task(tid, body.get("reason", ""))
                    else:
                        t = queue.update_ledger(tid, body.get("task_ledger"),
                                                body.get("progress_ledger"))
                except ValueError as e:
                    # wrong state -> 409, malformed ledger -> 400
                    code = 400 if "object" in str(e) else 409
                    return self._send(code, json.dumps({"error": str(e)}))
                if t is None: return self._send(404, '{"error":"task not found"}')
                persist()
                out = {"ok": True, "status": t.status.value, "task": _task_dict(t)}
                if action == "ledger":
                    out["task_ledger"] = t.task_ledger
                    out["progress_ledger"] = t.progress_ledger
                self._send(200, json.dumps(out, ensure_ascii=False))
            else: self._send(404, "{}")
    return H

def serve(queue, host="127.0.0.1", port=9529, store=None, token="", notifier=None, allow_no_auth=False,
          owner_token=""):
    ThreadingHTTPServer((host, port), make_handler(
        queue, store, token, notifier=notifier, allow_no_auth=allow_no_auth,
        owner_token=owner_token)).serve_forever()
