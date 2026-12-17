// v0.7.77 auth transaction (GPT round-3 P1-01/P1-02/P2-03).
// Same scenario group as tests/test_auth_transaction.py:
// member task parked input_required -> central approve ->
// re-claim authorized=true; crash left in approving -> first
// request scan resumes; repeat approve never re-appends
// context; auth_requested/auth_approved/task_resumed events
// all present with the shared detail shape.
import test from "node:test";
import assert from "node:assert/strict";
import { CoordinatorHub } from "../src/worker.js";

function makeState(store) {
  return { storage: {
    get: async k => Array.isArray(k)
      ? new Map(k.filter(x => store.has(x))
          .map(x => [x, structuredClone(store.get(x))]))
      : structuredClone(store.get(k)),
    put: async (k, v) => {
      const e = typeof k === "object" ? k : { [k]: v };
      for (const [a, b] of Object.entries(e))
        store.set(a, structuredClone(b));
    },
    delete: async k => {
      let n = 0;
      for (const x of (Array.isArray(k) ? k : [k]))
        if (store.delete(x)) n++;
      return n;
    },
    list: async ({ prefix = "", reverse = false, limit = null,
                   end = null } = {}) => {
      let e = [...store.entries()]
        .filter(([k]) => k.startsWith(prefix) &&
          (end == null || k < end))
        .sort(([a], [b]) => a < b ? -1 : a > b ? 1 : 0);
      if (reverse) e.reverse();
      if (limit != null) e = e.slice(0, limit);
      return new Map(e.map(([k, v]) => [k, structuredClone(v)]));
    },
    transaction: async fn => fn(makeState(store).storage),
  } };
}
const OWNER = "owner-token-0123456789abcdef0123456789";
const W2 = "worker2-token-0123456789abcdef01234";
function hub(store = new Map()) {
  const h = new CoordinatorHub(makeState(store), {
    COORDINATOR_OWNER_TOKEN: OWNER,
    COORDINATOR_WORKER_TOKENS: JSON.stringify({
      "muse-2": { token: W2 } }) });
  h.store = store;
  return h;
}
async function post(h, path, body, tok) {
  return h.fetch(new Request("https://x" + path, {
    method: "POST",
    headers: { "content-type": "application/json",
      "cf-connecting-ip": "203.0.113.7",
      ...(tok ? { authorization: "Bearer " + tok } : {}) },
    body: JSON.stringify(body) }));
}
async function get(h, path, tok) {
  return h.fetch(new Request("https://x" + path,
    { headers: tok ? { authorization: "Bearer " + tok } : {} }));
}
async function parkedMemberTask(h) {
  // Task creation is owner-only; a member-originated task is
  // created_by=<member> with approved_at=null (unauthorized
  // until the owner approves) -- seed that durable shape.
  let r = await post(h, "/api/tasks",
    { title: "open site", prompt: "fetch https://example.com",
      assigned_worker: "muse-2" }, OWNER);
  assert.equal(r.status, 201);
  const tid = (await r.json()).task.id;
  const seeded = h.store.get("tasks");
  seeded.find(t => t.id === tid).created_by = "muse-2";
  seeded.find(t => t.id === tid).approved_at = null;
  h.store.set("tasks", seeded);
  r = await post(h, "/api/claim", { worker: "muse-2" }, W2);
  assert.equal(r.status, 200);
  const claim = await r.json();
  assert.equal(claim.task.id, tid);
  assert.equal(claim.task.authorized, false);
  r = await post(h, "/api/message",
    { type: "input_required", task_id: tid, worker: "muse-2",
      claim_id: claim.task.claim_id,
      input_request: { reason: "authorization card" } }, W2);
  assert.equal(r.status, 200);
  return tid;
}
async function events(h) {
  const r = await get(h, "/api/events?limit=100", OWNER);
  assert.equal(r.status, 200);
  return (await r.json()).events;
}

