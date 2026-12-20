import test from "node:test";
import assert from "node:assert/strict";
import { CoordinatorHub } from "../src/worker.js";

// v0.7.62 audit remediation (Worker parity with Python tests).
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
    list: async ({ prefix = "" } = {}) =>
      new Map([...store.entries()]
        .filter(([k]) => k.startsWith(prefix))
        .map(([k, v]) => [k, structuredClone(v)])),
    transaction: async fn => fn(makeState(store).storage),
  } };
}
const OWNER = "owner-token-0123456789abcdef0123456789";
const W2 = "worker2-token-0123456789abcdef01234";
const W3 = "worker3-token-0123456789abcdef01234";
const SHARED = "shared-token-0123456789abcdef0123456";
function hub(env = {}) {
  const store = new Map();
  const h = new CoordinatorHub(makeState(store),
    { COORDINATOR_OWNER_TOKEN: OWNER, ...env });
  h.store = store;
  return h;
}
const envHub = () => hub({ COORDINATOR_WORKER_TOKENS: JSON.stringify({
  "muse-2": { token: W2 }, "muse-3": { token: W3 } }) });
async function post(h, path, body, tok) {
  return h.fetch(new Request("https://x" + path, {
    method: "POST",
    headers: { "content-type": "application/json",
      "cf-connecting-ip": "203.0.113.7",
      ...(tok ? { authorization: "Bearer " + tok } : {}) },
    body: JSON.stringify(body) }));
}
async function get(h, path, tok, headers = {}) {
  return h.fetch(new Request("https://x" + path,
    { headers: { ...headers,
      ...(tok ? { authorization: "Bearer " + tok } : {}) } }));
}

test("HSTS + unauthenticated GET / json 401", async () => {
  const h = envHub();
  const health = await get(h, "/health");
  assert.match(health.headers.get("strict-transport-security"),
    /max-age=31536000/);
  const root = await get(h, "/", null, { accept: "application/json" });
  assert.equal(root.status, 401);
});

test("worker cannot speak as owner; claim idempotency replays",
  async () => {
    const h = envHub();
    assert.equal((await post(h, "/api/chat",
      { from: "owner", to: "all", text: "x" }, W2)).status, 403);
    for (const title of ["first", "second"])
      assert.equal((await post(h, "/api/tasks",
        { title, prompt: "do " + title,
          assigned_worker: "muse-2", acceptance: "evidence" },
        OWNER)).status, 201);
    const body = { worker: "muse-2", capabilities: [],
      claim_idempotency_key: "poll-test-12345678" };
    const t1 = await (await post(h, "/api/claim", body, W2)).json();
    const t2 = await (await post(h, "/api/claim", body, W2)).json();
    assert.equal(t1.task.id, t2.task.id);
    assert.equal(t1.task.claim_id, t2.task.claim_id);
    assert.match(t1.task.authorization.task_hash, /^[0-9a-f]{64}$/);
    assert.equal(t1.task.authorization.acceptance_present, true);
    const t3 = await (await post(h, "/api/claim",
      { ...body, claim_idempotency_key: "poll-test-87654321" },
      W2)).json();
    assert.notEqual(t3.task.id, t1.task.id);
  });

test("concurrent same-key claims replay one lease", async () => {
  const h = envHub();
  for (const title of ["first", "second"])
    assert.equal((await post(h, "/api/tasks", {
      title, prompt: "do " + title, assigned_worker: "muse-2",
      acceptance: "evidence" }, OWNER)).status, 201);
  const body = { worker: "muse-2", capabilities: [],
    claim_idempotency_key: "poll-concurrent-1234" };
  const [r1, r2] = await Promise.all([
    post(h, "/api/claim", body, W2), post(h, "/api/claim", body, W2) ]);
  assert.equal(r1.status, 200); assert.equal(r2.status, 200);
  const [a, b] = await Promise.all([r1.json(), r2.json()]);
  assert.equal(a.task.id, b.task.id);
  assert.equal(a.task.claim_id, b.task.claim_id);
  const tasks = await (await get(h, "/api/tasks", OWNER)).json();
  assert.equal(tasks.tasks.filter(t => t.status === "running").length, 1);
});

test("stale owner wake: pending requeues, input_required never (v0.7.84)", () => {
  const h = envHub();
  const base = { id: "wake-1", context: "owner_chat_wake msg=abc",
    updated_at: Date.now() / 1000 - 181,
    created_at: Date.now() / 1000 - 300, retries: 0,
    assigned_worker: "muse-2", claimed_by: "muse-2",
    claim_id: "old", input_request: { question: "need input" } };
  const parked = { ...base, status: "input_required" };
  const events = [];
  assert.equal(h.requeueStaleWakes([parked], events), false);
  assert.equal(parked.status, "input_required");
  const t = { ...base, status: "pending" };
  assert.equal(h.requeueStaleWakes([t], events), true);
  assert.equal(t.status, "pending"); assert.equal(t.retries, 1);
  assert.equal(t.claim_id, ""); assert.equal(t.input_request, null);
  assert.equal(events.some(e => e.type === "wake_requeued"), true);
});

test("enrolled token carries expiry; shared cannot impersonate",
  async () => {
    const h = hub({ COORDINATOR_TOKEN: SHARED });
    const code = await (await post(h, "/api/enroll/codes",
      { worker: "muse-2" }, OWNER)).json();
    const redeemed = await (await post(h, "/api/enroll",
      { code: code.code, worker: "muse-2" })).json();
    assert.ok(redeemed.token);
    const me = await (await get(h, "/api/whoami",
      redeemed.token)).json();
    assert.ok(me.token_expires > Date.now() / 1000 + 86400 * 179);
    assert.equal((await post(h, "/api/chat",
      { from: "muse-2", to: "all", text: "x" }, SHARED)).status, 403);
    assert.equal((await post(h, "/api/claim",
      { worker: "muse-2" }, SHARED)).status, 403);
  });

test("subset message narrows file audience", async () => {
  const h = envHub();
  const up = await h.fetch(new Request(
    "https://x/api/files?name=a.txt&to=all", {
      method: "POST", body: "secret-body",
      headers: { "content-type": "text/plain",
        authorization: "Bearer " + OWNER } }));
  assert.equal(up.status, 201);
  const fid = (await up.json()).file.id;
  assert.equal((await post(h, "/api/chat",
    { from: "owner", recipients: ["muse-2"], text: "for you",
      file_ids: [fid] }, OWNER)).status, 201);
  assert.equal((await get(h, "/api/files/" + fid, W2)).status, 200);
  assert.equal((await get(h, "/api/files/" + fid, W3)).status, 403);
});
