"""SQLite persistence: save/load queue, resume after restart."""
import json, sqlite3, threading, time
from .queue import Task, TaskQueue, TaskStatus

SCHEMA = """CREATE TABLE IF NOT EXISTS tasks(
 id TEXT PRIMARY KEY, title TEXT, prompt TEXT, status TEXT, result TEXT,
 error TEXT, retries INTEGER, created_at REAL, finished_at REAL,
 depends_on TEXT, context TEXT, claimed_by TEXT, heartbeat_at REAL, priority INTEGER DEFAULT 0)"""
WORKERS_SCHEMA = """CREATE TABLE IF NOT EXISTS workers(name TEXT PRIMARY KEY, data TEXT)"""

class SQLiteStore:
    def __init__(self, path="coordinator.db"):
        self.path = path; self._lock = threading.Lock()
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.execute(SCHEMA); self._db.execute(WORKERS_SCHEMA)
        cols=[r[1] for r in self._db.execute("PRAGMA table_info(tasks)")]
        if "priority" not in cols: self._db.execute("ALTER TABLE tasks ADD COLUMN priority INTEGER DEFAULT 0")
        self._db.commit()
    def save(self, queue):
        with self._lock:
            for t in queue.all():
                self._db.execute("INSERT OR REPLACE INTO tasks VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (t.id, t.title, t.prompt, t.status.value, t.result, t.error, t.retries,
                     t.created_at, t.finished_at, json.dumps(t.depends_on),
                     getattr(t, "context", ""), getattr(t, "claimed_by", ""), getattr(t, "heartbeat_at", 0.0), getattr(t, "priority", 0)))
            for w in queue.workers():
                self._db.execute("INSERT OR REPLACE INTO workers VALUES (?,?)",(w["name"],json.dumps(w)))
            self._db.commit()
    def load(self, resume=True):
        """Load queue; running tasks go back to pending when resume (crash recovery)."""
        q = TaskQueue()
        with self._lock:
            rows = self._db.execute("SELECT * FROM tasks ORDER BY created_at").fetchall()
        for r in rows:
            status = TaskStatus(r[3])
            if resume and status == TaskStatus.RUNNING: status = TaskStatus.PENDING
            t = Task(title=r[1], prompt=r[2], id=r[0], status=status, result=r[4] or "",
                     error=r[5] or "", retries=r[6] or 0, created_at=r[7] or time.time(),
                     finished_at=r[8] or 0.0, depends_on=json.loads(r[9] or "[]"))
            t.context = r[10] or ""; t.claimed_by = r[11] or ""; t.heartbeat_at = r[12] or 0.0; t.priority = r[13] or 0
            q._tasks[t.id] = t
        try:
            for name,data in self._db.execute("SELECT name,data FROM workers"):
                q._workers[name]=json.loads(data)
        except Exception: pass
        return q
    def close(self): self._db.close()
