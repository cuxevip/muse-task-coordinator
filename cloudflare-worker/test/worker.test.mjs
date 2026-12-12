import test from "node:test";
import assert from "node:assert/strict";
import { CoordinatorHub } from "../src/worker.js";

function hub(env = {}) {
  const store = new Map();
  const state = { storage: {
    get: async k => store.get(k), put: async (k, v) => store.set(k, v) } };
  return new CoordinatorHub(state, env);
}
const post = (h, path, body, headers = {}) => h.fetch(new Request("https://hub" + path, {
  method: "POST", headers: { "content-type": "application/json", ...headers },
  body: JSON.stringify(body) }));

test("queue claim result dependency flow", async () => {
  const h = hub();
  const a = await (await post(h, "/api/tasks", { title: "A", prompt: "p", context: "bg" })).json();
  const b = await (await post(h, "/api/tasks", { title: "B", prompt: "p", depends_on: [a.task.id] })).json();
  const claim1 = await (await post(h, "/api/claim", { worker: "muse-2" })).json();
  assert.equal(claim1.task.id, a.task.id);
  assert.equal(claim1.task.context, "bg");
  assert.equal((await post(h, "/api/claim", { worker: "muse-3" })).status, 204); // B gated
  await post(h, "/api/message", { type: "result", task_id: a.task.id, worker: "muse-2", ok: true, result: "done" });
  const claim2 = await (await post(h, "/api/claim", { worker: "muse-3" })).json();
  assert.equal(claim2.task.id, b.task.id);
  const list = await (await h.fetch(new Request("https://hub/api/tasks"))).json();
  assert.equal(list.counts.done, 1); assert.equal(list.counts.running, 1);
});

test("auth and retry", async () => {
  const h = hub({ COORDINATOR_TOKEN: "secret-token", MAX_RETRIES: "0" });
  assert.equal((await post(h, "/api/tasks", { title: "X" })).status, 401);
  const auth = { authorization: "Bearer secret-token" };
  const x = await (await post(h, "/api/tasks", { title: "X", prompt: "p" }, auth)).json();
  await post(h, "/api/claim", { worker: "w" }, auth);
  await post(h, "/api/message", { type: "result", task_id: x.task.id, ok: false, error: "boom" }, auth);
  const list = await (await h.fetch(new Request("https://hub/api/tasks", { headers: auth }))).json();
  assert.equal(list.counts.failed, 1);
});

test("priority, registry, heartbeat requeue", async () => {
  const h = hub({ HEARTBEAT_TIMEOUT_SEC: "0" });
  await post(h, "/api/tasks", { title: "low", prompt: "p", priority: 1 });
  const high = await (await post(h, "/api/tasks", { title: "high", prompt: "p", priority: 9 })).json();
  assert.equal((await post(h, "/api/workers", { worker: "muse-2", capabilities: ["code"] })).status, 201);
  const claim = await (await post(h, "/api/claim", { worker: "muse-2" })).json();
  assert.equal(claim.task.id, high.task.id);
  const workers = await (await h.fetch(new Request("https://hub/api/workers"))).json();
  assert.equal(workers.workers[0].name, "muse-2"); assert.equal(workers.workers[0].online, true);
  await new Promise(r => setTimeout(r, 1100));
  const list = await (await h.fetch(new Request("https://hub/api/tasks"))).json();
  assert.equal(list.counts.pending, 2); assert.equal(list.counts.running, 0);
});

