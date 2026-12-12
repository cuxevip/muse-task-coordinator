// ===== 配置区（部署时改，勿提交真实凭据）=====
// COORDINATOR_TOKEN 用 wrangler secret 设置；MAX_RETRIES 可在 wrangler.toml [vars] 覆盖
const DEFAULT_MAX_RETRIES = 2;
const DEFAULT_HEARTBEAT_TIMEOUT_SEC = 300;
// ===== 配置区结束 =====

const json = (obj, status = 200) => new Response(JSON.stringify(obj), {
  status, headers: { "content-type": "application/json; charset=utf-8" },
});
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const now = () => Date.now() / 1000;
const uid = () => crypto.randomUUID().replaceAll("-", "").slice(0, 8);

function envelope(t) {
  return { protocol: 1, type: "task", task: {
    id: t.id, title: t.title, prompt: t.prompt, depends_on: t.depends_on,
    created_at: t.created_at, context: t.context || "", priority: t.priority || 0 } };
}
function counts(tasks) {
  const c = { pending: 0, running: 0, done: 0, failed: 0 };
  for (const t of tasks) c[t.status] = (c[t.status] || 0) + 1;
  return c;
}
function ready(tasks) {
  const byId = new Map(tasks.map(t => [t.id, t]));
  return tasks.filter(t => t.status === "pending" &&
    t.depends_on.every(d => byId.get(d)?.status === "done"))
    .sort((a,b) => (b.priority||0)-(a.priority||0) || a.created_at-b.created_at);
}

/** Durable Object hub: single-writer queue, strongly consistent claims. */
export class CoordinatorHub {
  constructor(state, env) { this.state = state; this.env = env; }
  async load() { return (await this.state.storage.get("tasks")) || []; }
  async save(tasks) { await this.state.storage.put("tasks", tasks); }
  async loadWorkers() { return (await this.state.storage.get("workers")) || {}; }
  async saveWorkers(w) { await this.state.storage.put("workers", w); }
  reap(tasks) {
    const timeout = Number(this.env.HEARTBEAT_TIMEOUT_SEC ?? DEFAULT_HEARTBEAT_TIMEOUT_SEC);
    let changed = false;
    for (const t of tasks) if (t.status === "running" && t.heartbeat_at && now() - t.heartbeat_at > timeout) {
      t.status = "pending"; t.error = "heartbeat expired, requeued"; t.claimed_by = ""; t.heartbeat_at = 0; changed = true;
    }
    return changed;
  }
  async register(name, capabilities) {
    const workers = await this.loadWorkers();
    const w = workers[name] || { name, registered_at: now(), tasks_done: 0, tasks_failed: 0 };
    w.capabilities = capabilities || w.capabilities || []; w.last_seen = now();
    workers[name] = w; await this.saveWorkers(workers); return w;
  }
  async notify(task) {
    const url = this.env.NOTIFY_WEBHOOK_URL; if (!url) return;
    try { await fetch(url, { method: "POST", headers: {"content-type":"application/json"},
      body: JSON.stringify({ event: task.status === "done" ? "task_done" : "task_failed",
        task_id: task.id, title: task.title, body: (task.result || task.error || "").slice(0,500) }) }); } catch {}
  }
  authorized(req) {
    const token = this.env.COORDINATOR_TOKEN;
    if (!token) return true; // local dev only; set secret in production
    return req.headers.get("authorization") === `Bearer ${token}`;
  }
  async fetch(req) {
    if (!this.authorized(req)) return json({ error: "unauthorized" }, 401);
    const url = new URL(req.url);
    const tasks = await this.load();
    if (this.reap(tasks)) await this.save(tasks);
    if (req.method === "GET" && url.pathname === "/api/workers") {
      const workers = await this.loadWorkers();
      return json({ workers: Object.values(workers).map(w => ({...w, online: now()-w.last_seen <= 120})) });
    }
    if (req.method === "GET" && url.pathname === "/api/tasks") {
      return json({ counts: counts(tasks), tasks: tasks.map(t => ({
        id: t.id, title: t.title, status: t.status, claimed_by: t.claimed_by, priority: t.priority || 0,
        result: t.result, error: t.error })) });
    }
    if (req.method === "GET" && url.pathname === "/") {
      const rows = tasks.map(t => `<tr><td>${esc(t.title)}</td><td>${esc(t.status)}</td>` +
        `<td>${esc(t.claimed_by)}</td><td>${esc((t.result || t.error || "").slice(0, 120))}</td></tr>`).join("");
      return new Response(`<!doctype html><meta charset=utf-8><meta http-equiv=refresh content=5>` +
        `<title>Muse Task Coordinator</title><h1>任务看板 ${esc(JSON.stringify(counts(tasks)))}</h1>` +
        `<table border=1 cellspacing=0 cellpadding=6><tr><th>任务<th>状态<th>执行者<th>结果${rows}</table>`,
        { headers: { "content-type": "text/html; charset=utf-8" } });
    }
    if (req.method !== "POST") return json({ error: "not found" }, 404);
    let body;
    try { body = await req.json(); } catch { return json({ error: "bad json" }, 400); }
    if (url.pathname === "/api/workers") {
      return json(await this.register(body.worker || "anon", body.capabilities), 201);
    }
    if (url.pathname === "/api/tasks") {
      const t = { id: uid(), title: body.title || "task", prompt: body.prompt || "",
        status: "pending", result: "", error: "", retries: 0, created_at: now(),
        finished_at: 0, depends_on: body.depends_on || [], context: body.context || "",
        claimed_by: "", heartbeat_at: 0, priority: Number(body.priority || 0) };
      tasks.push(t); await this.save(tasks);
      return json(envelope(t), 201);
    }
    if (url.pathname === "/api/claim") {
      await this.register(body.worker || "anon", body.capabilities);
      const next = ready(tasks)[0];
      if (!next) return new Response(null, { status: 204 });
      next.status = "running"; next.claimed_by = body.worker || "anon";
      next.heartbeat_at = now(); await this.save(tasks);
      return json(envelope(next));
    }
    if (url.pathname === "/api/message") {
      const t = tasks.find(x => x.id === body.task_id);
      if (!t) return json({ ok: false }, 404);
      if (body.type === "heartbeat") t.heartbeat_at = now();
      else if (body.type === "claim") {
        if (t.status === "pending") { t.status = "running"; t.claimed_by = body.worker || ""; t.heartbeat_at = now(); }
      } else if (body.type === "result") {
        if (body.ok) { t.status = "done"; t.result = body.result || ""; t.error = ""; }
        else {
          t.error = body.error || "worker failed"; t.retries += 1;
          const max = Number(this.env.MAX_RETRIES ?? DEFAULT_MAX_RETRIES);
          t.status = t.retries <= max ? "pending" : "failed";
        }
        t.finished_at = now();
      } else return json({ error: "unknown message type" }, 400);
      await this.save(tasks);
      if (body.type === "result" && (t.status === "done" || t.status === "failed")) await this.notify(t);
      return json({ ok: true });
    }
    return json({ error: "not found" }, 404);
  }
}

export default {
  async fetch(req, env) {
    const id = env.COORDINATOR.idFromName("main");
    return env.COORDINATOR.get(id).fetch(req);
  },
};
