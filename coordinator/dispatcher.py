# ===== 配置区（按需修改）=====
MAX_PARALLEL = 4          # 同时并行的子代理数
POLL_INTERVAL_SEC = 0.05  # 队列轮询间隔
# ===== 配置区结束 =====
import threading, time, uuid
from concurrent.futures import ThreadPoolExecutor
from .queue import (TaskStatus, MAX_RETRIES, TERMINAL_STATUSES,
                    merge_artifacts, normalize_lone_surrogates,
                    legacy_capability_labels, _deepcopy_value)
from .protocol import validate_result
from .notify import (deliver_task_finished_detailed,
                     notifier_has_custom_entry)

class Dispatcher:
    """Dispatch ready tasks to worker callables in parallel.

    worker(task) -> str result, or {"result":..,"artifacts":[{name,url}],
    "acceptance_passed":true}. Plug in a Muse subagent spawner,
    an API call, or any callable. Retries failed tasks up to MAX_RETRIES.

    Local results pass the same guardrails as /api/message results
    (acceptance attestation, 50 KB cap, credential patterns) before
    anything is stored, so a remote adapter cannot smuggle a credential
    into artifacts/result/error. A task canceled (or otherwise taken
    over) while the worker ran is never overwritten by the late outcome.
    """
    def __init__(self, queue, worker, max_parallel=MAX_PARALLEL, store=None, notifier=None):
        self.queue=queue; self.worker=worker; self.max_parallel=max_parallel; self.store=store; self.notifier=notifier
    def _persist(self):
        if not self.store: return
        # Capture unpersisted notification completions and partial
        # channel acks BEFORE the save; only those the save
        # actually held are forgotten when it commits (a failed
        # save keeps them tracked so a later retry re-saves
        # instead of skipping the task / re-sending a channel).
        pending=list(self.queue.notification_unpersisted())
        channel_pending=self.queue.notification_channel_unpersisted()
        self.store.save(self.queue)
        self.queue.mark_notifications_persisted(pending)
        self.queue.mark_notification_channels_persisted(channel_pending)
    def _still_mine_locked(self, task, claim_id):
        return (task.status==TaskStatus.RUNNING
                and task.claimed_by=="dispatcher"
                and getattr(task,"claim_id","")==claim_id)
    def _commit_failure_locked(self, task, error):
        task.error=normalize_lone_surrogates(str(error))
        task.retries+=1
        task.status=TaskStatus.PENDING if task.retries<=MAX_RETRIES else TaskStatus.FAILED
        task.quota_yield_since=0.0  # terminal/retry: clear
        task.finished_at=task.updated_at=time.time()
        if task.status==TaskStatus.PENDING:
            task.claimed_by=""; task.heartbeat_at=0.0; task.claim_id=""
        self.queue.record_event(
            "task_retry" if task.status==TaskStatus.PENDING else "task_failed",
            task.id, worker="dispatcher",
            detail={"retries":task.retries,"error":task.error})
        if task.status==TaskStatus.FAILED:
            self.queue.cascade_failed(task.id)
    def _run_one(self, task):
        claim_id=uuid.uuid4().hex
        with self.queue._lock:
            if task.status!=TaskStatus.PENDING:
                return  # canceled/claimed between ready() and dispatch
            if legacy_capability_labels(task):
                return  # blocked pending owner label migration
            task.status=TaskStatus.RUNNING; task.heartbeat_at=time.time()
            task.updated_at=task.heartbeat_at
            task.claimed_by="dispatcher"; task.claim_id=claim_id
            task.quota_yield_since=0.0  # claimed: clear
            task.notified=False
            task.notification_recovery_pending=False  # new attempt
            task.notification_delivered_channels=[]
            self.queue._notification_unpersisted.pop(task.id, None)
            self.queue._notification_channel_unpersisted.pop(task.id, None)
            self.queue.record_event("task_claimed", task.id, worker="dispatcher")
        committed_terminal=False
        try:
            out=self.worker(task)
            if isinstance(out, dict):
                msg={"ok":True,
                     "result":out.get("result")
                         if out.get("result") is not None else "",
                     "error":"","artifacts":out.get("artifacts") or [],
                     "acceptance_passed":out.get("acceptance_passed")}
            else:
                msg={"ok":True,
                     "result":out if out is not None else "",
                     "error":"","artifacts":[],
                     "acceptance_passed":None}
            # Guard before mutating: a rejected payload (credential-shaped
            # artifact, oversize, missing acceptance attestation) counts
            # as a bounded failure, never as stored output.
            reason=validate_result(task, msg)
            with self.queue._lock:
                if not self._still_mine_locked(task, claim_id):
                    return  # canceled/superseded mid-run: keep that state
                if reason:
                    self._commit_failure_locked(task, reason)
                else:
                    # Compute the merged artifacts BEFORE writing
                    # result/status: a merge rejection (over the
                    # 100-reference cap, over-long name/url) is a
                    # bounded failure, and the rejected result must
                    # never be stored on the task first.
                    try:
                        merged=merge_artifacts(
                            getattr(task,"artifacts",[]), msg["artifacts"]) \
                            if msg["artifacts"] else \
                            getattr(task,"artifacts",[])
                    except ValueError as e:
                        self._commit_failure_locked(task, str(e))
                    else:
                        # validate_result rewrote msg to the
                        # stored JS form and proved it
                        # serializes bindably before this
                        # terminal transition commits.
                        task.result=_deepcopy_value(msg["result"])
                        task.error=""
                        task.artifacts=merged
                        task.status=TaskStatus.DONE
                        task.quota_yield_since=0.0
                        task.finished_at=task.updated_at=time.time()
                        self.queue.record_event("task_done", task.id, worker="dispatcher",
                            detail={"artifacts":len(getattr(task,"artifacts",[]) or [])})
                committed_terminal=task.status in (TaskStatus.DONE, TaskStatus.FAILED)
        except Exception as e:
            # Exception text is stored as the task error and shown on the
            # board/report: run it through the same credential/size guard.
            error=str(e)
            if validate_result(task, {"ok":False,"result":"","error":error,
                                      "artifacts":[]}):
                error="worker failed (error redacted by result guardrail)"
            with self.queue._lock:
                if not self._still_mine_locked(task, claim_id):
                    return
                self._commit_failure_locked(task, error)
                committed_terminal=task.status==TaskStatus.FAILED
        finally:
            self._persist()
            if committed_terminal:
                snap=self.queue.claim_notification(task.id)
                if snap is not None:
                    if not self.notifier:
                        # No channel configured: nothing is pending,
                        # settle it so archive maintenance is not
                        # blocked forever (Worker parity).
                        self.queue.complete_notification(
                            task.id, outcome="settled_no_channel")
                    else:
                        try:
                            outcome=deliver_task_finished_detailed(
                                self.notifier, snap)
                        except Exception:
                            self.queue.fail_notification(
                                task.id,
                                getattr(snap,
                                        "notification_delivered_channels",
                                        []))
                            self._persist()
                            raise
                        if outcome["settled"]:
                            self.queue.complete_notification(
                                task.id,
                                outcome["delivered_channels"],
                                outcome="delivered"
                                if outcome["sent"] else
                                "settled_no_channel"
                                if not outcome.get("configured")
                                and not notifier_has_custom_entry(
                                    self.notifier)
                                and not outcome["delivered_channels"]
                                else "settled")
                        else:
                            # Some configured channel still owed:
                            # record the delivered ones (a retry
                            # skips them), never settle `notified`.
                            self.queue.fail_notification(
                                task.id,
                                outcome["delivered_channels"])
                    self._persist()
    def _resolve_blocked(self):
        """Pending tasks exist but none is ready and nothing is running
        in this dispatcher. Returns True when run_all should stop.

        Dependents of failed/canceled/missing parents fail (cascade).
        Tasks blocked only by a parent awaiting owner input (or running
        under an external worker) stay pending -- approval can still
        unblock them, so they are not a deadlock. A pure pending cycle
        can never run and fails explicitly.
        """
        with self.queue._lock:
            by_id={t.id:t for t in self.queue.all()}
            pending=[t for t in by_id.values() if t.status==TaskStatus.PENDING]
            if not pending: return True
            doomed=[t for t in pending if any(
                d not in by_id or (by_id[d].status in TERMINAL_STATUSES
                                   and by_id[d].status!=TaskStatus.DONE)
                for d in (t.depends_on or []))]
            if doomed:
                for t in doomed:
                    t.status=TaskStatus.FAILED; t.error="dependency failed"
                    t.quota_yield_since=0.0
                    t.finished_at=t.updated_at=time.time()
                    t.claimed_by=""; t.heartbeat_at=0.0; t.claim_id=""
                    # No executor, no notification owed (cascade
                    # rule in queue.cascade_failed): settled, so
                    # archive maintenance can retire it.
                    t.notified=True; t.notification_recovery_pending=False
                    t.notification_delivered_channels=[]
                    self.queue.record_event("task_failed", t.id,
                        detail={"error":"dependency failed",
                                "notification":"not_required"})
                for t in doomed:
                    self.queue.cascade_failed(t.id)
                return False  # re-evaluate: more may now be doomed/ready
            def blocked_by_wait(t, seen=None):
                seen=seen or set()
                for d in t.depends_on or []:
                    dep=by_id.get(d)
                    if dep is None or d in seen: continue
                    seen.add(d)
                    if dep.status in (TaskStatus.INPUT_REQUIRED, TaskStatus.RUNNING):
                        return True
                    if dep.status==TaskStatus.PENDING and (
                            legacy_capability_labels(dep)
                            or (getattr(dep,"assigned_worker","") or "")
                            or blocked_by_wait(dep, seen)):
                        return True
                return False
            # A legacy-labelled task waits on owner migration,
            # like input_required waits on the owner: leave it
            # (and its dependents) pending, never fail it as a
            # dependency cycle.
            if any(legacy_capability_labels(t) for t in pending):
                return True
            # Directed tasks wait on their named external worker,
            # like input_required waits on the owner.
            if any(getattr(t,"assigned_worker","") for t in pending):
                return True
            if any(blocked_by_wait(t) for t in pending):
                return True  # waiting on owner/external worker, not dead
            for t in pending:  # dependency cycle among pending tasks
                t.status=TaskStatus.FAILED; t.error="dependency cycle"
                t.quota_yield_since=0.0
                t.finished_at=t.updated_at=time.time()
                t.claimed_by=""; t.heartbeat_at=0.0; t.claim_id=""
                t.notified=True; t.notification_recovery_pending=False
                t.notification_delivered_channels=[]
                self.queue.record_event("task_failed", t.id,
                    detail={"error":"dependency cycle",
                            "notification":"not_required"})
            return True
    def run_all(self, timeout=3600):
        """Run until no pending/running tasks remain. Returns counts.

        Tasks waiting on owner input (and their dependents) are left
        pending and reported in the counts instead of being failed.
        """
        deadline=time.time()+timeout
        with ThreadPoolExecutor(max_workers=self.max_parallel) as pool:
            futures={}
            while time.time()<deadline:
                for t in self.queue.ready():
                    if getattr(t,"assigned_worker",""):
                        continue  # directed: only the named worker runs it
                    if t.id not in futures:
                        futures[t.id]=pool.submit(self._run_one,t)
                futures={k:v for k,v in futures.items() if not v.done()}
                counts=self.queue.counts()
                if counts["pending"]==0 and counts["running"]==0:
                    break
                if not futures and counts["pending"]>0 and not self.queue.ready():
                    if self._resolve_blocked():
                        break
                    continue
                time.sleep(POLL_INTERVAL_SEC)
        return self.queue.counts()