test("health, summary, events, idempotency, artifacts", async () => {
  const h = hub({ COORDINATOR_TOKEN: "s3cret" });
  const health = await h.fetch(new Request("https://hub/health"));  // no auth
  assert.equal(health.status, 200);
  const hj = await health.json();
  assert.equal(hj.ok, true); assert.equal(hj.version, "0.6.0");
  assert.equal((await h.fetch(new Request("https://hub/api/summary"))).status, 401);
  const auth = { authorization: "Bearer s3cret" };
  const r1 = await post(h, "/api/tasks",
    { title: "A", prompt: "p", idempotency_key: "k1" }, auth);
  const a = await r1.json();
  assert.equal(r1.status, 201); assert.equal(a.deduplicated, false);
  const r2 = await post(h, "/api/tasks",
    { title: "A", prompt: "p", idempotency_key: "k1" }, auth);
  const a2 = await r2.json();
  assert.equal(r2.status, 200); assert.equal(a2.deduplicated, true);
  assert.equal(a2.task.id, a.task.id);
  await post(h, "/api/claim", { worker: "muse-2" }, auth);
  const msg = { type: "result", task_id: a.task.id, worker: "muse-2", ok: true,
    result: "done", idempotency_key: "res-1",
    artifacts: [{ name: "报告", url: "https://example.com/r.md" },
                { name: "报告", url: "https://example.com/r.md" }] };
  assert.equal((await (await post(h, "/api/message", msg, auth)).json()).deduplicated, false);
  const dup = await (await post(h, "/api/message",
    { ...msg, ok: false, error: "boom" }, auth)).json();
  assert.equal(dup.deduplicated, true);  // retry applied once, still done
  const summary = await (await h.fetch(
    new Request("https://hub/api/summary", { headers: auth }))).json();
  assert.equal(summary.counts.done, 1); assert.equal(summary.total, 1);
  assert.equal(summary.workers.online, 1);
  assert.deepEqual(summary.tasks[0].artifacts,
    [{ name: "报告", url: "https://example.com/r.md" }]);
  assert.match(summary.markdown, /\[报告\]\(https:\/\/example\.com\/r\.md\)/);
  const events = await (await h.fetch(new Request(
    `https://hub/api/events?task_id=${a.task.id}`, { headers: auth }))).json();
  assert.deepEqual(events.events.map(e => e.type),
    ["task_created", "task_deduplicated", "task_claimed", "task_done",
     "message_deduplicated"]);
  const since = events.events.at(-2).seq;
  const tail = await (await h.fetch(new Request(
    `https://hub/api/events?since=${since}`, { headers: auth }))).json();
  assert.deepEqual(tail.events.map(e => e.type), ["message_deduplicated"]);
});

test("caps claim, state, export.md, upstream_results", async () => {
  const h = hub();
  const a = await (await post(h, "/api/tasks",
    { title: "research-task", prompt: "p", priority: 9,
      required_capabilities: ["research"] })).json();
  await post(h, "/api/tasks", { title: "any-task", prompt: "p", priority: 1 });
  // no caps: research task skipped despite higher priority
  const claim1 = await (await post(h, "/api/claim", { worker: "plain" })).json();
  assert.equal(claim1.task.title, "any-task");
  const claim2 = await (await post(h, "/api/claim",
    { worker: "scholar", caps: "research,coding" })).json();
  assert.equal(claim2.task.title, "research-task");
  assert.deepEqual(claim2.task.required_capabilities, ["research"]);
  await post(h, "/api/message", { type: "result", task_id: a.task.id,
    worker: "scholar", ok: true, result: "A-out",
    artifacts: [{ name: "r", url: "https://example.com/r" }] });
  const b = await (await post(h, "/api/tasks",
    { title: "B", prompt: "p", depends_on: [a.task.id] })).json();
  // registered caps survive claim without caps field; upstream rides along
  const claim3 = await (await post(h, "/api/claim", { worker: "scholar" })).json();
  assert.equal(claim3.task.id, b.task.id);
  assert.equal(claim3.upstream_results[a.task.id].result, "A-out");
  assert.equal(claim3.upstream_results[a.task.id].artifacts[0].name, "r");
  const state = await (await h.fetch(new Request("https://hub/api/state"))).json();
  assert.equal(state.counts.done, 1);
  assert.equal(state.tasks[a.task.id].status, "done");
  assert.equal(state.workers.scholar.online, true);
  assert.deepEqual(state.workers.scholar.capabilities, ["research", "coding"]);
  assert.ok(state.events.some(e => e.type === "task_done"));
  const exp = await h.fetch(new Request("https://hub/api/export.md"));
  assert.match(exp.headers.get("content-type"), /text\/markdown/);
  assert.match(exp.headers.get("content-disposition"), /muse-summary-report\.md/);
  const md = await exp.text();
  assert.match(md, /A-out/); assert.match(md, /\[r\]\(https:\/\/example\.com\/r\)/);
  const board = await (await h.fetch(new Request("https://hub/"))).text();
  assert.match(board, /导出汇总报告/); assert.match(board, /exportMarkdown/);
});

const get = (h, path) => h.fetch(new Request("https://hub" + path));

