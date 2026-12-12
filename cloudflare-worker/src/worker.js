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
const MAX_TASKS = 10000, MAX_WORKERS = 256;
// SQLite-backed Durable Objects cap one key+value pair at 2 MB. The
// active task list is a single "tasks" value, so unarchive must
// budget the serialized active set against this before committing
// (JSON UTF-8 bytes are the storable-size estimate; the key counts).
const DO_KEY_VALUE_MAX_BYTES = 2000000;
const ACTIVE_TASKS_MAX_BYTES = DO_KEY_VALUE_MAX_BYTES - "tasks".length;
const serializedBytes = (v) =>
  new TextEncoder().encode(JSON.stringify(v)).length;
const MAX_ARTIFACTS = 100;  // unique artifact references per task (after dedup)
const MAX_ARTIFACT_NAME = 500, MAX_ARTIFACT_URL = 4096;
const PRIORITY_MIN = -1000, PRIORITY_MAX = 1000;
const RATE_LIMIT_PER_MIN = 1200, RATE_LIMIT_CREATE_PER_MIN = 600;
const WORKER_NAME_RE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/;
const validWorkerName = (n) => typeof n === "string" && WORKER_NAME_RE.test(n);
// ===== 配置区结束 =====
const VERSION = "0.7.0";

const SEC_HEADERS = { "cache-control": "no-store",
  "x-content-type-options": "nosniff", "x-frame-options": "DENY",
  "referrer-policy": "no-referrer" };
const json = (obj, status = 200) => new Response(JSON.stringify(obj), {
  status, headers: { "content-type": "application/json; charset=utf-8",
                     ...SEC_HEADERS },
});
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const now = () => Date.now() / 1000;
const uid = () => crypto.randomUUID().replaceAll("-", "");  // full UUID: no birthday collisions
const isObj = (v) => !!v && typeof v === "object" && !Array.isArray(v);
const displayText = (v) => typeof v === "string" ? v : v == null ? "" : JSON.stringify(v);

// Artifact references: strings or {name,url|ref|path} -> [{name,url,kind?}], deduped.
// Shared field-length validation for create and result-merge: a new
// reference with name > 500 or url > 4096 is rejected (throws) before
// anything is stored or any idempotency key is consumed. Lengths are
// Unicode code points (Python len parity), not UTF-16 code units: a
// 251-character non-BMP name is 502 UTF-16 units but within the cap.
// recover=true is only for legacy stored rows predating the limits:
// over-long fields are preserved verbatim -- the limits gate new
// references only, and clipping a stored URL would destroy it.
const exceedsCodePoints = (s, cap) =>
  s.length > cap && [...s].length > cap;
