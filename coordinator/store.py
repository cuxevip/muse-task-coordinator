"""SQLite persistence: save/load queue, resume after restart.

Persists tasks (incl. idempotency_key, artifacts, role/acceptance/budget,
ledgers, stall/input state), workers (capability cards), the append-only
event trace, and processed message keys, so dedup survives restarts.
Older databases gain the new columns automatically on open.
"""
import json, os, sqlite3, threading, time
from .queue import (Task, TaskQueue, TaskStatus, recover_artifacts,
                    recover_capabilities, recover_capability_labels,
                    repair_depends_on, MAX_PROCESSED_KEYS,
                    default_task_ledger, default_progress_ledger)

SCHEMA = """CREATE TABLE IF NOT EXISTS tasks(
 id TEXT PRIMARY KEY, title TEXT, prompt TEXT, status TEXT, result TEXT,
 error TEXT, retries INTEGER, created_at REAL, finished_at REAL,
 depends_on TEXT, context TEXT, claimed_by TEXT, heartbeat_at REAL,
 priority INTEGER DEFAULT 0, idempotency_key TEXT DEFAULT '',
 artifacts TEXT DEFAULT '[]', required_capabilities TEXT DEFAULT '[]',
 role TEXT DEFAULT 'general', expected_output TEXT DEFAULT '',
 acceptance TEXT DEFAULT '', budget TEXT DEFAULT '{}',
 task_ledger TEXT DEFAULT '{}', progress_ledger TEXT DEFAULT '{}',
 stall_count INTEGER DEFAULT 0, input_request TEXT, updated_at REAL DEFAULT 0,
 claim_id TEXT DEFAULT '', notified INTEGER DEFAULT 0,
 created_by TEXT DEFAULT '')"""
WORKERS_SCHEMA = """CREATE TABLE IF NOT EXISTS workers(name TEXT PRIMARY KEY, data TEXT)"""
EVENTS_SCHEMA = """CREATE TABLE IF NOT EXISTS events(
 seq INTEGER PRIMARY KEY, ts REAL, type TEXT, task_id TEXT, worker TEXT, detail TEXT)"""
PROCESSED_SCHEMA = """CREATE TABLE IF NOT EXISTS processed_keys(
 key TEXT PRIMARY KEY, seq INTEGER)"""
COLS = ("id,title,prompt,status,result,error,retries,created_at,finished_at,"
        "depends_on,context,claimed_by,heartbeat_at,priority,idempotency_key,artifacts,"
        "required_capabilities,role,expected_output,acceptance,budget,task_ledger,"
        "progress_ledger,stall_count,input_request,updated_at,claim_id,notified,created_by")
NEW_COLS = (("priority","INTEGER DEFAULT 0"), ("idempotency_key","TEXT DEFAULT ''"),
            ("artifacts","TEXT DEFAULT '[]'"), ("required_capabilities","TEXT DEFAULT '[]'"),
            ("role","TEXT DEFAULT 'general'"), ("expected_output","TEXT DEFAULT ''"),
            ("acceptance","TEXT DEFAULT ''"), ("budget","TEXT DEFAULT '{}'"),
            ("task_ledger","TEXT DEFAULT '{}'"), ("progress_ledger","TEXT DEFAULT '{}'"),
            ("stall_count","INTEGER DEFAULT 0"), ("input_request","TEXT"),
            ("updated_at","REAL DEFAULT 0"), ("claim_id","TEXT DEFAULT ''"),
            ("notified","INTEGER DEFAULT 0"),
            ("created_by","TEXT DEFAULT ''"))

def _safe_depends_on(raw):
    """Stored depends_on, repaired -> (kept_ids, dropped_count).

    Legacy rows may mix a valid parent id with junk written before
    validation; keep the valid parents so the child stays gated, and
    report how many entries were dropped (recorded as an event on load
    instead of silently un-gating the task). Unparseable JSON drops all.
    """
    try:
        return repair_depends_on(json.loads(raw or "[]"))
    except Exception:
        return [], 1

