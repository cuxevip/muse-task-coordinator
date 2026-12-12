// ===== 配置区（部署时改，勿提交真实凭据）=====
// COORDINATOR_TOKEN 用 wrangler secret 设置；MAX_RETRIES / HEARTBEAT_TIMEOUT_SEC /
// STALL_TIMEOUT_SEC 可在 wrangler.toml [vars] 覆盖
const DEFAULT_MAX_RETRIES = 2;
const DEFAULT_HEARTBEAT_TIMEOUT_SEC = 300;
const DEFAULT_STALL_TIMEOUT_SEC = 900;
const RESULT_MAX_BYTES = 50000;  // 结果载荷上限 50KB，大产物走 artifacts 引用
const BODY_MAX_BYTES = 1024 * 1024;  // 请求正文上限 1MiB，读取时按字节计数
const EVENT_LIMIT = 10000;
const EVENT_DETAIL_MAX_BYTES = 4096;  // 单条事件 detail 上限，超限只留摘要
// ===== 配置区结束 =====
const VERSION = "0.6.1";

const SEC_HEADERS = { "cache-control": "no-store",
  "x-content-type-options": "nosniff", "x-frame-options": "DENY",
  "referrer-policy": "no-referrer" };
const json = (obj, status = 200) => new Response(JSON.stringify(obj), {
  status, headers: { "content-type": "application/json; charset=utf-8",
                     ...SEC_HEADERS },
});
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const now = () => Date.now() / 1000;
const uid = () => crypto.randomUUID().replaceAll("-", "").slice(0, 8);
const isObj = (v) => !!v && typeof v === "object" && !Array.isArray(v);
const displayText = (v) => typeof v === "string" ? v : v == null ? "" : JSON.stringify(v);

