#!/usr/bin/env python3
"""Migrate a Cloudflare Worker hub's data into the VPS (Python/SQLite) hub.

Two phases, cache in between so a quota-blocked or interrupted run resumes:

  export   Worker API -> <cache-dir>/export.json + <cache-dir>/files/<id>
  import   cache -> SQLite DB (tasks/archived_tasks/workers/events tables
           the Python hub reads, plus chat_threads/chat_messages/hub_files
           side tables and a files/ directory next to the DB, because the
           Python hub has no chat/file API yet -- data is preserved whole,
           not dropped)

Idempotent: every write is an upsert keyed by the original id, so re-running
never duplicates. --dry-run exports (or reuses cache) and prints counts
without touching the DB.

Known Worker API limits (v0.7.39, verified against worker.js):
  * taskDict() omits prompt/context/idempotency_key/claim_id, so API-exported
    tasks land with an empty prompt and the hub quarantines them (visible,
    never claimable). Pending/input_required tasks therefore need their
    prompt re-issued, or a raw storage dump (--from-dump) for full fidelity.
  * /api/chat/inbox returns at most the newest 200 messages per thread
    filter; older messages are unreachable through the API.
  * /api/events returns at most the newest 1000 events.
The script warns loudly whenever a cap is hit instead of silently truncating.

Usage (after the DO quota resets):
  HUB_OWNER_TOKEN=... python3 scripts/migrate_worker_to_vps.py \
      --worker https://muse-task-coordinator.a-747.workers.dev \
      --db /opt/muse-task-coordinator/data/coordinator.db
  # then restart muse-coordinator and compare counts with --verify-only
"""
import argparse
import json
import os
import re
import shutil
import sqlite3
import sys
import urllib.error
import urllib.request

UA = ("muse-task-coordinator/0.7.84 "
      "(+https://github.com/jimu2000/muse-task-coordinator)")

TASK_COLS = (
    "id,title,prompt,status,result,error,retries,created_at,finished_at,"
    "depends_on,context,claimed_by,heartbeat_at,priority,idempotency_key,"
    "artifacts,required_capabilities,role,expected_output,acceptance,budget,"
    "task_ledger,progress_ledger,stall_count,input_request,updated_at,"
    "claim_id,notified,created_by,notification_recovery_pending,"
    "notification_delivered_channels,quota_yield_since,result_json,error_json,"
    "notification_settled_no_channel,assigned_worker,attachments,deadline_at,"
    "deadline_action,stale_notified").split(",")

SIDE_SCHEMA = """
CREATE TABLE IF NOT EXISTS chat_threads(
 id TEXT PRIMARY KEY, data TEXT);
CREATE TABLE IF NOT EXISTS chat_messages(
 id TEXT PRIMARY KEY, thread_id TEXT DEFAULT '', ts REAL DEFAULT 0,
 sender TEXT DEFAULT '', data TEXT);
CREATE TABLE IF NOT EXISTS hub_files(
 id TEXT PRIMARY KEY, name TEXT DEFAULT '', size INTEGER DEFAULT 0,
 data TEXT);
"""


def warn(msg):
    print(f"WARNING: {msg}", file=sys.stderr)


class Worker:
    def __init__(self, base, token):
        self.base = base.rstrip("/")
        self.token = token

    def _req(self, path):
        req = urllib.request.Request(self.base + path, headers={
            "Authorization": f"Bearer {self.token}",
            "Origin": self.base,
            "User-Agent": UA,
        })
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def get_json(self, path):
        status, body = self._req(path)
        if status != 200:
            raise SystemExit(
                f"GET {path} -> HTTP {status}: {body[:300]!r}\n"
                "If this is 503 do_rows_quota_exceeded, wait for the "
                "00:00 UTC quota reset and re-run; the cache resumes.")
        return json.loads(body)

    def get_bytes(self, path):
        status, body = self._req(path)
        if status != 200:
            warn(f"GET {path} -> HTTP {status}, skipping file body")
            return None
        return body


def export_tasks(w, archived):
    tasks, offset = [], 0
    flag = "archived=1" if archived else "include_terminal=1"
    while True:
        page = w.get_json(f"/api/tasks?{flag}&limit=200&offset={offset}")
        tasks.extend(page.get("tasks", []))
        if not page.get("has_more"):
            return tasks, page.get("counts", {})
        offset = page["next_offset"]