test("parked -> approve -> re-claim authorized, events", async () => {
  const h = hub();
  const tid = await parkedMemberTask(h);
  let r = await post(h, "/api/auth-requests",
    { site: "https://example.com/x", worker: "muse-2",
      task_id: tid }, W2);
  assert.equal(r.status, 200);
  assert.equal((await r.json()).already_approved, false);
  r = await post(h, "/api/auth-requests/approve",
    { all_pending: true }, OWNER);
  assert.equal(r.status, 200);
  const body = await r.json();
  assert.deepEqual(body.approved_sites, ["example.com"]);
  assert.deepEqual(body.resumed_task_ids, [tid]);
  const task = h.store.get("tasks").find(t => t.id === tid);
  assert.equal(task.status, "pending");
  assert.ok(task.approved_at != null);
  r = await get(h, "/api/auth-requests", W2);
  const rec = (await r.json()).requests[0];
  assert.equal(rec.status, "approved");
  assert.deepEqual(rec.task_ids, [tid]); // GPT journal record shape
  r = await post(h, "/api/claim", { worker: "muse-2" }, W2);
  assert.equal(r.status, 200);
  const env = await r.json();
  assert.equal(env.task.id, tid);
  assert.equal(env.task.authorized, true);
  assert.equal(env.task.authorization.authorized, true);
  const evs = await events(h);
  const byType = t => evs.filter(e => e.type === t);
  assert.equal(byType("auth_requested")[0].detail.site, "example.com");
  assert.equal(byType("auth_requested")[0].detail.already_approved, false);
  assert.ok(byType("auth_requested")[0].detail.request_id
    .startsWith("auth-req:example.com:"));
  assert.equal(byType("auth_requested")[0].task_id, tid);
  assert.equal(byType("task_resumed")[0].task_id, tid);
  assert.equal(byType("task_resumed")[0].detail.site, "example.com");
  assert.deepEqual(byType("auth_approved")[0].detail.sites,
    ["example.com"]);
  assert.deepEqual(byType("auth_approved")[0].detail.resumed, [tid]);
});

test("repeat approve: no duplicate context or events", async () => {
  const h = hub();
  const tid = await parkedMemberTask(h);
  await post(h, "/api/auth-requests",
    { site: "example.com", worker: "muse-2", task_id: tid }, W2);
  await post(h, "/api/auth-requests/approve",
    { sites: ["example.com"] }, OWNER);
  const ctx = h.store.get("tasks").find(t => t.id === tid).context;
  assert.equal(ctx.split("Owner response:").length - 1, 1);
  const r = await post(h, "/api/auth-requests/approve",
    { sites: ["example.com"] }, OWNER);
  assert.equal(r.status, 200);
  assert.deepEqual((await r.json()).resumed_task_ids, []); // idempotent
  assert.equal(
    h.store.get("tasks").find(t => t.id === tid).context, ctx);
  const types = (await events(h)).map(e => e.type);
  for (const t of ["task_resumed", "auth_approved",
                   "owner_approved"])
    assert.equal(types.filter(x => x === t).length, 1, t);
  const r2 = await post(h, "/api/auth-requests",
    { site: "example.com", worker: "muse-2", task_id: tid }, W2);
  assert.equal((await r2.json()).already_approved, true);
});

test("crash in approving: first-request scan resumes", async () => {
  const store = new Map();
  const h = hub(store);
  const tid = await parkedMemberTask(h);
  await post(h, "/api/auth-requests",
    { site: "example.com", worker: "muse-2", task_id: tid }, W2);
  // Approving commit landed, then the process died before the
  // resume step: seed exactly that durable state.
  const reqs = store.get("auth-requests");
  reqs[0].status = "approving";
  reqs[0].approved_at = Date.now() / 1000;
  reqs[0].resume_task_ids = [tid];
  reqs[0].resumed_task_ids = [];
  reqs[0].settled_task_ids = [];
  store.set("auth-requests", reqs);
  store.set("allow-sites-approved", ["example.com"]);
  // Restart: cold instance over the same storage.
  const h2 = hub(store);
  const r = await get(h2, "/api/auth-requests", W2);
  assert.equal(r.status, 200);
  assert.equal((await r.json()).requests[0].status, "approved");
  const task = store.get("tasks").find(t => t.id === tid);
  assert.equal(task.status, "pending");
  assert.ok(task.approved_at != null);
  assert.equal(task.context.split("Owner response:").length - 1, 1);
  const types = (await events(h2)).map(e => e.type);
  assert.ok(types.includes("task_resumed"));
  assert.ok(types.includes("auth_approved"));
  const claim = await post(h2, "/api/claim",
    { worker: "muse-2" }, W2);
  assert.equal(claim.status, 200);
  assert.equal((await claim.json()).task.authorized, true);
});
