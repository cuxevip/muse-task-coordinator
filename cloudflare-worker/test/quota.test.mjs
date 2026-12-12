import test from "node:test";
import assert from "node:assert/strict";
import { CoordinatorHub } from "../src/worker.js";
function hub() {
  const store = new Map();
  const storage = {
    get: async k => structuredClone(store.get(k)),
    put: async (k, v) => { for (const [key, val] of Object.entries(
      typeof k === "object" ? k : { [k]: v })) store.set(key, structuredClone(val)); },
    delete: async k => { for (const key of [].concat(k)) store.delete(key); },
    list: async ({ prefix = "" } = {}) => new Map([...store.entries()]
      .filter(([k]) => k.startsWith(prefix)).map(([k, v]) => [k, structuredClone(v)])),
  };
  return new CoordinatorHub({ storage }, { ALLOW_NO_AUTH: "1" });
}
const post = (h, path, body) => h.fetch(new Request("https://localhost" + path, {
  method: "POST", headers: { "content-type": "application/json" },
  body: JSON.stringify(body) }));
test("weekly free quota: high first, low/zero yield, order reported", async () => {
  const h = hub();
  for (const [worker, pct] of [["low", 10], ["high", 90], ["zero", 0]])
    assert.equal((await post(h, "/api/workers", { worker,
      capabilities: ["coding"], weekly_free_quota_percent: pct })).status, 201);
  assert.equal((await post(h, "/api/workers", { worker: "bad",
    weekly_free_quota_percent: "80" })).status, 400);
  await post(h, "/api/tasks", { title: "A", prompt: "p",
    required_capabilities: ["coding"] });
  assert.equal((await post(h, "/api/claim", { worker: "low" })).status, 204);
  assert.equal((await post(h, "/api/claim", { worker: "zero" })).status, 204);
  const claim = await (await post(h, "/api/claim", { worker: "high" })).json();
  assert.equal(claim.task.title, "A"); assert.equal(claim.task.status, "running");
  const workers = (await (await h.fetch(
    new Request("https://localhost/api/workers"))).json()).workers;
  assert.deepEqual(workers.map(w => [w.name, w.quota_tier, w.dispatch_rank]),
    [["high", "high", 1], ["low", "low", 2], ["zero", "exhausted", 3]]);
  const summary = await (await h.fetch(
    new Request("https://localhost/api/summary"))).json();
  assert.equal(summary.workers.dispatch_order[0].name, "high");
});
