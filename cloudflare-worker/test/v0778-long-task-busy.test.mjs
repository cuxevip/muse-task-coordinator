import test from "node:test";
import assert from "node:assert/strict";
import { CoordinatorHub } from "../src/worker.js";

// v0.7.78 long-task protection busy check (Python parity).
// Protect iff heartbeat fresh AND (busy OR executing) AND
// executing_task matches. busy=false residual id must park/reap;
// a real long task survives 60 minutes; absent signals do not
// protect.
const nowSec = () => Date.now() / 1000;
const HOUR = 3600;

function hub() {
  return new CoordinatorHub(
    { storage: { get: async () => undefined,
                 put: async () => {}, delete: async () => 0,
                 list: async () => new Map() } },
    { ALLOW_NO_AUTH: "1" });
}
function task(over = {}) {
  return { id: "t1", title: "t", prompt: "p", result: "", error: "",
    retries: 0, created_at: nowSec() - HOUR, finished_at: 0,
    depends_on: [], context: "", claimed_by: "w",
    assigned_worker: "w", claim_id: "c1",
    heartbeat_at: nowSec() - HOUR, updated_at: nowSec() - HOUR,
    priority: 0, artifacts: [], required_capabilities: [],
    status: "running", ...over };
}
function workers(meta, age = 10) {
  return { w: { name: "w", last_seen: nowSec() - age,
                meta: { executing_task: "t1", ...meta } } };
}

test("reap: busy=false residual id recycles", async () => {
  const tasks = [task()];
  assert.equal(await hub().reap(tasks, [],
    workers({ busy: false, executing: false })), true);
  assert.equal(tasks[0].status, "pending");
  assert.equal(tasks[0].claim_id, "");
});

test("reap: absent busy/executing does not protect", async () => {
  const tasks = [task()];
  await hub().reap(tasks, [], workers({}));
  assert.equal(tasks[0].status, "pending");
});

test("reap: busy=false residual executing_tasks recycles",
  async () => {
    const tasks = [task()];
    await hub().reap(tasks, [],
      workers({ busy: false, executing_tasks: ["t1"] }));
    assert.equal(tasks[0].status, "pending");
  });

test("reap: real long task survives 60 minutes", async () => {
  const tasks = [task()];
  assert.equal(await hub().reap(tasks, [],
    workers({ busy: true, executing: true })), false);
  assert.equal(tasks[0].status, "running");
});

test("reap: executing=true alone protects (OR)", async () => {
  const tasks = [task()];
  assert.equal(await hub().reap(tasks, [],
    workers({ busy: false, executing: true })), false);
  assert.equal(tasks[0].status, "running");
});

test("reap: busy=true alone protects (OR)", async () => {
  const tasks = [task()];
  assert.equal(await hub().reap(tasks, [],
    workers({ busy: true, executing: false })), false);
  assert.equal(tasks[0].status, "running");
});

test("reap: executing_tasks list protects concurrent task",
  async () => {
    const tasks = [task()];
    const w = workers({ busy: true, executing_task: "other",
                        executing_tasks: ["other", "t1"] });
    assert.equal(await hub().reap(tasks, [], w), false);
    assert.equal(tasks[0].status, "running");
  });

test("reap: offline member does not protect", async () => {
  const tasks = [task()];
  await hub().reap(tasks, [],
    workers({ busy: true, executing: true }, HOUR));
  assert.equal(tasks[0].status, "pending");
});

test("park: busy=false residual id parks", () => {
  const tasks = [task()];
  assert.equal(
    hub().requeueStaleWakes(tasks, [],
      workers({ busy: false, executing: false })),
    true);
  assert.equal(tasks[0].status, "input_required");
  assert.equal(tasks[0].input_request.parked_stale, true);
});

test("park: real long task not parked at 60 minutes", () => {
  const tasks = [task()];
  assert.equal(
    hub().requeueStaleWakes(tasks, [],
      workers({ busy: true, executing: true })),
    false);
  assert.equal(tasks[0].status, "running");
});

test("park: offline member parks", () => {
  const tasks = [task()];
  hub().requeueStaleWakes(tasks, [],
    workers({ busy: true, executing: true }, HOUR));
  assert.equal(tasks[0].status, "input_required");
});