// Artifact references: strings or {name,url|ref|path} -> [{name,url,kind?}], deduped.
function normalizeArtifacts(list) {
  const out = [], seen = new Set();
  if (!Array.isArray(list)) return out;
  for (const item of list) {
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
  if (!Array.isArray(caps)) caps = [];
  const out = [], seen = new Set();
  for (const c of caps || []) {
    const v = String(c).trim();
    if (v && !seen.has(v)) { seen.add(v); out.push(v); }
  }
  return out;
}
// depends_on for NEW tasks: a list of non-empty task-id strings, deduped.
// Anything else is a caller error rejected before the task or its
// idempotency key is stored, matching the Python hub's 400.
function validateDependsOn(v) {
  if (v == null) return [];
  if (!Array.isArray(v) ||
      v.some(d => typeof d !== "string" || !d.trim())) {
    const e = new Error("depends_on must be a list of task ids");
    e.status = 400;
    throw e;
  }
  return [...new Set(v.map(d => d.trim()))];
}
// Legacy stored depends_on, repaired: keep every valid parent id so the
// child stays gated until that parent finishes (dropping the whole list
// would silently un-gate it); junk entries are dropped, a bare string id
// is kept as a single dependency, other non-lists become no dependencies
// instead of breaking ready() for every other task.
function repairDependsOn(v) {
  if (typeof v === "string") return v.trim() ? [v.trim()] : [];
  if (!Array.isArray(v)) return [];
  return [...new Set(v.filter(d => typeof d === "string" && d.trim())
                      .map(d => d.trim()))];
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
  t.depends_on = repairDependsOn(t.depends_on);
  t.artifacts = t.artifacts || [];
  t.required_capabilities = t.required_capabilities || [];
  t.claim_id = t.claim_id || "";
  t.notified = !!t.notified;
  return t;
}
function normalizeWorker(w) {
  w.capabilities = w.capabilities || [];
  w.tools = w.tools || [];
  w.model_tier = w.model_tier || "unknown";
  w.cost_level = w.cost_level || "unknown";
  // Legacy stored values: floor so a stored 1.5 can never admit a 2nd lease.
  w.max_concurrency = Math.max(1, Math.min(32,
    Math.floor(Number(w.max_concurrency)) || 1));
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

// max_concurrency is a lease count: only integers in [1, 32] are accepted.
// A fractional cap (1.5) would admit an extra claim (1 < 1.5); out-of-range
// values are rejected, not clamped, matching the Python hub's 400.
function parseMaxConcurrency(v) {
  // JSON number only: "2" is rejected, matching the Python hub's 400.
  const n = typeof v === "number" ? v : NaN;
  if (!Number.isInteger(n) || n < 1 || n > 32) {
    const e = new Error("max_concurrency must be an integer between 1 and 32");
    e.status = 400;
    throw e;
  }
  return n;
}

// Event detail is a trace summary, never a payload store: oversized details
// (e.g. a whole ledger body) are replaced by size + top-level keys so one
// event record stays far below the Durable Object per-value size limit.
function capEventDetail(detail) {
  const obj = isObj(detail) ? detail : { value: detail };
  const enc = new TextEncoder();
  let bytes;
  try { bytes = enc.encode(JSON.stringify(obj)).length; }
  catch { return { truncated: true, reason: "unserializable detail" }; }
  if (bytes <= EVENT_DETAIL_MAX_BYTES) return obj;
  const keys = Object.keys(obj);
  const summary = { truncated: true, bytes, keys: keys.slice(0, 20) };
  // The summary itself must fit the cap: long key names can blow past it
  // even with few keys, so fall back to size + key count only.
  if (enc.encode(JSON.stringify(summary)).length > EVENT_DETAIL_MAX_BYTES)
    return { truncated: true, bytes, key_count: keys.length };
  return summary;
}

// Processed idempotency keys live in per-key records (no ever-growing array
// value). Short plain keys embed directly; anything else is hashed with a
// synchronous 128-bit FNV-1a pair (no non-storage await between loading the
// task snapshot and saving it). The raw key is stored in the value and
// compared exactly, so a hash collision cannot fake a duplicate.
function fnv64(bytes, seed) {
  let h = seed;
  for (const b of bytes) {
    h ^= BigInt(b);
    h = (h * 1099511628211n) & ((1n << 64n) - 1n);
  }
  return h.toString(16).padStart(16, "0");
}
function processedEntryKey(key) {
  if (/^[A-Za-z0-9._~-]{1,256}$/.test(key)) return "processed:" + key;
  const bytes = new TextEncoder().encode(key);
  return "processed:hash:" + fnv64(bytes, 14695981039346656037n) +
    fnv64(bytes, 14695981039346656037n ^ 0x9e3779b97f4a7c15n);
}

// Read a request body with a hard byte cap enforced while streaming, so an
// oversized body is aborted (413) before it is fully buffered or parsed.
// Returns the decoded text, or null when the cap is exceeded.
async function readBodyText(req) {
  const declared = Number(req.headers.get("content-length"));
  if (Number.isFinite(declared) && declared > BODY_MAX_BYTES) return null;
  if (!req.body) return "";
  if (typeof req.body.getReader !== "function") {
    const text = await req.text();
    return new TextEncoder().encode(text).length > BODY_MAX_BYTES ? null : text;
  }
  const reader = req.body.getReader();
  const chunks = [];
  let total = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    total += value.byteLength;
    if (total > BODY_MAX_BYTES) {
      try { await reader.cancel(); } catch {}
      return null;
    }
    chunks.push(value);
  }
  const buf = new Uint8Array(total);
  let off = 0;
  for (const c of chunks) { buf.set(c, off); off += c.byteLength; }
  return new TextDecoder().decode(buf);
}

// Result guardrails: acceptance attestation, 50KB cap, credential patterns.
// Returns an error string, or null when the result may be applied.
const SECRET_PATTERNS = [
  /-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----/,
  /Bearer\s+[A-Za-z0-9._~+/=-]{16,}/i,
  /\b(?:ghp|github_pat|xox[baprs]|sk_live|sk_test)_[A-Za-z0-9_-]{12,}\b/,
  /\bsk-[A-Za-z0-9_-]{20,}\b/,
  /\bAKIA[0-9A-Z]{16}\b/,
];
function validateResult(t, body) {
  if (body.artifacts != null && !Array.isArray(body.artifacts))
    return "artifacts must be an array";
  if (body.ok && t.acceptance && body.acceptance_passed !== true)
    return "acceptance criteria require acceptance_passed=true";
  const payload = { result: body.result ?? null,
    error: body.error ?? null, artifacts: body.artifacts ?? [] };
  const serialized = JSON.stringify(payload);
  if (new TextEncoder().encode(serialized).length > RESULT_MAX_BYTES)
    return "result payload exceeds 50 KB; upload large output as an artifact and send its URI";
  // Scan the raw strings, not the JSON serialization: escaping turns a
  // newline/tab after "Bearer" into a literal backslash sequence, which
  // would slip past the credential patterns (Python hub does the same).
  const stack = [payload];
  while (stack.length) {
    const v = stack.pop();
    if (typeof v === "string") {
      if (SECRET_PATTERNS.some(p => p.test(v)))
        return "result appears to contain a credential or private key; redact it before submission";
    } else if (Array.isArray(v)) stack.push(...v);
    else if (v && typeof v === "object")
      for (const [k, val] of Object.entries(v)) stack.push(k, val);
  }
  return null;
}

function envelope(t, includeClaimId = false) {
  normalizeTask(t);
  return { protocol: 1, type: "task", task: {
    id: t.id, title: t.title, prompt: t.prompt, depends_on: t.depends_on,
    created_at: t.created_at, updated_at: t.updated_at, context: t.context || "",
    priority: t.priority || 0, status: t.status,
    role: t.role, expected_output: t.expected_output, acceptance: t.acceptance,
    budget: t.budget, task_ledger: t.task_ledger, progress_ledger: t.progress_ledger,
    stall_count: t.stall_count, input_request: t.input_request,
    artifacts: t.artifacts || [],
    claim_id: includeClaimId ? (t.claim_id || "") : "",
    required_capabilities: t.required_capabilities || [] } };
}
function envelopeWithUpstream(t, tasks) {
  const env = envelope(t, true);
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
    notified: !!t.notified, artifacts: t.artifacts || [],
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
    repairDependsOn(t.depends_on).every(d => byId.get(d)?.status === "done") &&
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
  constructor(state, env) {
    this.state = state; this.env = env;
    this._persistedEventSeqs = new Set();  // seqs stored as event:<seq> records
    this._legacyEventSeqs = new Set();     // seqs still only in the old array
    this._legacyEventsPending = false;
    this._pendingWorkers = null;  // worker card write riding the next persist
    this._notifyClaims = new Set();  // in-flight terminal notifications
  }
  async load() { return (await this.state.storage.get("tasks")) || []; }
  async loadWorkers() {
    const w = (await this.state.storage.get("workers")) || {};
    for (const rec of Object.values(w)) normalizeWorker(rec);
    return w;
  }
  // Events are individual records (event:<seq>), never one growing array
  // value: a single Durable Object value has a byte limit, and repeated
  // large ledger bodies would push an array value past it. The legacy
  // "events" array (pre-split deployments) is merged on load and migrated
  // to per-event records by persist(), then deleted.
  eventKey(seq) { return "event:" + String(seq).padStart(12, "0"); }
  async loadEvents() {
    const legacy = await this.state.storage.get("events");
    const bySeq = new Map();
    this._legacyEventSeqs = new Set();
    this._legacyEventsPending = legacy != null;
    if (Array.isArray(legacy))
      for (const ev of legacy)
        if (ev && Number.isFinite(ev.seq)) {
          bySeq.set(ev.seq, ev); this._legacyEventSeqs.add(ev.seq);
        }
    this._persistedEventSeqs = new Set();
    if (typeof this.state.storage.list === "function") {
      const listed = await this.state.storage.list({ prefix: "event:" });
      for (const ev of listed.values())
        if (ev && Number.isFinite(ev.seq)) {
          bySeq.set(ev.seq, ev); this._persistedEventSeqs.add(ev.seq);
        }
    }
    const events = [...bySeq.values()].sort((a, b) => a.seq - b.seq);
    for (const ev of events) ev.detail = capEventDetail(ev.detail ?? {});
    return events.slice(-EVENT_LIMIT);
  }
  // Commit new event records together with any other entries (tasks,
  // workers, a processed idempotency key) in ONE storage.put, so a ledger
  // update and its event — or a result and its idempotency key — land
  // atomically or not at all. Legacy migration and retention pruning run
  // afterwards, best-effort: their failure leaves work for the next persist
  // (load dedupes by seq) instead of failing an already-committed request.
  async persist(events, entries = {}) {
    const kept = events.slice(-EVENT_LIMIT);
    const out = { ...entries };
    if (this._pendingWorkers) out.workers = this._pendingWorkers;
    for (const ev of kept)
      if (!this._persistedEventSeqs.has(ev.seq) &&
          !this._legacyEventSeqs.has(ev.seq))
        out[this.eventKey(ev.seq)] = ev;
    const outKeys = Object.keys(out);
    if (outKeys.length > 128 &&
        typeof this.state.storage.transaction === "function") {
      // One put() takes at most 128 pairs; a big cascade can record more
      // events than that in one request. Chunk inside a transaction so
      // the commit is still all-or-nothing.
      await this.state.storage.transaction(async txn => {
        for (let i = 0; i < outKeys.length; i += 100)
          await txn.put(Object.fromEntries(
            outKeys.slice(i, i + 100).map(k => [k, out[k]])));
      });
    } else if (outKeys.length) {
      await this.state.storage.put(out);
    }
    for (const ev of kept)
      if (!this._legacyEventSeqs.has(ev.seq))
        this._persistedEventSeqs.add(ev.seq);
    if (out.workers && out.workers === this._pendingWorkers)
      this._pendingWorkers = null;
    await this.cleanupEvents(kept);
    return kept;
  }
  async cleanupEvents(kept) {
    const storage = this.state.storage;
    if (typeof storage.delete !== "function") {
      this._legacyEventsPending = false; this._legacyEventSeqs.clear();
      return;
    }
    try {
      if (this._legacyEventsPending) {
        const migrate = kept.filter(ev => this._legacyEventSeqs.has(ev.seq) &&
                                          !this._persistedEventSeqs.has(ev.seq));
        for (let i = 0; i < migrate.length; i += 100) {
          const chunk = migrate.slice(i, i + 100);
          await storage.put(Object.fromEntries(
            chunk.map(ev => [this.eventKey(ev.seq), ev])));
          for (const ev of chunk) this._persistedEventSeqs.add(ev.seq);
        }
        await storage.delete("events");
        this._legacyEventsPending = false; this._legacyEventSeqs.clear();
      }
      const keptSeqs = new Set(kept.map(ev => ev.seq));
      const prune = [...this._persistedEventSeqs]
        .filter(seq => !keptSeqs.has(seq));
      for (let i = 0; i < prune.length; i += 100) {  // delete() caps at 128
        const chunk = prune.slice(i, i + 100);
        await storage.delete(chunk.map(seq => this.eventKey(seq)));
        for (const seq of chunk) this._persistedEventSeqs.delete(seq);
      }
    } catch { /* retried on the next persist; the main commit already landed */ }
  }
  async saveEvents(events) { return this.persist(events); }
  async saveTasksAndEvents(tasks, events, extra = {}) {
    return this.persist(events, { tasks, ...extra });
  }
  // Legacy processed-keys array: read-only fallback for pre-split records;
  // new keys are written as processed:<key> records (see processedEntryKey).
  async loadLegacyProcessed() {
    return (await this.state.storage.get("processed_keys")) || [];
  }
  // Append to the trace; caller persists via saveEvents/saveTasksAndEvents.
  record(events, type, taskId = "", worker = "", detail = {}) {
    const seq = (events.length ? events[events.length - 1].seq : 0) + 1;
    events.push({ seq, ts: now(), type, task_id: taskId || "", worker: worker || "",
                  detail: capEventDetail(detail) });
    return events;
  }
  reap(tasks, events) {
    const timeout = Number(this.env.HEARTBEAT_TIMEOUT_SEC ?? DEFAULT_HEARTBEAT_TIMEOUT_SEC);
    let changed = false;
    for (const t of tasks) if (t.status === "running" && t.heartbeat_at && now() - t.heartbeat_at > timeout) {
      this.record(events, "task_requeued", t.id, t.claimed_by, { reason: "heartbeat_expired" });
      t.status = "pending"; t.error = "heartbeat expired, requeued"; t.claimed_by = "";
      t.heartbeat_at = 0; t.claim_id = ""; t.updated_at = now(); changed = true;
    }
    return changed;
  }
  // Dependents of a failed/canceled task can never run: fail them transitively.
  cascade(tasks, events, parentId) {
    // input_required dependents fail too (Python parity): approving one
    // after its parent failed/canceled must not resurrect it to a
    // pending state the ready gate can never select.
    for (const t of tasks)
      if ((t.status === "pending" || t.status === "input_required") &&
          repairDependsOn(t.depends_on).includes(parentId)) {
        t.status = "failed"; t.error = `dependency ${parentId} failed`;
        t.finished_at = now(); t.updated_at = now();
        t.claimed_by = ""; t.heartbeat_at = 0; t.claim_id = "";
        t.input_request = null;
        this.record(events, "dependency_failed", t.id, "", { dependency: parentId });
        this.cascade(tasks, events, t.id);
      }
  }
  // Capability card: only fields actually provided overwrite the stored card,
  // so a bare claim never resets a registered max_concurrency / tools / tier.
  async register(name, card, events, updateCard = true) {
    card = isObj(card) ? card : {};
    // Validate before touching storage so a rejected card changes nothing.
    const maxConcurrency = card.max_concurrency != null
      ? parseMaxConcurrency(card.max_concurrency) : undefined;
    const workers = await this.loadWorkers();
    const isNew = !workers[name];
    const w = normalizeWorker(workers[name] ||
      { name, registered_at: now(), tasks_done: 0, tasks_failed: 0 });
    // A direct claim message only reads the card (Python parity): its
    // capabilities field scopes that one claim and must not overwrite
    // the registered card -- an explicit [] would erase it.
    if (updateCard) {
      const caps = card.capabilities ?? card.caps;
      if (caps != null) w.capabilities = normalizeCaps(caps);
      if (card.tools != null) w.tools = normalizeCaps(card.tools);
      if (card.model_tier != null) w.model_tier = String(card.model_tier);
      if (card.cost_level != null) w.cost_level = String(card.cost_level);
      if (maxConcurrency !== undefined) w.max_concurrency = maxConcurrency;
      if (card.meta != null) w.meta = card.meta;
      if (card.metadata != null) w.metadata = card.metadata;
    }
    w.last_seen = now();
    workers[name] = w;
    // Persisted by the caller's next persist(), atomically with its
    // tasks/events, instead of a separate write here.
    this._pendingWorkers = workers;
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
  // At-least-once terminal notification without duplicates: delivery is
  // recorded in a notified:<task_id> record AFTER notify() runs, so a
  // crash between the result commit and delivery leaves no record and
  // an idempotent replay re-triggers it; the in-memory claim keeps
  // concurrent copies to a single send.
  async notifyOnce(task) {
    if (!this.env.NOTIFY_WEBHOOK_URL) return;
    if (task.notified || this._notifyClaims.has(task.id)) return;
    const key = "notified:" + task.id;
    if (await this.state.storage.get(key)) { task.notified = true; return; }
    if (this._notifyClaims.has(task.id)) return;
    this._notifyClaims.add(task.id);
    try {
      await this.notify(task);
      task.notified = true;
      await this.state.storage.put(key, { task_id: task.id, ts: now() });
    } finally {
      this._notifyClaims.delete(task.id);
    }
  }
  bearerOk(req, expected) {
    const auth = req.headers.get("authorization") || "";
    if (!expected || !auth.startsWith("Bearer ")) return false;
    const presented = auth.slice(7);
    // Constant-time compare (length folded in, no early exit).
    let diff = presented.length ^ expected.length;
    const n = Math.max(presented.length, expected.length);
    for (let i = 0; i < n; i++)
      diff |= (presented.charCodeAt(i) || 0) ^ (expected.charCodeAt(i) || 0);
    return diff === 0;
  }
  authorized(req) {
    const token = this.env.COORDINATOR_TOKEN;
    const owner = this.env.COORDINATOR_OWNER_TOKEN;
    if (!token && !owner) return this.env.ALLOW_NO_AUTH === "1"; // deny by default; local dev opts in explicitly
    return this.bearerOk(req, token) || this.bearerOk(req, owner);
  }
  // Owner routes (create/maintenance/approve/cancel/ledger + all reads):
  // the shared collaborator token suffices only when no separate owner
  // token is configured (trusted-collaborator mode). With an owner token
  // set, collaborators can only register/claim/report -- they cannot
  // inject tasks, read other tasks, or cancel/rewrite them. The two
  // tokens must differ, or there is no separation.
  ownerAuthorized(req) {
    const owner = this.env.COORDINATOR_OWNER_TOKEN;
    return !owner || this.bearerOk(req, owner);
  }
  async fetch(req) {
    const url = new URL(req.url);
    if (req.method === "GET" && url.pathname === "/health")  // no auth, no task data
      return json({ ok: true, status: "ok", version: VERSION, ts: now() });
    if (!this.authorized(req)) return json({ error: "unauthorized" }, 401);
    if (req.method === "GET" && url.pathname !== "/api/templates" &&
        !this.ownerAuthorized(req))
      return json({ error: "owner token required" }, 403);
    this._pendingWorkers = null;
    // POST: read and parse the body BEFORE loading the task snapshot. The
    // Durable Object input gate only blocks other requests during storage
    // operations, so awaiting the body after loading would let a concurrent
    // request (e.g. a cancel) commit in between and then be overwritten by
    // this request saving its stale whole-array snapshot. After the body,
    // load-to-save contains storage awaits only.
    let body = null;
    if (req.method === "POST") {
      const text = await readBodyText(req);
      if (text === null)
        return json({ error: "request body exceeds 1 MiB" }, 413);
      try { body = text.trim() ? JSON.parse(text) : {}; }
      catch { return json({ error: "bad json" }, 400); }
      if (!isObj(body)) body = { value: body };
    }
    const tasks = await this.load();
    tasks.forEach(normalizeTask);
    if (req.method === "GET" &&
        typeof this.state.storage.list === "function") {
      // notified:<id> records are the delivery authority (written after
      // notify, outside the tasks snapshot); reflect them in outputs.
      const notified = await this.state.storage.list({ prefix: "notified:" });
      for (const t of tasks)
        if (notified.has("notified:" + t.id)) t.notified = true;
    }
    const events = await this.loadEvents();
    // Stall maintenance must see running tasks before heartbeat reap
    // requeues them (stall timeout > heartbeat timeout by default), so it
    // skips the reap like the Python hub; every other route reaps first.
    const isStallMaintenance = req.method === "POST" &&
      url.pathname === "/api/maintenance/stalls";
    if (!isStallMaintenance && this.reap(tasks, events))
      await this.saveTasksAndEvents(tasks, events);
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
      return new Response(markdown(tasks), { headers: { ...SEC_HEADERS,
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
        // Export from the rendered summary; never store the bearer
        // token in localStorage, where any XSS could steal it.
        `<script>async function exportMarkdown(){let md=document.getElementById("summary").textContent;` +
        `const a=document.createElement("a");` +
        `a.href=URL.createObjectURL(new Blob([md],{type:"text/markdown;charset=utf-8"}));` +
        `a.download="muse-summary-report.md";a.click();}</script>`,
        { headers: { ...SEC_HEADERS, "content-type": "text/html; charset=utf-8",
          "content-security-policy": "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'" } });
    }
    if (req.method !== "POST") return json({ error: "not found" }, 404);
    if (url.pathname === "/api/workers") {
      let w;
      try { w = await this.register(body.worker || "anon", body, events); }
      catch (e) {
        if (e.status === 400) return json({ error: e.message }, 400);
        throw e;
      }
      await this.saveEvents(events);
      return json(workerDict(w, tasks), 201);
    }
    if (url.pathname === "/api/tasks") {
      if (!this.ownerAuthorized(req))
        return json({ error: "owner token required" }, 403);
      // Validate before dedup/storage (Python parity): a bad depends_on
      // or ledger/budget must not store a task or consume the key, so a
      // corrected retry with the same key can still create it.
      let dependsOn;
      try {
        dependsOn = validateDependsOn(body.depends_on);
        for (const f of ["budget", "task_ledger", "progress_ledger"])
          if (body[f] != null && !isObj(body[f])) {
            const e = new Error(`${f} must be an object`); e.status = 400;
            throw e;
          }
      } catch (e) {
        if (e.status === 400) return json({ error: e.message }, 400);
        throw e;
      }
      const key = String(body.idempotency_key || "");
      const existing = key && tasks.find(t => t.idempotency_key === key);
      if (existing) {
        this.record(events, "task_deduplicated", existing.id, "", { deduplicated: true });
        await this.saveEvents(events);
        return json({ ...envelope(existing), deduplicated: true }, 200);
      }
      const ts = now();
      const t = { id: uid(), title: body.title || "task", prompt: body.prompt || "",
        status: "pending", result: "", error: "", retries: 0, created_at: ts,
        updated_at: ts, finished_at: 0, depends_on: dependsOn,
        claim_id: "", notified: false,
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
        { title: t.title, priority: t.priority, depends_on: t.depends_on, role: t.role });
      await this.saveTasksAndEvents(tasks, events);
      return json({ ...envelope(t), deduplicated: false }, 201);
    }
    if (url.pathname === "/api/claim") {
      const worker = body.worker || "anon";
      let caps = body.capabilities ?? body.caps;
      let w;
      try { w = await this.register(worker, body, events); }  // card fields optional
      catch (e) {
        if (e.status === 400) return json({ error: e.message }, 400);
        throw e;
      }
      if (caps == null) caps = w.capabilities || [];
      if (activeCount(tasks, worker) >= w.max_concurrency) {
        await this.saveEvents(events);
        return new Response(null, { status: 204 });  // concurrency full
      }
      const next = ready(tasks, caps)[0];
      if (!next) { await this.saveEvents(events); return new Response(null, { status: 204 }); }
      next.status = "running"; next.claimed_by = worker;
      next.claim_id = crypto.randomUUID(); next.notified = false;
      next.heartbeat_at = now(); next.updated_at = now();
      next.progress_ledger = { ...next.progress_ledger, stalled: false };
      this.record(events, "task_claimed", next.id, next.claimed_by);
      await this.saveTasksAndEvents(tasks, events);
      return json(envelopeWithUpstream(next, tasks));
    }
    if (url.pathname === "/api/maintenance/stalls") {
      if (!this.ownerAuthorized(req))
        return json({ error: "owner token required" }, 403);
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
      if (detected.length) { await this.saveTasksAndEvents(tasks, events); }
      return json({ ok: true, detected });
    }
    const actionMatch = url.pathname.match(/^\/api\/tasks\/([^/]+)\/(approve|cancel|ledger)$/);
    if (actionMatch) {
      if (!this.ownerAuthorized(req))
        return json({ error: "owner token required" }, 403);
      const t = tasks.find(x => x.id === decodeURIComponent(actionMatch[1]));
      if (!t) return json({ error: "task not found" }, 404);
      const action = actionMatch[2];
      if (action === "approve") {
        if (t.status !== "input_required")
          return json({ error: "task is not awaiting input" }, 409);
        t.status = "pending"; t.input_request = null; t.approved_at = now();
        t.claimed_by = ""; t.heartbeat_at = 0; t.claim_id = "";
        t.updated_at = now();
        t.context = (t.context || "") + `\n\nOwner response:\n${JSON.stringify(body)}`;
        this.record(events, "owner_approved", t.id, "", body);
        await this.saveTasksAndEvents(tasks, events);
        return json({ ok: true, status: t.status });
      }
      if (action === "cancel") {
        if (["done", "failed", "canceled"].includes(t.status))
          return json({ error: "task is already terminal" }, 409);
        t.status = "canceled"; t.claimed_by = ""; t.heartbeat_at = 0;
        t.claim_id = ""; t.finished_at = now(); t.updated_at = now();
        this.record(events, "task_canceled", t.id, "", {});
        this.cascade(tasks, events, t.id);
        await this.saveTasksAndEvents(tasks, events);
        return json({ ok: true, status: t.status });
      }
      // ledger: shallow-merge both ledgers (non-object is a 400, as Python)
      for (const f of ["task_ledger", "progress_ledger"])
        if (body[f] != null && !isObj(body[f]))
          return json({ error: "ledger must be an object" }, 400);
      t.task_ledger = mergeLedger(t.task_ledger, body.task_ledger);
      t.progress_ledger = mergeLedger(t.progress_ledger, body.progress_ledger);
      t.updated_at = now();
      this.record(events, "ledger_updated", t.id, "", body);
      await this.saveTasksAndEvents(tasks, events);
      return json({ ok: true, task_ledger: t.task_ledger,
                    progress_ledger: t.progress_ledger });
    }
    if (url.pathname === "/api/message") {
      const t = tasks.find(x => x.id === body.task_id);
      if (!t) return json({ ok: false }, 404);
      let deduplicated = false;
      let extraEntries = {};  // e.g. processed idempotency key, same commit
      // Only the current claim may move a running task: a late message from
      // a superseded/canceled claim must not reopen or finish the task.
      // claim_id must match the current claim's nonce, so a stale
      // attempt cannot move a task re-claimed by the same worker name.
      // The per-claim nonce is required: worker names are visible to
      // every token holder, so name alone must not forge results.
      // (Idempotent result replays are handled before this check.)
      const claimIdOk = !!body.claim_id && body.claim_id === t.claim_id;
      const isCurrentClaim = t.status === "running" && !!body.worker &&
        body.worker === t.claimed_by && claimIdOk;
      if (body.type === "heartbeat") {
        // Only the current claim refreshes the lease/progress/stall flag:
        // a superseded worker's late heartbeat is a harmless no-op.
        if (isCurrentClaim) {
          t.heartbeat_at = now(); t.updated_at = now();
          if (isObj(body.progress))
            t.progress_ledger = { ...t.progress_ledger, ...body.progress };
          if (t.progress_ledger.stalled)
            t.progress_ledger = { ...t.progress_ledger, stalled: false };
        }
      } else if (body.type === "input_required") {
        if (!isCurrentClaim) {
          this.record(events, "input_required_rejected", t.id, body.worker || "",
                      { reason: "task is not running under this worker",
                        status: t.status });
          await this.saveEvents(events);
          return json({ error: "task is not running under this worker",
                        status: t.status }, 409);
        }
        t.status = "input_required";
        t.input_request = body.input_request ?? {};
        t.claimed_by = ""; t.heartbeat_at = 0; t.claim_id = "";
        // lease released while waiting
        t.updated_at = now();
        this.record(events, "input_required", t.id, body.worker || "",
                    isObj(t.input_request) ? t.input_request
                                           : { input_request: t.input_request });
      } else if (body.type === "claim") {
        // Same rules as /api/claim and the Python hub: worker required,
        // capabilities fall back to the registered card when the field
        // is omitted (explicit [] stays empty), dependencies must be
        // done, and max_concurrency is always enforced.
        const required = t.required_capabilities || [];
        if (!body.worker) {
          this.record(events, "task_claim_rejected", t.id, "",
                      { reason: "worker_required" });
        } else {
          let w;
          try { w = await this.register(body.worker, body, events, false); }
          catch (e) {
            if (e.status === 400) return json({ error: e.message }, 400);
            throw e;
          }
          const caps = normalizeCaps(
            body.capabilities ?? body.caps ?? w.capabilities ?? []);
          const byId = new Map(tasks.map(x => [x.id, x]));
          const depsDone = repairDependsOn(t.depends_on)
            .every(d => byId.get(d)?.status === "done");
          if (!required.every(c => caps.includes(c))) {
            this.record(events, "task_claim_rejected", t.id, body.worker,
                        { required_capabilities: required });
          } else if (t.status === "running" && t.claimed_by === w.name) {
            // re-claiming own running task: harmless no-op, holds claim
          } else if (t.status !== "pending") {
            // not claimable; status reported back unchanged
          } else if (!depsDone) {
            this.record(events, "task_claim_rejected", t.id, body.worker,
                        { reason: "dependencies_unmet",
                          depends_on: repairDependsOn(t.depends_on) });
          } else if (activeCount(tasks, w.name) >= w.max_concurrency) {
            this.record(events, "task_claim_rejected", t.id, body.worker,
                        { reason: "max_concurrency" });
          } else {
            t.status = "running"; t.claimed_by = w.name;
            t.claim_id = crypto.randomUUID(); t.notified = false;
            t.heartbeat_at = now(); t.updated_at = now();
            t.progress_ledger = { ...t.progress_ledger, stalled: false };
            this.record(events, "task_claimed", t.id, t.claimed_by);
          }
        }
      } else if (body.type === "result") {
        const key = String(body.idempotency_key || "");
        const entryKey = key ? processedEntryKey(key) : "";
        const [legacyProcessed, processedEntry] = key
          ? [await this.loadLegacyProcessed(),
             await this.state.storage.get(entryKey)]
          : [[], null];
        if (key && (legacyProcessed.includes(key) ||
                    processedEntry?.key === key)) {
          // Already-accepted result: idempotent replay stays a no-op even
          // though the task is no longer running under this worker.
          deduplicated = true;
          this.record(events, "message_deduplicated", t.id, body.worker || "",
                      { deduplicated: true });
        } else if (!isCurrentClaim) {
          // Late result (canceled / requeued / another worker's claim):
          // reject without consuming the idempotency key or touching the
          // task, so dependents already cascaded to failed stay consistent.
          this.record(events, "result_rejected", t.id, body.worker || "",
                      { reason: "task is not running under this worker",
                        status: t.status });
          await this.saveEvents(events);
          return json({ error: "task is not running under this worker",
                        status: t.status }, 409);
        } else {
          const guardError = validateResult(t, body);
          if (guardError) {  // rejected: task untouched, key not consumed
            this.record(events, "result_rejected", t.id, body.worker || "",
                        { reason: guardError });
            await this.saveEvents(events);
            return json({ error: guardError }, 422);
          }
          // Normalize everything before the commit below; the idempotency
          // key rides in extraEntries so it is persisted in the same atomic
          // put as the task/event/worker writes. If that put fails, nothing
          // is stored and the caller may retry with the same key.
          if (body.artifacts) t.artifacts = mergeArtifacts(t.artifacts, body.artifacts);
          let ev;
          if (body.ok) { t.status = "done"; t.result = body.result ?? ""; t.error = ""; ev = "task_done"; }
          else {
            t.error = body.error || "worker failed"; t.retries += 1;
            const max = Number(this.env.MAX_RETRIES ?? DEFAULT_MAX_RETRIES);
            t.status = t.retries <= max ? "pending" : "failed";
            ev = t.status === "pending" ? "task_retry" : "task_failed";
            if (t.status === "pending") {  // retry: free the worker slot
              t.claimed_by = ""; t.heartbeat_at = 0; t.claim_id = "";
            }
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
                     this._pendingWorkers = workers; }
          }
          if (key) extraEntries[entryKey] =
            { key, task_id: t.id, ts: now() };
        }
      } else return json({ error: "unknown message type" }, 400);
      await this.saveTasksAndEvents(tasks, events, extraEntries);
      // Notify after the commit; a deduplicated replay re-triggers
      // delivery only when no notified record exists yet (crash between
      // commit and notify), never a second send.
      if (body.type === "result" &&
          (t.status === "done" || t.status === "failed"))
        await this.notifyOnce(t);
      const out = { ok: true, deduplicated, status: t.status };
      if (body.type === "claim" && t.status === "running" &&
          t.claimed_by === body.worker)
        out.claim_id = t.claim_id;  // only to the claimer
      return json(out);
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