class SQLiteStore:
    def __init__(self, path="coordinator.db"):
        self.path = path; self._lock = threading.Lock()
        # Task prompts/results are plaintext in the DB: create/tighten
        # to 0600 (and sidecars) instead of inheriting a 0644 umask.
        if path != ":memory:" and not os.path.exists(path):
            os.close(os.open(path, os.O_CREAT | os.O_WRONLY, 0o600))
        self._db = sqlite3.connect(path, check_same_thread=False)
        if path != ":memory:":
            for suffix in ("", "-wal", "-shm", "-journal"):
                try: os.chmod(path + suffix, 0o600)
                except OSError: pass
        # The whole schema migration is ONE transaction, begun before
        # any ALTER: the created_by column and its backfill must land
        # together or not at all. If the ALTER committed alone (crash
        # or failure before the UPDATE), the column would exist with
        # '' rows and pre-identity tasks would be indistinguishable
        # from explicitly-empty creators forever -- their owner scope
        # could never be stamped on a later open. BEGIN IMMEDIATE
        # also serialises concurrent openers, so two processes
        # migrating the same legacy DB cannot both see a column
        # missing and race the ALTER.
        self._db.execute("BEGIN IMMEDIATE")
        try:
            self._db.execute(SCHEMA); self._db.execute(WORKERS_SCHEMA)
            self._db.execute(EVENTS_SCHEMA)
            self._db.execute(PROCESSED_SCHEMA)
            cols=[r[1] for r in self._db.execute(
                "PRAGMA table_info(tasks)")]
            # Distinguish "column did not exist" (pre-identity rows:
            # the only principal who could create tasks was the
            # owner, so their idempotency scope migrates to "owner")
            # from a row in a current-schema DB whose creator is
            # explicitly empty (must round-trip as "", never silently
            # become "owner"). The migration is stamped into the rows
            # here, in the same transaction that adds the column --
            # afterwards the two cases would be indistinguishable,
            # both reading back as ''.
            created_by_missing = "created_by" not in cols
            for col, ddl in NEW_COLS:
                if col not in cols:
                    self._db.execute(
                        f"ALTER TABLE tasks ADD COLUMN {col} {ddl}")
            if created_by_missing:
                self._db.execute(
                    "UPDATE tasks SET created_by='owner' "
                    "WHERE created_by IS NULL OR created_by=''")
            # Processed-key order is the eviction order; legacy tables
            # have no seq column, so backfill it from insertion rowid.
            pcols=[r[1] for r in self._db.execute(
                "PRAGMA table_info(processed_keys)")]
            if "seq" not in pcols:
                self._db.execute(
                    "ALTER TABLE processed_keys ADD COLUMN seq INTEGER")
            self._db.execute(
                "UPDATE processed_keys SET seq=rowid WHERE seq IS NULL")
            self._db.commit()
        except Exception:
            # Roll the ALTERs back with the failed backfill: the DB
            # stays in its pre-migration shape and the next open
            # retries the whole migration instead of finding a
            # half-migrated schema it can no longer repair.
            self._db.rollback()
            self._db.close()
            raise
    def save(self, queue):
        """Persist one consistent queue snapshot.

        Tasks, workers, events and processed keys all come from the
        same snapshot taken under the queue lock, so a result applied
        concurrently is either fully in this save (transition + key)
        or fully in the next -- never key-without-transition, which
        would make a post-crash retry look like a duplicate.
        """
        with self._lock:
            snap = queue.snapshot()
            try:
                for t in snap["tasks"]:
                    self._db.execute(
                        f"INSERT OR REPLACE INTO tasks({COLS}) VALUES ({','.join('?'*len(COLS.split(',')))})",
                        (t.id, t.title, t.prompt, t.status.value, t.result, t.error, t.retries,
                         t.created_at, t.finished_at, json.dumps(t.depends_on),
                         getattr(t, "context", ""), getattr(t, "claimed_by", ""),
                         getattr(t, "heartbeat_at", 0.0), getattr(t, "priority", 0),
                         getattr(t, "idempotency_key", ""),
                         json.dumps(getattr(t, "artifacts", []) or [], ensure_ascii=False),
                         json.dumps(getattr(t, "required_capabilities", []) or []),
                         getattr(t, "role", "general") or "general",
                         getattr(t, "expected_output", "") or "",
                         getattr(t, "acceptance", "") or "",
                         json.dumps(getattr(t, "budget", {}) or {}, ensure_ascii=False),
                         json.dumps(getattr(t, "task_ledger", {}) or {}, ensure_ascii=False),
                         json.dumps(getattr(t, "progress_ledger", {}) or {}, ensure_ascii=False),
                         int(getattr(t, "stall_count", 0) or 0),
                         json.dumps(t.input_request, ensure_ascii=False)
                         if getattr(t, "input_request", None) is not None else None,
                         getattr(t, "updated_at", 0.0) or t.created_at,
                         getattr(t, "claim_id", "") or "",
                         1 if getattr(t, "notified", False) else 0,
                         getattr(t, "created_by", "") or ""))
                for w in snap["workers"]:
                    self._db.execute("INSERT OR REPLACE INTO workers VALUES (?,?)",
                                     (w["name"], json.dumps(w, ensure_ascii=False)))
                all_evs = snap["events"]
                for e in all_evs:
                    self._db.execute("INSERT OR REPLACE INTO events VALUES (?,?,?,?,?,?)",
                        (e["seq"], e["ts"], e["type"], e["task_id"], e["worker"],
                         json.dumps(e["detail"], ensure_ascii=False)))
                if all_evs:
                    self._db.execute("DELETE FROM events WHERE seq < ?", (all_evs[0]["seq"],))
                # Exact ordered sync of the retained dedup window, in
                # the same transaction as the task transitions: keys
                # evicted from memory are deleted here too (an
                # insert-only sync resurrected them on restart, and
                # unordered storage lost which keys evict next).
                retained=[]; seen=set()
                for k in snap["processed"]:
                    if k not in seen: seen.add(k); retained.append(k)
                retained=retained[-MAX_PROCESSED_KEYS:] \
                    if MAX_PROCESSED_KEYS > 0 else []
                self._db.execute("DELETE FROM processed_keys")
                self._db.executemany(
                    "INSERT INTO processed_keys(key, seq) VALUES (?,?)",
                    [(k, i) for i, k in enumerate(retained)])
                self._db.commit()
            except Exception:
                self._db.rollback()
                raise
    def load(self, resume=True):
        """Load queue; running tasks go back to pending when resume (crash recovery)."""
        q = TaskQueue()
        with self._lock:
            rows = self._db.execute(f"SELECT {COLS} FROM tasks ORDER BY created_at").fetchall()
            ev_rows = self._db.execute(
                "SELECT seq,ts,type,task_id,worker,detail FROM events ORDER BY seq").fetchall()
            key_rows = self._db.execute(
                "SELECT key FROM processed_keys ORDER BY seq, rowid").fetchall()
            worker_rows = self._db.execute("SELECT name,data FROM workers").fetchall()
        repairs = []
        truncations = []  # (task_id, worker, detail) legacy-limit repairs
        for r in rows:
            status = TaskStatus(r[3])
            resumed = bool(resume and status == TaskStatus.RUNNING)
            if resumed: status = TaskStatus.PENDING
            deps, dropped = _safe_depends_on(r[9])
            if dropped: repairs.append((r[0], deps, dropped))
            # Recovery, not a new request: rows written before the
            # 100-artifact request cap existed must load (truncated
            # to the cap, excess counted) instead of crashing startup
            # on limits they predated. Required capabilities are the
            # exception: they are a claim gate, so every label is
            # preserved exactly -- truncating/clipping them would let
            # a worker lacking the dropped label claim the task. New
            # requests keep the 64-label cap (queue.normalize_*).
            artifacts, art_dropped = recover_artifacts(
                json.loads(r[15] or "[]"))
            if art_dropped:
                truncations.append((r[0], "", {
                    "field": "artifacts", "kept": len(artifacts),
                    "dropped": art_dropped}))
            req_caps = recover_capability_labels(
                json.loads(r[16] or "[]"))
            # created_by round-trips exactly as stored: pre-identity
            # rows were stamped "owner" when the column was added
            # (see __init__), and an explicitly empty creator in a
            # current-schema DB stays empty -- no owner fallback here.
            created_by = r[28] if len(r) > 28 and \
                isinstance(r[28], str) else ""
            t = Task(title=r[1], prompt=r[2], id=r[0], status=status, result=r[4] or "",
                     error=r[5] or "", retries=r[6] or 0, created_at=r[7] or time.time(),
                     finished_at=r[8] or 0.0, depends_on=deps,
                     context=r[10] or "",
                     claimed_by="" if resumed else (r[11] or ""),
                     heartbeat_at=0.0 if resumed else (r[12] or 0.0),
                     priority=r[13] or 0,
                     idempotency_key=r[14] or "",
                     artifacts=artifacts,
                     required_capabilities=req_caps,
                     role=r[17] or "general", expected_output=r[18] or "",
                     acceptance=r[19] or "",
                     budget=json.loads(r[20] or "{}"),
                     task_ledger={**default_task_ledger(), **json.loads(r[21] or "{}")},
                     progress_ledger={**default_progress_ledger(),
                                      **json.loads(r[22] or "{}")},
                     stall_count=r[23] or 0,
                     input_request=json.loads(r[24]) if r[24] else None,
                     updated_at=r[25] or r[7] or time.time(),
                     claim_id="" if resumed else (r[26] or ""),
                     notified=bool(r[27]),
                     created_by=created_by)
            q._tasks[t.id] = t
            if t.idempotency_key:  # scoped to creator, as in queue.add
                q._idem[f"{t.created_by}\0{t.idempotency_key}"] = t.id
        for name, data in worker_rows:
            try:
                w=json.loads(data)
                w.pop("online", None); w.pop("active_count", None)  # recomputed
                mc=w.get("max_concurrency",1)
                w["max_concurrency"]=mc if type(mc) is int and 1<=mc<=32 else 1
                # A recovered card's capabilities are the other side
                # of the claim gate: preserve them exactly too, so a
                # legacy worker holding all 65 labels can still claim
                # the legacy task requiring them. Tools are purely
                # descriptive and keep the truncating recovery.
                w["capabilities"] = recover_capability_labels(
                    w.get("capabilities"))
                if w.get("tools") is not None:
                    w["tools"], tool_dropped = recover_capabilities(
                        w.get("tools"))
                    if tool_dropped:
                        truncations.append(("", name, {
                            "field": "worker_tools",
                            "kept": len(w["tools"]),
                            "dropped": tool_dropped}))
                q._workers[name]=w
            except Exception: pass
        q._events=[{"seq":r[0],"ts":r[1],"type":r[2],"task_id":r[3] or "",
                    "worker":r[4] or "","detail":json.loads(r[5] or "{}")} for r in ev_rows]
        q._event_seq=q._events[-1]["seq"] if q._events else 0
        # Restore the retained window oldest-first (eviction order);
        # a legacy DB holding more than the window (insert-only sync
        # never deleted evicted keys) keeps only the newest window,
        # and the next save deletes the rest in its transaction.
        keys=[r[0] for r in key_rows]
        if MAX_PROCESSED_KEYS > 0:
            keys=keys[-MAX_PROCESSED_KEYS:]
        else:
            keys=[]
        q._processed={k: True for k in keys}
        for tid, deps, dropped in repairs:
            q.record_event("depends_on_repaired", tid,
                           detail={"kept": deps, "dropped": dropped})
        for tid, worker, detail in truncations:
            q.record_event("legacy_limits_repaired", tid, worker=worker,
                           detail=detail)
        return q
    def close(self): self._db.close()
