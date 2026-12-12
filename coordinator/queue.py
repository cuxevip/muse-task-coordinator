# ===== 配置区（按需修改）=====
MAX_RETRIES = 2
HEARTBEAT_TIMEOUT_SEC = 300  # running task with older heartbeat is requeued
WORKER_ONLINE_SEC = 120
# ===== 配置区结束 =====
import threading, time, uuid
from dataclasses import dataclass, field
from enum import Enum

class TaskStatus(Enum):
    PENDING="pending"; RUNNING="running"; DONE="done"; FAILED="failed"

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

class TaskQueue:
    """Thread-safe task queue with dependency gating."""
    def __init__(self):
        self._tasks={}; self._workers={}; self._lock=threading.Lock()
    def add(self, title, prompt, depends_on=None, context="", priority=0):
        t=Task(title=title,prompt=prompt,depends_on=depends_on or [],context=context,priority=int(priority))
        with self._lock: self._tasks[t.id]=t
        return t
    def get(self, tid):
        with self._lock: return self._tasks.get(tid)
    def all(self):
        with self._lock: return list(self._tasks.values())
    def ready(self):
        """Pending tasks whose dependencies are done."""
        with self._lock:
            ready=[t for t in self._tasks.values() if t.status==TaskStatus.PENDING
                    and all(self._tasks.get(d) and self._tasks[d].status==TaskStatus.DONE for d in t.depends_on)]
            return sorted(ready, key=lambda t: (-t.priority, t.created_at))
    def counts(self):
        c={s.value:0 for s in TaskStatus}
        for t in self.all(): c[t.status.value]+=1
        return c

    # ---- collaborator registry ----
    def register_worker(self, name, capabilities=None, meta=None):
        now=time.time()
        with self._lock:
            w=self._workers.get(name, {"name":name,"registered_at":now,"tasks_done":0,"tasks_failed":0})
            w.update(capabilities=list(capabilities or []), meta=dict(meta or {}), last_seen=now)
            self._workers[name]=w; return dict(w)
    def touch_worker(self, name):
        if not name: return
        with self._lock:
            w=self._workers.setdefault(name,{"name":name,"registered_at":time.time(),"capabilities":[],"meta":{},"tasks_done":0,"tasks_failed":0})
            w["last_seen"]=time.time()
    def workers(self, online_sec=WORKER_ONLINE_SEC):
        now=time.time()
        with self._lock:
            return [dict(w, online=now-w.get("last_seen",0)<=online_sec) for w in self._workers.values()]
    def reap_stale(self, timeout=HEARTBEAT_TIMEOUT_SEC, now=None):
        """Requeue running tasks whose heartbeat expired (worker died). Returns requeued ids."""
        now=now or time.time(); out=[]
        with self._lock:
            for t in self._tasks.values():
                if t.status==TaskStatus.RUNNING and t.heartbeat_at and now-t.heartbeat_at>timeout:
                    t.status=TaskStatus.PENDING; t.error="heartbeat expired, requeued"
                    t.claimed_by=""; t.heartbeat_at=0.0; out.append(t.id)
        return out