test("task contract fields, defaults, templates", async () => {
  const h = hub();
  const a = await (await post(h, "/api/tasks", { title: "A", prompt: "p",
    role: "review", expected_output: "findings", acceptance: "tests pass",
    budget: { max_rounds: 2 }, task_ledger: { plan: ["read"] } })).json();
  assert.equal(a.task.role, "review");
  assert.equal(a.task.expected_output, "findings");
  assert.equal(a.task.acceptance, "tests pass");
  assert.deepEqual(a.task.budget, { max_rounds: 2 });
  assert.deepEqual(a.task.task_ledger,
    { known_facts: [], unknowns: [], assumptions: [], plan: ["read"] });
  assert.deepEqual(a.task.progress_ledger,
    { completion: 0, stalled: false, next_action: "" });
  assert.equal(a.task.stall_count, 0); assert.equal(a.task.input_request, null);
  assert.equal(a.task.updated_at, a.task.created_at);
  const b = await (await post(h, "/api/tasks", { title: "B", prompt: "p" })).json();
  assert.equal(b.task.role, "general"); assert.equal(b.task.acceptance, "");
  assert.deepEqual(b.task.budget, {});
  const list = await (await get(h, "/api/tasks")).json();
  assert.equal(list.counts.input_required, 0); assert.equal(list.counts.canceled, 0);
  assert.equal(list.tasks[0].role, "review");
  const tpl = await (await get(h, "/api/templates")).json();
  assert.deepEqual(tpl.roles,
    ["research", "implementation", "review", "synthesis", "general"]);
  assert.equal(tpl.sops[0].id, "research-implement-review");
  assert.deepEqual(tpl.sops[0].steps,
    ["research", "implementation", "review", "synthesis"]);
});

test("worker capability card and claim concurrency", async () => {
  const h = hub();
  const ids = [];
  for (const title of ["A", "B", "C"])
    ids.push((await (await post(h, "/api/tasks", { title, prompt: "p" })).json()).task.id);
  const reg = await (await post(h, "/api/workers", { worker: "solo",
    capabilities: ["code"], tools: ["git", "node"], model_tier: "high",
    cost_level: "medium", max_concurrency: 1 })).json();
  assert.deepEqual(reg.tools, ["git", "node"]);
  assert.equal(reg.model_tier, "high"); assert.equal(reg.cost_level, "medium");
  assert.equal(reg.max_concurrency, 1); assert.equal(reg.active_count, 0);
  await post(h, "/api/claim", { worker: "solo" });  // bare claim keeps the card
  assert.equal((await post(h, "/api/claim", { worker: "solo" })).status, 204);
  // direct message-claim cannot bypass the concurrency cap either
  await post(h, "/api/message",
    { type: "claim", task_id: ids[1], worker: "solo" });
  const afterBypass = await (await get(h, "/api/tasks")).json();
  assert.equal(afterBypass.tasks.find(t => t.id === ids[1]).status, "pending");
  let workers = await (await get(h, "/api/workers")).json();
  const solo = workers.workers.find(w => w.name === "solo");
  assert.equal(solo.active_count, 1); assert.equal(solo.max_concurrency, 1);
  assert.deepEqual(solo.tools, ["git", "node"]);
  // a second worker with room for two takes the rest
  await post(h, "/api/workers", { worker: "duo", max_concurrency: 2 });
  assert.equal((await post(h, "/api/claim", { worker: "duo" })).status, 200);
  assert.equal((await post(h, "/api/claim", { worker: "duo" })).status, 200);
  workers = await (await get(h, "/api/workers")).json();
  assert.equal(workers.workers.find(w => w.name === "duo").active_count, 2);
  const state = await (await get(h, "/api/state")).json();
  assert.equal(state.workers.duo.active_count, 2);
  assert.equal(state.workers.duo.model_tier, "unknown");
});

