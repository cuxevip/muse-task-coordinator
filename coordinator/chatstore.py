"""Chat threads/messages/files for the Python hub (Worker parity).

Storage mirrors the migration side tables so Worker data imported by
scripts/migrate_worker_to_vps.py is readable here directly:
chat_threads(id, data JSON), chat_messages(id, thread_id, ts, sender,
data JSON), hub_files(id, name, size, data JSON); file bodies live in
<db dir>/files/<id>. In-memory hubs (no store) keep dicts instead.
"""
import hashlib
import json
import os
import re
import secrets
import sqlite3
import threading
import time

CHAT_TEXT_MAX = 8192
FILE_MAX_BYTES = 10 * 1024 * 1024
# Total upload quota (GPT audit P1): a per-file cap alone lets any
# member fill the disk / DO storage with repeated 10 MiB uploads.
# Global + per-member byte and count caps, checked atomically with
# the insert under the store lock; over quota -> 429. Env-tunable
# for bigger hubs (0 disables that cap).
def _quota_env(name, default):
    try:
        v = int(os.environ.get(name, "") or default)
    except ValueError:
        return default
    return v if v >= 0 else default


FILE_QUOTA_TOTAL_BYTES = _quota_env(
    "COORDINATOR_FILE_QUOTA_TOTAL_BYTES", 2 * 1024 ** 3)
FILE_QUOTA_MEMBER_BYTES = _quota_env(
    "COORDINATOR_FILE_QUOTA_MEMBER_BYTES", 512 * 1024 ** 2)
FILE_QUOTA_TOTAL_COUNT = _quota_env(
    "COORDINATOR_FILE_QUOTA_TOTAL_COUNT", 5000)
FILE_QUOTA_MEMBER_COUNT = _quota_env(
    "COORDINATOR_FILE_QUOTA_MEMBER_COUNT", 1000)


class FileQuotaExceeded(Exception):
    """Upload would exceed a total quota cap (-> HTTP 429)."""
    def __init__(self, scope, limit):
        super().__init__(f"file quota exceeded: {scope} limit {limit}")
        self.scope = scope
        self.limit = limit
_ID_RE = re.compile(r"^[a-f0-9]{32}$")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS chat_threads(id TEXT PRIMARY KEY, data TEXT);
CREATE TABLE IF NOT EXISTS chat_messages(
 id TEXT PRIMARY KEY, thread_id TEXT DEFAULT '', ts REAL DEFAULT 0,
 sender TEXT DEFAULT '', data TEXT);
CREATE TABLE IF NOT EXISTS hub_files(
 id TEXT PRIMARY KEY, name TEXT DEFAULT '', size INTEGER DEFAULT 0,
 data TEXT);
CREATE TABLE IF NOT EXISTS hub_pubkeys(
 worker TEXT PRIMARY KEY, data TEXT);
CREATE TABLE IF NOT EXISTS hub_secrets(
 id TEXT PRIMARY KEY, sender TEXT DEFAULT '', recipient TEXT DEFAULT '',
 expires_at REAL DEFAULT 0, data TEXT);
