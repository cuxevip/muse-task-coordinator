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
                    QUOTA_RESETS_AT_MAX, has_lone_surrogate,
                    channel_identity, materialize_deep_snapshots,
                    default_task_ledger, default_progress_ledger,
                    normalize_lone_surrogates, sanitize_text_value,
                    _dumps_json_value, dumps_js_json,
                    normalize_js_number)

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
 notification_delivered_channels TEXT DEFAULT '[]',
 quota_yield_since REAL DEFAULT 0,
 result_json TEXT, error_json TEXT,
 notification_settled_no_channel INTEGER DEFAULT 0,
 assigned_worker TEXT DEFAULT '', attachments TEXT DEFAULT '[]',
 deadline_at REAL DEFAULT 0, deadline_action TEXT DEFAULT '',
 stale_notified INTEGER DEFAULT 0,
 reap_count INTEGER NOT NULL DEFAULT 0)"""
# Archived terminal tasks: same columns, own table, out of the
# active quota but retained complete and restorable (queue.
# archive_terminal). Create-idempotency records are rebuilt from
# BOTH tables on load, so archiving never loses a dedup record.
ARCHIVED_SCHEMA = SCHEMA.replace("tasks(", "archived_tasks(", 1)
WORKERS_SCHEMA = """CREATE TABLE IF NOT EXISTS workers(name TEXT PRIMARY KEY, data TEXT)"""
EVENTS_SCHEMA = """CREATE TABLE IF NOT EXISTS events(
 seq INTEGER PRIMARY KEY, ts REAL, type TEXT, task_id TEXT, worker TEXT, detail TEXT)"""
# processed_keys keeps its ORIGINAL one-column shape forever:
# the pre-v0.7 hub saves with a column-list-free single-value
# INSERT INTO processed_keys VALUES (?), which SQLite refuses
# outright ("table processed_keys has 4 columns but 1 values
# were supplied") once seq/task_id/worker live on the same
# table -- a rollback to the old hub then rolled back EVERY
# save transaction, tasks and all. Order/attribution therefore
# live in the side table processed_key_meta, which the old hub
# simply ignores; its inserts land in processed_keys exactly
# as before, and this hub backfills meta for them on open
# (unattributed, newest in eviction order). Databases an
# interim build already migrated to the 4-column shape are
# converted back on open (see __init__).
PROCESSED_SCHEMA = """CREATE TABLE IF NOT EXISTS processed_keys(
 key TEXT PRIMARY KEY)"""
PROCESSED_META_SCHEMA = """CREATE TABLE IF NOT EXISTS processed_key_meta(
 key TEXT PRIMARY KEY, seq INTEGER,
 task_id TEXT DEFAULT '', worker TEXT DEFAULT '')"""
# The per-channel delivery record also lives in a side table
# the old hub ignores. notification_delivered_channels is a
# column the pre-v0.7 hub does not know: rolling back to it,
# its save (INSERT OR REPLACE with its own column list)
# rewrites each task row without that column, resetting it to
# the '[]' default -- every partial-delivery acknowledgement
# (bark delivered, webhook owed) was silently cleared, so the
# next retry after re-upgrading re-sent the delivered channel.
# save() therefore writes the record to BOTH the column and
# this side table in the same transaction; the old hub's
# replace clears only the column, and load() merges the side
# record back (the first save then rewrites the column). A
# record legitimately cleared by this hub (fresh claim, cascade
# settle) deletes its side row in that same save, so nothing
# resurrects; departed tasks' side rows delete with them.
DELIVERED_CHANNELS_META_SCHEMA = """CREATE TABLE IF NOT EXISTS
 notification_delivered_channel_meta(
 task_id TEXT PRIMARY KEY, channels TEXT DEFAULT '[]')"""
# Structured result/error type info also lives in a side table
# the old hub ignores, for the same rollback reason: result_json/
# error_json are columns the pre-structured-value hub does not
# know, so its save (INSERT OR REPLACE with its own column list)
# rewrites each task row without them, resetting both to NULL --
# the TEXT columns still carry the JSON text, but the type is
# gone and a structured {"answer": [...]} would reload as the
# plain string '{"answer": [...]}' after re-upgrading. save()
# therefore writes the JSON columns to BOTH the row and this
# side table in the same transaction; the old hub's replace
# clears only the columns, and load() merges the side record
# back -- but only where the side record's value VERSION still
# matches the row (see _value_version): the TEXT column holding
# exactly that JSON text is not proof, because the old hub can
# genuinely submit a new plain string whose content happens to
# be that same text ('["e1"]'), and display-text equality would
# resurrect the old structured type over the new string. A
# value legitimately back to a plain string deletes its side
# row in that same save, so nothing resurrects; departed tasks'
# side rows delete with them.
VALUE_META_SCHEMA = """CREATE TABLE IF NOT EXISTS
 task_value_meta(
 task_id TEXT PRIMARY KEY, result_json TEXT, error_json TEXT,
 result_version TEXT, error_version TEXT)"""
COLS = ("id,title,prompt,status,result,error,retries,created_at,finished_at,"
        "depends_on,context,claimed_by,heartbeat_at,priority,idempotency_key,artifacts,"
        "required_capabilities,role,expected_output,acceptance,budget,task_ledger,"
        "progress_ledger,stall_count,input_request,updated_at,claim_id,notified,created_by,"
        "notification_recovery_pending,notification_delivered_channels,"
        "quota_yield_since,result_json,error_json,"
        "notification_settled_no_channel,assigned_worker,attachments,deadline_at,deadline_action,stale_notified,reap_count")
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
            ("notification_delivered_channels","TEXT DEFAULT '[]'"),
            # First quota yield of the current pending round
            # (queue.Task.quota_yield_since): persisted so the
            # 60-second anti-starvation window survives restart.
            ("quota_yield_since","REAL DEFAULT 0"),
            # Structured result/error in JS JSON form; the
            # plain result/error TEXT columns keep the string
            # form (or the same JSON text for a structured
            # value, so an older hub still sees the content).
            # NULL means the TEXT column is the value itself.
            ("result_json","TEXT"),
            ("error_json","TEXT"),
            # Settled only for lack of a notification channel
            # (queue.Task.notification_settled_no_channel): not
            # delivery, resendable once a channel is configured.
            ("notification_settled_no_channel",
             "INTEGER DEFAULT 0"),
            # Directed dispatch target (queue.Task.assigned_worker);
            # old rows default '' = anyone may claim.
            ("assigned_worker", "TEXT DEFAULT ''"),
            ("attachments", "TEXT DEFAULT '[]'"),
            ("deadline_at", "REAL DEFAULT 0"),
            ("deadline_action", "TEXT DEFAULT ''"),
            ("stale_notified", "INTEGER DEFAULT 0"),
            # Lease-reap count (queue.Task.reap_count, v0.8.3).
            ("reap_count", "INTEGER NOT NULL DEFAULT 0"))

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

def _value_version_hash(parts):
    h=hashlib.sha256()
    for part in parts:
        data=part.encode("utf-8", "surrogatepass") \
            if isinstance(part, str) else repr(part).encode()
        h.update(b"%d:" % len(data)); h.update(data); h.update(b";")
    return h.hexdigest()

def _value_version(task_id, field, text, retries, finished_at):
    """Verifiable version of one structured result/error value.

    Binds the side-table type record to the submission that
    produced the value, not to its display text, and
    distinguishes a FIELD update from a mere termination-time
    update. Two candidate hashes are stored ("v2:<exact>:
    <retained>"):

    - exact binds retries+finished_at: an old hub that merely
      re-saves the row (claim, heartbeat, ledger, notify -- none
      of which move retries/finished_at) keeps it, so the type
      restores.
    - retained covers the old-hub transitions that move
      finished_at WITHOUT writing this field. For error that is
      an empty-reason cancel: status becomes canceled and
      finished_at moves, but retries and the error text do not
      -- so the retained hash binds retries (and the canceled
      transition) and deliberately not finished_at. A failure
      submission writing a NEW plain string with identical
      content ('["e1"]') increments retries, so neither
      candidate matches and load() keeps the string; a later
      empty cancel of that new string still mismatches on
      retries. For result the retained transitions are failure
      (retries/finished_at move, result kept) and cancel: the
      only old-hub path that WRITES result is a done submission,
      so the retained hash binds the text to a non-done status;
      a new plain-string result lands done with a moved
      finished_at and matches neither candidate.

    Display-text equality alone never restores a type, and an
    unversioned side record proves nothing. Computed from the
    stored row values on both sides (save row tuple, load DB
    row), so the two agree exactly. Pre-v2 versions (a bare
    exact hash) still verify on the exact candidate only; the
    open-time backfill / next save restamps them to v2 while
    the JSON column is present to prove the value.
    """
    exact=_value_version_hash(
        ("task-value-version-v2-exact", field, task_id, text,
         f"{type(retries).__name__}:{retries!r}",
         f"{type(finished_at).__name__}:{finished_at!r}"))
    if field=="error":
        retained=_value_version_hash(
            ("task-value-version-v2-retained", field, task_id,
             text, f"{type(retries).__name__}:{retries!r}",
             "canceled-without-error-update"))
    else:
        retained=_value_version_hash(
            ("task-value-version-v2-retained", field, task_id,
             text, "retained-without-result-update"))
    return f"v2:{exact}:{retained}"

def _value_version_matches(side_version, task_id, field, text,
                           retries, finished_at, status,
                           cancel_reason=None):
    """Does a side record's version prove this row's value?

    Exact candidate: retries+finished_at unchanged since the
    structured value was saved. Retained candidate: the row
    moved only through a transition that does not write this
    field (see _value_version) -- error via an empty-reason
    cancel (canceled, retries unchanged, finished_at free to
    move), result via failure/cancel (any non-done status).
    A same-text new submission matches neither: a failure
    increments retries, a done result submission moves
    finished_at into done status. A cancel WITH a reason is a
    field update, not a retained transition: its row is
    identical to an empty-reason cancel when the reason equals
    the old JSON text, so the retained candidate requires
    positive evidence: the task_canceled event the old hub
    recorded must be present with an empty reason
    (cancel_reason == ""). A missing event -- evicted from the
    retained window, or never recorded -- is NOT an empty
    reason: the row cannot distinguish the two cancels, so
    the string the old hub may have written is kept rather
    than resurrecting the old type. The exact candidate is
    not vetoed: a structured value saved on an already-
    canceled task and merely re-saved by the old hub is exact.
    """
    if not isinstance(side_version, str) or not side_version:
        return False
    current=_value_version(task_id, field, text, retries,
                           finished_at)
    if side_version==current:
        return True
    parts=side_version.split(":")
    if len(parts)==3 and parts[0]=="v2":
        if parts[1]==current.split(":")[1]:
            return True
        if parts[2]!=current.split(":")[2]:
            return False
        if field=="error":
            return status=="canceled" and cancel_reason==""
        return status!="done"
    # Pre-v2 bare exact hash (retries+finished_at, v1 domain).
    return side_version==_value_version_hash(
        ("task-value-version-v1", field, task_id, text,
         f"{type(retries).__name__}:{retries!r}",
         f"{type(finished_at).__name__}:{finished_at!r}"))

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
    re-sends, at-least-once, never loses delivery). Names are
    identities: a lone-surrogate custom channel and its U+FFFD
    spelling round-trip as distinct entries -- save() writes
    them JSON-escaped (ensure_ascii), load() reads the exact
    spelling back, never merged by the text sanitizer.
    """
    channels=[]
    if isinstance(value, (list, tuple)):
        for channel in value:
            if isinstance(channel, str) and channel:
                channel=channel_identity(channel)
                if channel not in channels:
                    channels.append(channel)
    return channels

def _capability_labels_json(labels):
    """Capability labels as stored JSON, old identity preserved.

    A recovered legacy label carrying a lone surrogate is a
    distinct identity from its U+FFFD spelling (see
    queue.legacy_capability_labels): it must round-trip through
    SQLite in its exact old spelling -- as a JSON \\ud800 escape,
    which binds as plain ASCII -- never merged into U+FFFD by the
    persistence-boundary sanitizer, or the next restart would
    hand the task to a U+FFFD ceiling. Ordinary labels (and valid
    surrogate pairs, one astral character) normalize as before.
    """
    if isinstance(labels, str):
        labels=[labels]
    out=[]
    for label in labels or []:
        if isinstance(label, str):
            out.append(label if has_lone_surrogate(label)
                       else normalize_lone_surrogates(label))
        else:
            out.append(sanitize_text_value(label))
    return _dumps_json_value(out)

def _worker_json(worker):
    """Worker card as stored JSON, capability identity preserved.

    Same rule as _capability_labels_json for the card's
    capabilities (a recovered exact-spelling label must not merge
    into U+FFFD on save); every other field takes the usual
    U+FFFD sanitizer. ensure_ascii escapes the lone surrogate
    (and any other non-ASCII) so the row binds as ASCII and loads
    back byte-identical in identity.
    """
    payload=sanitize_text_value(
        {k: v for k, v in worker.items() if k != "capabilities"})
    payload["capabilities"]=json.loads(_capability_labels_json(
        worker.get("capabilities") or []))
    return _dumps_json_value(payload)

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
        # Last-committed state for change-scoped saves: the queue
        # object it describes, per-table {id: (task, revision,
        # container fingerprint, row hash)}, and workers/events/
        # processed fingerprints. save() snapshots only records
        # that changed against this state, so a heartbeat neither
        # copies, scans, hashes, nor rewrites the (unbounded)
        # archive bodies. Updated only after a successful commit:
        # a rolled-back save leaves the cache describing the DB
        # exactly as it still is, so the retry rewrites exactly
        # the records that never landed. None until first
        # commit/load prime.
        self._persisted = None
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
            self._db.execute(PROCESSED_META_SCHEMA)
            self._db.execute(DELIVERED_CHANNELS_META_SCHEMA)
            self._db.execute(VALUE_META_SCHEMA)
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
            # Backfill the delivered-channels side table from
            # the column (a database written before the side
            # table existed): INSERT OR IGNORE, so a side record
            # that survived an old-hub rollback -- column reset
            # to '[]' by its replace -- is never overwritten by
            # the cleared column, and a legitimately cleared
            # record (column '[]', side row deleted by save)
            # stays cleared. Active rows win a corrupt duplicate
            # id over archived ones, as in load().
            for table in ("tasks", "archived_tasks"):
                self._db.execute(
                    "INSERT OR IGNORE INTO "
                    "notification_delivered_channel_meta"
                    "(task_id, channels) "
                    "SELECT id, notification_delivered_channels "
                    f"FROM {table} "
                    "WHERE notification_delivered_channels "
                    "IS NOT NULL "
                    "AND notification_delivered_channels "
                    "NOT IN ('', '[]')")
            # Value-version columns on a side table an earlier
            # build created without them.
            vcols=[r[1] for r in self._db.execute(
                "PRAGMA table_info(task_value_meta)")]
            for col in ("result_version", "error_version"):
                if col not in vcols:
                    self._db.execute(
                        "ALTER TABLE task_value_meta "
                        f"ADD COLUMN {col} TEXT")
            # Backfill the value side table from the columns (a
            # database written before the side table existed, or
            # by an interim build with the columns but no side
            # table / no value versions): a non-NULL JSON column
            # is the current truth and replaces any older side
            # record, stamped with the value version of the row
            # as it stands. Rows whose columns are both NULL are
            # untouched -- that is either a plain-string value
            # (side row legitimately deleted by save) or an
            # old-hub rollback that cleared the columns, whose
            # surviving side record (version included) must be
            # preserved for load() to merge back, never erased
            # or re-stamped here: re-stamping from the cleared
            # row would bless whatever string the old hub last
            # wrote as the structured value's version. Only rows
            # whose side record is missing, stale, or unversioned
            # are read, so a steady-state open scans no bodies.
            # Active rows win a corrupt duplicate id over
            # archived ones, as in load(): archived first, then
            # active replaces.
            for table in ("archived_tasks", "tasks"):
                stale=self._db.execute(
                    "SELECT t.id, t.result, t.error, t.retries, "
                    "t.finished_at, t.result_json, t.error_json "
                    f"FROM {table} t LEFT JOIN task_value_meta m "
                    "ON m.task_id=t.id "
                    "WHERE (t.result_json IS NOT NULL "
                    "OR t.error_json IS NOT NULL) "
                    "AND (m.task_id IS NULL "
                    "OR m.result_json IS NOT t.result_json "
                    "OR m.error_json IS NOT t.error_json "
                    "OR (t.result_json IS NOT NULL "
                    "AND (m.result_version IS NULL "
                    "OR m.result_version NOT LIKE 'v2:%')) "
                    "OR (t.error_json IS NOT NULL "
                    "AND (m.error_version IS NULL "
                    "OR m.error_version NOT LIKE 'v2:%')))"
                    ).fetchall()
                self._db.executemany(
                    "INSERT OR REPLACE INTO task_value_meta"
                    "(task_id, result_json, error_json, "
                    "result_version, error_version) "
                    "VALUES (?,?,?,?,?)",
                    [(tid, result_json, error_json,
                      _value_version(tid, "result", result_text,
                                     retries, finished_at)
                      if result_json is not None else None,
                      _value_version(tid, "error", error_text,
                                     retries, finished_at)
                      if error_json is not None else None)
                     for tid, result_text, error_text, retries, \
                         finished_at, result_json, error_json \
                         in stale])
            # Processed-key order is the eviction order, and
            # task_id/worker are the attribution bound in the same
            # record as the key; both live in processed_key_meta
            # so processed_keys itself keeps the one-column shape
            # the pre-v0.7 hub's column-list-free single-value
            # INSERT requires (see PROCESSED_SCHEMA). A database
            # an interim build migrated to seq/task_id/worker
            # columns ON processed_keys is converted back here,
            # in this same transaction: order/attribution copy
            # to the side table, then the table is rebuilt
            # one-column, keys and insertion order preserved --
            # after this open, the old hub can save against the
            # database again instead of rolling back every save.
            mcols=[r[1] for r in self._db.execute(
                "PRAGMA table_info(processed_key_meta)")]
            for col in ("seq INTEGER", "task_id TEXT DEFAULT ''",
                        "worker TEXT DEFAULT ''"):
                if col.split()[0] not in mcols:
                    self._db.execute(
                        "ALTER TABLE processed_key_meta "
                        f"ADD COLUMN {col}")
            pcols=[r[1] for r in self._db.execute(
                "PRAGMA table_info(processed_keys)")]
            if any(col in pcols
                   for col in ("seq", "task_id", "worker")):
                seq_expr="COALESCE(seq, rowid)" \
                    if "seq" in pcols else "rowid"
                task_expr="COALESCE(task_id, '')" \
                    if "task_id" in pcols else "''"
                worker_expr="COALESCE(worker, '')" \
                    if "worker" in pcols else "''"
                # Upsert, preserving a non-empty side-table
                # attribution when the 4-column row carries
                # none (an interim build that merely opened
                # the database added the columns and stamped
                # seq=rowid without ever saving attribution).
                self._db.execute(
                    "INSERT INTO processed_key_meta"
                    "(key, seq, task_id, worker) "
                    f"SELECT key, {seq_expr}, {task_expr}, "
                    f"{worker_expr} FROM processed_keys WHERE 1 "
                    "ON CONFLICT(key) DO UPDATE SET "
                    "seq=excluded.seq, "
                    "task_id=CASE WHEN excluded.task_id='' "
                    "THEN processed_key_meta.task_id "
                    "ELSE excluded.task_id END, "
                    "worker=CASE WHEN excluded.worker='' "
                    "THEN processed_key_meta.worker "
                    "ELSE excluded.worker END")
                self._db.execute(
                    "DROP TABLE IF EXISTS "
                    "processed_keys_one_column_rebuild")
                self._db.execute(
                    "CREATE TABLE processed_keys_one_column_rebuild"
                    "(key TEXT PRIMARY KEY)")
                self._db.execute(
                    "INSERT INTO processed_keys_one_column_rebuild"
                    "(key) SELECT key FROM processed_keys "
                    "ORDER BY rowid")
                self._db.execute("DROP TABLE processed_keys")
                self._db.execute(
                    "ALTER TABLE processed_keys_one_column_rebuild "
                    "RENAME TO processed_keys")
            # Orphan meta (its key evicted/deleted without the
            # side row) must not resurrect a stale attribution
            # if the bare key is ever inserted again.
            self._db.execute(
                "DELETE FROM processed_key_meta WHERE NOT EXISTS "
                "(SELECT 1 FROM processed_keys "
                "WHERE processed_keys.key="
                "processed_key_meta.key)")
            # Keys with no meta row are legacy rows, or rows the
            # old hub inserted while rolled back: unattributed
            # (the bare key binds neither task nor executor and
            # must never migrate on separate evidence), ordered
            # by insertion rowid after every seq the retained
            # window already carries -- newest, matching the
            # order the old hub appended them in. (seq=rowid
            # would misorder them when existing seq values
            # carry an offset, e.g. preserved from a converted
            # 4-column table whose rowids were rebuilt small.)
            base=self._db.execute(
                "SELECT COALESCE(MAX(seq), -1) "
                "FROM processed_key_meta "
                "WHERE typeof(seq) IN ('integer', 'real')"
            ).fetchone()[0]
            missing=[r[0] for r in self._db.execute(
                "SELECT p.key FROM processed_keys p "
                "LEFT JOIN processed_key_meta m ON m.key=p.key "
                "WHERE m.key IS NULL AND p.key IS NOT NULL "
                "ORDER BY p.rowid")]
            if missing:
                self._db.executemany(
                    "INSERT INTO processed_key_meta"
                    "(key, seq, task_id, worker) VALUES (?,?,?,?)",
                    [(key, base + 1 + i, "", "")
                     for i, key in enumerate(missing)])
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

        The snapshot is change-scoped against the last committed
        state: unchanged records (above all the unbounded archive)
        are neither copied, body-scanned, hashed, nor rewritten --
        a heartbeat save processes only the rows that changed.
        A row's body is processed when it is new, modified, or
        moved between the active/archived tables, and both sides
        of a move land in this one transaction.
        """
        with self._lock:
            snap = queue.snapshot(self._persisted)
            try:
                # Persistence boundary, same U+FFFD rule as ingress
                # and the envelope: even a directly-mutated task
                # object cannot brick every save with a lone
                # surrogate SQLite cannot bind -- the row lands in
                # the normalized form the envelope ships and load
                # reads back. Clean values pass through unchanged.
                # The one exception is required_capabilities: a
                # recovered legacy lone-surrogate label keeps its
                # exact old identity in stored JSON (see
                # _capability_labels_json), never merged to U+FFFD.
                def _text(v):
                    return normalize_lone_surrogates(v) \
                        if isinstance(v, str) else v
                def _json(v, **kw):
                    # Preserving encoder: a directly-mutated
                    # 1.0 / -0.0 in a JSON column round-trips
                    # as itself (fingerprint contract), while
                    # the iterative walk binds a ledger nested
                    # past the C encoder's recursion limit.
                    return _dumps_json_value(
                        sanitize_text_value(v), **kw)
                def _int_col(v, lo, hi):
                    try:
                        return max(lo, min(hi, int(v or 0)))
                    except (TypeError, ValueError, OverflowError):
                        return 0
                def _float_col(v):
                    if isinstance(v, bool) \
                            or not isinstance(v, (int, float)):
                        return 0.0
                    number = normalize_js_number(v)
                    return float(number) if number is not None else 0.0
                def _value_columns(v):
                    # (TEXT column, JSON column): a string
                    # value is itself with a NULL JSON column;
                    # a structured value encodes once to JS
                    # JSON text carried by both (an older hub
                    # reading only TEXT still sees the
                    # content; the JSON column carries type).
                    if isinstance(v, str):
                        return _text(v), None
                    encoded = dumps_js_json(
                        sanitize_text_value(v),
                        ensure_ascii=False)
                    return encoded, encoded
                def row(t):
                    result_text, result_json = _value_columns(t.result)
                    error_text, error_json = _value_columns(t.error)
                    return (_text(t.id), _text(t.title), _text(t.prompt),
                         t.status.value, result_text,
                         error_text,
                         _int_col(t.retries, 0, 9223372036854775807),
                         _float_col(t.created_at),
                         _float_col(t.finished_at),
                         _json(t.depends_on),
                         _text(getattr(t, "context", "")),
                         _text(getattr(t, "claimed_by", "")),
                         _float_col(getattr(t, "heartbeat_at", 0.0)),
                         _int_col(getattr(t, "priority", 0),
                                  -1000, 1000),
                         _text(getattr(t, "idempotency_key", "")),
                         _json(getattr(t, "artifacts", []) or [],
                               ensure_ascii=False),
                         _capability_labels_json(
                             getattr(t, "required_capabilities", [])
                             or []),
                         _text(getattr(t, "role", "general")
                               or "general"),
                         _text(getattr(t, "expected_output", "") or ""),
                         _text(getattr(t, "acceptance", "") or ""),
                         _json(getattr(t, "budget", {}) or {},
                               ensure_ascii=False),
                         _json(getattr(t, "task_ledger", {}) or {},
                               ensure_ascii=False),
                         _json(getattr(t, "progress_ledger", {}) or {},
                               ensure_ascii=False),
                         _int_col(getattr(t, "stall_count", 0),
                                  0, 9223372036854775807),
                         _json(t.input_request, ensure_ascii=False)
                         if getattr(t, "input_request", None) is not None else None,
                         _float_col(getattr(t, "updated_at", 0.0)
                                    or t.created_at),
                         _text(getattr(t, "claim_id", "") or ""),
                         1 if getattr(t, "notified", False) else 0,
                         # Legacy marker round-trips as NULL until the
                         # create path migrates it to an operator
                         # scope; an explicitly empty creator stays "".
                         None if getattr(t, "created_by_legacy", False)
                         and not getattr(t, "created_by", "")
                         else _text(getattr(t, "created_by", "") or ""),
                         1 if getattr(t, "notification_recovery_pending",
                                      False) else 0,
                         # ensure_ascii: a lone-surrogate channel
                         # identity binds as a \ud800 JSON escape
                         # and loads back exact, never merged
                         # into its U+FFFD spelling.
                         _dumps_json_value(_delivered_channels(
                             getattr(
                                 t,
                                 "notification_delivered_channels",
                                 []) or [])),
                         # Persisted first-yield stamp (0 = the
                         # current pending round never yielded).
                         max(0.0, _float_col(getattr(
                             t, "quota_yield_since", 0.0))),
                         result_json, error_json,
                         1 if getattr(
                             t,"notification_settled_no_channel",
                             False) else 0,
                         _text(getattr(t,"assigned_worker","") or ""),
                         json.dumps(getattr(t,"attachments",[]) or [], ensure_ascii=False),
                         float(getattr(t,"deadline_at",0) or 0),
                         _text(getattr(t,"deadline_action","") or ""),
                         1 if getattr(t,"stale_notified",False) else 0,
                         max(0, _int_col(getattr(t,"reap_count",0),
                                         0, 9223372036854775807)))
                # Active and archived sets sync EXACTLY, deletions
                # included, in this transaction: an insert-only sync
                # would resurrect an archived task as active on
                # restart (and an unarchived one in both tables).
                # Only new/modified/moved rows are even built,
                # though: the snapshot hands over changed records
                # only, so an unchanged archived body is never
                # scanned, encoded, or hashed on a heartbeat save
                # (the archive has no cumulative cap; the old
                # build-and-hash-every-row save grew with total
                # history while holding the store lock). A changed
                # row whose content hash still matches the committed
                # row (a no-op assignment, a load repair that
                # reproduced the stored form) skips the write too.
                # Departed ids delete one by one (difference set,
                # never a chunked NOT IN that would delete other
                # chunks or bind every archived id past SQLite's
                # variable limit); a move between tables is an
                # upsert on one side plus a departed delete on the
                # other, in this same transaction.
                same_queue=self._persisted is not None and \
                    self._persisted.get("queue") is queue
                pending={"queue": queue,
                         "workers_fingerprint":
                             snap["workers_fingerprint"],
                         "events_fingerprint":
                             snap["events_fingerprint"],
                         "processed_fingerprint":
                             snap["processed_fingerprint"]}
                # Stored row per changed task, for the value
                # side table's version stamps below (computed
                # from the row values load() will read back).
                saved_rows={}
                for table, changed, all_ids, revisions in (
                        ("tasks", snap["tasks"], snap["task_ids"],
                         snap["task_revisions"]),
                        ("archived_tasks", snap.get("archived") or [],
                         snap["archived_ids"],
                         snap["archived_revisions"])):
                    if same_queue:
                        committed={tid: entry[3] for tid, entry in
                                   self._persisted[table].items()}
                    else:
                        # First save through this store (or a
                        # different queue): read the committed
                        # hashes once (a legacy row whose stored
                        # JSON formatting differs rewrites once,
                        # then matches).
                        committed={r[0]: _row_hash(tuple(r)) for r in
                                   self._db.execute(
                                       f"SELECT {COLS} FROM {table}")}
                    placeholders=",".join("?"*len(COLS.split(",")))
                    hashes={}
                    for t in changed:
                        r=row(t); tid=r[0]
                        saved_rows[tid]=r
                        hashes[tid]=_row_hash(r)
                        if committed.get(tid) != hashes[tid]:
                            self._db.execute(
                                f"INSERT OR REPLACE INTO {table}({COLS}) "
                                f"VALUES ({placeholders})", r)
                    # Ids actually in the table but not in the
                    # snapshot (moved to the other table, or left
                    # by an earlier writer) delete individually.
                    # Ids only -- no body is read for this.
                    existing=(set(committed) if same_queue else
                        {r[0] for r in self._db.execute(
                            f"SELECT id FROM {table}")})
                    departed=sorted(
                        existing - {_text(tid) for tid in all_ids})
                    if departed:
                        self._db.executemany(
                            f"DELETE FROM {table} WHERE id=?",
                            [(tid,) for tid in departed])
                    pending[table]={
                        _text(tid): (
                            ref, revision, fingerprint,
                            hashes.get(_text(tid),
                                       committed.get(_text(tid))))
                        for tid, (ref, revision, fingerprint)
                        in revisions.items()}
                # Delivered-channels side table, same transaction
                # as the task rows above: changed tasks sync their
                # record (a cleared record deletes its side row,
                # so a fresh claim's reset never resurrects), and
                # side rows for tasks no longer in either table
                # delete with them. Unchanged tasks keep the side
                # row their last save (or the open-time backfill)
                # wrote -- an old-hub rollback in between cleared
                # only the column, and load() merged the side
                # record back before this save could run.
                existing_side={r[0]: r[1] for r in self._db.execute(
                    "SELECT task_id, channels FROM "
                    "notification_delivered_channel_meta")}
                live_ids={_text(tid) for tid in
                          snap["task_ids"] + snap["archived_ids"]}
                for t in snap["tasks"] + (snap.get("archived")
                                          or []):
                    tid=_text(t.id)
                    channels=_delivered_channels(getattr(
                        t, "notification_delivered_channels",
                        []) or [])
                    desired=_dumps_json_value(channels) \
                        if channels else None
                    if existing_side.get(tid) == desired:
                        continue
                    if desired is None:
                        self._db.execute(
                            "DELETE FROM "
                            "notification_delivered_channel_meta "
                            "WHERE task_id=?", (tid,))
                    else:
                        self._db.execute(
                            "INSERT OR REPLACE INTO "
                            "notification_delivered_channel_meta"
                            "(task_id, channels) VALUES (?,?)",
                            (tid, desired))
                departed_side=sorted(
                    set(existing_side) - live_ids)
                if departed_side:
                    self._db.executemany(
                        "DELETE FROM "
                        "notification_delivered_channel_meta "
                        "WHERE task_id=?",
                        [(tid,) for tid in departed_side])
                # Structured-value side table, same transaction
                # and same contract as the delivered-channels one
                # above: changed tasks sync their result_json/
                # error_json record AND its value version (both
                # back to plain strings deletes the side row, so
                # a cleared structured value never resurrects),
                # departed tasks' rows delete with them, unchanged
                # tasks keep the row their last save (or the
                # open-time backfill) wrote -- an old-hub rollback
                # in between cleared only the columns, and load()
                # merged the side record back before this save
                # could run. The version re-stamps on every
                # changed save even when the JSON text is the
                # same: a submission that retained the value
                # moved retries/finished_at, and the stamp must
                # describe the row as now stored, or a later
                # old-hub re-save of THIS row would not match it.
                existing_value_side={r[0]: (r[1], r[2], r[3], r[4])
                    for r in self._db.execute(
                        "SELECT task_id, result_json, error_json, "
                        "result_version, error_version "
                        "FROM task_value_meta")}
                for t in snap["tasks"] + (snap.get("archived")
                                          or []):
                    tid=_text(t.id)
                    r=saved_rows[tid]
                    desired=(
                        r[32], r[33],
                        _value_version(tid, "result", r[4],
                                       r[6], r[8])
                        if r[32] is not None else None,
                        _value_version(tid, "error", r[5],
                                       r[6], r[8])
                        if r[33] is not None else None)
                    if existing_value_side.get(tid) == desired:
                        continue
                    if desired[:2] == (None, None):
                        self._db.execute(
                            "DELETE FROM task_value_meta "
                            "WHERE task_id=?", (tid,))
                    else:
                        self._db.execute(
                            "INSERT OR REPLACE INTO task_value_meta"
                            "(task_id, result_json, error_json, "
                            "result_version, error_version) "
                            "VALUES (?,?,?,?,?)",
                            (tid,) + desired)
                departed_value_side=sorted(
                    set(existing_value_side) - live_ids)
                if departed_value_side:
                    self._db.executemany(
                        "DELETE FROM task_value_meta "
                        "WHERE task_id=?",
                        [(tid,) for tid in departed_value_side])
                # Workers/events/processed keys write only when
                # their fingerprint moved (None = unchanged): a
                # heartbeat rewrites none of them.
                if snap["workers"] is not None:
                    live_workers = {_text(w["name"])
                                    for w in snap["workers"]}
                    for w in snap["workers"]:
                        self._db.execute(
                            "INSERT OR REPLACE INTO workers VALUES (?,?)",
                            (_text(w["name"]), _worker_json(w)))
                    # Deleted members must stay deleted across a
                    # restart: drop rows no longer in the snapshot.
                    departed_workers = [
                        r[0] for r in self._db.execute(
                            "SELECT name FROM workers")
                        if r[0] not in live_workers]
                    if departed_workers:
                        self._db.executemany(
                            "DELETE FROM workers WHERE name=?",
                            [(n,) for n in departed_workers])
                if snap["events"] is not None:
                    for e in snap["events"]:
                        self._db.execute(
                            "INSERT OR REPLACE INTO events "
                            "VALUES (?,?,?,?,?,?)",
                            (e["seq"], e["ts"], _text(e["type"]),
                             _text(e["task_id"]), _text(e["worker"]),
                             _json(e["detail"], ensure_ascii=False)))
                    if snap["events_first_seq"]:
                        self._db.execute(
                            "DELETE FROM events WHERE seq < ?",
                            (snap["events_first_seq"],))
                if snap["processed"] is not None:
                    # Exact ordered sync of the retained dedup
                    # window, in the same transaction as the task
                    # transitions: keys evicted from memory are
                    # deleted here too (an insert-only sync
                    # resurrected them on restart, and unordered
                    # storage lost which keys evict next).
                    retained=[]; seen=set()
                    for k in snap["processed"]:
                        if k not in seen: seen.add(k); retained.append(k)
                    retained=retained[-MAX_PROCESSED_KEYS:] \
                        if MAX_PROCESSED_KEYS > 0 else []
                    attribution=snap.get("processed_attribution") or {}
                    # Keys in the one-column table the old hub
                    # writes, order/attribution in the side
                    # table it ignores -- same transaction, so
                    # a rollback leaves both as they were.
                    # v0.7.75 incremental sync: only departed
                    # keys delete, only new keys insert; existing
                    # rows keep their seq (order preserved, new
                    # keys append after max seq) instead of a
                    # full DELETE+re-INSERT every save.
                    existing_meta={r[0]:(r[1],r[2],r[3]) for r in
                        self._db.execute(
                            "SELECT key, seq, task_id, worker "
                            "FROM processed_key_meta")}
                    existing_keys={r[0] for r in self._db.execute(
                        "SELECT key FROM processed_keys")}
                    retained_text=[_text(k) for k in retained]
                    retained_set=set(retained_text)
                    departed=[k for k in existing_keys
                              if k not in retained_set]
                    if departed:
                        self._db.executemany(
                            "DELETE FROM processed_keys WHERE key=?",
                            [(k,) for k in departed])
                        self._db.executemany(
                            "DELETE FROM processed_key_meta "
                            "WHERE key=?",
                            [(k,) for k in departed])
                    next_seq=max(
                        (v[0] for k,v in existing_meta.items()
                         if k in retained_set), default=-1)+1
                    for k in retained:
                        tk=_text(k)
                        attr=(_text(attribution.get(
                                  k, ("", ""))[0]),
                              _text(attribution.get(
                                  k, ("", ""))[1]))
                        if tk not in existing_keys:
                            self._db.execute(
                                "INSERT INTO processed_keys "
                                "VALUES (?)", (tk,))
                        cur=existing_meta.get(tk)
                        if cur is None:
                            self._db.execute(
                                "INSERT OR REPLACE INTO "
                                "processed_key_meta"
                                "(key, seq, task_id, worker) "
                                "VALUES (?,?,?,?)",
                                (tk, retained_text.index(tk) if departed else next_seq, attr[0], attr[1]))
                            next_seq+=1
                        elif (cur[1],cur[2]) != attr or (
                                departed and cur[0] !=
                                retained_text.index(tk)):
                            # Renumber only when keys departed
                            # (eviction), keeping seq 0..n-1.
                            self._db.execute(
                                "UPDATE processed_key_meta SET "
                                "seq=?, task_id=?, worker=? "
                                "WHERE key=?",
                                (retained_text.index(tk),
                                 attr[0], attr[1], tk))
                self._db.commit()
                # Only now does the committed-state cache describe
                # the DB; a failed save above leaves it matching
                # the rolled-back state, so the retry rewrites
                # exactly the records that never landed.
                self._persisted=pending
                # Notification completions THIS snapshot held are
                # now committed; forget their re-save tracking. A
                # completion bumps the task revision, so it is
                # always among the snapshot's changed rows; one
                # that landed after the snapshot stays tracked.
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
            # Order/attribution from the side table; a key with
            # no meta row (inserted by the old hub after this
            # store opened, or a legacy row) is unattributed
            # and sorts newest, by insertion rowid.
            key_rows = self._db.execute(
                "SELECT p.key, m.task_id, m.worker "
                "FROM processed_keys p "
                "LEFT JOIN processed_key_meta m ON m.key=p.key "
                "ORDER BY (m.seq IS NULL), m.seq, p.rowid").fetchall()
            worker_rows = self._db.execute("SELECT name,data FROM workers").fetchall()
            # Delivered-channels side record (see
            # DELIVERED_CHANNELS_META_SCHEMA): merged over the
            # task row's column in build(), so a partial-delivery
            # acknowledgement an old-hub rollback cleared from
            # the column is restored on re-upgrade.
            side_channel_rows = self._db.execute(
                "SELECT task_id, channels FROM "
                "notification_delivered_channel_meta").fetchall()
            # Structured-value side record (see VALUE_META_SCHEMA):
            # merged in build() where an old-hub rollback cleared
            # the result_json/error_json columns.
            side_value_rows = self._db.execute(
                "SELECT task_id, result_json, error_json, "
                "result_version, error_version FROM "
                "task_value_meta").fetchall()
        repairs = []
        # Latest task_canceled reason per task, from the event
        # trace both hubs append to: the evidence distinguishing
        # an empty-reason cancel (error retained) from a cancel
        # whose reason rewrote the error field (see
        # _value_version_matches). A missing/corrupt/evicted
        # event is no evidence at all (None below), never an
        # empty reason.
        cancel_reasons = {}
        for r in ev_rows:
            if r[2] != "task_canceled":
                continue
            try:
                detail = json.loads(r[5] or "{}")
            except Exception:
                continue
            if isinstance(detail, dict) and isinstance(
                    detail.get("reason"), str):
                cancel_reasons[r[3]] = detail["reason"]
        truncations = []  # (task_id, worker, detail) legacy-limit repairs
        side_values = {
            task_id: (result_json, error_json,
                      result_version, error_version)
            for task_id, result_json, error_json,
                result_version, error_version in side_value_rows}
        side_channels = {}
        for task_id, raw in side_channel_rows:
            try:
                side_channels[task_id] = _delivered_channels(
                    json.loads(raw or "[]"))
            except Exception:
                side_channels[task_id] = []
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
            # the dropped label claim the task, and a legacy
            # lone-surrogate label keeps its exact old identity
            # (blocked pending owner migration, never merged into
            # U+FFFD). New requests keep the caps
            # (queue.normalize_*).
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
            created_by = normalize_lone_surrogates(raw_created_by) \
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
            # nothing delivered (at-least-once re-send). The
            # side-table record merges over the column: an
            # old-hub rollback's replace reset the column to
            # '[]' but ignored the side table, so the partial
            # acknowledgement survives there and restores here
            # (the primed row hash still describes the cleared
            # column, so the first save rewrites it).
            try:
                raw_channels = json.loads(r[30] or "[]") \
                    if len(r) > 30 else []
            except Exception:
                raw_channels = []
            delivered_channels = _delivered_channels(
                _delivered_channels(raw_channels)
                + side_channels.get(r[0], []))
            # Legacy repair, same FFFD rule as ingress: a JSON
            # column can carry a "\\ud800" escape that loads as a
            # lone surrogate (plain TEXT columns cannot), which
            # would then fail every save and envelope encoding.
            # Normalize on load so the repaired row re-saves and
            # ships identically. Non-text stored junk passes
            # through untouched, as before. Required capabilities
            # are the exception (above): their exact old spelling
            # is an authorization identity, preserved and blocked,
            # and re-saves in that exact spelling.
            def _text(v):
                return normalize_lone_surrogates(v) \
                    if isinstance(v, str) else v
            def _stored_value(field, text, json_text,
                              side_json=None, side_version=None):
                # result_json/error_json carry a structured
                # value's type; NULL means the TEXT column is
                # the (string) value itself, as every legacy
                # row holds it. A corrupt JSON column falls
                # back to the TEXT content, never loses it.
                if json_text is not None:
                    try:
                        return sanitize_text_value(
                            json.loads(json_text))
                    except Exception:
                        pass
                elif side_json is not None and text == side_json \
                        and _value_version_matches(
                            side_version, r[0], field, text,
                            r[6], r[8], r[3],
                            cancel_reasons.get(r[0])):
                    # Old-hub rollback: its INSERT OR REPLACE
                    # cleared the JSON column but kept the TEXT
                    # column, which for a structured value holds
                    # exactly this JSON text. The type restores
                    # only when the side record's value VERSION
                    # still matches this row -- proof the old hub
                    # re-saved the value as-is, or moved the row
                    # only through a transition that does not
                    # write this field (an empty-reason cancel
                    # moves finished_at/status, not the error;
                    # a failure keeps the result). Identical
                    # display text alone is not proof: a new
                    # submission of a plain string with that
                    # same content increments retries (error) or
                    # lands done with a moved finished_at
                    # (result), the version mismatches, and the
                    # string the old hub wrote is kept below. An
                    # unversioned side record likewise cannot
                    # prove anything and never restores. (The
                    # primed row hash still describes the
                    # cleared column, so the first save rewrites
                    # the column from the restored value.)
                    try:
                        return sanitize_text_value(
                            json.loads(side_json))
                    except Exception:
                        pass
                return _text(text or "")
            quota_yield_since = r[31] if len(r) > 31 else 0
            if isinstance(quota_yield_since, bool) \
                    or not isinstance(quota_yield_since,
                                      (int, float)) \
                    or quota_yield_since != quota_yield_since \
                    or quota_yield_since in (float("inf"),
                                             float("-inf")) \
                    or quota_yield_since < 0 or resumed \
                    or status in (TaskStatus.DONE,
                                  TaskStatus.FAILED,
                                  TaskStatus.CANCELED):
                quota_yield_since = 0.0
            t = Task(title=_text(r[1]), prompt=_text(r[2]), id=r[0],
                     status=status,
                     result=_stored_value(
                         "result", r[4],
                         r[32] if len(r) > 32 else None,
                         side_values.get(
                             r[0], (None,) * 4)[0],
                         side_values.get(
                             r[0], (None,) * 4)[2]),
                     error=_stored_value(
                         "error", r[5],
                         r[33] if len(r) > 33 else None,
                         side_values.get(
                             r[0], (None,) * 4)[1],
                         side_values.get(
                             r[0], (None,) * 4)[3]),
                     retries=r[6] or 0,
                     created_at=r[7] or time.time(),
                     finished_at=r[8] or 0.0, depends_on=deps,
                     context=_text(r[10] or ""),
                     claimed_by="" if resumed else _text(r[11] or ""),
                     heartbeat_at=0.0 if resumed else (r[12] or 0.0),
                     priority=r[13] or 0,
                     idempotency_key=_text(r[14] or ""),
                     artifacts=artifacts,
                     required_capabilities=req_caps,
                     role=_text(r[17] or "general"),
                     expected_output=_text(r[18] or ""),
                     acceptance=_text(r[19] or ""),
                     budget=sanitize_text_value(
                         json.loads(r[20] or "{}")),
                     task_ledger=sanitize_text_value(
                         {**default_task_ledger(),
                          **json.loads(r[21] or "{}")}),
                     progress_ledger=sanitize_text_value(
                         {**default_progress_ledger(),
                          **json.loads(r[22] or "{}")}),
                     stall_count=r[23] or 0,
                     input_request=sanitize_text_value(
                         json.loads(r[24])) if r[24] else None,
                     updated_at=r[25] or r[7] or time.time(),
                     claim_id="" if resumed else _text(r[26] or ""),
                     notified=notified,
                     created_by=created_by,
                     created_by_legacy=created_by_legacy,
                     notification_recovery_pending=recovery_pending,
                     notification_delivered_channels=delivered_channels,
                     quota_yield_since=float(quota_yield_since),
                     notification_settled_no_channel=bool(
                         len(r) > 34 and r[34]
                         and notified
                         and status in (TaskStatus.DONE,
                                        TaskStatus.FAILED)),
                     assigned_worker=_text(r[35] or "")
                         if len(r) > 35 else "",
                     attachments=(json.loads(r[36]) if len(r)>36 and r[36] else []),
                     deadline_at=float(r[37] or 0) if len(r)>37 else 0.0,
                     deadline_action=_text(r[38] or "") if len(r)>38 else "",
                     stale_notified=bool(len(r)>39 and r[39]),
                     reap_count=max(0, r[40] or 0)
                         if len(r) > 40 and isinstance(r[40], int)
                         and not isinstance(r[40], bool) else 0)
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
                    else:
                        w[_f] = normalize_js_number(_v)
                mc=w.get("max_concurrency",5)
                w["max_concurrency"]=max(5,mc) if type(mc) is int and 1<=mc<=32 else 5
                mo=w.get("max_concurrency_owner")
                if type(mo) is int and 1<=mo<=32:
                    w["max_concurrency_owner"]=max(5,mo)
                else:
                    w.pop("max_concurrency_owner",None)
                # A recovered card's capabilities are the other side
                # of the claim gate: preserve them exactly too, so a
                # legacy worker holding all 65 labels can still claim
                # the legacy task requiring them, and a legacy
                # lone-surrogate label is not merged into the
                # distinct U+FFFD label it never held. Tools are
                # purely descriptive and keep the truncating
                # recovery.
                recovered_caps = recover_capability_labels(
                    w.get("capabilities"))
                w["capabilities"] = recovered_caps
                if w.get("tools") is not None:
                    w["tools"], tool_dropped = recover_capabilities(
                        w.get("tools"))
                    if tool_dropped:
                        truncations.append(("", name, {
                            "field": "worker_tools",
                            "kept": len(w["tools"]),
                            "dropped": tool_dropped}))
                w=sanitize_text_value(w)
                # Sanitizing merged the exact legacy label above
                # into U+FFFD; restore the recovered identity.
                w["capabilities"]=recovered_caps
                w["name"]=name
                q._workers[name]=w
            except Exception: pass
        q._events=[{"seq":r[0],"ts":r[1],
                    "type":normalize_lone_surrogates(r[2])
                    if isinstance(r[2], str) else r[2],
                    "task_id":normalize_lone_surrogates(r[3] or ""),
                    "worker":normalize_lone_surrogates(r[4] or ""),
                    "detail":sanitize_text_value(
                        json.loads(r[5] or "{}"))} for r in ev_rows]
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
            normalize_lone_surrogates(r[0])
            if isinstance(r[0], str) else r[0]:
            (normalize_lone_surrogates(r[1]),
             normalize_lone_surrogates(r[2]))
            if isinstance(r[1], str) and r[1]
            and isinstance(r[2], str) and r[2] else None
            for r in key_rows}
        for tid, deps, dropped in repairs:
            q.record_event("depends_on_repaired", tid,
                           detail={"kept": deps, "dropped": dropped})
        for tid, worker, detail in truncations:
            q.record_event("legacy_limits_repaired", tid, worker=worker,
                           detail=detail)
        # Prime the committed-state cache from what was just read.
        # Task revisions start at the -1 sentinel: the first save
        # rebuilds each row once and writes only those the load
        # repairs/resumes actually changed (hash comparison), then
        # steady-state saves process changed rows only. Workers/
        # processed fingerprints start unset for the same one-time
        # repair sync; the events fingerprint is the DB's own, so
        # repair events recorded above append on that first save.
        def prime_fingerprint(t):
            # Materialized: the primed fingerprint is committed
            # state, so its deep snapshots must be independent
            # copies -- an in-place edit past the fingerprint
            # cap before the first save must compare against
            # what was loaded, not against itself.
            fingerprint=q._container_fingerprint(t)
            materialize_deep_snapshots(fingerprint)
            return fingerprint
        with self._lock:
            self._persisted={
                "queue": q,
                "tasks": {
                    t.id: (t, -1, prime_fingerprint(t),
                           _row_hash(tuple(r)))
                    for t, r in ((q._tasks[r[0]], r) for r in rows
                                 if r[0] in q._tasks)},
                "archived_tasks": {
                    t.id: (t, -1, prime_fingerprint(t),
                           _row_hash(tuple(r)))
                    for t, r in ((q._archived[r[0]], r)
                                 for r in archived_rows
                                 if r[0] in q._archived)},
                "workers_fingerprint": None,
                "events_fingerprint": (
                    ev_rows[0][0] if ev_rows else 0,
                    ev_rows[-1][0] if ev_rows else 0,
                    len(ev_rows)),
                "processed_fingerprint": None}
        return q
    def close(self): self._db.close()
