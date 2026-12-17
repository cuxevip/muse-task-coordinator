import test from "node:test";
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { CoordinatorHub } from "../src/worker.js";

function storedEvents(h) {
  return [...h.testStore.entries()]
    .filter(([key]) => String(key).startsWith("event:"))
    .map(([, value]) => value).sort((a, b) => a.seq - b.seq);
}

function makeHub() {
  const store = new Map();
  const storage = {
    get: async k => Array.isArray(k)
      ? new Map(k.filter(x => store.has(x)).map(x => [x, structuredClone(store.get(x))]))
      : structuredClone(store.get(k)),
    put: async (k, v) => {
      const entries = typeof k === "object" ? k : { [k]: v };
      if (store.failPutWhen?.(entries)) throw new Error("injected storage failure");
      for (const [key, value] of Object.entries(entries)) store.set(key, structuredClone(value));
    },
    delete: async k => { for (const key of Array.isArray(k) ? k : [k]) store.delete(key); },
    transaction: async fn => {
      const snapshot = new Map([...store].map(([k, v]) => [k, structuredClone(v)]));
      try { return await fn(storage); }
      catch (e) { store.clear(); for (const [k, v] of snapshot) store.set(k, v); throw e; }
    },
    list: async ({ prefix = "" } = {}) => new Map([...store].filter(([k]) => k.startsWith(prefix))),
  };
  const hub = new CoordinatorHub({ storage }, { ALLOW_NO_AUTH: "1" });
  hub.testStore = store;
  return hub;
}
async function request(h, path, body, method = "POST") {
  return h.fetch(new Request("https://localhost" + path, {
    method, headers: body ? { "content-type": "application/json" } : {},
    ...(body ? { body: JSON.stringify(body) } : {})
  }));
}

async function createParkedTask(h) {
  const created = await (await request(h, "/api/tasks", {
    title: "authorized site task", prompt: "visit example.com"
  })).json();
  const tid = created.task.id;
  const claim = await (await request(h, "/api/claim", { worker: "muse-2" })).json();
  await request(h, "/api/message", { type: "input_required", task_id: tid,
    worker: "muse-2", claim_id: claim.task.claim_id,
    input_request: { question: "allow example.com" } });
  await request(h, "/api/auth-requests", { site: "example.com",
    worker: "muse-2", task_id: tid });
  return tid;
}