def export_all(w, cache):
    os.makedirs(os.path.join(cache, "files"), exist_ok=True)
    active, counts = export_tasks(w, archived=False)
    arch_list, _ = export_tasks(w, archived=True)
    active_ids = {t["id"] for t in active}
    archived = [t for t in arch_list if t["id"] not in active_ids]
    state = w.get_json("/api/state?limit=1")
    workers = state.get("workers", {})
    events = w.get_json("/api/events?since=0&limit=1000").get("events", [])
    if len(events) >= 1000:
        warn("events hit the 1000 cap; older events are unreachable via API")
    threads = w.get_json("/api/threads").get("threads", [])
    messages = {}
    inbox = w.get_json("/api/chat/inbox?limit=200")
    for m in inbox.get("messages", []):
        messages[m["id"]] = m
    for t in threads:
        data = w.get_json(
            f"/api/chat/inbox?limit=200&thread_id={t['id']}")
        got = data.get("messages", [])
        if len(got) >= 200:
            warn(f"thread {t['id']} hit the 200-message cap; "
                 "older messages are unreachable via API")
        for m in got:
            messages[m["id"]] = m
    file_meta = {}
    for m in messages.values():
        for f in m.get("files", []):
            file_meta[f["id"]] = f
        for fid in m.get("file_ids", []):
            file_meta.setdefault(fid, {"id": fid})
    for t in active + archived:
        for a in (t.get("attachments") or []) + (t.get("artifacts") or []):
            href = str(a.get("href") or a.get("url") or "")
            m = re.search(r"/api/files/([a-f0-9]{32})", href)
            if m:
                file_meta.setdefault(m.group(1),
                                     {"id": m.group(1),
                                      "name": a.get("name", "")})
    for fid in sorted(file_meta):
        dest = os.path.join(cache, "files", fid)
        if os.path.exists(dest) and os.path.getsize(dest) > 0:
            continue  # resume: already downloaded
        body = w.get_bytes(f"/api/files/{fid}")
        if body is not None:
            with open(dest, "wb") as fh:
                fh.write(body)
    export_md = w.get_bytes("/api/export.md")
    if export_md:
        with open(os.path.join(cache, "export.md"), "wb") as fh:
            fh.write(export_md)
    data = {"counts": counts, "tasks": active, "archived_tasks": archived,
            "workers": workers, "events": events, "threads": threads,
            "messages": sorted(messages.values(), key=lambda m: m.get("ts", 0)),
            "files": sorted(file_meta.values(), key=lambda f: f["id"])}
    with open(os.path.join(cache, "export.json"), "w") as fh:
        json.dump(data, fh, ensure_ascii=False)
    return data


def load_dump(path):
    """Raw DO storage dump (NDJSON {key, value}) -> same shape as export.

    Full fidelity: stored task records carry prompt/context. Produced by a
    future owner-only dump endpoint; accepted here so the import side is
    ready the day the Worker grows one.
    """
    data = {"counts": {}, "tasks": [], "archived_tasks": [], "workers": {},
            "events": [], "threads": [], "messages": [], "files": []}
    with open(path) as fh:
        for line in fh:
            if not line.strip():
                continue
            rec = json.loads(line)
            key, val = rec.get("key", ""), rec.get("value")
            if key == "tasks":
                data["tasks"] = val or []
            elif key == "workers":
                data["workers"] = val or {}
            elif key.startswith("archived:") and isinstance(val, dict) \
                    and val.get("id"):
                data["archived_tasks"].append(val)
            elif key.startswith("chat:"):
                data["messages"].append(val)
            elif key.startswith("thread:"):
                data["threads"].append(val)
            elif key.startswith("file:"):
                data["files"].append(val)
            elif key.startswith("event:") or key == "events":
                data["events"].extend(val if isinstance(val, list) else [val])
    data["messages"].sort(key=lambda m: m.get("ts", 0))
    return data


def _text(v):
    if v is None:
        return None
    return v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)


def _json_text(v, default):
    if v is None:
        v = default
    return v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)


