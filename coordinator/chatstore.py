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
_ID_RE = re.compile(r"^[a-f0-9]{32}$")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS chat_threads(id TEXT PRIMARY KEY, data TEXT);
CREATE TABLE IF NOT EXISTS chat_messages(
 id TEXT PRIMARY KEY, thread_id TEXT DEFAULT '', ts REAL DEFAULT 0,
 sender TEXT DEFAULT '', data TEXT);
CREATE TABLE IF NOT EXISTS hub_files(
 id TEXT PRIMARY KEY, name TEXT DEFAULT '', size INTEGER DEFAULT 0,
 data TEXT);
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

    def list_messages(self, since=0, thread_id="", limit=1000):
        with self._lock:
            if thread_id:
                rows = self._db.execute(
                    "SELECT data FROM chat_messages WHERE ts>? "
                    "AND thread_id=? ORDER BY ts DESC LIMIT ?",
                    (since, thread_id, limit)).fetchall()
            else:
                rows = self._db.execute(
                    "SELECT data FROM chat_messages WHERE ts>? "
                    "ORDER BY ts DESC LIMIT ?",
                    (since, limit)).fetchall()
        msgs = [json.loads(r[0]) for r in rows]
        msgs.reverse()
        return msgs

    # -- files -------------------------------------------------------
    def put_file(self, meta, body):
        with self._lock:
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

    def get_file_body(self, fid):
        with self._lock:
            if self.files_dir:
                path = os.path.join(self.files_dir, fid)
                if not os.path.isfile(path):
                    return None
                with open(path, "rb") as f:
                    return f.read()
            return self._mem_files.get(fid)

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
