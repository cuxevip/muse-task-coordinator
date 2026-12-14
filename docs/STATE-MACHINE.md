# Task state machine / 任务状态机

Methods borrowed (not code) from BullMQ / Celery / Temporal / LangGraph
and Gas Town / Beads: named-queue routing, atomic claim, lease fencing,
idempotent events, backoff, human-in-the-loop pause.

借鉴方法（不抄代码）：BullMQ/Celery/Temporal/LangGraph 与
Gas Town/Beads——命名队列路由、原子领取、租约 fencing、事件幂等、
退避、人工暂停。

## States / 状态

`pending -> running -> done | failed`
`running -> input_required -> pending` (owner approve / 主人批准)
`pending|running|input_required -> canceled`
Empty-prompt legacy tasks are `quarantined: true`: visible, never
claimable, owner repairs via approve `{prompt}` or cancels.
空 prompt 旧任务 `quarantined: true`：可见、不可领，主人补
prompt 或取消。

## Rules / 规矩

- Directed routing is a hard server-side check on
  `assigned_worker`/`target_worker`/`designated_worker`/`assignee`
  (and legacy `worker:<name>` folded at create). Identity comes
  only from the token; declared `worker:<other>` is stripped,
  `worker:<self>` is kept through the capability ceiling.
  定向是服务端硬校验；身份只取 Token。
- Claim is atomic (single-writer Durable Object / queue lock);
  `claim_id` is the lease fencing nonce — heartbeat, result and
  input_required must present the current nonce, stale attempts
  cannot move a re-claimed task.
  原子领取；`claim_id` 是租约 fencing，旧尝试动不了新租约。
- `input_required` is an independent pause: not claimable, lease
  released, only owner approve returns it to `pending` (second
  approve is 409). Same-reason repeats within 30 min update
  state/events without re-notifying (Bark/webhook dedup).
  input_required 独立暂停不可领；同因 30 分钟通知去重。
- Result events are idempotent, scoped to (task, worker).
  Claim 204 carries `Retry-After: 5` as a backoff hint.
  结果事件幂等；领取 204 带退避提示。
- Envelope carries `designated_worker` and `authorized`:
  dispatch is authorization, approval state travels with work.
  信封带定向与授权状态，派活即授权。
