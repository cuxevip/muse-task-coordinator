# ===== 配置区（按需修改）=====
MAX_RETRIES = 2
HEARTBEAT_TIMEOUT_SEC = 300  # running task with older heartbeat is requeued
STALL_TIMEOUT_SEC = 900      # running task with no update this long is stalled
WORKER_ONLINE_SEC = 120
EVENT_LIMIT = 10000          # append-only trace kept in memory / store
# ===== 配置区结束 =====
import copy, json, threading, time, uuid
from dataclasses import dataclass, field
from enum import Enum

class TaskStatus(Enum):
    PENDING="pending"; RUNNING="running"; DONE="done"; FAILED="failed"
    INPUT_REQUIRED="input_required"; CANCELED="canceled"

TERMINAL_STATUSES=(TaskStatus.DONE, TaskStatus.FAILED, TaskStatus.CANCELED)

def default_task_ledger():
    return {"known_facts":[],"unknowns":[],"assumptions":[],"plan":[]}
def default_progress_ledger():
    return {"completion":0,"stalled":False,"next_action":""}
def normalize_ledger(ledger, default):
    """Ledger dict merged over defaults; non-dict is a caller error."""
    if ledger is None: return default()
    if not isinstance(ledger, dict): raise ValueError("ledger must be an object")
    return {**default(), **ledger}
def normalize_budget(budget):
    if budget is None: return {}
    if not isinstance(budget, dict): raise ValueError("budget must be an object")
    return dict(budget)

def normalize_artifacts(artifacts):
    """Normalize artifact references to [{name, url, kind?}], deduped.

    Accepts strings (path/URL) or dicts with name/url (ref/path as url alias).
    Large results stay outside the message body; only references travel.
    """
    out=[]; seen=set()
    for item in artifacts or []:
        if isinstance(item, str):
            name=url=item.strip()
        elif isinstance(item, dict):
            url=str(item.get("url") or item.get("ref") or item.get("path") or "").strip()
            name=str(item.get("name") or url).strip()
        else:
            continue
        if not name and not url: continue
        name=name or url
        if (name,url) in seen: continue
        seen.add((name,url))
        entry={"name":name,"url":url}
        if isinstance(item, dict) and item.get("kind"): entry["kind"]=str(item["kind"])
        out.append(entry)
    return out

def merge_artifacts(existing, new):
    return normalize_artifacts(list(existing or [])+list(new or []))

def normalize_capabilities(caps):
    """Accept list or comma string -> deduped capability labels."""
    if isinstance(caps, str): caps=caps.split(",")
    if caps is not None and not isinstance(caps, (list, tuple, set)):
        raise ValueError("capabilities must be a list or comma string")
    out=[]; seen=set()
    for c in caps or []:
        c=str(c).strip()
        if c and c not in seen: seen.add(c); out.append(c)
    return out

def normalize_depends_on(depends_on):
    """Validate depends_on -> deduped list of task-id strings.

    Anything else (a bare id string, a number, non-string items) is a
    caller error raised before the task or its idempotency key is stored,
    so a corrected retry with the same key can still create the task.
    """
    if depends_on is None: return []
    if not isinstance(depends_on, (list, tuple)):
        raise ValueError("depends_on must be a list of task ids")
    out=[]; seen=set()
    for dep in depends_on:
        if not isinstance(dep, str) or not dep.strip():
            raise ValueError("depends_on must be a list of task ids")
        dep=dep.strip()
        if dep not in seen: seen.add(dep); out.append(dep)
    return out

def repair_depends_on(value):
    """Legacy stored depends_on -> (kept_ids, dropped_count).

    Rows written before validation may mix a valid parent id with junk
    (numbers, nulls). Keep every valid parent so the child stays gated
    until that parent finishes; dropping the whole list would silently
    un-gate it. A bare string id is kept as a single dependency.
    """
    if value is None: return [], 0
    if isinstance(value, str):
        return ([value.strip()], 0) if value.strip() else ([], 1)
    if not isinstance(value, (list, tuple)): return [], 1
    out=[]; seen=set(); dropped=0
    for dep in value:
        if isinstance(dep, str) and dep.strip():
            dep=dep.strip()
            if dep not in seen: seen.add(dep); out.append(dep)
        else:
            dropped+=1
    return out, dropped

