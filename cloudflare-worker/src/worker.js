// ===== 配置区（部署时改，勿提交真实凭据）=====
// COORDINATOR_TOKEN 用 wrangler secret 设置；MAX_RETRIES / HEARTBEAT_TIMEOUT_SEC /
// STALL_TIMEOUT_SEC 可在 wrangler.toml [vars] 覆盖
const DEFAULT_MAX_RETRIES = 2;
const DEFAULT_HEARTBEAT_TIMEOUT_SEC = 300;
const DEFAULT_STALL_TIMEOUT_SEC = 900;
const RESULT_MAX_BYTES = 50000;  // 结果载荷上限 50KB，大产物走 artifacts 引用
const EVENT_LIMIT = 10000;
// ===== 配置区结束 =====
const VERSION = "0.6.0";

const json = (obj, status = 200) => new Response(JSON.stringify(obj), {
  status, headers: { "content-type": "application/json; charset=utf-8" },
});
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const now = () => Date.now() / 1000;
const uid = () => crypto.randomUUID().replaceAll("-", "").slice(0, 8);
const isObj = (v) => !!v && typeof v === "object" && !Array.isArray(v);
const displayText = (v) => typeof v === "string" ? v : v == null ? "" : JSON.stringify(v);

// Artifact references: strings or {name,url|ref|path} -> [{name,url,kind?}], deduped.
function normalizeArtifacts(list) {
  const out = [], seen = new Set();
  for (const item of list || []) {
    let name = "", url = "", kind = "";
    if (typeof item === "string") { name = url = item.trim(); }
    else if (item && typeof item === "object") {
      url = String(item.url || item.ref || item.path || "").trim();
      name = String(item.name || url).trim(); kind = item.kind ? String(item.kind) : "";
    } else continue;
    if (!name && !url) continue;
    name = name || url;
    const key = name + "\0" + url;
    if (seen.has(key)) continue;
    seen.add(key);
    out.push(kind ? { name, url, kind } : { name, url });
  }
  return out;
}
const mergeArtifacts = (a, b) => normalizeArtifacts([...(a || []), ...(b || [])]);
// Capability / tool labels: list or comma string -> deduped list.
function normalizeCaps(caps) {
  if (typeof caps === "string") caps = caps.split(",");
  const out = [];
  for (const c of caps || []) {
    const v = String(c).trim();
    if (v && !out.includes(v)) out.push(v);
  }
  return out;
}
const defaultTaskLedger = () => ({ known_facts: [], unknowns: [], assumptions: [], plan: [] });
const defaultProgressLedger = () => ({ completion: 0, stalled: false, next_action: "" });
const mergeLedger = (base, patch) => ({ ...base, ...(isObj(patch) ? patch : {}) });

// Backfill fields on tasks stored by older versions so every output is complete.
function normalizeTask(t) {
  t.role = t.role || "general";
  t.expected_output = t.expected_output || "";
  t.acceptance = t.acceptance || "";
  t.budget = t.budget ?? {};
  t.task_ledger = mergeLedger(defaultTaskLedger(), t.task_ledger);
  t.progress_ledger = mergeLedger(defaultProgressLedger(), t.progress_ledger);
  t.stall_count = t.stall_count || 0;
  t.input_request = t.input_request ?? null;
  t.approved_at = t.approved_at ?? null;
  t.created_at = t.created_at || now();
  t.updated_at = t.updated_at || t.created_at;
  t.depends_on = t.depends_on || [];
  t.artifacts = t.artifacts || [];
  t.required_capabilities = t.required_capabilities || [];
  return t;
}
function normalizeWorker(w) {
  w.capabilities = w.capabilities || [];
  w.tools = w.tools || [];
  w.model_tier = w.model_tier || "unknown";
  w.cost_level = w.cost_level || "unknown";
  w.max_concurrency = Math.max(1, Math.min(32, Number(w.max_concurrency) || 1));
  w.tasks_done = w.tasks_done || 0;
  w.tasks_failed = w.tasks_failed || 0;
  return w;
}
// Active leases are derived from running tasks: reap/cancel/input/result can
// never leave a stored counter drifted from reality.
const activeCount = (tasks, name) =>
  tasks.filter(t => t.status === "running" && t.claimed_by === name).length;
