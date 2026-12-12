"""SQLite persistence: save/load queue, resume after restart.

Persists tasks (incl. idempotency_key, artifacts, role/acceptance/budget,
ledgers, stall/input state), workers (capability cards), the append-only
event trace, and processed message keys, so dedup survives restarts.
Older databases gain the new columns automatically on open.
"""
import hashlib, json, os, sqlite3, threading, time
from .queue import (Task, TaskQueue, TaskStatus, recover_artifacts,
                    recover_capabilities, recover_capability_labels,
                    repair_depends_on, MAX_PROCESSED_KEYS,
                    QUOTA_RESETS_AT_MAX,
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
 created_by TEXT DEFAULT '',
 notification_recovery_pending INTEGER DEFAULT 0,
 notification_delivered_channels TEXT DEFAULT '[]')"""
# Archived terminal tasks: same columns, own table, out of the
# active quota but retained complete and restorable (queue.
# archive_terminal). Create-idempotency records are rebuilt from
# BOTH tables on load, so archiving never loses a dedup record.
ARCHIVED_SCHEMA = SCHEMA.replace("tasks(", "archived_tasks(", 1)
WORKERS_SCHEMA = """CREATE TABLE IF NOT EXISTS workers(name TEXT PRIMARY KEY, data TEXT)"""
EVENTS_SCHEMA = """CREATE TABLE IF NOT EXISTS events(
 seq INTEGER PRIMARY KEY, ts REAL, type TEXT, task_id TEXT, worker TEXT, detail TEXT)"""
PROCESSED_SCHEMA = """CREATE TABLE IF NOT EXISTS processed_keys(
 key TEXT PRIMARY KEY, seq INTEGER,
 task_id TEXT DEFAULT '', worker TEXT DEFAULT '')"""
COLS = ("id,title,prompt,status,result,error,retries,created_at,finished_at,"
        "depends_on,context,claimed_by,heartbeat_at,priority,idempotency_key,artifacts,"
        "required_capabilities,role,expected_output,acceptance,budget,task_ledger,"
        "progress_ledger,stall_count,input_request,updated_at,claim_id,notified,created_by,"
        "notification_recovery_pending,notification_delivered_channels")
NEW_COLS = (("priority","INTEGER DEFAULT 0"), ("idempotency_key","TEXT DEFAULT ''"),
            ("artifacts","TEXT DEFAULT '[]'"), ("required_capabilities","TEXT DEFAULT '[]'"),
            ("role","TEXT DEFAULT 'general'"), ("expected_output","TEXT DEFAULT ''"),
            ("acceptance","TEXT DEFAULT ''"), ("budget","TEXT DEFAULT '{}'"),
            ("task_ledger","TEXT DEFAULT '{}'"), ("progress_ledger","TEXT DEFAULT '{}'"),
            ("stall_count","INTEGER DEFAULT 0"), ("input_request","TEXT"),
            ("updated_at","REAL DEFAULT 0"), ("claim_id","TEXT DEFAULT ''"),
            ("notified","INTEGER DEFAULT 0"),
            # No DEFAULT: adding the column to a pre-identity table
            # leaves existing rows NULL, the legacy marker (see
            # __init__); a DEFAULT '' would erase the distinction
            # from an explicitly empty creator.
            ("created_by","TEXT"),
            # Pending-notification recovery marker, separate from
            # the created_by legacy marker (see queue.Task).
            ("notification_recovery_pending","INTEGER DEFAULT 0"),
            # Per-channel delivery record: a retry after restart
            # still skips channels already delivered.
            ("notification_delivered_channels","TEXT DEFAULT '[]'"))

def _row_hash(row):
    """Content hash of one stored task row (tuple in COLS order).

    Lets save() tell an unchanged archived row from a new/modified/
    moved one without binding its (potentially 40 KiB) fields into
    SQLite again on every heartbeat.
    """
    h=hashlib.sha256()
    for value in row:
        if value is None:
            h.update(b"n;")
        elif isinstance(value, str):
            data=value.encode("utf-8", "surrogatepass")
            h.update(b"s%d:" % len(data)); h.update(data); h.update(b";")
        else:
            h.update(b"v%r;" % (value,))
    return h.digest()

def _delivered_channels(value):
    """Per-channel delivery record under ONE save/restore contract.

    Deduped non-empty strings, with NO length or count cap on
    either side: save() writes exactly what load() restores. The
    old restore-side caps (64 characters, 16 channels) silently
    dropped a 65-character channel name -- and a 17th channel --
    that a custom notifier had already delivered to and save()
    had persisted whole, so the next retry after a restart
    re-sent an acked notification. Channel names come from the
    notifier's own configuration (trusted local code), not from
    a remote payload; if new channel configurations ever need a
    limit, it belongs in pre-send validation, never in silently
    discarding an already-acked record on restore. A corrupt
    non-list value reads as nothing delivered (the retry then
    re-sends, at-least-once, never loses delivery).
    """
    channels=[]
    if isinstance(value, (list, tuple)):
        for channel in value:
            if isinstance(channel, str) and channel \
                    and channel not in channels:
                channels.append(channel)
    return channels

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
        # RLock: the web archive path holds this lock across the
        # queue move + save (store -> queue lock order everywhere;
        # save's snapshot takes the queue lock inside this one).
        self.path = path; self._lock = threading.RLock()
        # Hashes of the task rows this store last committed, per
        # table ({id: hash}); None until first read from the DB.
        # save() upserts only rows whose hash changed and deletes
        # only ids that left the snapshot, so a heartbeat no longer
        # rewrites the whole (unbounded) archive. Updated only
        # after a successful commit: a rolled-back save leaves the
        # cache describing the DB exactly as it still is.
        self._persisted_rows = {"tasks": None, "archived_tasks": None}
        # Incremental-save caches (same post-commit update rule):
        # events are append-only, so only seq past the watermark is
        # new; processed keys / worker cards rewrite only on change.
        # Without these every heartbeat re-inserted up to 10000
        # events and delete+reinserted up to 50000 dedup keys.
        self._persisted_event_seq = None
        self._persisted_processed = None
        self._persisted_workers = {}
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
        # any ALTER, so a failure midway leaves the DB in its
        # pre-migration shape and the next open retries the whole
        # migration instead of finding a half-migrated schema.
        # BEGIN IMMEDIATE also serialises concurrent openers, so two
        # processes migrating the same legacy DB cannot both see a
        # column missing and race the ALTER.
        self._db.execute("BEGIN IMMEDIATE")
        try:
            self._db.execute(SCHEMA); self._db.execute(ARCHIVED_SCHEMA)
            self._db.execute(WORKERS_SCHEMA)
            self._db.execute(EVENTS_SCHEMA)
            self._db.execute(PROCESSED_SCHEMA)
            # Pre-identity rows keep the legacy marker: created_by
            # is added WITHOUT a default, so existing rows read back
            # NULL -- distinct from an explicitly empty creator (""),
            # which must round-trip as "" and never migrate. The
            # marker is NOT stamped to a scope here: which operator
            # scope it migrates to depends on the deployment mode at
            # replay time ("shared" while still in shared-token
            # mode, "owner" after upgrading to owner/identity mode),
            # and only the create path migrates it, when the
            # currently authorized operator replays the key (see
            # queue.add). Stamping "owner" at open would duplicate
            # the task on a shared-mode replay.
            for table in ("tasks", "archived_tasks"):
                cols=[r[1] for r in self._db.execute(
                    f"PRAGMA table_info({table})")]
                for col, ddl in NEW_COLS:
                    if col not in cols:
                        self._db.execute(
                            f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")
                # Backfill the SEPARATE pending-notification marker
                # for pre-identity terminal rows whose notification
                # was never delivered. It must survive a later
                # create-key replay migrating created_by (which
                # clears only the legacy marker); confirmed delivery
                # sets notified=1 and clears it in the same save,
                # so this backfill never resurrects a delivered one.
                self._db.execute(
                    f"UPDATE {table} SET "
                    "notification_recovery_pending=1 "
                    "WHERE created_by IS NULL "
                    "AND status IN ('done','failed') "
                    "AND COALESCE(notified,0)=0")
            # Processed-key order is the eviction order; legacy tables
            # have no seq column, so backfill it from insertion rowid.
            # task_id/worker are the attribution bound in the same
            # record as the key; legacy rows get '' (unattributed:
            # the bare key binds neither task nor executor and must
            # never migrate on separate evidence).
            pcols=[r[1] for r in self._db.execute(
                "PRAGMA table_info(processed_keys)")]
            for col in ("seq INTEGER", "task_id TEXT DEFAULT ''",
                        "worker TEXT DEFAULT ''"):
                if col.split()[0] not in pcols:
                    self._db.execute(
                        f"ALTER TABLE processed_keys ADD COLUMN {col}")
            self._db.execute(
                "UPDATE processed_keys SET seq=rowid WHERE seq IS NULL")
            self._db.commit()
        except Exception:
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
                def row(t):
                    return (t.id, t.title, t.prompt, t.status.value, t.result, t.error, t.retries,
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
                         # Legacy marker round-trips as NULL until the
                         # create path migrates it to an operator
                         # scope; an explicitly empty creator stays "".
                         None if getattr(t, "created_by_legacy", False)
                         and not getattr(t, "created_by", "")
                         else getattr(t, "created_by", "") or "",
                         1 if getattr(t, "notification_recovery_pending",
                                      False) else 0,
                         json.dumps(_delivered_channels(getattr(
                             t, "notification_delivered_channels",
                             []) or [])))
                # Active and archived sets sync EXACTLY, deletions
                # included, in this transaction: an insert-only sync
                # would resurrect an archived task as active on
                # restart (and an unarchived one in both tables).
                # Only new/modified/moved rows are written, though:
                # the archive has no cumulative cap, so rewriting
                # every archived row (and binding every archived id
                # into one NOT IN (...) statement, past SQLite's
                # variable limit) on each heartbeat save made save
                # cost -- and eventually failure -- grow with total
                # history. Changed rows upsert by hash comparison
                # against the last committed state; departed ids
                # delete one by one (difference set, never a
                # chunked NOT IN that would delete other chunks).
                pending_cache={}
                for table, tasks in (("tasks", snap["tasks"]),
                                     ("archived_tasks",
                                      snap.get("archived") or [])):
                    rows={t.id: row(t) for t in tasks}
                    hashes={tid: _row_hash(r) for tid, r in rows.items()}
                    committed=self._persisted_rows[table]
                    if committed is None:
                        # First save through this store: read the
                        # committed hashes once (a legacy row whose
                        # stored JSON formatting differs rewrites
                        # once, then matches).
                        committed={r[0]: _row_hash(tuple(r)) for r in
                                   self._db.execute(
                                       f"SELECT {COLS} FROM {table}")}
                    placeholders=",".join("?"*len(COLS.split(",")))
                    for tid, r in rows.items():
                        if committed.get(tid) != hashes[tid]:
                            self._db.execute(
                                f"INSERT OR REPLACE INTO {table}({COLS}) "
                                f"VALUES ({placeholders})", r)
                    # Ids actually in the table but not in the
                    # snapshot (moved to the other table, or left
                    # by an earlier writer) delete individually.
                    existing={r[0] for r in self._db.execute(
                        f"SELECT id FROM {table}")}
                    departed=sorted(existing - rows.keys())
                    if departed:
                        self._db.executemany(
                            f"DELETE FROM {table} WHERE id=?",
                            [(tid,) for tid in departed])
                    pending_cache[table]=hashes
                pending_workers={}
                for w in snap["workers"]:
                    data=json.dumps(w, ensure_ascii=False)
                    digest=hashlib.sha256(data.encode()).hexdigest()
                    pending_workers[w["name"]]=digest
                    if self._persisted_workers.get(w["name"]) != digest:
                        self._db.execute(
                            "INSERT OR REPLACE INTO workers VALUES (?,?)",
                            (w["name"], data))
                all_evs = snap["events"]
                watermark = self._persisted_event_seq
                for e in all_evs:
                    if watermark is not None and e["seq"] <= watermark:
                        continue
                    self._db.execute("INSERT OR REPLACE INTO events VALUES (?,?,?,?,?,?)",
                        (e["seq"], e["ts"], e["type"], e["task_id"], e["worker"],
                         json.dumps(e["detail"], ensure_ascii=False)))
                if all_evs:
                    self._db.execute("DELETE FROM events WHERE seq < ?", (all_evs[0]["seq"],))
                pending_event_seq = all_evs[-1]["seq"] if all_evs else watermark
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
                attribution=snap.get("processed_attribution") or {}
                proc_rows=[(k, i,
                            attribution.get(k, ("", ""))[0],
                            attribution.get(k, ("", ""))[1])
                           for i, k in enumerate(retained)]
                pending_processed=hashlib.sha256(
                    repr(proc_rows).encode()).hexdigest()
                if pending_processed != self._persisted_processed:
                    self._db.execute("DELETE FROM processed_keys")
                    self._db.executemany(
                        "INSERT INTO processed_keys(key, seq, task_id, worker) "
                        "VALUES (?,?,?,?)", proc_rows)
                self._db.commit()
                # Only now does the hash cache describe the DB; a
                # failed save above leaves it matching the
                # rolled-back state, so the retry rewrites exactly
                # the rows that never landed.
                self._persisted_rows.update(pending_cache)
                self._persisted_event_seq = pending_event_seq
                self._persisted_processed = pending_processed
                self._persisted_workers = pending_workers
                # Notification completions THIS snapshot held are
                # now committed; forget their re-save tracking. A
                # completion that landed after the snapshot (its
                # snapshot row still un-notified) stays tracked.
                queue.mark_notifications_persisted(
                    [t.id for t in snap["tasks"]
                     + (snap.get("archived") or [])
                     if getattr(t, "notified", False)])
                # Same for partial channel acks: forget exactly
                # the channels the committed snapshot rows carry,
                # so an ack that landed after the snapshot stays
                # tracked until a save actually holds it.
                queue.mark_notification_channels_persisted(
                    {t.id: list(getattr(
                        t, "notification_delivered_channels", [])
                        or [])
                     for t in snap["tasks"]
                     + (snap.get("archived") or [])})
            except Exception:
                self._db.rollback()
                raise
    def load(self, resume=True):
        """Load queue; running tasks go back to pending when resume (crash recovery)."""
        q = TaskQueue()
        with self._lock:
            rows = self._db.execute(f"SELECT {COLS} FROM tasks ORDER BY created_at").fetchall()
            archived_rows = self._db.execute(
                f"SELECT {COLS} FROM archived_tasks ORDER BY created_at").fetchall()
            ev_rows = self._db.execute(
                "SELECT seq,ts,type,task_id,worker,detail FROM events ORDER BY seq").fetchall()
            key_rows = self._db.execute(
                "SELECT key, task_id, worker FROM processed_keys "
                "ORDER BY seq, rowid").fetchall()
            worker_rows = self._db.execute("SELECT name,data FROM workers").fetchall()
            # Prime the committed-row hash cache from what was just
            # read: the next save then writes only rows the load
            # repairs/resumes actually changed, not the whole
            # archive again.
            self._persisted_rows={
                "tasks": {r[0]: _row_hash(tuple(r)) for r in rows},
                "archived_tasks": {r[0]: _row_hash(tuple(r))
                                   for r in archived_rows}}
        repairs = []
        truncations = []  # (task_id, worker, detail) legacy-limit repairs
        def build(r, archived=False):
            status = TaskStatus(r[3])
            resumed = bool(resume and not archived
                           and status == TaskStatus.RUNNING)
            if resumed: status = TaskStatus.PENDING
            deps, dropped = _safe_depends_on(r[9])
            if dropped: repairs.append((r[0], deps, dropped))
            # Recovery, not a new request: rows written before the
            # 100-artifact request cap existed load COMPLETE --
            # every stored reference (101+) and over-long name/url
            # preserved; the cap binds only new creates/additions.
            # Required capabilities likewise: they are a claim
            # gate, so every label is preserved exactly --
            # truncating/clipping them would let a worker lacking
            # the dropped label claim the task. New requests keep
            # the caps (queue.normalize_*).
            artifacts, _dropped = recover_artifacts(
                json.loads(r[15] or "[]"))
            req_caps = recover_capability_labels(
                json.loads(r[16] or "[]"))
            # created_by round-trips exactly as stored: NULL is the
            # pre-identity legacy marker (kept as a flag, output as
            # ""), an explicitly empty creator stays "" and is not
            # legacy, and a non-text stored value is explicit junk,
            # not the marker. No scope is stamped here -- migration
            # happens only on an authorized operator replay.
            raw_created_by = r[28] if len(r) > 28 else None
            created_by_legacy = raw_created_by is None
            created_by = raw_created_by \
                if isinstance(raw_created_by, str) else ""
            # Pending-notification marker: stored column, or derived
            # for a pre-identity terminal row still undelivered
            # (the migration backfills the column too). Separate
            # from created_by_legacy: migrating the creator on a
            # create replay must not clear it; only confirmed
            # delivery (notified=1, marker cleared in that save)
            # closes the recovery window.
            notified = bool(r[27])
            recovery_pending = bool(
                (len(r) > 29 and r[29])
                or (created_by_legacy and not notified
                    and status in (TaskStatus.DONE, TaskStatus.FAILED)))
            # Rows cascade-failed before that transition settled
            # its notification: failed, no executor left
            # (claimed_by cleared by the cascade -- an executor
            # result failure keeps its worker), dependency error.
            # No notification was ever owed or can be replayed, so
            # settle it here instead of leaving it unarchivable
            # (and blocking its parent) forever. A genuinely
            # undelivered executor notification keeps claimed_by
            # and stays pending/restricted.
            if status == TaskStatus.FAILED and not notified \
                    and not (r[11] or "") \
                    and isinstance(r[5], str) and (
                        r[5].startswith("dependency ")
                        or r[5] in ("dependency failed",
                                    "dependency cycle")):
                notified = True
                recovery_pending = False
            # Per-channel delivery record: the same contract
            # save() writes (see _delivered_channels) -- every
            # deduped non-empty channel name survives, however
            # long or however many, so an acked channel is never
            # re-sent after a restart. A corrupt value reads as
            # nothing delivered (at-least-once re-send).
            try:
                raw_channels = json.loads(r[30] or "[]") \
                    if len(r) > 30 else []
            except Exception:
                raw_channels = []
            delivered_channels = _delivered_channels(raw_channels)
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
                     notified=notified,
                     created_by=created_by,
                     created_by_legacy=created_by_legacy,
                     notification_recovery_pending=recovery_pending,
                     notification_delivered_channels=delivered_channels)
            return t
        for r in rows:
            t = build(r)
            q._tasks[t.id] = t
        for r in archived_rows:
            t = build(r, archived=True)
            if t.id not in q._tasks:  # active row wins a corrupt dup
                q._archived[t.id] = t
        for t in list(q._tasks.values()) + list(q._archived.values()):
            if t.idempotency_key and not t.created_by_legacy:
                # Scoped to creator, as in queue.add, rebuilt from
                # BOTH tables: archiving preserves the dedup record.
                # A legacy-marker task is deliberately not indexed
                # under the empty scope: an explicit-empty creator
                # must not dedup against it, and operator migration
                # scans for the marker instead.
                q._idem.setdefault(
                    f"{t.created_by}\0{t.idempotency_key}", t.id)
        for name, data in worker_rows:
            try:
                w=json.loads(data)
                w.pop("online", None); w.pop("active_count", None)  # recomputed
                w.pop("quota_tier", None); w.pop("dispatch_rank", None)
                for _f, _hi in (("weekly_free_quota_percent", 100),
                                ("weekly_free_quota_resets_at",
                                 QUOTA_RESETS_AT_MAX),
                                ("quota_reported_at", None)):
                    _v = w.get(_f)
                    if isinstance(_v, bool) or not isinstance(_v, (int, float)) \
                            or _v != _v or _v in (float("inf"), float("-inf")) \
                            or _v < 0 or (_hi is not None and _v > _hi):
                        w[_f] = None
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
        # Attribution is restored only when the same record binds
        # both task and worker; a legacy bare key stays unattributed.
        if MAX_PROCESSED_KEYS > 0:
            key_rows=key_rows[-MAX_PROCESSED_KEYS:]
        else:
            key_rows=[]
        q._processed={
            r[0]: (r[1], r[2])
            if isinstance(r[1], str) and r[1]
            and isinstance(r[2], str) and r[2] else None
            for r in key_rows}
        for tid, deps, dropped in repairs:
            q.record_event("depends_on_repaired", tid,
                           detail={"kept": deps, "dropped": dropped})
        for tid, worker, detail in truncations:
            q.record_event("legacy_limits_repaired", tid, worker=worker,
                           detail=detail)
        return q
    def close(self): self._db.close()
