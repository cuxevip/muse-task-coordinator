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