function workerDict(w, tasks) {
  normalizeWorker(w);
  return { ...w, active_count: activeCount(tasks, w.name),
    completed_count: w.tasks_done, failed_count: w.tasks_failed,
    online: now() - w.last_seen <= 120 };
}

// Result guardrails: acceptance attestation, 50KB cap, credential patterns.
// Returns an error string, or null when the result may be applied.
const SECRET_PATTERNS = [
  /-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----/,
  /Bearer\s+[A-Za-z0-9._~+/=-]{16,}/i,
  /\b(?:ghp|github_pat|xox[baprs]|sk_live|sk_test)_[A-Za-z0-9_-]{12,}\b/,
  /\bAKIA[0-9A-Z]{16}\b/,
];
function validateResult(t, body) {
  if (body.ok && t.acceptance && body.acceptance_passed !== true)
    return "acceptance criteria require acceptance_passed=true";
  const serialized = JSON.stringify({ result: body.result ?? null,
    error: body.error ?? null, artifacts: body.artifacts ?? [] });
  if (new TextEncoder().encode(serialized).length > RESULT_MAX_BYTES)
    return "result payload exceeds 50 KB; upload large output as an artifact and send its URI";
  if (SECRET_PATTERNS.some(p => p.test(serialized)))
    return "result appears to contain a credential or private key; redact it before submission";
  return null;
}

function envelope(t) {
  normalizeTask(t);
  return { protocol: 1, type: "task", task: {
    id: t.id, title: t.title, prompt: t.prompt, depends_on: t.depends_on,
    created_at: t.created_at, updated_at: t.updated_at, context: t.context || "",
    priority: t.priority || 0, status: t.status,
    role: t.role, expected_output: t.expected_output, acceptance: t.acceptance,
    budget: t.budget, task_ledger: t.task_ledger, progress_ledger: t.progress_ledger,
    stall_count: t.stall_count, input_request: t.input_request,
    idempotency_key: t.idempotency_key || "", artifacts: t.artifacts || [],
    required_capabilities: t.required_capabilities || [] } };
}
function envelopeWithUpstream(t, tasks) {
  const env = envelope(t);
  env.upstream_results = {};
  for (const dep of t.depends_on || []) {
    const d = tasks.find(x => x.id === dep);
    if (d) env.upstream_results[dep] =
      { title: d.title, result: d.result, artifacts: d.artifacts || [] };
  }
  return env;
}
function taskDict(t) {
  normalizeTask(t);
  return { id: t.id, title: t.title, status: t.status, claimed_by: t.claimed_by || "",
    priority: t.priority || 0, retries: t.retries || 0, result: t.result, error: t.error,
    role: t.role, expected_output: t.expected_output, acceptance: t.acceptance,
    budget: t.budget, task_ledger: t.task_ledger, progress_ledger: t.progress_ledger,
    stall_count: t.stall_count, input_request: t.input_request,
    approved_at: t.approved_at, created_at: t.created_at, updated_at: t.updated_at,
    finished_at: t.finished_at || 0,
    idempotency_key: t.idempotency_key || "", artifacts: t.artifacts || [],
    required_capabilities: t.required_capabilities || [],
    depends_on: t.depends_on || [] };
}
function counts(tasks) {
  const c = { pending: 0, running: 0, done: 0, failed: 0,
              input_required: 0, canceled: 0 };
  for (const t of tasks) c[t.status] = (c[t.status] || 0) + 1;
  return c;
}
function ready(tasks, capabilities) {
  const byId = new Map(tasks.map(t => [t.id, t]));
  const caps = capabilities == null ? null : new Set(normalizeCaps(capabilities));
  return tasks.filter(t => t.status === "pending" &&
    t.depends_on.every(d => byId.get(d)?.status === "done") &&
    (caps === null || (t.required_capabilities || []).every(c => caps.has(c))))
    .sort((a,b) => (b.priority||0)-(a.priority||0) || a.created_at-b.created_at);
}
function markdown(tasks) {
  const c = counts(tasks);
  const lines = [`# 任务汇总 done=${c.done} failed=${c.failed} pending=${c.pending}` +
    ` input_required=${c.input_required} canceled=${c.canceled}`, ""];
  for (const t of tasks) {
    const mark = t.status === "done" ? "✅" : t.status === "failed" ? "❌"
      : t.status === "canceled" ? "🚫" : t.status === "input_required" ? "⏸" : "⏳";
    lines.push(`## ${mark} ${t.title} (${t.id})`);
    lines.push(t.status === "done" ? displayText(t.result)
      : t.status === "input_required" ? `等待输入: ${displayText(t.input_request)}`
      : displayText(t.error || t.status));
    for (const a of t.artifacts || [])
      lines.push(a.url ? `- 产物: [${a.name}](${a.url})` : `- 产物: ${a.name}`);
    lines.push("");
  }
  return lines.join("\n");
}
const TEMPLATES = { roles: ["research", "implementation", "review", "synthesis", "general"],
  sops: [{ id: "research-implement-review", name: "Research → Implement → Review",
           steps: ["research", "implementation", "review", "synthesis"] },
         { id: "design-review", name: "Independent proposals → Review → Synthesis",
           steps: ["research", "review", "synthesis"] }] };