@dataclass
class Task:
    title: str
    prompt: str
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    status: TaskStatus = TaskStatus.PENDING
    result: str = ""
    error: str = ""
    retries: int = 0
    created_at: float = field(default_factory=time.time)
    finished_at: float = 0.0
    depends_on: list = field(default_factory=list)
    context: str = ""        # self-contained background for collaborators
    claimed_by: str = ""
    heartbeat_at: float = 0.0
    priority: int = 0  # higher runs first; ties break by created_at
    idempotency_key: str = ""  # same key re-submitted returns this task
    artifacts: list = field(default_factory=list)  # [{name,url}] references
    required_capabilities: list = field(default_factory=list)  # claim needs all
    role: str = "general"          # research/implementation/review/synthesis/...
    expected_output: str = ""      # what a good result looks like
    acceptance: str = ""           # criteria; ok result must attest acceptance_passed
    budget: dict = field(default_factory=dict)  # e.g. {"tokens":..,"seconds":..}
    task_ledger: dict = field(default_factory=default_task_ledger)
    progress_ledger: dict = field(default_factory=default_progress_ledger)
    stall_count: int = 0
    input_request: dict = None     # set while status == input_required
    updated_at: float = field(default_factory=time.time)
    claim_id: str = ""      # nonce of the current claim; stale attempts differ
    notified: bool = False  # terminal notification delivered (at-least-once)