test("result guardrails: acceptance, size, credentials", async () => {
  const h = hub();
  const a = await (await post(h, "/api/tasks", { title: "A", prompt: "p",
    acceptance: "tests pass" })).json();
  await post(h, "/api/claim", { worker: "w" });
  const msg = { type: "result", task_id: a.task.id, worker: "w", ok: true,
    result: "done", idempotency_key: "res-guard" };
  const noAttest = await post(h, "/api/message", msg);
  assert.equal(noAttest.status, 422);
  assert.match((await noAttest.json()).error, /acceptance_passed/);
  const big = await post(h, "/api/message",
    { ...msg, acceptance_passed: true, result: "x".repeat(51000) });
  assert.equal(big.status, 422);
  assert.match((await big.json()).error, /50 KB/);
  const leaked = await post(h, "/api/message", { ...msg, acceptance_passed: true,
    result: "token ghp_" + "A".repeat(20) });
  assert.equal(leaked.status, 422);
  assert.match((await leaked.json()).error, /credential/);
  const keyLeak = await post(h, "/api/message", { ...msg, acceptance_passed: true,
    result: "-----BEGIN " + "PRIVATE KEY-----" });
  assert.equal(keyLeak.status, 422);
  // rejections leave the task running and do not consume the idempotency key
  let list = await (await get(h, "/api/tasks")).json();
  assert.equal(list.counts.running, 1); assert.equal(list.counts.done, 0);
  const okRes = await (await post(h, "/api/message",
    { ...msg, acceptance_passed: true })).json();
  assert.equal(okRes.deduplicated, false); assert.equal(okRes.status, "done");
  const events = await (await get(h, `/api/events?task_id=${a.task.id}`)).json();
  assert.equal(events.events.filter(e => e.type === "result_rejected").length, 4);
});

test("heartbeat progress, input_required, approve resume", async () => {
  const h = hub();
  const a = await (await post(h, "/api/tasks",
    { title: "A", prompt: "p", context: "bg" })).json();
  await post(h, "/api/claim", { worker: "w" });
  await post(h, "/api/message", { type: "heartbeat", task_id: a.task.id,
    worker: "w", progress: { completion: 40, next_action: "ask owner" } });
  let list = await (await get(h, "/api/tasks")).json();
  assert.deepEqual(list.tasks[0].progress_ledger,
    { completion: 40, stalled: false, next_action: "ask owner" });
  const ask = await (await post(h, "/api/message", { type: "input_required",
    task_id: a.task.id, worker: "w",
    input_request: { question: "Proceed?" } })).json();
  assert.equal(ask.status, "input_required");
  list = await (await get(h, "/api/tasks")).json();
  assert.equal(list.counts.input_required, 1);
  assert.deepEqual(list.tasks[0].input_request, { question: "Proceed?" });
  const workers = await (await get(h, "/api/workers")).json();
  assert.equal(workers.workers[0].active_count, 0);  // lease released
  assert.equal((await post(h, "/api/claim", { worker: "w2" })).status, 204);
  const approved = await (await post(h,
    `/api/tasks/${a.task.id}/approve`, { answer: "yes" })).json();
  assert.deepEqual(approved, { ok: true, status: "pending" });
  assert.equal((await post(h, `/api/tasks/${a.task.id}/approve`, {})).status, 409);
  const claim = await (await post(h, "/api/claim", { worker: "w2" })).json();
  assert.equal(claim.task.id, a.task.id);
  assert.match(claim.task.context, /Owner response:\n\{"answer":"yes"\}/);
  assert.equal(claim.task.input_request, null);
  assert.equal((await post(h, "/api/tasks/nope/approve", {})).status, 404);
  const events = await (await get(h, `/api/events?task_id=${a.task.id}`)).json();
  assert.ok(events.events.some(e => e.type === "input_required"));
  assert.ok(events.events.some(e => e.type === "owner_approved"));
});