def task_row(t):
    result, error = t.get("result"), t.get("error")
    row = {
        "id": t["id"], "title": t.get("title", ""),
        "prompt": t.get("prompt", "") or "",
        "status": t.get("status", "pending"),
        "result": _text(result), "error": _text(error),
        "retries": int(t.get("retries") or 0),
        "created_at": float(t.get("created_at") or 0),
        "finished_at": float(t.get("finished_at") or 0) or None,
        "depends_on": _json_text(t.get("depends_on"), []),
        "context": t.get("context", "") or "",
        "claimed_by": t.get("claimed_by", "") or "",
        "heartbeat_at": float(t.get("heartbeat_at") or 0) or None,
        "priority": int(t.get("priority") or 0),
        "idempotency_key": t.get("idempotency_key", "") or "",
        "artifacts": _json_text(t.get("artifacts"), []),
        "required_capabilities": _json_text(
            t.get("required_capabilities"), []),
        "role": t.get("role", "general") or "general",
        "expected_output": t.get("expected_output", "") or "",
        "acceptance": t.get("acceptance", "") or "",
        "budget": _json_text(t.get("budget"), {}),
        "task_ledger": _json_text(t.get("task_ledger"), {}),
        "progress_ledger": _json_text(t.get("progress_ledger"), {}),
        "stall_count": int(t.get("stall_count") or 0),
        "input_request": _text(t.get("input_request")),
        "updated_at": float(t.get("updated_at") or 0),
        "claim_id": t.get("claim_id", "") or "",
        "notified": 1 if t.get("notified") else 0,
        "created_by": t.get("created_by", "") or "",
        "notification_recovery_pending":
            1 if t.get("notification_recovery_pending") else 0,
        "notification_delivered_channels": _json_text(
            t.get("notification_delivered_channels"), []),
        "quota_yield_since": float(t.get("quota_yield_since") or 0),
        "result_json": _text(result) if not isinstance(result, str) else None,
        "error_json": _text(error) if not isinstance(error, str) else None,
        "notification_settled_no_channel":
            1 if t.get("notification_settled_no_channel") else 0,
        "assigned_worker": t.get("assigned_worker", "") or "",
        "attachments": _json_text(t.get("attachments"), []),
        "deadline_at": float(t.get("deadline_at") or 0),
        "deadline_action": t.get("deadline_action", "") or "",
        "stale_notified": 1 if t.get("stale_notified") else 0,
    }
    return [row[c] for c in TASK_COLS]


def import_all(data, cache, db_path, files_dir):
    os.makedirs(files_dir, exist_ok=True)
    db = sqlite3.connect(db_path)
    try:
        # Let the Python hub's own store create its tables first if the DB
        # is fresh, so schema/columns always match the running version.
        sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
        try:
            from coordinator.store import SQLiteStore
            SQLiteStore(db_path).close()
        except Exception as e:  # repo not beside the script on the VPS
            warn(f"could not init schema via coordinator.store ({e}); "
                 "assuming the hub already created the DB")
        db.executescript(SIDE_SCHEMA)
        cols = ",".join(TASK_COLS)
        marks = ",".join("?" * len(TASK_COLS))
        no_prompt = 0
        for table, tasks in (("tasks", data["tasks"]),
                             ("archived_tasks", data["archived_tasks"])):
            for t in tasks:
                if not str(t.get("prompt") or "").strip() and \
                        t.get("status") not in ("done", "failed", "canceled"):
                    no_prompt += 1
                db.execute(
                    f"INSERT OR REPLACE INTO {table}({cols}) VALUES({marks})",
                    task_row(t))
        if no_prompt:
            warn(f"{no_prompt} non-terminal tasks have no prompt "
                 "(Worker API omits it); the hub quarantines them until "
                 "the prompt is re-issued or a raw dump is imported")
        for name, w in (data["workers"] or {}).items():
            card = {k: v for k, v in w.items()
                    if k not in ("online", "active_count", "completed_count",
                                 "failed_count", "custom_name")}
            card.setdefault("name", name)
            db.execute("INSERT OR REPLACE INTO workers(name,data) VALUES(?,?)",
                       (name, json.dumps(card, ensure_ascii=False)))
        for e in data["events"]:
            db.execute(
                "INSERT OR REPLACE INTO events(seq,ts,type,task_id,worker,"
                "detail) VALUES(?,?,?,?,?,?)",
                (int(e["seq"]), float(e.get("ts") or 0), e.get("type", ""),
                 e.get("task_id", ""), e.get("worker", ""),
                 _json_text(e.get("detail"), {})))
        for t in data["threads"]:
            db.execute("INSERT OR REPLACE INTO chat_threads(id,data) "
                       "VALUES(?,?)",
                       (t["id"], json.dumps(t, ensure_ascii=False)))
        for m in data["messages"]:
            db.execute(
                "INSERT OR REPLACE INTO chat_messages(id,thread_id,ts,"
                "sender,data) VALUES(?,?,?,?,?)",
                (m["id"], m.get("thread_id", ""), float(m.get("ts") or 0),
                 m.get("from", ""), json.dumps(m, ensure_ascii=False)))
        copied = 0
        for f in data["files"]:
            src = os.path.join(cache, "files", f["id"])
            size = os.path.getsize(src) if os.path.exists(src) else 0
            if size:
                shutil.copyfile(src, os.path.join(files_dir, f["id"]))
                copied += 1
            db.execute(
                "INSERT OR REPLACE INTO hub_files(id,name,size,data) "
                "VALUES(?,?,?,?)",
                (f["id"], f.get("name", ""), size or int(f.get("size") or 0),
                 json.dumps(f, ensure_ascii=False)))
        db.commit()
        return {"file_bodies_copied": copied, "no_prompt": no_prompt}
    finally:
        db.close()