class TaskQueue:
    """Thread-safe task queue with dependency gating, event trace, dedup."""
    def __init__(self):
        self._tasks={}; self._workers={}; self._lock=threading.RLock()
        self._events=[]; self._event_seq=0
        self._idem={}          # idempotency_key -> task_id
        self._processed=set()  # processed message idempotency keys
        self._notification_claims=set()  # in-flight terminal notifications

    # ---- event trace (append-only) ----
    def record_event(self, type, task_id="", worker="", detail=None):
        with self._lock:
            self._event_seq+=1
            ev={"seq":self._event_seq,"ts":time.time(),"type":type,
                "task_id":task_id or "","worker":worker or "","detail":dict(detail or {})}
            self._events.append(ev)
            if len(self._events)>EVENT_LIMIT: del self._events[:len(self._events)-EVENT_LIMIT]
            return dict(ev)
    def events(self, task_id=None, type=None, since=0, limit=100):
        limit=max(1,min(int(limit or 100),1000))
        with self._lock:
            evs=[dict(e) for e in self._events
                 if e["seq"]>int(since or 0)
                 and (not task_id or e["task_id"]==task_id)
                 and (not type or e["type"]==type)]
        return evs[-limit:]

    # ---- idempotent messages ----
    def mark_processed(self, key):
        """True if key is new (caller should apply), False if duplicate."""
        if not key: return True
        with self._lock:
            if key in self._processed: return False
            self._processed.add(key); return True
    def was_processed(self, key):
        with self._lock: return bool(key) and key in self._processed

    def add(self, title, prompt, depends_on=None, context="", priority=0,
            idempotency_key="", artifacts=None, required_capabilities=None,
            role="general", expected_output="", acceptance="", budget=None,
            task_ledger=None, progress_ledger=None, stall_count=0,
            input_request=None):
        key=str(idempotency_key or "")
        # Validate/normalize every field before storing anything: a bad
        # depends_on (or ledger/budget) must not leave a task or consume
        # the idempotency key, so a corrected retry can still create it.
        deps=normalize_depends_on(depends_on)
        fields=dict(depends_on=deps, context=context, priority=int(priority),
               idempotency_key=key, artifacts=normalize_artifacts(artifacts),
               required_capabilities=normalize_capabilities(required_capabilities),
               role=str(role or "general"), expected_output=str(expected_output or ""),
               acceptance=str(acceptance or ""), budget=normalize_budget(budget),
               task_ledger=normalize_ledger(task_ledger, default_task_ledger),
               progress_ledger=normalize_ledger(progress_ledger, default_progress_ledger),
               stall_count=int(stall_count or 0),
               input_request=dict(input_request) if isinstance(input_request, dict) else None)
        with self._lock:
            if key:
                existing=self.get_by_idempotency_key(key)
                if existing is not None:
                    self.record_event("task_deduplicated", existing.id,
                                      detail={"idempotency_key":key})
                    return existing
            t=Task(title=title,prompt=prompt,**fields)
            t.updated_at=t.created_at
            self._tasks[t.id]=t
            if key: self._idem[key]=t.id
            self.record_event("task_created", t.id,
                              detail={"title":t.title,"priority":t.priority,
                                      "depends_on":list(t.depends_on),
                                      **({"idempotency_key":key} if key else {})})
            return t
    def get_by_idempotency_key(self, key):
        with self._lock:
            tid=self._idem.get(str(key or ""))
            return self._tasks.get(tid) if tid else None
    def get(self, tid):
        with self._lock: return self._tasks.get(tid)
    def all(self):
        with self._lock: return list(self._tasks.values())
    def ready(self, capabilities=None):
        """Pending tasks whose dependencies are done.

        capabilities=None: no capability filter (dispatcher / board).
        Otherwise only tasks whose required_capabilities are all held.
        """
        caps=None if capabilities is None else set(normalize_capabilities(capabilities))
        with self._lock: return self._ready_locked(caps)
    def _ready_locked(self, caps):
        ready=[t for t in self._tasks.values() if t.status==TaskStatus.PENDING
                and all(self._tasks.get(d) and self._tasks[d].status==TaskStatus.DONE
                        for d in (t.depends_on or []))
                and (caps is None or set(getattr(t,"required_capabilities",[]) or [])<=caps)]
        return sorted(ready, key=lambda t: (-t.priority, t.created_at))
    def counts(self):
        with self._lock:
            c={s.value:0 for s in TaskStatus}
            for t in self._tasks.values(): c[t.status.value]+=1
            return c
    def _active_count_locked(self, name):
        return sum(1 for t in self._tasks.values()
                   if t.status==TaskStatus.RUNNING and t.claimed_by==name)
    def _max_concurrency_locked(self, name):
        w=self._workers.get(name) or {}
        value=w.get("max_concurrency",1)
        return value if type(value) is int and 1<=value<=32 else 1
    def _claim_locked(self, t, worker):
        t.status=TaskStatus.RUNNING; t.claimed_by=worker
        t.claim_id=uuid.uuid4().hex; t.notified=False
        t.heartbeat_at=t.updated_at=time.time()
        if isinstance(getattr(t,"progress_ledger",None),dict):
            t.progress_ledger={**default_progress_ledger(),
                               **t.progress_ledger,"stalled":False}
        self.record_event("task_claimed",t.id,worker=worker)
    def claim_task(self, tid, worker, capabilities=None):
        """Atomically claim one task by id (direct claim message).

        capabilities=None means "use the registered capability card";
        an explicit value (even []) overrides it. Enforces required
        capabilities and the worker's max_concurrency in the same
        critical section as the status change. Returns
        (task|None, holds_claim, rejection_reason|None); a rejection
        leaves the task untouched and records task_claim_rejected.
        Re-claiming a task already running under this worker is a no-op
        that still holds the claim.
        """
        with self._lock:
            t=self._tasks.get(tid)
            if t is None: return None,False,None
            if not worker:
                self.record_event("task_claim_rejected",t.id,
                                  detail={"reason":"worker_required"})
                return t,False,"worker_required"
            if capabilities is None:
                card=self._workers.get(worker) or {}
                caps=set(normalize_capabilities(card.get("capabilities")))
            else:
                caps=set(normalize_capabilities(capabilities))
            required=set(getattr(t,"required_capabilities",[]) or [])
            if not required<=caps:
                self.record_event("task_claim_rejected",t.id,worker=worker,
                                  detail={"required_capabilities":sorted(required)})
                return t,False,"capabilities"
            if t.status==TaskStatus.RUNNING and t.claimed_by==worker:
                return t,True,None
            if t.status!=TaskStatus.PENDING:
                return t,False,None
            # Direct claim obeys the same dependency gate as claim_next:
            # every parent must be done before this task may run.
            if not all(self._tasks.get(d) and
                       self._tasks[d].status==TaskStatus.DONE
                       for d in (t.depends_on or [])):
                self.record_event("task_claim_rejected",t.id,worker=worker,
                                  detail={"reason":"dependencies_unmet",
                                          "depends_on":list(t.depends_on or [])})
                return t,False,"dependencies_unmet"
            if self._active_count_locked(worker)>=self._max_concurrency_locked(worker):
                self.record_event("task_claim_rejected",t.id,worker=worker,
                                  detail={"reason":"max_concurrency"})
                return t,False,"max_concurrency"
            self._claim_locked(t,worker)
            return t,True,None
    def claim_next(self, worker, capabilities=None):
        """Atomically claim the next ready task for a worker, or None.

        Capacity check, task selection and the status change happen in
        one critical section, so concurrent claims by the same worker
        can never exceed max_concurrency. capabilities=None uses the
        registered card; an explicit value overrides it.
        """
        with self._lock:
            if not worker: return None
            if capabilities is None:
                card=self._workers.get(worker) or {}
                caps=set(normalize_capabilities(card.get("capabilities")))
            else:
                caps=set(normalize_capabilities(capabilities))
            if self._active_count_locked(worker)>=self._max_concurrency_locked(worker):
                return None
            ready=self._ready_locked(caps)
            if not ready: return None
            t=ready[0]; self._claim_locked(t,worker)
            return t
    def snapshot(self):
        """One consistent deep copy of tasks/workers/events/processed keys.

        Persistence writes from this snapshot, so a result applied while
        a save is in flight can never persist its idempotency key
        without the task transition (or vice versa).
        """
        with self._lock:
            now=time.time()
            return {"tasks":copy.deepcopy(list(self._tasks.values())),
                    "workers":[copy.deepcopy(self._worker_dict_locked(w,now))
                               for w in self._workers.values()],
                    "events":copy.deepcopy(self._events),
                    "processed":set(self._processed)}

    # ---- terminal notification (at-least-once, no duplicates) ----
    def claim_notification(self, tid):
        """Reserve the terminal notification for tid; snapshot or None.

        Returns a deep copy to notify from, or None when the task is not
        terminal, already notified, or another thread is notifying now.
        The persisted `notified` flag is only set by complete_notification
        after delivery, so a crash before delivery leaves the flag clear
        and an idempotent replay re-triggers the notification.
        """
        with self._lock:
            t=self._tasks.get(tid)
            if t is None or t.status not in (TaskStatus.DONE, TaskStatus.FAILED):
                return None
            if getattr(t,"notified",False) or tid in self._notification_claims:
                return None
            self._notification_claims.add(tid)
            return copy.deepcopy(t)
    def complete_notification(self, tid):
        with self._lock:
            t=self._tasks.get(tid)
            if t is not None: t.notified=True
            self._notification_claims.discard(tid)
    def release_notification(self, tid):
        with self._lock: self._notification_claims.discard(tid)

    # ---- collaborator registry ----
    def register_worker(self, name, capabilities=None, meta=None, tools=None,
                        model_tier=None, cost_level=None, max_concurrency=None):
        """Register/refresh a worker capability card.

        Card fields left as None keep their registered values; defaults are
        tools=[], model_tier/cost_level="unknown", max_concurrency=1 (1-32).
        """
        if max_concurrency is not None:
            # Strict int: 1.5 / true / "2" are caller errors, not 1.
            if type(max_concurrency) is not int or not 1<=max_concurrency<=32:
                raise ValueError("max_concurrency must be between 1 and 32")
        now=time.time()
        with self._lock:
            is_new=name not in self._workers
            w=self._workers.get(name, {"name":name,"registered_at":now,"tasks_done":0,"tasks_failed":0})
            if capabilities is not None:
                w["capabilities"]=normalize_capabilities(capabilities)
            if tools is not None:
                w["tools"]=normalize_capabilities(tools)
            if model_tier is not None: w["model_tier"]=str(model_tier)
            if cost_level is not None: w["cost_level"]=str(cost_level)
            if max_concurrency is not None: w["max_concurrency"]=max_concurrency
            w.setdefault("capabilities",[]); w.setdefault("tools",[])
            w.setdefault("model_tier","unknown"); w.setdefault("cost_level","unknown")
            w.setdefault("max_concurrency",1)
            w.update(meta=dict(meta or {}) if meta is not None else w.get("meta",{}), last_seen=now)
            self._workers[name]=w; out=self._worker_dict_locked(w, now)
            if is_new: self.record_event("worker_registered", worker=name,
                                         detail={"capabilities":normalize_capabilities(capabilities)})
            return out
    def _worker_dict_locked(self, w, now=None):
        now=now or time.time()
        out=dict(w)
        out.setdefault("capabilities",[]); out.setdefault("tools",[])
        out.setdefault("model_tier","unknown"); out.setdefault("cost_level","unknown")
        out.setdefault("max_concurrency",1); out.setdefault("meta",{})
        out["active_count"]=sum(1 for t in self._tasks.values()
                                if t.status==TaskStatus.RUNNING and t.claimed_by==w["name"])
        out["online"]=now-w.get("last_seen",0)<=WORKER_ONLINE_SEC
        return out
    def get_worker(self, name):
        with self._lock:
            w=self._workers.get(name)
            return self._worker_dict_locked(w) if w else None
    def touch_worker(self, name):
        if not name: return
        with self._lock:
            w=self._workers.setdefault(name,{"name":name,"registered_at":time.time(),
                "capabilities":[],"tools":[],"model_tier":"unknown",
                "cost_level":"unknown","max_concurrency":1,"meta":{},
                "tasks_done":0,"tasks_failed":0})
            w["last_seen"]=time.time()
    def workers(self, online_sec=WORKER_ONLINE_SEC):
        now=time.time()
        with self._lock:
            out=[]
            for w in self._workers.values():
                d=self._worker_dict_locked(w, now)
                d["online"]=now-w.get("last_seen",0)<=online_sec
                out.append(d)
            return out
    # ---- owner / maintenance operations ----
    def cascade_failed(self, parent_id, reason="failed"):
        """Fail non-terminal dependents of a failed/canceled task, recursively."""
        now=time.time(); failed=[]
        with self._lock:
            queue=[parent_id]
            while queue:
                pid=queue.pop(0)
                for t in self._tasks.values():
                    if pid in (t.depends_on or []) and t.status in (TaskStatus.PENDING, TaskStatus.INPUT_REQUIRED):
                        t.status=TaskStatus.FAILED
                        t.error=f"dependency {pid} {reason}"
                        t.finished_at=now; t.updated_at=now
                        t.claimed_by=""; t.heartbeat_at=0.0; t.claim_id=""
                        t.input_request=None
                        failed.append((t.id,pid)); queue.append(t.id)
            for tid,pid in failed:
                self.record_event("dependency_failed", tid,
                                  detail={"dependency":pid,"reason":reason})
            return [tid for tid,_ in failed]
    def approve_task(self, tid, response=None):
        """input_required -> pending, owner response appended to context.

        Returns the task, None if unknown; ValueError if not awaiting input.
        """
        # State check and write in one critical section: a concurrent
        # second approval (or cancel) can never also succeed/append.
        with self._lock:
            t=self._tasks.get(tid)
            if t is None: return None
            if t.status!=TaskStatus.INPUT_REQUIRED:
                raise ValueError("task is not awaiting input")
            text=response if isinstance(response, str) else json.dumps(response or {}, ensure_ascii=False)
            t.context=(t.context or "")+"\n\nOwner response:\n"+text
            t.status=TaskStatus.PENDING; t.input_request=None
            t.claimed_by=""; t.heartbeat_at=0.0; t.claim_id=""
            t.updated_at=time.time()
            self.record_event("owner_approved", t.id, detail={"response":response})
            return t
    def cancel_task(self, tid, reason=""):
        """Non-terminal -> canceled; dependents cascade to failed.

        Returns the task, None if unknown; ValueError if already terminal.
        """
        with self._lock:
            t=self._tasks.get(tid)
            if t is None: return None
            if t.status in TERMINAL_STATUSES:
                raise ValueError("task is already terminal")
            worker=t.claimed_by
            t.status=TaskStatus.CANCELED; t.finished_at=time.time(); t.updated_at=t.finished_at
            if reason: t.error=str(reason)
            t.claimed_by=""; t.heartbeat_at=0.0; t.claim_id=""
            self.record_event("task_canceled", t.id, worker=worker,
                              detail={"reason":str(reason or "")})
            self.cascade_failed(t.id, reason="canceled")
            return t
    def update_ledger(self, tid, task_ledger=None, progress_ledger=None):
        """Merge ledger updates; returns task or None. ValueError on non-dict."""
        for led in (task_ledger, progress_ledger):
            if led is not None and not isinstance(led, dict):
                raise ValueError("ledger must be an object")
        with self._lock:
            t=self._tasks.get(tid)
            if t is None: return None
            if task_ledger: t.task_ledger={**default_task_ledger(), **(t.task_ledger or {}), **task_ledger}
            if progress_ledger: t.progress_ledger={**default_progress_ledger(), **(t.progress_ledger or {}), **progress_ledger}
            t.updated_at=time.time()
            self.record_event("ledger_updated", t.id,
                              detail={"task_ledger":task_ledger or {},
                                      "progress_ledger":progress_ledger or {}})
            return t
    def detect_stalls(self, timeout=STALL_TIMEOUT_SEC, now=None):
        """Mark running tasks with no update for `timeout` sec as stalled.

        Already-stalled tasks are not re-counted until progress clears the
        flag. Returns newly detected task ids.
        """
        now=now or time.time(); detected=[]
        with self._lock:
            for t in self._tasks.values():
                if t.status!=TaskStatus.RUNNING: continue
                if now-(getattr(t,"updated_at",0) or t.created_at)<=timeout: continue
                led={**default_progress_ledger(), **(t.progress_ledger or {})}
                if led.get("stalled"): continue
                led["stalled"]=True; led["stall_detected_at"]=now
                t.progress_ledger=led; t.stall_count=int(t.stall_count or 0)+1
                t.updated_at=now; detected.append((t.id,t.claimed_by))
            for tid,worker in detected:
                self.record_event("stall_detected", tid, worker=worker,
                                  detail={"stall_timeout_sec":timeout})
            return [tid for tid,_ in detected]
    def reap_stale(self, timeout=HEARTBEAT_TIMEOUT_SEC, now=None):
        """Requeue running tasks whose heartbeat expired (worker died). Returns requeued ids."""
        now=now or time.time(); out=[]
        with self._lock:
            for t in self._tasks.values():
                if t.status==TaskStatus.RUNNING and t.heartbeat_at and now-t.heartbeat_at>timeout:
                    t.status=TaskStatus.PENDING; t.error="heartbeat expired, requeued"
                    t.updated_at=now
                    out.append((t.id,t.claimed_by)); t.claimed_by=""
                    t.heartbeat_at=0.0; t.claim_id=""
            for tid,worker in out:
                self.record_event("task_requeued", tid, worker=worker,
                                  detail={"reason":"heartbeat_expired"})
            return [tid for tid,_ in out]