test("cancel cascades to dependents, ledger merge", async () => {
  const h = hub();
  const a = await (await post(h, "/api/tasks", { title: "A", prompt: "p" })).json();
  const b = await (await post(h, "/api/tasks",
    { title: "B", prompt: "p", depends_on: [a.task.id] })).json();
  const c = await (await post(h, "/api/tasks",
    { title: "C", prompt: "p", depends_on: [b.task.id] })).json();
  const ledger = await (await post(h, `/api/tasks/${a.task.id}/ledger`,
    { task_ledger: { known_facts: ["f1"] },
      progress_ledger: { completion: 10 } })).json();
  assert.equal(ledger.ok, true);
  assert.deepEqual(ledger.task_ledger.known_facts, ["f1"]);
  assert.deepEqual(ledger.task_ledger.plan, []);  // defaults survive merge
  assert.equal(ledger.progress_ledger.completion, 10);
  assert.equal(ledger.progress_ledger.next_action, "");
  assert.equal((await post(h, "/api/tasks/nope/ledger", {})).status, 404);
  const canceled = await (await post(h, `/api/tasks/${a.task.id}/cancel`, {})).json();
  assert.deepEqual(canceled, { ok: true, status: "canceled" });
  assert.equal((await post(h, `/api/tasks/${a.task.id}/cancel`, {})).status, 409);
  const list = await (await get(h, "/api/tasks")).json();
  assert.equal(list.counts.canceled, 1); assert.equal(list.counts.failed, 2);
  const byId = Object.fromEntries(list.tasks.map(t => [t.id, t]));
  assert.equal(byId[b.task.id].error, `dependency ${a.task.id} failed`);
  assert.equal(byId[c.task.id].status, "failed");
  const events = await (await get(h, "/api/events")).json();
  assert.ok(events.events.some(e => e.type === "task_canceled"));
  assert.equal(events.events.filter(e => e.type === "dependency_failed").length, 2);
  assert.ok(events.events.some(e => e.type === "ledger_updated"));
  // canceling a running task frees the worker's concurrency slot
  const d = await (await post(h, "/api/tasks", { title: "D", prompt: "p" })).json();
  await post(h, "/api/claim", { worker: "w" });
  await post(h, `/api/tasks/${d.task.id}/cancel`, {});
  const workers = await (await get(h, "/api/workers")).json();
  assert.equal(workers.workers.find(w => w.name === "w").active_count, 0);
});

test("stall detection marks once until heartbeat resumes", async () => {
  const h = hub({ STALL_TIMEOUT_SEC: "0" });
  const a = await (await post(h, "/api/tasks", { title: "A", prompt: "p" })).json();
  await post(h, "/api/claim", { worker: "w" });
  await new Promise(r => setTimeout(r, 10));
  const first = await (await post(h, "/api/maintenance/stalls", {})).json();
  assert.deepEqual(first, { ok: true, detected: [a.task.id] });
  let list = await (await get(h, "/api/tasks")).json();
  assert.equal(list.tasks[0].stall_count, 1);
  assert.equal(list.tasks[0].progress_ledger.stalled, true);
  assert.ok(list.tasks[0].progress_ledger.stall_detected_at > 0);
  const second = await (await post(h, "/api/maintenance/stalls", {})).json();
  assert.deepEqual(second.detected, []);  // already marked
  await post(h, "/api/message", { type: "heartbeat", task_id: a.task.id,
    worker: "w", progress: { completion: 50 } });
  list = await (await get(h, "/api/tasks")).json();
  assert.equal(list.tasks[0].progress_ledger.stalled, false);
  await new Promise(r => setTimeout(r, 10));
  const third = await (await post(h, "/api/maintenance/stalls", {})).json();
  assert.deepEqual(third.detected, [a.task.id]);
  list = await (await get(h, "/api/tasks")).json();
  assert.equal(list.tasks[0].stall_count, 2);
  const events = await (await get(h, "/api/events?type=stall_detected")).json();
  assert.equal(events.events.length, 2);
});

test("legacy stored tasks and workers get new-field defaults", async () => {
  const store = new Map([
    ["tasks", [{ id: "old1", title: "old", prompt: "p", status: "running",
      result: "", error: "", retries: 0, created_at: 1000, finished_at: 0,
      depends_on: [], context: "", claimed_by: "w", heartbeat_at: Date.now() / 1000,
      priority: 0, idempotency_key: "", artifacts: [], required_capabilities: [] }]],
    ["workers", { w: { name: "w", registered_at: 1000, tasks_done: 3,
      tasks_failed: 1, capabilities: ["code"], last_seen: Date.now() / 1000 } }],
  ]);
  const state = { storage: {
    get: async k => store.get(k), put: async (k, v) => store.set(k, v) } };
  const h = new CoordinatorHub(state, {});
  const list = await (await get(h, "/api/tasks")).json();
  assert.equal(list.tasks[0].role, "general");
  assert.equal(list.tasks[0].updated_at, 1000);
  assert.deepEqual(list.tasks[0].progress_ledger,
    { completion: 0, stalled: false, next_action: "" });
  const workers = await (await get(h, "/api/workers")).json();
  assert.equal(workers.workers[0].max_concurrency, 1);
  assert.deepEqual(workers.workers[0].tools, []);
  assert.equal(workers.workers[0].active_count, 1);
  assert.equal(workers.workers[0].completed_count, 3);
});
