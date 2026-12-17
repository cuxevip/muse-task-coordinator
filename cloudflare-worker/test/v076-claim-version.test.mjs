import test from "node:test";
import assert from "node:assert/strict";
import { CoordinatorHub } from "../src/worker.js";

// v0.7.77: claim long-poll reloads the task list only when
// the tasks change version moved; wait cap unified at 25s.
function makeState(store, counter) {
  return { storage: {
    get: async k => {
      if (k === "tasks") counter.tasksGets++;
      return Array.isArray(k)
        ? new Map(k.filter(x => store.has(x))
            .map(x => [x, structuredClone(store.get(x))]))
        : structuredClone(store.get(k));
    },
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
    transaction: async fn => fn(makeState(store, counter).storage),
  } };
}
const OWNER = "owner-token-0123456789abcdef0123456789";
const W2 = "worker2-token-0123456789abcdef01234";
function hub() {
  const store = new Map();
  const counter = { tasksGets: 0 };
  const h = new CoordinatorHub(makeState(store, counter), {
    COORDINATOR_OWNER_TOKEN: OWNER,
    COORDINATOR_WORKER_TOKENS: JSON.stringify({
      "muse-2": { token: W2 } }) });
  h.store = store;
  h.counter = counter;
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
const sleep = ms => new Promise(r => setTimeout(r, ms));

test("claim wait: no change, no repeated full tasks load",
  async () => {
    const h = hub();
    const claim = post(h, "/api/claim",
      { worker: "muse-2", capabilities: ["coding"], wait: 5 }, W2);
    await sleep(300);  // claim is inside the wait loop now
    const before = h.counter.tasksGets;
    const r = await claim;
    assert.equal(r.status, 204);
    // First wait check reloads once (snapshot version unknown);
    // later 2s passes with an unchanged version must not load.
    assert.ok(h.counter.tasksGets - before <= 1,
      `tasks loaded ${h.counter.tasksGets - before} times in wait`);
  });

test("claim wait: task created mid-wait is claimed", async () => {
  const h = hub();
  const claim = post(h, "/api/claim",
    { worker: "muse-2", capabilities: ["coding"], wait: 10 }, W2);
  await sleep(2500);  // past the first (empty) reload
  const created = await post(h, "/api/tasks",
    { title: "mid-wait", prompt: "do it",
      assigned_worker: "muse-2" }, OWNER);
  assert.equal(created.status, 201);
  const r = await claim;
  assert.equal(r.status, 200);
  const body = await r.json();
  assert.equal(body.task.title, "mid-wait");
});