def db_counts(db_path):
    db = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        out = {}
        for table in ("tasks", "archived_tasks", "workers", "events",
                      "chat_threads", "chat_messages", "hub_files"):
            try:
                out[table] = db.execute(
                    f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            except sqlite3.Error:
                out[table] = None
        return out
    finally:
        db.close()


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--worker",
                    default="https://muse-task-coordinator.a-747.workers.dev")
    ap.add_argument("--token-file",
                    default=os.path.expanduser(
                        "~/workspace/cloudflare/coordinator-owner-token"))
    ap.add_argument("--cache-dir", default="migration-cache")
    ap.add_argument("--db",
                    default="/opt/muse-task-coordinator/data/coordinator.db")
    ap.add_argument("--files-dir", default=None,
                    help="default: <db dir>/files")
    ap.add_argument("--skip-export", action="store_true",
                    help="reuse <cache-dir>/export.json")
    ap.add_argument("--from-dump", default=None,
                    help="raw DO storage NDJSON dump instead of API export")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--verify-only", action="store_true",
                    help="print DB counts vs cache counts and exit")
    args = ap.parse_args()
    files_dir = args.files_dir or os.path.join(
        os.path.dirname(os.path.abspath(args.db)), "files")

    if args.from_dump:
        data = load_dump(args.from_dump)
    elif args.skip_export or args.verify_only:
        with open(os.path.join(args.cache_dir, "export.json")) as fh:
            data = json.load(fh)
    else:
        token = os.environ.get("HUB_OWNER_TOKEN", "")
        if not token and os.path.exists(args.token_file):
            with open(args.token_file) as _tf:
                token = _tf.read().strip()
        if not token:
            raise SystemExit("no owner token: set HUB_OWNER_TOKEN or "
                             "--token-file")
        data = export_all(Worker(args.worker, token), args.cache_dir)

    cache_counts = {"tasks": len(data["tasks"]),
                    "archived_tasks": len(data["archived_tasks"]),
                    "workers": len(data["workers"] or {}),
                    "events": len(data["events"]),
                    "chat_threads": len(data["threads"]),
                    "chat_messages": len(data["messages"]),
                    "hub_files": len(data["files"])}
    print("export counts:", json.dumps(cache_counts))
    if data.get("counts"):
        print("worker task counts:", json.dumps(data["counts"]))
    if args.verify_only:
        print("db counts:    ", json.dumps(db_counts(args.db)))
        return
    if args.dry_run:
        print("dry-run: DB untouched")
        return
    result = import_all(data, args.cache_dir, args.db, files_dir)
    print("import result:", json.dumps(result))
    print("db counts:    ", json.dumps(db_counts(args.db)))
    print("next: systemctl restart muse-coordinator, then check "
          "/api/tasks counts against the worker counts above")


if __name__ == "__main__":
    main()
