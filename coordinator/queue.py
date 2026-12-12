# ===== 配置区（按需修改）=====
MAX_RETRIES = 2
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

class TaskQueue:
    """Thread-safe task queue with dependency gating."""
    def __init__(self):
        self._tasks={}; self._lock=threading.Lock()
    def add(self, title, prompt, depends_on=None, context=""):
        t=Task(title=title,prompt=prompt,depends_on=depends_on or [],context=context)
        with self._lock: self._tasks[t.id]=t
        return t
    def get(self, tid):
        with self._lock: return self._tasks.get(tid)
    def all(self):
        with self._lock: return list(self._tasks.values())
    def ready(self):
        """Pending tasks whose dependencies are done."""
        with self._lock:
            return [t for t in self._tasks.values() if t.status==TaskStatus.PENDING
                    and all(self._tasks.get(d) and self._tasks[d].status==TaskStatus.DONE for d in t.depends_on)]
    def counts(self):
        c={s.value:0 for s in TaskStatus}
        for t in self.all(): c[t.status.value]+=1
        return c