test("auth approval journal replays after task commit failure and is idempotent", async () => {
  const h = makeHub();
  const tid = await createParkedTask(h);
  h.testStore.failPutWhen = entries => Object.hasOwn(entries, "tasks");
  await assert.rejects(
    request(h, "/api/auth-requests/approve", { sites: ["example.com"] }),
    /injected storage failure/);
  assert.equal((await h.testStore.get("auth-approval-journal")).length, 1);

  h.testStore.failPutWhen = null;
  // The auth queue read is the replay trigger after a runtime restart.
  const listed = await request(h, "/api/auth-requests", null, "GET");
  assert.equal(listed.status, 200);
  const tasks = await h.testStore.get("tasks");
  const task = tasks.find(x => x.id === tid);
  assert.equal(task.status, "pending");
  assert.ok(task.approved_at);
  assert.equal((task.context.match(/\[auth-approval:/g) || []).length, 1);
  assert.deepEqual(await h.testStore.get("auth-approval-journal"), []);
  const reqs = await h.testStore.get("auth-requests");
  assert.equal(reqs.find(x => x.site === "example.com").status, "approved");

  await request(h, "/api/auth-requests/approve", { sites: ["example.com"] });
  const after = (await h.testStore.get("tasks")).find(x => x.id === tid);
  assert.equal((after.context.match(/\[auth-approval:/g) || []).length, 1);
  const events = storedEvents(h);
  assert.ok(events.some(e => e.type === "auth_requested"));
  assert.ok(events.some(e => e.type === "auth_approved"));
  assert.ok(events.some(e => e.type === "task_resumed" &&
    e.task_id === tid && e.detail.approval_id));
});

test("fresh busy/executing worker protects stale long task; offline worker is parked", async () => {
  const h = makeHub();
  const created = await (await request(h, "/api/tasks", {
    title: "long task", prompt: "run child process"
  })).json();
  const tid = created.task.id;
  await request(h, "/api/claim", { worker: "muse-2" });
  let tasks = await h.testStore.get("tasks");
  let task = tasks.find(x => x.id === tid);
  task.heartbeat_at = 0; task.updated_at = 1;
  h.testStore.set("tasks", structuredClone(tasks));
  let workers = await h.testStore.get("workers");
  workers["muse-2"].last_seen = Date.now() / 1000 - 30;
  workers["muse-2"].meta = { busy: true, executing: true, executing_task: tid };
  h.testStore.set("workers", structuredClone(workers));
  await request(h, "/api/tasks", null, "GET");
  tasks = await h.testStore.get("tasks");
  task = tasks.find(x => x.id === tid);
  assert.equal(task.status, "running");

  workers = await h.testStore.get("workers");
  workers["muse-2"].last_seen = Date.now() / 1000 - 300;
  h.testStore.set("workers", structuredClone(workers));
  await request(h, "/api/tasks", null, "GET");
  tasks = await h.testStore.get("tasks");
  task = tasks.find(x => x.id === tid);
  assert.equal(task.status, "input_required");
  assert.equal(task.input_request.parked_stale, true);
});


test("fresh member heartbeat prevents generic lease reap of long child process", async () => {
  const h = makeHub();
  const created = await (await request(h, "/api/tasks", {
    title: "long child", prompt: "wait without task progress"
  })).json();
  const tid = created.task.id;
  await request(h, "/api/claim", { worker: "muse-2" });
  let tasks = await h.testStore.get("tasks");
  const task = tasks.find(x => x.id === tid);
  task.heartbeat_at = Date.now() / 1000 - 600;
  task.updated_at = task.heartbeat_at;
  h.testStore.set("tasks", structuredClone(tasks));
  let workers = await h.testStore.get("workers");
  workers["muse-2"].last_seen = Date.now() / 1000 - 30;
  workers["muse-2"].meta = { busy: true, executing: true, executing_task: tid };
  h.testStore.set("workers", structuredClone(workers));
  await request(h, "/api/tasks", null, "GET");
  tasks = await h.testStore.get("tasks");
  assert.equal(tasks.find(x => x.id === tid).status, "running");

  workers["muse-2"].last_seen = Date.now() / 1000 - 300;
  h.testStore.set("workers", structuredClone(workers));
  await request(h, "/api/tasks", null, "GET");
  tasks = await h.testStore.get("tasks");
  assert.equal(tasks.find(x => x.id === tid).status, "pending");
});


test("client-config publishes approved-site list and stable SHA-256 version", async () => {
  const h = makeHub();
  h.testStore.set("allow-sites-approved", ["z.example", "a.example", "a.example"]);
  const cfg = await (await request(h, "/api/client-config", null, "GET")).json();
  assert.deepEqual(cfg.approved_sites, ["a.example", "z.example"]);
  assert.equal(cfg.approved_sites_version, createHash("sha256")
    .update(JSON.stringify(["a.example", "z.example"])).digest("hex"));
  const again = await (await request(h, "/api/client-config", null, "GET")).json();
  assert.equal(again.approved_sites_version, cfg.approved_sites_version);
});

test("already-approved auth request emits auth_requested audit event", async () => {
  const h = makeHub();
  h.testStore.set("allow-sites-approved", ["example.com"]);
  const r = await request(h, "/api/auth-requests", {
    site: "example.com", worker: "muse-2", task_id: "task-123"
  });
  assert.equal(r.status, 200);
  const events = storedEvents(h);
  const ev = events.find(e => e.type === "auth_requested");
  assert.ok(ev);
  assert.equal(ev.task_id, "task-123");
  assert.equal(ev.detail.site, "example.com");
  assert.equal(ev.detail.already_approved, true);
});