"""


def uid():
    return secrets.token_hex(16)


def safe_file_name(name):
    name = re.sub(r"[\x00-\x1f/\\]", "_", str(name or "file"))[:200]
    return name or "file"


class ChatStore:
    def __init__(self, db_path=None):
        self._lock = threading.RLock()
        self.db_path = db_path
        if db_path and db_path != ":memory:":
            self.files_dir = os.path.join(
                os.path.dirname(os.path.abspath(db_path)), "files")
            os.makedirs(self.files_dir, exist_ok=True)
            self._db = sqlite3.connect(db_path, check_same_thread=False)
            self._db.executescript(_SCHEMA)
            self._db.commit()
        else:
            self.files_dir = None
            self._db = sqlite3.connect(":memory:", check_same_thread=False)
            self._db.executescript(_SCHEMA)
            self._mem_files = {}

    # -- threads -----------------------------------------------------
    def put_thread(self, thread):
        with self._lock:
            self._db.execute(
                "INSERT OR REPLACE INTO chat_threads(id,data) VALUES(?,?)",
                (thread["id"], json.dumps(thread, ensure_ascii=False)))
            self._db.commit()

    def get_thread(self, tid):
        with self._lock:
            row = self._db.execute(
                "SELECT data FROM chat_threads WHERE id=?",
                (tid,)).fetchone()
        return json.loads(row[0]) if row else None

    def list_threads(self):
        with self._lock:
            rows = self._db.execute(
                "SELECT data FROM chat_threads").fetchall()
        return [json.loads(r[0]) for r in rows]

    # -- messages ----------------------------------------------------
    def put_message(self, msg):
        with self._lock:
            # Monotonic message ts (v0.7.63, muse-4 flaky
            # pagination, Worker parity): ids are random, so
            # messages sharing a timestamp sorted by (ts, id)
            # came back in random order and inbox pages skipped
            # around (e.g. [m3, m5] for [m4, m5]). A new message
            # always sorts after every earlier one; re-putting
            # an existing message (read_by marks) keeps its ts.
            exists = self._db.execute(
                "SELECT 1 FROM chat_messages WHERE id=?",
                (msg["id"],)).fetchone()
            if not exists:
                row = self._db.execute(
                    "SELECT MAX(ts) FROM chat_messages").fetchone()
                last = float(row[0] or 0) if row else 0
                if not float(msg.get("ts") or 0) > last:
                    msg["ts"] = last + 0.001
            self._db.execute(
                "INSERT OR REPLACE INTO chat_messages"
                "(id,thread_id,ts,sender,data) VALUES(?,?,?,?,?)",
                (msg["id"], msg.get("thread_id", ""),
                 float(msg.get("ts") or 0), msg.get("from", ""),
                 json.dumps(msg, ensure_ascii=False)))
            self._db.commit()

    def get_message(self, mid):
        with self._lock:
            row = self._db.execute(
                "SELECT data FROM chat_messages WHERE id=?",
                (mid,)).fetchone()
        return json.loads(row[0]) if row else None

    def list_messages(self, since=0, thread_id="", limit=1000,
                      before=None, after=None):
        """Messages ascending by (ts, id). Cursor pagination
        (v0.7.58): before=(ts,id) returns the newest `limit`
        strictly older than the cursor, after=(ts,id) the oldest
        `limit` strictly newer; no cursor keeps the legacy
        newest-`limit` behaviour. (ts,id) ordering means messages
        sharing a timestamp are never skipped or repeated across
        pages, unlike a bare `since` filter."""
        where = ["ts>?"]
        args = [since]
        if thread_id:
            where.append("thread_id=?")
            args.append(thread_id)
        if before is not None:
            where.append("(ts<? OR (ts=? AND id<?))")
            args += [before[0], before[0], before[1]]
        if after is not None:
            where.append("(ts>? OR (ts=? AND id>?))")
            args += [after[0], after[0], after[1]]
        order = "ASC" if after is not None else "DESC"
        with self._lock:
            rows = self._db.execute(
                "SELECT data FROM chat_messages WHERE "
                + " AND ".join(where)
                + f" ORDER BY ts {order}, id {order} LIMIT ?",
                (*args, limit)).fetchall()
        msgs = [json.loads(r[0]) for r in rows]
        if after is None:
            msgs.reverse()
        return msgs

    # -- files -------------------------------------------------------
    def _file_usage(self):
        rows = self._db.execute(
            "SELECT size, data FROM hub_files").fetchall()
        total_bytes = total_count = 0
        by_member = {}
        for size, data in rows:
            try:
                sender = json.loads(data).get("from") or ""
            except Exception:
                sender = ""
            n = int(size or 0)
            total_bytes += n
            total_count += 1
            b, c = by_member.get(sender, (0, 0))
            by_member[sender] = (b + n, c + 1)
        return total_bytes, total_count, by_member

    def put_file(self, meta, body):
        with self._lock:
            # Atomic quota gate: usage read + insert share the lock,
            # so concurrent uploads cannot both pass a stale check.
            size = int(meta.get("size") or len(body))
            sender = meta.get("from") or ""
            old = self.get_file_meta(meta["id"])
            total_bytes, total_count, by_member = self._file_usage()
            if old:  # replacing same id: its old bytes free up
                total_bytes -= int(old.get("size") or 0)
                total_count -= 1
                ob, oc = by_member.get(old.get("from") or "", (0, 0))
                by_member[old.get("from") or ""] = (
                    ob - int(old.get("size") or 0), oc - 1)
            member_bytes, member_count = by_member.get(sender, (0, 0))
            for scope, used, add, limit in (
                    ("member_bytes", member_bytes, size,
                     FILE_QUOTA_MEMBER_BYTES),
                    ("member_count", member_count, 1,
                     FILE_QUOTA_MEMBER_COUNT),
                    ("total_bytes", total_bytes, size,
                     FILE_QUOTA_TOTAL_BYTES),
                    ("total_count", total_count, 1,
                     FILE_QUOTA_TOTAL_COUNT)):
                if limit and used + add > limit:
                    raise FileQuotaExceeded(scope, limit)
            if self.files_dir:
                path = os.path.join(self.files_dir, meta["id"])
                with open(path, "wb") as f:
                    f.write(body)
                os.chmod(path, 0o600)
            else:
                self._mem_files[meta["id"]] = body
            self._db.execute(
                "INSERT OR REPLACE INTO hub_files(id,name,size,data) "
                "VALUES(?,?,?,?)",
                (meta["id"], meta.get("name", ""),
                 int(meta.get("size") or len(body)),
                 json.dumps(meta, ensure_ascii=False)))
            self._db.commit()

    def get_file_meta(self, fid):
        with self._lock:
            row = self._db.execute(
                "SELECT data FROM hub_files WHERE id=?",
                (fid,)).fetchone()
        return json.loads(row[0]) if row else None

    def update_file_audience(self, fid, to, recipients):
        """Narrow/extend a file's audience to a chat message's
        recipients (v0.7.62 file ACL): a file uploaded with
        to=all then attached to a subset message must not stay
        downloadable by everyone who learns its id. Audiences
        union across messages; "all" only sticks when a message
        really is broadcast."""
        with self._lock:
            meta = self.get_file_meta(fid)
            if not meta:
                return None
            recips = [r for r in (recipients or [])
                      if isinstance(r, str) and r]
            if to == "all" or "all" in recips:
                meta["to"] = "all"
                meta["recipients"] = ["all"]
            else:
                cur = [r for r in (meta.get("recipients") or [])
                       if r != "all"]
                if meta.get("to") not in (None, "", "all", "multi") \
                        and not str(meta.get("to")).startswith("thread:") \
                        and meta.get("to") not in cur and meta.get("audience_locked"):
                    cur.append(meta["to"])
                for r in recips:
                    if r not in cur:
                        cur.append(r)
                if to and to not in ("multi",) and \
                        not str(to).startswith("thread:") and to not in cur:
                    cur.append(to)
                meta["recipients"] = cur
                meta["audience_locked"] = True
                if str(to).startswith("thread:"):
                    meta["to"] = to
                elif len(cur) == 1:
                    meta["to"] = cur[0]
                elif cur:
                    meta["to"] = "multi"
            self._db.execute(
                "UPDATE hub_files SET data=? WHERE id=?",
                (json.dumps(meta, ensure_ascii=False), fid))
            self._db.commit()
            return meta

    def get_file_body(self, fid):
        with self._lock:
            if self.files_dir:
                path = os.path.join(self.files_dir, fid)
                if not os.path.isfile(path):
                    return None
                with open(path, "rb") as f:
                    return f.read()
            return self._mem_files.get(fid)

    # -- sealed secrets (v0.7.66): ciphertext only, hub never
    # sees plaintext or any private key. Pubkeys are public.
    def put_pubkey(self, worker, rec):
        with self._lock:
            self._db.execute(
                "INSERT OR REPLACE INTO hub_pubkeys(worker,data) "
                "VALUES(?,?)",
                (worker, json.dumps(rec, ensure_ascii=False)))
            self._db.commit()

    def get_pubkey(self, worker):
        with self._lock:
            row = self._db.execute(
                "SELECT data FROM hub_pubkeys WHERE worker=?",
                (worker,)).fetchone()
        return json.loads(row[0]) if row else None

    def list_pubkeys(self):
        with self._lock:
            rows = self._db.execute(
                "SELECT data FROM hub_pubkeys").fetchall()
        return [json.loads(r[0]) for r in rows]

    def put_secret(self, rec):
        with self._lock:
            self._db.execute(
                "INSERT OR REPLACE INTO hub_secrets"
                "(id,sender,recipient,expires_at,data) "
                "VALUES(?,?,?,?,?)",
                (rec["id"], rec.get("from", ""), rec.get("to", ""),
                 float(rec.get("expires_at") or 0),
                 json.dumps(rec, ensure_ascii=False)))
            self._db.commit()

    def get_secret(self, sid):
        with self._lock:
            row = self._db.execute(
                "SELECT data FROM hub_secrets WHERE id=?",
                (sid,)).fetchone()
        return json.loads(row[0]) if row else None

    def list_secrets(self):
        with self._lock:
            rows = self._db.execute(
                "SELECT data FROM hub_secrets").fetchall()
        return [json.loads(r[0]) for r in rows]

    def delete_secret(self, sid):
        with self._lock:
            cur = self._db.execute(
                "DELETE FROM hub_secrets WHERE id=?", (sid,))
            self._db.commit()
            return cur.rowcount > 0

    def delete_file(self, fid):
        with self._lock:
            self._db.execute("DELETE FROM hub_files WHERE id=?", (fid,))
            self._db.commit()
            if self.files_dir:
                try:
                    os.unlink(os.path.join(self.files_dir, fid))
                except OSError:
                    pass
            else:
                self._mem_files.pop(fid, None)


def file_meta(fid, name, body, ctype, sender, to):
    return {"id": fid, "name": safe_file_name(name), "size": len(body),
            "sha256": hashlib.sha256(body).hexdigest(),
            "content_type": ctype, "from": sender, "to": to,
            "ts": time.time(), "chunks": 1}