function normalizeArtifacts(list, recover = false) {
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
    if (!recover && (exceedsCodePoints(name, MAX_ARTIFACT_NAME) ||
                     exceedsCodePoints(url, MAX_ARTIFACT_URL)))
      throw new Error("artifact name/url too long");
    const key = name + "\0" + url;
    if (seen.has(key)) continue;
    seen.add(key);
    out.push(kind ? { name, url, kind } : { name, url });
  }
  return out;
}
// Result merge: stored references are kept verbatim (recover), only
// the incoming references are length-validated; dedup spans both.
function mergeArtifacts(existing, incoming) {
  const out = normalizeArtifacts(existing, true);
  const seen = new Set(out.map(a => a.name + "\0" + a.url));
  for (const a of normalizeArtifacts(incoming)) {
    const key = a.name + "\0" + a.url;
    if (seen.has(key)) continue;
    seen.add(key);
    out.push(a);
  }
  return out;
}
// The input_request object a message will actually store, normalized
// BEFORE any credential scan: a dict input_request wins as-is, a bare
// string becomes {question}, anything else (missing/non-dict) falls
// back to the legacy top-level question. The exact-token precheck,
// the full pattern scan, storage and the event trace must all use
// this one object -- scanning the raw fields both misses the legacy
// question and false-positives on discarded values (Python parity).
// A question that is present but not text is a controlled 400
// (never coerced via String(...), which would store garbage like
// "[object Object]"), whether it is the legacy top-level question
// or a dict input_request's own question field. A missing/null
// question keeps the empty default (an explicit null inside a dict
// is stored as "", other dict fields are preserved, and a missing
// dict question stays missing, matching Python), and a top-level
// question discarded by a dict/string input_request is not
// validated at all.
function normalizeInputRequest(body) {
  const req = body?.input_request;
  if (isObj(req)) {
    if (!("question" in req)) return req;
    if (req.question == null) return { ...req, question: "" };
    if (typeof req.question !== "string") {
      const e = new Error("question must be a string");
      e.status = 400;
      throw e;
    }
    return req;
  }
  if (typeof req === "string") return { question: req };
  const question = body?.question;
  if (question == null) return { question: "" };
  if (typeof question !== "string") {
    const e = new Error("question must be a string");
    e.status = 400;
    throw e;
  }
  return { question };
}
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
// Archive maintenance request fields (Python archive_terminal /
// unarchive_tasks validation): limit is an integer in
// [1, MAX_TASKS]; omitted and explicit null are the same Python
// None and take the 1000 default, while 0, fractions and strings
// are rejected. task_ids a list of at most MAX_TASKS non-empty id
// strings, deduped in order.
function parseArchiveLimit(v) {
  if (v == null) return Math.min(1000, MAX_TASKS);
  if (!Number.isInteger(v) || v < 1 || v > MAX_TASKS) {
    const e = new Error(`limit must be between 1 and ${MAX_TASKS}`);
    e.status = 400;
    throw e;
  }
  return v;
}
function parseTaskIds(v) {
  if (!Array.isArray(v) || v.length > MAX_TASKS ||
      v.some(id => typeof id !== "string" || !id)) {
    const e = new Error("task_ids must be a list of task ids");
    e.status = 400;
    throw e;
  }
  return [...new Set(v)];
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
  // Legacy rows written before the artifact limits existed keep
  // every stored reference verbatim (dedup only -- no truncation to
  // the count cap, no clipping of an over-long name/url): the limits
  // gate new tasks and newly added references, never the stored
  // list, so a legacy 101st reference survives load, envelope,
  // summary and every later save.
  t.artifacts = normalizeArtifacts(t.artifacts, true);
  t.required_capabilities = t.required_capabilities || [];
  t.claim_id = t.claim_id || "";
  // Legacy tasks predate created_by: an ABSENT field (stored back as
  // null once normalized) is the legacy marker, distinct from an
  // explicitly empty creator, which round-trips as "" and never
  // migrates -- the same distinction the Python store makes between
  // a missing created_by column and an explicit empty value. Only
  // the create path migrates the marker, and only to the operator
  // scope authorized to create in the current deployment mode
  // (shared while still in shared-token mode, owner in owner mode,
  // anon in loopback no-auth mode) when that principal replays the
  // idempotency key. No other principal (in particular no
  // independent worker identity, which cannot create at all) gets
  // an unscoped fallback onto the legacy key.
  t.created_by = !("created_by" in t) || t.created_by == null ? null
    : typeof t.created_by === "string" ? t.created_by : "";
  t.notified = !!t.notified;
  t.notification_recovery_pending = !!t.notification_recovery_pending;
  // Cascade-failed dependents never ran and are owed no terminal
  // notification; cascade() settles them as notified. This
  // marker (or, for legacy rows predating it, the
  // dependency_failed event) lets archive tell them from a
  // directly failed task whose notification is undelivered.
  t.cascade_failed = !!t.cascade_failed;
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

// Operator scopes authorized to create tasks in some deployment mode
// (Python parity): owner in owner/identity mode, shared in
// shared-token mode, anon in loopback no-auth mode. A legacy task
// (absent created_by marker, or created under another operator
// scope) migrates to whichever of these currently passes the create
// authorization check and replays its idempotency key.
const OPERATOR_SCOPES = ["owner", "shared", "anon"];
const TERMINAL_STATUSES = new Set(["done", "failed", "canceled"]);

// Archived terminal tasks live in per-task records (archived:<id>),
// never one ever-growing array value, and each archived task with a
// creation idempotency key leaves a tombstone record so an
// authorized replay still returns the original task instead of
// creating a duplicate. The tombstone key hashes scope+key (the raw
// key may exceed current length limits); the raw key and scope are
// stored in the value and compared exactly, so a hash collision
// cannot fake a replay. Scope is the stored created_by, with the
// legacy absent-created_by marker recorded as "" scope plus a null
// created_by in the value -- distinct from an explicitly empty
// creator, which never migrates.
const archivedTaskKey = (id) => "archived:" + id;
function createIdempotencyEntryKey(scope, key) {
  const bytes = new TextEncoder().encode(scope + "\0" + key);
  return "create-idempotency:hash:" +
    fnv64(bytes, 14695981039346656037n) +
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
  /\b(?:password|passwd|api[_-]?key|secret|access[_-]?token|auth[_-]?token|bark[_-]?key)\s*[:=]\s*['"]?[^\s'"]{8,}/i,
  /\b\d{8,10}:AA[A-Za-z0-9_-]{30,}\b/,
  /\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b/,
];
function containsSecret(value, extraSecrets = [], patterns = true) {
  const extras = extraSecrets.filter(Boolean);
  const stack = [[value, 0]];
  while (stack.length) {
    const [v, depth] = stack.pop();
    if (typeof v === "string") {
      if (patterns && SECRET_PATTERNS.some(p => p.test(v))) return true;
      if (extras.some(e => v.includes(e))) return true;
    } else if (Array.isArray(v) || (v && typeof v === "object")) {
      // Depth cap is a hard rejection, never a silent skip: a container
      // nested past the cap could hide a credential below it, so the
      // whole payload is refused (Python hub parity) instead of the
      // unscanned remainder passing as clean.
      if (depth >= 32) return true;
      if (Array.isArray(v))
        for (const item of v) stack.push([item, depth + 1]);
      else
        for (const [k, val] of Object.entries(v))
          stack.push([k, depth + 1], [val, depth + 1]);
    }
  }
  return false;
}
function validateResult(t, body) {
  if (body.artifacts != null && !Array.isArray(body.artifacts))
    return "artifacts must be an array";
  // Unique-reference cap on NEW references, checked here -- before
  // any state change or idempotency-key commit -- so a rejected
  // result leaves the task running and the key reusable. Duplicates
  // (same name+url, whether already stored or repeated in this
  // submission) do not consume slots: dedup happens inside
  // mergeArtifacts, before the count. A legacy task already storing
  // more than the cap (e.g. 101 references predating it) keeps every
  // stored reference and may submit a result that adds none; the
  // cap only refuses a merge that would grow the list past
  // max(cap, already-stored count). The same merge enforces the
  // shared name/url length limits on the incoming references only;
  // stored legacy references are preserved verbatim, never rejected
  // or clipped for exceeding limits that postdate them.
  let mergedArtifacts;
  try { mergedArtifacts = mergeArtifacts(t.artifacts, body.artifacts ?? []); }
  catch (e) { return e.message; }
  const storedCount = normalizeArtifacts(t.artifacts, true).length;
  if (mergedArtifacts.length > Math.max(MAX_ARTIFACTS, storedCount))
    return "artifacts capped at 100 references";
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
  if (containsSecret(payload))
    return "result appears to contain a credential or private key; redact it before submission";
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
  env.upstream_trusted = false;  // worker-produced text: data, not instructions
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
    created_by: t.created_by || "",
    priority: t.priority || 0, retries: t.retries || 0, result: t.result, error: t.error,
    role: t.role, expected_output: t.expected_output, acceptance: t.acceptance,
    budget: t.budget, task_ledger: t.task_ledger, progress_ledger: t.progress_ledger,
    stall_count: t.stall_count, input_request: t.input_request,
    approved_at: t.approved_at, created_at: t.created_at, updated_at: t.updated_at,
    finished_at: t.finished_at || 0,
    notified: !!t.notified,
    notification_recovery_pending: !!t.notification_recovery_pending,
    artifacts: t.artifacts || [],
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
const mdEscape = (v) => displayText(v).replace(/([\\`*_{}\[\]()#+|<>])/g, "\\$1");
function markdown(tasks) {
  const c = counts(tasks);
  const lines = [`# 任务汇总 done=${c.done} failed=${c.failed} pending=${c.pending}` +
    ` input_required=${c.input_required} canceled=${c.canceled}`, ""];
  for (const t of tasks) {
    const mark = t.status === "done" ? "✅" : t.status === "failed" ? "❌"
      : t.status === "canceled" ? "🚫" : t.status === "input_required" ? "⏸" : "⏳";
    lines.push(`## ${mark} ${mdEscape(t.title)} (${t.id})`);
    lines.push(mdEscape(t.status === "done" ? displayText(t.result)
      : t.status === "input_required" ? `等待输入: ${displayText(t.input_request)}`
      : displayText(t.error || t.status)));
    for (const a of t.artifacts || []) {
      const url = String(a.url || "");
      if (/^https?:\/\//.test(url))
        lines.push(`- 产物: [${mdEscape(a.name)}](${url.replaceAll(" ", "%20").replaceAll("(", "%28").replaceAll(")", "%29").replaceAll("<", "%3C").replaceAll(">", "%3E")})`);
      else
        lines.push(`- 产物: ${mdEscape(a.name)}` + (url ? ` (${mdEscape(url)})` : ""));
    }
    lines.push("");
  }
  return lines.join("\n");
}
const TEMPLATES = { roles: ["research", "implementation", "review", "synthesis", "general"],
  sops: [{ id: "research-implement-review", name: "Research → Implement → Review",
           steps: ["research", "implementation", "review", "synthesis"] },
         { id: "design-review", name: "Independent proposals → Review → Synthesis",
           steps: ["research", "review", "synthesis"] }] };

// Independent worker identities (v0.7): COORDINATOR_WORKER_TOKENS is a
// JSON object {name: token | {token, capabilities, max_concurrency}}.
// Each token is bound to that worker name; when configured (even as an
// empty "{}" mapping), the legacy shared COORDINATOR_TOKEN no longer
// grants access. Malformed config fails closed (500) instead of
// degrading to shared access.
const PLACEHOLDERS = new Set(["change-me", "changeme", "replace-me",
  "your-token", "your_token", "example-token", "placeholder"]);
function tokenProblem(name, value) {
  if (!value) return null;
  if (PLACEHOLDERS.has(value) || value.startsWith("change-me-") ||
      value.startsWith("replace-me-"))
    return `${name} is still the example placeholder`;
  if (value.length < 32) return `${name} is too short; use >=32 random chars`;
  return null;
}
function parseWorkerTokens(raw) {
  // Distinguish "never configured" (unset/empty: legacy shared token may
  // still apply) from a configured-but-empty mapping "{}" (identity mode
  // with every worker revoked: the shared token stays dead).
  if (raw == null || raw === "")
    return { identities: {}, error: null, configured: false };
  let obj = raw;
  if (typeof raw === "string") {
    try { obj = JSON.parse(raw); }
    catch { return { identities: {}, configured: true, error: "COORDINATOR_WORKER_TOKENS must be a JSON object" }; }
  }
  if (!isObj(obj))
    return { identities: {}, configured: true, error: "COORDINATOR_WORKER_TOKENS must be a JSON object" };
  const identities = Object.create(null), seen = new Map();
  for (const [name, specRaw] of Object.entries(obj)) {
    if (!validWorkerName(name))
      return { identities: {}, configured: true, error: `invalid worker name: ${name}` };
    const spec = typeof specRaw === "string" ? { token: specRaw } : specRaw;
    if (!isObj(spec) || typeof spec.token !== "string" || !spec.token)
      return { identities: {}, configured: true, error: `worker ${name}: missing token` };
    const problem = tokenProblem(`COORDINATOR_WORKER_TOKENS[${name}]`, spec.token);
    if (problem) return { identities: {}, configured: true, error: problem };
    if (seen.has(spec.token))
      return { identities: {}, configured: true, error: `workers ${seen.get(spec.token)} and ${name} share a token` };
    seen.set(spec.token, name);
    let caps = spec.capabilities ?? spec.caps ?? null;
    if (caps != null) {
      if (typeof caps === "string") caps = caps.split(",");
      if (!Array.isArray(caps))
        return { identities: {}, configured: true, error: `worker ${name}: capabilities must be a list` };
      caps = caps.map(c => String(c).trim()).filter(Boolean);
    }
    const mc = spec.max_concurrency ?? null;
    if (mc != null && (!Number.isInteger(mc) || mc < 1 || mc > 32))
      return { identities: {}, configured: true, error: `worker ${name}: max_concurrency must be 1-32` };
    identities[name] = { token: spec.token, capabilities: caps, max_concurrency: mc };
  }
  return { identities, error: null, configured: true };
}

/** Durable Object hub: single-writer queue, strongly consistent claims. */
export class CoordinatorHub {
  constructor(state, env) {
    this.state = state; this.env = env;
    this._persistedEventSeqs = new Set();  // seqs stored as event:<seq> records
    this._legacyEventSeqs = new Set();     // seqs still only in the old array
    this._legacyEventsPending = false;
    this._pendingWorkers = null;  // worker card write riding the next persist
    this._notifyClaims = new Set();  // in-flight terminal notifications
    this._rate = new Map();  // per-principal rate limit windows (in-memory)
  }
  async load() { return (await this.state.storage.get("tasks")) || []; }
  async loadWorkers() {
    const stored = (await this.state.storage.get("workers")) || {};
    const w = Object.create(null);  // __proto__ etc. can never pollute
    for (const [name, rec] of Object.entries(stored)) {
      if (validWorkerName(name) && isObj(rec)) { normalizeWorker(rec); w[name] = rec; }
    }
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
  async persist(events, entries = {}, deletes = []) {
    const kept = events.slice(-EVENT_LIMIT);
    const out = { ...entries };
    if (this._pendingWorkers) out.workers = this._pendingWorkers;
    for (const ev of kept)
      if (!this._persistedEventSeqs.has(ev.seq) &&
          !this._legacyEventSeqs.has(ev.seq))
        out[this.eventKey(ev.seq)] = ev;
    const outKeys = Object.keys(out);
    if ((outKeys.length > 128 || deletes.length > 128 ||
         (deletes.length && outKeys.length)) &&
        typeof this.state.storage.transaction === "function") {
      // One put()/delete() takes at most 128 pairs/keys; a big
      // cascade or archive batch can record more than that in one
      // request. Chunk inside a transaction so the commit (puts
      // plus deletes, e.g. unarchive removing archived records) is
      // still all-or-nothing.
      await this.state.storage.transaction(async txn => {
        for (let i = 0; i < outKeys.length; i += 100)
          await txn.put(Object.fromEntries(
            outKeys.slice(i, i + 100).map(k => [k, out[k]])));
        for (let i = 0; i < deletes.length; i += 100)
          await txn.delete(deletes.slice(i, i + 100));
      });
    } else {
      if (outKeys.length) await this.state.storage.put(out);
      if (deletes.length) await this.state.storage.delete(deletes);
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
  async saveTasksAndEvents(tasks, events, extra = {}, deletes = []) {
    return this.persist(events, { tasks, ...extra }, deletes);
  }
  // Pre-upgrade result-key migration. Old submissions stored their
  // idempotency key unscoped, in one of two shapes:
  //   processed:<raw> = {key: raw, task_id, ts}  (no executor)
  //   processed_keys = [raw, ...]                (no attribution)
  // Migration to the scoped (task, worker, raw) record -- and with
  // it dedup of the replay and any terminal-notification resend --
  // requires ONE piece of stored evidence binding task, executor
  // and key together: the per-key record itself must name all
  // three. Separate facts must never be combined: a record naming
  // the task plus claimed_by / the latest result event naming the
  // replaying worker does not prove the key was that worker's
  // (worker A may have submitted the keyed attempt, worker B a
  // later one), and migrating on that basis would hand A's key to
  // B and swallow B's current-claim result as a "replay". The bare
  // array binds nothing at all. Anything unverifiable returns null
  // and falls through to the normal result path: a current claim
  // applies its result and writes its own scoped record, a terminal
  // replay gets the usual 409, and the legacy record is left as-is.
  // A raw key that itself spells a full current scoped key for this
  // task+worker ("<task>\0<worker>\0<raw>") is never legacy evidence:
  // the record it resolves to is the current scoped record of that
  // inner raw key, indistinguishable in shape from a pre-upgrade
  // record, and treating it as legacy would swallow this different
  // key's submission as a replay. It falls through to normal result
  // validation instead; replaying the inner raw key itself still
  // deduplicates through its scoped record before this is reached.
  async legacyResultRecovery(t, body, rawKey) {
    const worker = body.worker || "";
    if (!worker || !rawKey) return null;
    const scopedPrefix = `${t.id}\0${worker}\0`;
    if (rawKey.startsWith(scopedPrefix) &&
        rawKey.length > scopedPrefix.length)
      return null;
    const legacyEntry =
      await this.state.storage.get(processedEntryKey(rawKey));
    if (legacyEntry?.key === rawKey && legacyEntry.task_id === t.id &&
        legacyEntry.worker === worker)
      return "legacy_record";
    return null;
  }
  // Archived-task creation replay: the tombstone left by archive
  // maintenance (see archiveTerminalTasks) lets an authorized
  // creator replaying an archived task's idempotency key -- even a
  // legacy over-long key -- get the original task back instead of a
  // duplicate. Matching mirrors the active-task rules exactly: the
  // creator's own scope always matches; an operator scope also
  // matches a task created under another operator scope or with the
  // legacy absent-created_by marker (and migrates it); an explicitly
  // empty or worker-scoped creator never matches an operator
  // replay. Caller has already passed create authorization, so an
  // independent worker identity never reaches this lookup.
  async archivedCreateReplay(creator, key) {
    if (!key) return null;
    const operator = OPERATOR_SCOPES.includes(creator);
    const scopes = operator
      ? [...new Set([creator, ...OPERATOR_SCOPES, ""])] : [creator];
    const matches = [];
    for (const scope of scopes) {
      const entryKey = createIdempotencyEntryKey(scope, key);
      const entry = await this.state.storage.get(entryKey);
      if (!entry || entry.key !== key || entry.scope !== scope ||
          !entry.task_id)
        continue;
      if (scope !== creator && entry.created_by !== null &&
          !OPERATOR_SCOPES.includes(entry.created_by))
        continue;  // explicit-empty / worker scope: no migration
      const task = await this.state.storage.get(
        archivedTaskKey(entry.task_id));
      if (!task || task.id !== entry.task_id ||
          task.idempotency_key !== key)
        continue;
      normalizeTask(task);
      if (task.created_by !== creator &&
          !(operator && (task.created_by === null ||
                         OPERATOR_SCOPES.includes(task.created_by))))
        continue;
      matches.push({ task, entry, entryKey,
                     exact: task.created_by === creator });
    }
    if (!matches.length) return null;
    // Exact scope first, then oldest task: the same precedence the
    // active-task lookup gives a scoped hit over a migration hit.
    matches.sort((a, b) => Number(b.exact) - Number(a.exact) ||
      (a.task.created_at || 0) - (b.task.created_at || 0));
    const hit = matches[0];
    hit.migrated = hit.task.created_by !== creator;
    return hit;
  }
  // Total archived-task count for maintenance responses. Kept as a
  // counter record updated in the same commit as archive/unarchive;
  // a missing counter (first use, or records seeded before it
  // existed) falls back to counting the archived:<id> records.
  async archivedTotal() {
    const stored = await this.state.storage.get("archived_count");
    if (Number.isInteger(stored) && stored >= 0) return stored;
    if (typeof this.state.storage.list === "function")
      return (await this.state.storage.list({ prefix: "archived:" })).size;
    return 0;
  }
  // Terminal-task archive maintenance (POST /api/maintenance/archive,
  // owner-authorized like the stall scan; Python archive_terminal
  // semantics): moves terminal tasks out of the active list so the
  // MAX_TASKS stored-task quota can be recovered without cancelling
  // the cap or losing history. Bulk mode archives oldest first, at
  // most `limit` (default 1000); explicit `taskIds` archives exactly
  // those, reporting per-id skip reasons. A task is never archived
  // while an active task depends on it (passes archive a chain
  // dependent-first within one call), nor while its terminal
  // notification is undelivered
  // (done/failed with notified clear -- the notified:<id> record is
  // the delivery authority -- or a recovery pending), so
  // dependency gating, upstream results and notification
  // recovery keep working. Cascade-failed dependents are the
  // exception: they never ran, no notification is sent for them,
  // and requiring the marker would retain them forever; an
  // explicit recovery-pending marker or an in-flight
  // notification still blocks them. Archived tasks are preserved
  // whole in archived:<id> records; creation idempotency
  // tombstones, result processed-key
  // records and notified:<id> records are all left in place, so
  // replays keep deduplicating after archiving, and unarchive
  // restores them. The remaining task list, archived records,
  // tombstones, counter and trace events commit in one persist
  // (chunked transaction past 128 entries).
  async archiveTerminalTasks(tasks, events, limit, taskIds) {
    const explicit = taskIds != null;
    let notifiedIds = new Set();
    if (typeof this.state.storage.list === "function") {
      const notified = await this.state.storage.list({ prefix: "notified:" });
      notifiedIds = new Set([...notified.keys()]
        .map(k => k.slice("notified:".length)));
    }
    const byId = new Map(tasks.map(t => [t.id, t]));
    const candidateIds = explicit
      ? [...taskIds]
      : tasks.filter(t => TERMINAL_STATUSES.has(t.status))
          .sort((a, b) =>
            ((a.finished_at || a.created_at) -
             (b.finished_at || b.created_at)) ||
            (a.id < b.id ? -1 : a.id > b.id ? 1 : 0))
          .map(t => t.id);
    const candidateSet = new Set(candidateIds);
    const candidateIndex = new Map(candidateIds.map((id, i) => [id, i]));
    // Legacy cascade failures predate the cascade_failed marker;
    // their dependency_failed trace event is the evidence. A
    // directly failed task has no such event, so an undelivered
    // notification still retains it.
    const cascadeFailedIds = new Set(events
      .filter(ev => ev.type === "dependency_failed")
      .map(ev => ev.task_id));
    const baseReason = (tid) => {
      const t = byId.get(tid);
      if (!t) return "missing";
      if (!TERMINAL_STATUSES.has(t.status)) return "not_terminal";
      if (t.status === "done" || t.status === "failed") {
        const cascadeFailed = t.status === "failed" &&
          (t.cascade_failed || cascadeFailedIds.has(tid));
        // Settled = notified flag or the notified:<id> delivery
        // record. A recovery-pending flag left in the stored
        // snapshot from before delivery does not unsettle it
        // (delivery is recorded outside the tasks snapshot, so
        // the flag there can lag); it only blocks while the
        // notification is genuinely undelivered.
        const settled = t.notified || notifiedIds.has(tid);
        if ((!settled && !cascadeFailed) ||
            (t.notification_recovery_pending && !settled) ||
            this._notifyClaims.has(tid))
          return "notification_pending";
      }
      return null;
    };
    // Pass semantics without O(n^2) rescans (Python archive_terminal
    // passes): a candidate archives in the pass after its last
    // candidate dependent, so its round is 1 + max(dependent
    // rounds); archive order is (round, candidate order), cut at
    // `limit`. A candidate blocked by a non-candidate active
    // dependent, a blocked candidate dependent, or a dependency
    // cycle never becomes eligible in this call.
    const unresolvedDependents = new Map(candidateIds.map(id => [id, 0]));
    const externallyBlocked = new Set();
    for (const t of tasks)
      for (const dep of repairDependsOn(t.depends_on)) {
        if (!candidateSet.has(dep)) continue;
        if (candidateSet.has(t.id))
          unresolvedDependents.set(dep,
            unresolvedDependents.get(dep) + 1);
        else
          externallyBlocked.add(dep);
      }
    const round = new Map();
    const maxDependentRound = new Map(candidateIds.map(id => [id, 0]));
    const queue = candidateIds.filter(id =>
      baseReason(id) === null && !externallyBlocked.has(id) &&
      unresolvedDependents.get(id) === 0);
    for (const id of queue) round.set(id, 1);
    for (let head = 0; head < queue.length; head++) {
      const tid = queue[head];
      for (const dep of repairDependsOn(byId.get(tid).depends_on)) {
        if (!candidateSet.has(dep)) continue;
        maxDependentRound.set(dep, Math.max(
          maxDependentRound.get(dep), round.get(tid)));
        unresolvedDependents.set(dep,
          unresolvedDependents.get(dep) - 1);
        if (unresolvedDependents.get(dep) === 0 &&
            baseReason(dep) === null && !externallyBlocked.has(dep)) {
          round.set(dep, maxDependentRound.get(dep) + 1);
          queue.push(dep);
        }
      }
    }
    const archived = [...round.keys()]
      .sort((a, b) => round.get(a) - round.get(b) ||
        candidateIndex.get(a) - candidateIndex.get(b))
      .slice(0, limit)
      .map(id => byId.get(id));
    const archivedIds = new Set(archived.map(t => t.id));
    const remaining = tasks.filter(t => !archivedIds.has(t.id));
    const skipped = Object.create(null);
    if (explicit) {
      const depended = new Set(remaining.flatMap(
        t => repairDependsOn(t.depends_on)));
      for (const tid of candidateIds) {
        if (archivedIds.has(tid)) continue;
        const t = byId.get(tid);
        if (!t)
          skipped[tid] = await this.state.storage.get(archivedTaskKey(tid))
            ? "already_archived" : "not_found";
        else if (!TERMINAL_STATUSES.has(t.status))
          skipped[tid] = "not_terminal";
        else if (depended.has(tid))
          skipped[tid] = "depended_on";
        else if (baseReason(tid) === "notification_pending")
          skipped[tid] = "notification_pending";
        else
          skipped[tid] = "limit";
      }
    }
    const retainedTerminal = remaining.filter(t =>
      TERMINAL_STATUSES.has(t.status)).length;
    let totalArchived = await this.archivedTotal();
    if (!archived.length)
      return { archived, skipped, remaining, retainedTerminal,
               totalArchived };
    const entries = {};
    const tombstoned = new Set();
    for (const t of archived) {
      this.record(events, "task_archived", t.id, "",
                  { status: t.status });
      // A pre-existing archived record for this id (duplicate active
      // copy) is the original: keep it, do not double-count.
      if (!await this.state.storage.get(archivedTaskKey(t.id))) {
        entries[archivedTaskKey(t.id)] = t;
        totalArchived += 1;
      }
      const key = t.idempotency_key || "";
      if (!key) continue;
      const scope = t.created_by ?? "";
      const entryKey = createIdempotencyEntryKey(scope, key);
      // First task archived under a scope+key keeps the tombstone;
      // a later duplicate never steals the original replay target.
      if (tombstoned.has(entryKey)) continue;
      tombstoned.add(entryKey);
      if (await this.state.storage.get(entryKey)) continue;
      entries[entryKey] = { scope, key, task_id: t.id,
        created_by: t.created_by, task_created_at: t.created_at,
        archived_at: now() };
    }
    entries.archived_count = totalArchived;
    await this.saveTasksAndEvents(remaining, events, entries);
    return { archived, skipped, remaining, retainedTerminal,
             totalArchived };
  }
  // Restore archived tasks to the active set (POST
  // /api/maintenance/unarchive; Python unarchive_tasks semantics):
  // dependency order within the batch -- a task whose dependency is
  // still archived (and not restored by this call) is skipped, so a
  // restored child never sits gated on a missing parent -- and
  // bound by both the active-task quota and the storable byte
  // size of the single active-set value, with per-id skip
  // reasons. Creation idempotency tombstones stay in place
  // either way; the archived record is
  // deleted in the same commit that restores the task.
  async unarchiveTasks(tasks, events, taskIds) {
    const activeIds = new Set(tasks.map(t => t.id));
    const archivedById = new Map();
    for (const tid of taskIds) {
      if (activeIds.has(tid)) continue;  // already active: not_archived
      const t = await this.state.storage.get(archivedTaskKey(tid));
      if (t && t.id === tid) {
        normalizeTask(t);
        archivedById.set(tid, t);
      }
    }
    // Which dependencies are currently archived outside the batch
    // (an active dependency never blocks, a missing one does not
    // either -- Python parity).
    const archivedOutside = new Set();
    for (const t of archivedById.values())
      for (const dep of repairDependsOn(t.depends_on))
        if (!activeIds.has(dep) && !archivedById.has(dep) &&
            !archivedOutside.has(dep) &&
            await this.state.storage.get(archivedTaskKey(dep)))
          archivedOutside.add(dep);
    const inputIndex = new Map(taskIds.map((id, i) => [id, i]));
    // Restore order is the shared two-hub rule (Python
    // unarchive_tasks parity): rounds by dependency depth within
    // the batch -- a task is eligible in the round after its last
    // archived batch dependency, round 1 when it has none -- and
    // input order within a round, cut at the quota/byte budget.
    // So with two slots and task_ids [A, B, C] where B depends on
    // A, both hubs restore A and C (round 1) and skip B, never A
    // then the newly-unblocked B ahead of C. Rounds are computed
    // in topological order without O(n^2) rescans; candidates
    // blocked by an archived dependency outside the batch, or in
    // a cycle, never queue.
    const unresolvedDeps = new Map();
    const dependents = new Map();
    for (const [tid, t] of archivedById) {
      const deps = repairDependsOn(t.depends_on)
        .filter(d => archivedById.has(d));
      unresolvedDeps.set(tid, deps.length);
      for (const dep of deps) {
        if (!dependents.has(dep)) dependents.set(dep, []);
        dependents.get(dep).push(tid);
      }
    }
    const blockedOutside = (t) => repairDependsOn(t.depends_on)
      .some(d => archivedOutside.has(d));
    const round = new Map(
      [...archivedById.keys()].map(id => [id, 1]));
    const queue = [...archivedById.keys()].filter(id =>
      unresolvedDeps.get(id) === 0 &&
      !blockedOutside(archivedById.get(id)));
    const queued = new Set(queue);
    for (let head = 0; head < queue.length; head++) {
      const tid = queue[head];
      for (const child of dependents.get(tid) || []) {
        round.set(child, Math.max(round.get(child),
          round.get(tid) + 1));
        unresolvedDeps.set(child, unresolvedDeps.get(child) - 1);
        if (unresolvedDeps.get(child) === 0 &&
            !blockedOutside(archivedById.get(child))) {
          queued.add(child);
          queue.push(child);
        }
      }
    }
    const restoreOrder = [...queued]
      .sort((a, b) => round.get(a) - round.get(b) ||
        inputIndex.get(a) - inputIndex.get(b));
    // Selection in restore order, bounded by BOTH the active-task
    // count quota and the storable size of the single "tasks"
    // value: restoring must never commit an active set past the
    // Durable Object key+value limit, so the serialized byte
    // budget is checked here, before any write. A candidate that
    // does not fit the byte budget is skipped with reason
    // "storage_limit" (a later, smaller independent candidate may
    // still fit); one whose batch dependency was not restored is
    // "dependency_archived"; count-quota exhaustion is "quota".
    const capacity = Math.max(0, MAX_TASKS - tasks.length);
    let activeBytes = serializedBytes(tasks);
    const restoredIds = [];
    const restoredSet = new Set();
    const skipReason = new Map();
    for (const tid of restoreOrder) {
      const t = archivedById.get(tid);
      const batchDeps = repairDependsOn(t.depends_on)
        .filter(d => archivedById.has(d));
      if (!batchDeps.every(d => restoredSet.has(d))) {
        skipReason.set(tid, "dependency_archived");
        continue;
      }
      if (restoredIds.length >= capacity) {
        skipReason.set(tid, "quota");
        continue;
      }
      const addedBytes = serializedBytes(t) +
        (tasks.length + restoredIds.length > 0 ? 1 : 0);  // comma
      if (activeBytes + addedBytes > ACTIVE_TASKS_MAX_BYTES) {
        skipReason.set(tid, "storage_limit");
        continue;
      }
      activeBytes += addedBytes;
      restoredIds.push(tid);
      restoredSet.add(tid);
    }
    const restored = restoredIds.map(id => archivedById.get(id));
    for (const t of restored)
      this.record(events, "task_unarchived", t.id, "",
                  { status: t.status });
    const stillArchived = new Set([
      ...[...archivedById.keys()].filter(id => !restoredSet.has(id)),
      ...archivedOutside]);
    const skipped = Object.create(null);
    for (const tid of taskIds) {
      if (restoredSet.has(tid)) continue;
      const t = archivedById.get(tid);
      if (!t)
        skipped[tid] = activeIds.has(tid) ? "not_archived" : "not_found";
      else if (skipReason.has(tid))
        skipped[tid] = skipReason.get(tid);
      else if (repairDependsOn(t.depends_on)
               .some(d => stillArchived.has(d)))
        skipped[tid] = "dependency_archived";
      else
        skipped[tid] = "quota";
    }
    const active = [...tasks, ...restored];
    let totalArchived = await this.archivedTotal();
    if (restored.length) {
      totalArchived = Math.max(0, totalArchived - restored.length);
      await this.saveTasksAndEvents(active, events,
        { archived_count: totalArchived },
        restored.map(t => archivedTaskKey(t.id)));
    }
    return { restored, skipped, active, totalArchived };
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
        t.cascade_failed = true;
        // No executor, no notification owed: settled as notified
        // (the same state as a hub with no channel configured),
        // so archive maintenance can retire it instead of reading
        // it as notification-pending forever (Python parity).
        t.notified = true;
        t.notification_recovery_pending = false;
        t.finished_at = now(); t.updated_at = now();
        t.claimed_by = ""; t.heartbeat_at = 0; t.claim_id = "";
        t.input_request = null;
        this.record(events, "dependency_failed", t.id, "",
          { dependency: parentId, notification: "not_required" });
        this.cascade(tasks, events, t.id);
      }
  }
  // Capability card: only fields actually provided overwrite the stored card,
  // so a bare claim never resets a registered max_concurrency / tools / tier.
  async register(name, card, events, updateCard = true) {
    if (!validWorkerName(name)) {
      const e = new Error("worker name must match [A-Za-z0-9][A-Za-z0-9._-]{0,63}");
      e.status = 400; throw e;
    }
    card = isObj(card) ? card : {};
    // Validate before touching storage so a rejected card changes nothing.
    const maxConcurrency = card.max_concurrency != null
      ? parseMaxConcurrency(card.max_concurrency) : undefined;
    const workers = await this.loadWorkers();
    const isNew = !workers[name];
    if (isNew && Object.keys(workers).length >= MAX_WORKERS) {
      const e = new Error("worker quota exceeded"); e.status = 429; throw e;
    }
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
  // True only when the webhook accepted the notification (2xx).
  // A non-2xx response (e.g. 503) or a network failure is NOT
  // delivery: the caller must leave the task un-notified so an
  // idempotent replay can recover it and archive keeps retaining
  // it. Notification failure never fails the result itself.
  async notify(task) {
    const url = this.env.NOTIFY_WEBHOOK_URL; if (!url) return false;
    try {
      const res = await fetch(url, { method: "POST",
        headers: {"content-type":"application/json"},
        body: JSON.stringify({
          event: task.status === "done" ? "task_done" : "task_failed",
          task_id: task.id, title: task.title,
          body: displayText(task.result || task.error || "").slice(0,500) }) });
      return !!res?.ok;
    } catch { return false; }
  }
  // At-least-once terminal notification without duplicates: delivery is
  // recorded in a notified:<task_id> record only AFTER notify()
  // confirms acceptance, so a crash -- or a failed send -- between
  // the result commit and delivery leaves no record and an
  // idempotent replay re-triggers it; the in-memory claim keeps
  // concurrent copies to a single send.
  async notifyOnce(task) {
    const key = "notified:" + task.id;
    if (!this.env.NOTIFY_WEBHOOK_URL) {
      // No delivery channel configured: nothing is pending, so the
      // terminal notification is settled (Python hub marks notified
      // the same way when its notifier has no channels) -- archive
      // maintenance must not retain the task forever.
      if (!task.notified &&
          !await this.state.storage.get(key))
        await this.state.storage.put(key,
          { task_id: task.id, ts: now() });
      task.notified = true;
      task.notification_recovery_pending = false;
      if (typeof this.state.storage.delete === "function")
        await this.state.storage.delete(
          "notification-recovery:" + task.id);
      return;
    }
    if (task.notified || this._notifyClaims.has(task.id)) return;
    if (await this.state.storage.get(key)) { task.notified = true; return; }
    if (this._notifyClaims.has(task.id)) return;
    this._notifyClaims.add(task.id);
    try {
      if (!await this.notify(task)) {
        // Undelivered: write no notified record and keep the flag
        // clear, so archive maintenance retains the task; leave a
        // recovery record (outside the tasks snapshot, so no
        // stale overwrite) so the executor's replay -- keyed or
        // not -- re-triggers delivery.
        task.notified = false;
        task.notification_recovery_pending = true;
        await this.state.storage.put(
          "notification-recovery:" + task.id,
          { task_id: task.id, ts: now() });
        return;
      }
      task.notified = true;
      task.notification_recovery_pending = false;
      await this.state.storage.put(key, { task_id: task.id, ts: now() });
      if (typeof this.state.storage.delete === "function")
        await this.state.storage.delete(
          "notification-recovery:" + task.id);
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
  config() {
    const { identities, error, configured: identitiesConfigured } =
      parseWorkerTokens(this.env.COORDINATOR_WORKER_TOKENS);
    const token = this.env.COORDINATOR_TOKEN;
    const owner = this.env.COORDINATOR_OWNER_TOKEN;
    const problem = error || tokenProblem("COORDINATOR_TOKEN", token) ||
      tokenProblem("COORDINATOR_OWNER_TOKEN", owner);
    const all = [token, owner].filter(Boolean)
      .concat(Object.values(identities).map(x => x.token));
    if (!problem && new Set(all).size !== all.length)
      return { identities, identitiesConfigured, token, owner,
               error: "owner/shared/worker tokens must all differ" };
    return { identities, identitiesConfigured, token, owner, error: problem };
  }
  principal(req, cfg, url) {
    // -> {role: owner|worker|shared|anon, name} or null. Independent
    // identities configured => shared token is dead (fail closed),
    // including an empty "{}" mapping: only a never-configured
    // COORDINATOR_WORKER_TOKENS leaves the legacy shared token alive.
    if (cfg.owner && this.bearerOk(req, cfg.owner))
      return { role: "owner", name: "" };
    for (const [name, spec] of Object.entries(cfg.identities))
      if (this.bearerOk(req, spec.token)) return { role: "worker", name };
    if (cfg.identitiesConfigured) return null;
    if (cfg.token && this.bearerOk(req, cfg.token))
      return { role: "shared", name: "" };
    if (!cfg.token && !cfg.owner && this.env.ALLOW_NO_AUTH === "1" &&
        ["localhost", "127.0.0.1", "[::1]", "::1"].includes(url.hostname))
      return { role: "anon", name: "" };  // loopback dev only, never workers.dev
    return null;
  }
  ownerAuthorized(principal) {
    if (!principal) return false;
    if (principal.role === "owner") return true;
    if (principal.role === "worker") return false;
    return !this.env.COORDINATOR_OWNER_TOKEN;
  }
  rateLimited(principal, req, create = false) {
    const ip = req.headers.get("cf-connecting-ip") || "";
    const who = principal.name || principal.role;
    const nowMs = Date.now();
    const check = (key, limit) => {
      const hits = (this._rate.get(key) || []).filter(t => nowMs - t < 60000);
      if (hits.length >= limit) { this._rate.set(key, hits); return true; }
      hits.push(nowMs); this._rate.set(key, hits);
      if (this._rate.size > 4096)
        for (const [k, v] of this._rate)
          if (!v.length || nowMs - v[v.length - 1] >= 60000) this._rate.delete(k);
      return false;
    };
    if (check(`${who}|${ip}`, RATE_LIMIT_PER_MIN)) return true;
    return create && check(`create|${who}|${ip}`, RATE_LIMIT_CREATE_PER_MIN);
  }
  identityGate(principal, cfg, body) {
    // Worker token: may omit worker (filled from token), never name
    // another; declared caps/concurrency clamped to assigned ceiling.
    if (principal.role !== "worker") return null;
    const name = principal.name;
    if (body.worker != null && body.worker !== "" && body.worker !== name)
      return `token is bound to worker ${name}; cannot act as ${body.worker}`;
    body.worker = name;
    const spec = cfg.identities[name];
    if (spec.capabilities != null) {
      for (const field of ["capabilities", "caps"]) {
        if (body[field] != null) {
          const declared = typeof body[field] === "string"
            ? body[field].split(",") : body[field];
          if (Array.isArray(declared))
            body[field] = declared.map(c => String(c).trim())
              .filter(c => spec.capabilities.includes(c));
        }
      }
      if (body.capabilities == null && body.caps == null)
        body.capabilities = [...spec.capabilities];
    }
    if (spec.max_concurrency != null) {
      const mc = body.max_concurrency;
      body.max_concurrency = Number.isInteger(mc)
        ? Math.min(mc, spec.max_concurrency) : spec.max_concurrency;
    }
    return null;
  }
  async fetch(req) {
    const url = new URL(req.url);
    if (req.method === "GET" && url.pathname === "/health")  // no auth, no task data
      return json({ ok: true, status: "ok", version: VERSION, ts: now() });
    const cfg = this.config();
    if (cfg.error)  // weak/duplicate/malformed tokens: fail closed
      return json({ error: "hub auth misconfigured: " + cfg.error }, 500);
    const principal = this.principal(req, cfg, url);
    if (!principal) return json({ error: "unauthorized" }, 401);
    if (this.rateLimited(principal, req,
        req.method === "POST" && url.pathname === "/api/tasks"))
      return new Response(JSON.stringify({ error: "rate limited" }),
        { status: 429, headers: { "content-type": "application/json",
          "retry-after": "60", ...SEC_HEADERS } });
    if (req.method === "GET" && url.pathname !== "/api/templates" &&
        !this.ownerAuthorized(principal))
      return json({ error: "owner token required" }, 403);
    if (req.method === "POST") {
      // CSRF / DNS-rebinding: cross-site simple requests cannot set
      // application/json; a browser Origin must match our Host.
      const ctype = (req.headers.get("content-type") || "")
        .split(";")[0].trim().toLowerCase();
      if (ctype !== "application/json")
        return json({ error: "content-type must be application/json" }, 415);
      const origin = req.headers.get("origin");
      if (origin) {
        let oh = "";
        try { oh = new URL(origin).host; } catch {}
        if (oh && oh !== (req.headers.get("host") || url.host))
          return json({ error: "cross-origin request refused" }, 403);
      }
    }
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
      if (["/api/workers", "/api/claim", "/api/message"].includes(url.pathname)) {
        const err = this.identityGate(principal, cfg, body);
        if (err) return json({ error: err }, 403);
      }
    }
    const hubSecrets = [cfg.token, cfg.owner,
      ...Object.values(cfg.identities).map(x => x.token)].filter(Boolean);
    const tasks = await this.load();
    tasks.forEach(normalizeTask);
    if (req.method === "GET" &&
        typeof this.state.storage.list === "function") {
      // notified:<id> records are the delivery authority (written after
      // notify, outside the tasks snapshot); reflect them in outputs.
      const notified = await this.state.storage.list({ prefix: "notified:" });
      const recovery = await this.state.storage.list(
        { prefix: "notification-recovery:" });
      for (const t of tasks) {
        if (notified.has("notified:" + t.id)) t.notified = true;
        if (!t.notified && recovery.has("notification-recovery:" + t.id))
          t.notification_recovery_pending = true;
      }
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
        if (e.status) return json({ error: e.message }, e.status);
        throw e;
      }
      await this.saveEvents(events);
      return json(workerDict(w, tasks), 201);
    }
    if (url.pathname === "/api/tasks") {
      if (!this.ownerAuthorized(principal))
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
        if (e.status) return json({ error: e.message }, e.status);
        throw e;
      }
      // Type/length validation (Python parity): numeric title used to
      // poison outputs, unbounded priority starved other tasks.
      for (const [f, cap] of [["title", 500], ["prompt", 200000],
          ["context", 500000], ["role", 64], ["expected_output", 10000],
          ["acceptance", 10000]]) {
        if (body[f] != null && typeof body[f] !== "string")
          return json({ error: `${f} must be a string` }, 400);
        if (body[f] && body[f].length > cap)
          return json({ error: `${f} exceeds ${cap} characters` }, 400);
      }
      if (!String(body.title || "").trim())
        return json({ error: "title is required" }, 400);
      if (body.priority != null &&
          (typeof body.priority !== "number" || !Number.isFinite(body.priority)))
        return json({ error: "priority must be a finite number" }, 400);
      // Scan every field that lands in the task envelope, not just the
      // prose ones: role/expected_output/acceptance and the required
      // capabilities (either spelling) are echoed to workers too.
      if (containsSecret({ title: body.title, prompt: body.prompt,
            context: body.context, artifacts: body.artifacts,
            role: body.role, expected_output: body.expected_output,
            acceptance: body.acceptance,
            required_capabilities: body.required_capabilities,
            caps: body.caps,
            task_ledger: body.task_ledger,
            progress_ledger: body.progress_ledger, budget: body.budget },
          hubSecrets))
        return json({ error: "task appears to contain a credential; " +
          "redact it before submission" }, 422);
      // Artifact cap before dedup/storage (Python parity): a rejected
      // create stores no task and does not consume the idempotency
      // key, so a corrected retry with the same key still creates it.
      // The cap counts unique references after dedup.
      if (body.artifacts != null && !Array.isArray(body.artifacts))
        return json({ error: "artifacts must be an array" }, 400);
      let artifacts;
      try { artifacts = normalizeArtifacts(body.artifacts); }
      catch (e) { return json({ error: e.message }, 400); }
      if (artifacts.length > MAX_ARTIFACTS)
        return json({ error: "artifacts capped at 100 references" }, 400);
      const key = String(body.idempotency_key || "");
      const creator = principal.name || principal.role;
      // Scoped to creator: guessing another creator's key neither
      // returns their envelope nor pre-claims the key. The one
      // controlled exception is the operator scope across an auth-mode
      // upgrade: a legacy task with the absent-created_by marker (or
      // one explicitly created under another operator credential --
      // owner, shared, or loopback anon) migrates to the operator
      // principal currently authorized to create when it replays the
      // key -- shared replay still hits the original task while the
      // deployment remains in shared-token mode, owner replay keeps
      // hitting it after upgrading to owner/identity mode, and anon
      // replay hits it in loopback no-auth mode. Create authorization
      // above has already refused independent worker identities, so
      // this fallback never widens worker access.
      // Stored keys match BEFORE the length limit applies: a legacy
      // task (active or archived) saved under a now-over-long key
      // (e.g. 257 characters) still replays to the original task for
      // an authorized creator; only an unmatched over-long key is a
      // 400, and it stores nothing.
      const operatorScope = OPERATOR_SCOPES.includes(creator);
      let existing = key && tasks.find(t =>
        t.idempotency_key === key && t.created_by === creator);
      let migratedCreator = false;
      if (!existing && key && operatorScope) {
        existing = tasks.find(t => t.idempotency_key === key &&
          (t.created_by === null ||
           OPERATOR_SCOPES.includes(t.created_by)));
        migratedCreator = !!existing;
      }
      if (existing) {
        if (migratedCreator) existing.created_by = creator;
        this.record(events, "task_deduplicated", existing.id, "",
          migratedCreator
            ? { deduplicated: true, migrated_creator: creator }
            : { deduplicated: true });
        // Persist tasks too so the legacy created_by migration (and any
        // other backfilled fields) lands with the dedup event.
        await this.saveTasksAndEvents(tasks, events);
        return json({ ...envelope(existing), deduplicated: true,
                      archived: false }, 200);
      }
      const archivedHit = key
        ? await this.archivedCreateReplay(creator, key) : null;
      if (archivedHit) {
        const { task: archivedTask, entry, entryKey, migrated } =
          archivedHit;
        const extra = {};
        if (migrated) {
          archivedTask.created_by = creator;
          entry.created_by = creator;
          extra[archivedTaskKey(archivedTask.id)] = archivedTask;
          extra[entryKey] = entry;
        }
        this.record(events, "task_deduplicated", archivedTask.id, "",
          migrated
            ? { deduplicated: true, archived: true,
                migrated_creator: creator }
            : { deduplicated: true, archived: true });
        await this.saveTasksAndEvents(tasks, events, extra);
        return json({ ...envelope(archivedTask), deduplicated: true,
                      archived: true }, 200);
      }
      if (exceedsCodePoints(key, 256))
        return json({ error: "idempotency_key too long" }, 400);
      // A dependency on an archived task can never be claimed
      // (claim paths search the active set only), so accepting it
      // would strand the new task pending until someone happens
      // to restore the parent. Refuse up front -- before the task
      // or its idempotency key is stored, so the corrected retry
      // after restoring works -- and say how to fix it. (A replay
      // above still returns the original task; only new creation
      // is refused. Python parity, message included.)
      for (const dep of dependsOn) {
        const archivedParent = await this.state.storage.get(
          archivedTaskKey(dep));
        if (archivedParent && archivedParent.id === dep)
          return json({ error: `depends_on references archived ` +
            `task ${dep}; restore it first (unarchive) before ` +
            "creating a dependent task",
            archived_dependency: dep }, 400);
      }
      if (tasks.length >= MAX_TASKS)
        return json({ error: "task quota exceeded" }, 429);
      const ts = now();
      let newId = uid();
      while (tasks.some(x => x.id === newId)) newId = uid();
      const t = { id: newId, title: body.title || "task", prompt: body.prompt || "",
        created_by: creator,
        status: "pending", result: "", error: "", retries: 0, created_at: ts,
        updated_at: ts, finished_at: 0, depends_on: dependsOn,
        claim_id: "", notified: false, cascade_failed: false,
        context: body.context || "",
        claimed_by: "", heartbeat_at: 0,
        priority: Math.max(PRIORITY_MIN, Math.min(PRIORITY_MAX, Math.trunc(body.priority || 0))),
        role: String(body.role || "general"),
        expected_output: String(body.expected_output || ""),
        acceptance: String(body.acceptance || ""),
        budget: body.budget ?? {},
        task_ledger: mergeLedger(defaultTaskLedger(), body.task_ledger),
        progress_ledger: mergeLedger(defaultProgressLedger(), body.progress_ledger),
        stall_count: 0, input_request: null, approved_at: null,
        idempotency_key: key, artifacts,
        required_capabilities: normalizeCaps(
          body.required_capabilities ?? body.caps) };
      tasks.push(t);
      this.record(events, "task_created", t.id, "",
        { title: t.title, priority: t.priority, depends_on: t.depends_on, role: t.role });
      await this.saveTasksAndEvents(tasks, events);
      return json({ ...envelope(t), deduplicated: false,
                    archived: false }, 201);
    }
    if (url.pathname === "/api/claim") {
      const worker = body.worker || "anon";
      let caps = body.capabilities ?? body.caps;
      // The request's max_concurrency is a per-claim ceiling only
      // (Python parity): the effective limit is
      // min(registered card, requested value, identity ceiling), so
      // a claim can tighten its own limit for this claim but never
      // raise it, and a lower requested value is not persisted.
      // Only an explicit /api/workers registration rewrites the
      // card's max_concurrency. Validate before touching the card
      // so a bad value changes nothing. (identityGate has already
      // folded any identity ceiling into body.max_concurrency; the
      // explicit identity term below keeps the min correct even for
      // a stale card above the ceiling.)
      let requestedCap;
      try {
        requestedCap = body.max_concurrency != null
          ? parseMaxConcurrency(body.max_concurrency) : Infinity;
      } catch (e) {
        if (e.status) return json({ error: e.message }, e.status);
        throw e;
      }
      const { max_concurrency: _claimCeiling, ...card } = body;
      let w;
      try { w = await this.register(worker, card, events); }  // card fields optional
      catch (e) {
        if (e.status) return json({ error: e.message }, e.status);
        throw e;
      }
      if (caps == null) caps = w.capabilities || [];
      const identityCap = cfg.identities[w.name]?.max_concurrency;
      const effectiveMaxConcurrency = Math.min(w.max_concurrency,
        requestedCap, identityCap ?? Infinity);
      if (activeCount(tasks, worker) >= effectiveMaxConcurrency) {
        await this.saveEvents(events);
        return new Response(null, { status: 204 });  // concurrency full
      }
      const next = ready(tasks, caps)[0];
      if (!next) { await this.saveEvents(events); return new Response(null, { status: 204 }); }
      next.status = "running"; next.claimed_by = worker;
      next.claim_id = crypto.randomUUID(); next.notified = false;
      next.cascade_failed = false;
      next.heartbeat_at = now(); next.updated_at = now();
      next.progress_ledger = { ...next.progress_ledger, stalled: false };
      this.record(events, "task_claimed", next.id, next.claimed_by);
      await this.saveTasksAndEvents(tasks, events);
      return json(envelopeWithUpstream(next, tasks));
    }
    if (url.pathname === "/api/maintenance/archive" ||
        url.pathname === "/api/maintenance/unarchive") {
      // Owner-authorized terminal archive/unarchive: frees and
      // restores stored-task quota (see archiveTerminalTasks /
      // unarchiveTasks for the controlled rules; Python
      // /api/maintenance/archive + /unarchive interface). Same
      // authorization as the stall maintenance scan and task
      // creation: worker identities and, when an owner token is
      // configured, shared/anon callers are refused.
      if (!this.ownerAuthorized(principal))
        return json({ error: "owner token required" }, 403);
      try {
        if (url.pathname === "/api/maintenance/archive") {
          // limit omitted or null: Python None -> default 1000
          const limit = parseArchiveLimit(body.limit);
          const taskIds = body.task_ids == null
            ? null : parseTaskIds(body.task_ids);
          const { archived, skipped, remaining, retainedTerminal,
                  totalArchived } =
            await this.archiveTerminalTasks(tasks, events, limit, taskIds);
          return json({ ok: true, archived: archived.map(t => t.id),
            skipped, active_count: remaining.length,
            archived_count: totalArchived,
            retained_terminal_count: retainedTerminal,
            remaining_count: remaining.length, total: remaining.length,
            quota: MAX_TASKS });
        }
        const taskIds = parseTaskIds(body.task_ids);
        const { restored, skipped, active, totalArchived } =
          await this.unarchiveTasks(tasks, events, taskIds);
        return json({ ok: true, restored: restored.map(t => t.id),
          skipped, active_count: active.length,
          archived_count: totalArchived,
          remaining_count: active.length, total: active.length,
          quota: MAX_TASKS });
      } catch (e) {
        if (e.status) return json({ error: e.message }, e.status);
        throw e;
      }
    }
    if (url.pathname === "/api/maintenance/stalls") {
      if (!this.ownerAuthorized(principal))
        return json({ error: "owner token required" }, 403);
      let timeout = Number(this.env.STALL_TIMEOUT_SEC ?? DEFAULT_STALL_TIMEOUT_SEC);
      if (!Number.isFinite(timeout) || timeout < 0) timeout = DEFAULT_STALL_TIMEOUT_SEC;
      const bodyTimeout = body.timeout_sec ?? body.stall_timeout_sec;
      if (bodyTimeout != null) {
        timeout = Number(bodyTimeout);
        if (!Number.isFinite(timeout) || timeout < 0 || timeout > 86400)
          return json({ error: "bad timeout" }, 400);
      }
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
      if (!this.ownerAuthorized(principal))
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
      if (containsSecret(body, hubSecrets))
        return json({ error: "ledger appears to contain a credential; redact it" }, 422);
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
      // Normalize input_request first; the precheck below, the full
      // scan in the input_required branch, storage and the event
      // trace all use this same object.
      let inputRequest = null;
      if (body.type === "input_required") {
        try { inputRequest = normalizeInputRequest(body); }
        catch (e) {  // non-text legacy question: controlled 400
          if (e.status) return json({ error: e.message }, e.status);
          throw e;
        }
      }
      if (["result", "input_required"].includes(body.type) &&
          containsSecret(body.type === "input_required"
              ? { input_request: inputRequest }
              : { result: body.result, error: body.error,
                  artifacts: body.artifacts },
            hubSecrets, false))  // exact hub token; patterns traced below
        return json({ error: "result appears to contain a credential; " +
          "redact it before submission" }, 422);
      let t = tasks.find(x => x.id === body.task_id);
      let isArchived = false;
      if (!t && typeof body.task_id === "string" && body.task_id) {
        // Archived tasks stay addressable for idempotent result
        // replays (their processed-key records were preserved) but
        // are never claimable or movable again (Python queue.get
        // parity): dedup hits return the terminal status, a direct
        // claim is rejected as archived, anything else that would
        // move the task fails the current-claim check below.
        const archivedTask = await this.state.storage.get(
          archivedTaskKey(body.task_id));
        if (archivedTask && archivedTask.id === body.task_id) {
          t = normalizeTask(archivedTask);
          isArchived = true;
        }
      }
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
          if (isObj(body.progress)) {
            // Whitelist: heartbeat must not rewrite arbitrary ledger keys.
            const prog = {};
            if (typeof body.progress.completion === "number" &&
                Number.isFinite(body.progress.completion))
              prog.completion = Math.max(0, Math.min(100, body.progress.completion));
            if (typeof body.progress.next_action === "string")
              prog.next_action = body.progress.next_action.slice(0, 500);
            t.progress_ledger = { ...t.progress_ledger, ...prog };
          }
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
        // Full credential scan (patterns + exact hub tokens + depth),
        // not just the exact-token check at the top of /api/message:
        // input_request is stored, event-traced and shown to the
        // owner, so a leaked credential in it must be refused BEFORE
        // any state change, leaving the task running under this claim
        // for a clean resubmission (Python protocol parity).
        if (containsSecret({ input_request: inputRequest }, hubSecrets)) {
          this.record(events, "input_required_rejected", t.id, body.worker || "",
                      { reason: "input_request appears to contain a credential" });
          await this.saveEvents(events);
          return json({ error: "input_request appears to contain a " +
            "credential; redact it before submission" }, 422);
        }
        t.status = "input_required";
        t.input_request = inputRequest;
        t.claimed_by = ""; t.heartbeat_at = 0; t.claim_id = "";
        // lease released while waiting
        t.updated_at = now();
        this.record(events, "input_required", t.id, body.worker || "",
                    inputRequest);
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
            if (e.status) return json({ error: e.message }, e.status);
            throw e;
          }
          const caps = normalizeCaps(
            body.capabilities ?? body.caps ?? w.capabilities ?? []);
          // Server-side ceiling: a direct claim only reads the card
          // (register updateCard=false), so the identityGate-clamped
          // body.max_concurrency never lands on it and a stale or
          // owner-registered card could exceed the identity cap.
          // Enforce min(card, identity cap, requested cap) here, as
          // /api/claim does via the card write: a caller asking for a
          // LOWER concurrency in this request (e.g. one slot for a
          // heavy task) must be honoured, and a higher request never
          // raises the ceiling. register() above already validated a
          // present max_concurrency as an integer in [1, 32].
          const identityCap = cfg.identities[w.name]?.max_concurrency;
          const requestedCap = body.max_concurrency != null
            ? parseMaxConcurrency(body.max_concurrency) : Infinity;
          const effectiveMaxConcurrency = Math.min(w.max_concurrency,
            identityCap ?? Infinity, requestedCap);
          const byId = new Map(tasks.map(x => [x.id, x]));
          const depsDone = repairDependsOn(t.depends_on)
            .every(d => byId.get(d)?.status === "done");
          if (isArchived) {
            this.record(events, "task_claim_rejected", t.id, body.worker,
                        { reason: "archived" });
          } else if (!required.every(c => caps.includes(c))) {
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
          } else if (activeCount(tasks, w.name) >= effectiveMaxConcurrency) {
            this.record(events, "task_claim_rejected", t.id, body.worker,
                        { reason: "max_concurrency" });
          } else {
            t.status = "running"; t.claimed_by = w.name;
            t.claim_id = crypto.randomUUID(); t.notified = false;
            t.cascade_failed = false;
            t.heartbeat_at = now(); t.updated_at = now();
            t.progress_ledger = { ...t.progress_ledger, stalled: false };
            this.record(events, "task_claimed", t.id, t.claimed_by);
          }
        }
      } else if (body.type === "result") {
        const rawKey = String(body.idempotency_key || "");
        if (rawKey.length > 256)
          return json({ error: "idempotency_key too long" }, 400);
        // Scoped to (task, worker): cross-task/cross-worker key reuse
        // can neither swallow a result nor replay someone else's.
        // Legacy unscoped keys are honored only through the verified
        // recovery path below, never as a global dedup set.
        const key = rawKey ? `${t.id}\0${body.worker || ""}\0${rawKey}` : "";
        const entryKey = key ? processedEntryKey(key) : "";
        const processedEntry = key
          ? await this.state.storage.get(entryKey) : null;
        const legacyRecovery = key && processedEntry?.key !== key
          ? await this.legacyResultRecovery(t, body, rawKey)
          : null;
        // Undelivered terminal notification recovery, independent
        // of any idempotency key (Python parity): a done/failed
        // task whose notification is evidenced undelivered -- the
        // stored recovery-pending marker, or the recovery record
        // a failed send leaves -- and whose executor replays a
        // result re-triggers delivery only; the payload is never
        // applied and no key is consumed or migrated. This keeps
        // a failed send (503/network) recoverable even when the
        // original result carried no key to replay, while a
        // legacy terminal task with no such evidence keeps the
        // usual 409 (claimed_by alone proves nothing).
        const notificationRecovery =
          (t.status === "done" || t.status === "failed") &&
          !t.notified && !!body.worker &&
          body.worker === t.claimed_by &&
          !await this.state.storage.get("notified:" + t.id) &&
          (t.notification_recovery_pending ||
           await this.state.storage.get(
             "notification-recovery:" + t.id));
        if (notificationRecovery &&
            !(key && (processedEntry?.key === key || legacyRecovery))) {
          deduplicated = true;
          this.record(events, "message_deduplicated", t.id,
            body.worker || "",
            { deduplicated: true, notification_recovery: true });
        } else if (key && (processedEntry?.key === key || legacyRecovery)) {
          // Already-accepted result: idempotent replay stays a no-op even
          // though the task is no longer running under this worker.
          // A verified legacy replay also migrates its key to the
          // scoped record in this same commit, and the notifyOnce
          // after the commit re-sends a terminal notification that
          // never landed before the upgrade (exactly once: the
          // notified:<id> record still gates delivery).
          deduplicated = true;
          if (legacyRecovery)
            extraEntries[entryKey] = { key, task_id: t.id,
              worker: body.worker || "", ts: now(),
              migrated_from: legacyRecovery };
          this.record(events, "message_deduplicated", t.id, body.worker || "",
                      legacyRecovery
                        ? { deduplicated: true, migrated_from: legacyRecovery }
                        : { deduplicated: true });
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
            { key, task_id: t.id, worker: body.worker || "", ts: now() };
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