/** Durable Object hub: single-writer queue, strongly consistent claims. */
export class CoordinatorHub {
  constructor(state, env) { this.state = state; this.env = env; }
  async load() { return (await this.state.storage.get("tasks")) || []; }
  async save(tasks) { await this.state.storage.put("tasks", tasks); }
  async loadWorkers() {
    const w = (await this.state.storage.get("workers")) || {};
    for (const rec of Object.values(w)) normalizeWorker(rec);
    return w;
  }
  async saveWorkers(w) { await this.state.storage.put("workers", w); }
  async loadEvents() { return (await this.state.storage.get("events")) || []; }
  async saveEvents(e) { await this.state.storage.put("events", e.slice(-EVENT_LIMIT)); }
  async loadProcessed() { return (await this.state.storage.get("processed_keys")) || []; }
  // Append to the trace; caller persists via saveEvents(events).
  record(events, type, taskId = "", worker = "", detail = {}) {
    const seq = (events.length ? events[events.length - 1].seq : 0) + 1;
    events.push({ seq, ts: now(), type, task_id: taskId || "", worker: worker || "",
                  detail: isObj(detail) ? detail : { value: detail } });
    return events;
  }
  reap(tasks, events) {
    const timeout = Number(this.env.HEARTBEAT_TIMEOUT_SEC ?? DEFAULT_HEARTBEAT_TIMEOUT_SEC);
    let changed = false;
    for (const t of tasks) if (t.status === "running" && t.heartbeat_at && now() - t.heartbeat_at > timeout) {
      this.record(events, "task_requeued", t.id, t.claimed_by, { reason: "heartbeat_expired" });
      t.status = "pending"; t.error = "heartbeat expired, requeued"; t.claimed_by = "";
      t.heartbeat_at = 0; t.updated_at = now(); changed = true;
    }
    return changed;
  }
  // Dependents of a failed/canceled task can never run: fail them transitively.
  cascade(tasks, events, parentId) {
    for (const t of tasks)
      if (t.status === "pending" && (t.depends_on || []).includes(parentId)) {
        t.status = "failed"; t.error = `dependency ${parentId} failed`;
        t.finished_at = now(); t.updated_at = now();
        this.record(events, "dependency_failed", t.id, "", { dependency: parentId });
        this.cascade(tasks, events, t.id);
      }
  }
  // Capability card: only fields actually provided overwrite the stored card,
  // so a bare claim never resets a registered max_concurrency / tools / tier.
  async register(name, card, events) {
    const workers = await this.loadWorkers();
    const isNew = !workers[name];
    const w = normalizeWorker(workers[name] ||
      { name, registered_at: now(), tasks_done: 0, tasks_failed: 0 });
    card = isObj(card) ? card : {};
    const caps = card.capabilities ?? card.caps;
    if (caps != null) w.capabilities = normalizeCaps(caps);
    if (card.tools != null) w.tools = normalizeCaps(card.tools);
    if (card.model_tier != null) w.model_tier = String(card.model_tier);
    if (card.cost_level != null) w.cost_level = String(card.cost_level);
    if (card.max_concurrency != null)
      w.max_concurrency = Math.max(1, Math.min(32, Number(card.max_concurrency) || 1));
    if (card.meta != null) w.meta = card.meta;
    if (card.metadata != null) w.metadata = card.metadata;
    w.last_seen = now();
    workers[name] = w; await this.saveWorkers(workers);
    if (isNew && events) this.record(events, "worker_registered", "", name,
                                     { capabilities: w.capabilities });
    return w;
  }
  async notify(task) {
    const url = this.env.NOTIFY_WEBHOOK_URL; if (!url) return;
    try { await fetch(url, { method: "POST", headers: {"content-type":"application/json"},
      body: JSON.stringify({ event: task.status === "done" ? "task_done" : "task_failed",
        task_id: task.id, title: task.title,
        body: displayText(task.result || task.error || "").slice(0,500) }) }); } catch {}
  }
  authorized(req) {
    const token = this.env.COORDINATOR_TOKEN;
    if (!token) return true; // local dev only; set secret in production
    return req.headers.get("authorization") === `Bearer ${token}`;
  }
  async fetch(req) {
    const url = new URL(req.url);
    if (req.method === "GET" && url.pathname === "/health")  // no auth, no task data
      return json({ ok: true, status: "ok", version: VERSION, ts: now() });
    if (!this.authorized(req)) return json({ error: "unauthorized" }, 401);
    const tasks = await this.load();
    tasks.forEach(normalizeTask);
    const events = await this.loadEvents();
    if (this.reap(tasks, events)) { await this.save(tasks); await this.saveEvents(events); }
    if (req.method === "GET" && url.pathname === "/api/workers") {
      const workers = await this.loadWorkers();
      return json({ workers: Object.values(workers).map(w => workerDict(w, tasks)) });
    }
    if (req.method === "GET" && url.pathname === "/api/templates") {
      return json(TEMPLATES);
    }
    if (req.method === "GET" && url.pathname === "/api/tasks") {
      return json({ counts: counts(tasks), tasks: tasks.map(taskDict) });
    }
    if (req.method === "GET" && url.pathname === "/api/summary") {
      const workers = Object.values(await this.loadWorkers());
      return json({ version: VERSION, counts: counts(tasks), total: tasks.length,
        workers: { total: workers.length,
                   online: workers.filter(w => now() - w.last_seen <= 120).length,
                   with_capacity: workers.filter(
                     w => activeCount(tasks, w.name) < w.max_concurrency).length },
        tasks: tasks.map(t => ({ ...taskDict(t),
          created_at: t.created_at, finished_at: t.finished_at || 0 })),
        markdown: markdown(tasks) });
    }
    if (req.method === "GET" && url.pathname === "/api/state") {
      const workers = await this.loadWorkers();
      return json({ version: VERSION, counts: counts(tasks),
        tasks: Object.fromEntries(tasks.map(t => [t.id, taskDict(t)])),
        workers: Object.fromEntries(Object.values(workers).map(w =>
          [w.name, workerDict(w, tasks)])),
        events: events.slice(-100) });
    }
    if (req.method === "GET" && url.pathname === "/api/export.md") {
      return new Response(markdown(tasks), { headers: {
        "content-type": "text/markdown; charset=utf-8",
        "content-disposition": 'attachment; filename="muse-summary-report.md"' } });
    }
    if (req.method === "GET" && url.pathname === "/api/events") {
      const q = url.searchParams;
      const since = Number(q.get("since") || 0);
      const limit = Math.max(1, Math.min(Number(q.get("limit") || 100) || 100, 1000));
      if (Number.isNaN(since)) return json({ error: "bad query" }, 400);
      const evs = events.filter(e => e.seq > since &&
        (!q.get("task_id") || e.task_id === q.get("task_id")) &&
        (!q.get("type") || e.type === q.get("type")));
      return json({ events: evs.slice(-limit) });
    }
    if (req.method === "GET" && url.pathname === "/") {
      const art = t => (t.artifacts || []).map(a =>
        /^https?:\/\//.test(a.url || "")
          ? `<a href="${esc(a.url)}">${esc(a.name)}</a>` : esc(a.name)).join(" ");
      const rows = tasks.map(t => `<tr><td>${esc(t.title)}</td><td>${esc(t.status)}</td>` +
        `<td>${esc(t.claimed_by)}</td><td>${esc(displayText(t.result || t.error || "").slice(0, 120))} ${art(t)}</td></tr>`).join("");
      const evs = events.slice(-30)
        .map(e => `#${e.seq} ${e.type} task=${e.task_id} worker=${e.worker}`).join("\n");
      return new Response(`<!doctype html><meta charset=utf-8><meta http-equiv=refresh content=5>` +
        `<title>Muse Task Coordinator</title><h1>任务看板 ${esc(JSON.stringify(counts(tasks)))}</h1>` +
        `<p><button onclick="exportMarkdown()">导出汇总报告</button></p>` +
        `<table border=1 cellspacing=0 cellpadding=6><tr><th>任务<th>状态<th>执行者<th>结果/产物${rows}</table>` +
        `<h2>事件 Trace</h2><pre>${esc(evs)}</pre><pre id="summary">${esc(markdown(tasks))}</pre>` +
        `<script>async function exportMarkdown(){let md=document.getElementById("summary").textContent;` +
        `try{const token=localStorage.getItem("muse_token")||"";` +
        `const res=await fetch("/api/export.md",{headers:token?{Authorization:"Bearer "+token}:{}});` +
        `if(res.ok)md=await res.text();}catch(e){}` +
        `const a=document.createElement("a");` +
        `a.href=URL.createObjectURL(new Blob([md],{type:"text/markdown;charset=utf-8"}));` +
        `a.download="muse-summary-report.md";a.click();}</script>`,
        { headers: { "content-type": "text/html; charset=utf-8" } });
    }
    if (req.method !== "POST") return json({ error: "not found" }, 404);
    let body;
    try { const text = await req.text(); body = text.trim() ? JSON.parse(text) : {}; }
    catch { return json({ error: "bad json" }, 400); }
    if (!isObj(body)) body = { value: body };
    if (url.pathname === "/api/workers") {
      const w = await this.register(body.worker || "anon", body, events);
      await this.saveEvents(events);
      return json(workerDict(w, tasks), 201);
    }
    if (url.pathname === "/api/tasks") {
      const key = String(body.idempotency_key || "");
      const existing = key && tasks.find(t => t.idempotency_key === key);
      if (existing) {
        this.record(events, "task_deduplicated", existing.id, "", { idempotency_key: key });
        await this.saveEvents(events);
        return json({ ...envelope(existing), deduplicated: true }, 200);
      }
      const ts = now();
      const t = { id: uid(), title: body.title || "task", prompt: body.prompt || "",
        status: "pending", result: "", error: "", retries: 0, created_at: ts,
        updated_at: ts, finished_at: 0, depends_on: body.depends_on || [],
        context: body.context || "",
        claimed_by: "", heartbeat_at: 0, priority: Number(body.priority || 0),
        role: String(body.role || "general"),
        expected_output: String(body.expected_output || ""),
        acceptance: String(body.acceptance || ""),
        budget: body.budget ?? {},
        task_ledger: mergeLedger(defaultTaskLedger(), body.task_ledger),
        progress_ledger: mergeLedger(defaultProgressLedger(), body.progress_ledger),
        stall_count: 0, input_request: null, approved_at: null,
        idempotency_key: key, artifacts: normalizeArtifacts(body.artifacts),
        required_capabilities: normalizeCaps(
          body.required_capabilities ?? body.caps) };
      tasks.push(t);
      this.record(events, "task_created", t.id, "",
        { title: t.title, priority: t.priority, depends_on: t.depends_on, role: t.role,
          ...(key ? { idempotency_key: key } : {}) });
      await this.save(tasks); await this.saveEvents(events);
      return json({ ...envelope(t), deduplicated: false }, 201);
    }
    if (url.pathname === "/api/claim") {
      const worker = body.worker || "anon";
      let caps = body.capabilities ?? body.caps;
      const w = await this.register(worker, body, events);  // card fields optional
      if (caps == null) caps = w.capabilities || [];
      if (activeCount(tasks, worker) >= w.max_concurrency) {
        await this.saveEvents(events);
        return new Response(null, { status: 204 });  // concurrency full
      }
      const next = ready(tasks, caps)[0];
      if (!next) { await this.saveEvents(events); return new Response(null, { status: 204 }); }
      next.status = "running"; next.claimed_by = worker;
      next.heartbeat_at = now(); next.updated_at = now();
      next.progress_ledger = { ...next.progress_ledger, stalled: false };
      this.record(events, "task_claimed", next.id, next.claimed_by);
      await this.save(tasks); await this.saveEvents(events);
      return json(envelopeWithUpstream(next, tasks));
    }
    if (url.pathname === "/api/maintenance/stalls") {
      const raw = Number(this.env.STALL_TIMEOUT_SEC ?? DEFAULT_STALL_TIMEOUT_SEC);
      const timeout = Number.isFinite(raw) && raw >= 0 ? raw : DEFAULT_STALL_TIMEOUT_SEC;
      const cutoff = now() - timeout, detected = [];
      for (const t of tasks)
        if (t.status === "running" && t.updated_at < cutoff && !t.progress_ledger.stalled) {
          t.progress_ledger = { ...t.progress_ledger, stalled: true,
                                stall_detected_at: now() };
          t.stall_count += 1; t.updated_at = now(); detected.push(t.id);
          this.record(events, "stall_detected", t.id, t.claimed_by,
                      { stall_timeout_sec: timeout });
        }
      if (detected.length) { await this.save(tasks); await this.saveEvents(events); }
      return json({ ok: true, detected });
    }
    const actionMatch = url.pathname.match(/^\/api\/tasks\/([^/]+)\/(approve|cancel|ledger)$/);
    if (actionMatch) {
      const t = tasks.find(x => x.id === decodeURIComponent(actionMatch[1]));
      if (!t) return json({ error: "task not found" }, 404);
      const action = actionMatch[2];
      if (action === "approve") {
        if (t.status !== "input_required")
          return json({ error: "task is not awaiting input" }, 409);
        t.status = "pending"; t.input_request = null; t.approved_at = now();
        t.claimed_by = ""; t.heartbeat_at = 0; t.updated_at = now();
        t.context = (t.context || "") + `\n\nOwner response:\n${JSON.stringify(body)}`;
        this.record(events, "owner_approved", t.id, "", body);
        await this.save(tasks); await this.saveEvents(events);
        return json({ ok: true, status: t.status });
      }
      if (action === "cancel") {
        if (["done", "failed", "canceled"].includes(t.status))
          return json({ error: "task is already terminal" }, 409);
        t.status = "canceled"; t.claimed_by = ""; t.heartbeat_at = 0;
        t.finished_at = now(); t.updated_at = now();
        this.record(events, "task_canceled", t.id, "", {});
        this.cascade(tasks, events, t.id);
        await this.save(tasks); await this.saveEvents(events);
        return json({ ok: true, status: t.status });
      }
      // ledger: shallow-merge both ledgers
      t.task_ledger = mergeLedger(t.task_ledger, body.task_ledger);
      t.progress_ledger = mergeLedger(t.progress_ledger, body.progress_ledger);
      t.updated_at = now();
      this.record(events, "ledger_updated", t.id, "", body);
      await this.save(tasks); await this.saveEvents(events);
      return json({ ok: true, task_ledger: t.task_ledger,
                    progress_ledger: t.progress_ledger });
    }
    if (url.pathname === "/api/message") {
      const t = tasks.find(x => x.id === body.task_id);
      if (!t) return json({ ok: false }, 404);
      let deduplicated = false;
      if (body.type === "heartbeat") {
        t.heartbeat_at = now(); t.updated_at = now();
        if (isObj(body.progress))
          t.progress_ledger = { ...t.progress_ledger, ...body.progress };
        if (t.progress_ledger.stalled)
          t.progress_ledger = { ...t.progress_ledger, stalled: false };
      } else if (body.type === "input_required") {
        t.status = "input_required";
        t.input_request = body.input_request ?? {};
        t.updated_at = now();
        this.record(events, "input_required", t.id, body.worker || "",
                    isObj(t.input_request) ? t.input_request
                                           : { input_request: t.input_request });
      } else if (body.type === "claim") {
        const required = t.required_capabilities || [];
        const w = body.worker
          ? await this.register(body.worker, body, events) : null;
        if (required.length && body.capabilities != null &&
            !required.every(c => normalizeCaps(body.capabilities).includes(c))) {
          this.record(events, "task_claim_rejected", t.id, body.worker || "",
                      { required_capabilities: required });
        } else if (w && activeCount(tasks, w.name) >= w.max_concurrency &&
                   !(t.status === "running" && t.claimed_by === w.name)) {
          this.record(events, "task_claim_rejected", t.id, body.worker || "",
                      { reason: "max_concurrency" });
        } else if (t.status === "pending") {
          t.status = "running"; t.claimed_by = body.worker || "";
          t.heartbeat_at = now(); t.updated_at = now();
          t.progress_ledger = { ...t.progress_ledger, stalled: false };
          this.record(events, "task_claimed", t.id, t.claimed_by);
        }
      } else if (body.type === "result") {
        const key = String(body.idempotency_key || "");
        const processed = await this.loadProcessed();
        if (key && processed.includes(key)) {
          deduplicated = true;
          this.record(events, "message_deduplicated", t.id, body.worker || "",
                      { idempotency_key: key });
        } else {
          const guardError = validateResult(t, body);
          if (guardError) {  // rejected: task untouched, key not consumed
            this.record(events, "result_rejected", t.id, body.worker || "",
                        { reason: guardError });
            await this.saveEvents(events);
            return json({ error: guardError }, 422);
          }
          if (key) { processed.push(key);
            await this.state.storage.put("processed_keys", processed); }
          if (body.artifacts) t.artifacts = mergeArtifacts(t.artifacts, body.artifacts);
          let ev;
          if (body.ok) { t.status = "done"; t.result = body.result ?? ""; t.error = ""; ev = "task_done"; }
          else {
            t.error = body.error || "worker failed"; t.retries += 1;
            const max = Number(this.env.MAX_RETRIES ?? DEFAULT_MAX_RETRIES);
            t.status = t.retries <= max ? "pending" : "failed";
            ev = t.status === "pending" ? "task_retry" : "task_failed";
          }
          t.finished_at = now(); t.updated_at = now();
          this.record(events, ev, t.id, body.worker || "",
            { retries: t.retries, error: displayText(t.error),
              artifacts: (t.artifacts || []).length });
          if (t.status === "failed") this.cascade(tasks, events, t.id);
          if (t.status === "done" || t.status === "failed") {
            const workers = await this.loadWorkers();
            const w = workers[body.worker || ""];
            if (w) { w[t.status === "done" ? "tasks_done" : "tasks_failed"] =
                       (w[t.status === "done" ? "tasks_done" : "tasks_failed"] || 0) + 1;
                     await this.saveWorkers(workers); }
          }
        }
      } else return json({ error: "unknown message type" }, 400);
      await this.save(tasks); await this.saveEvents(events);
      if (!deduplicated && body.type === "result" &&
          (t.status === "done" || t.status === "failed")) await this.notify(t);
      return json({ ok: true, deduplicated, status: t.status });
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
