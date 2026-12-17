"""Resource locks + interval schedules (Worker parity).

Locks: cooperative file/resource occupancy for remote members --
claim returns the holder on conflict instead of silently letting
two members edit the same thing. Leases expire; re-claiming your
own lock renews it (heartbeat). Owner may force-release.

Schedules: owner interval templates ("every N minutes dispatch
this"); due templates materialize on the next authenticated
request tick (members poll every minute, so latency <= ~1 min).
No cron-expression parser by design.
"""
import json
import secrets
import sqlite3
import threading
import time

_SCHEMA = """
CREATE TABLE IF NOT EXISTS resource_locks(
 resource TEXT PRIMARY KEY, worker TEXT, task_id TEXT DEFAULT '',
 claimed_at REAL, expires_at REAL);
CREATE TABLE IF NOT EXISTS schedules(
 id TEXT PRIMARY KEY, data TEXT);
CREATE TABLE IF NOT EXISTS hub_settings(
 key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS claim_idempotency(
 key TEXT PRIMARY KEY, worker TEXT NOT NULL,
 task_id TEXT DEFAULT '', created_at REAL NOT NULL);
"""
LOCK_TTL_MIN, LOCK_TTL_MAX, LOCK_TTL_DEFAULT = 10, 86400, 300
SCHEDULE_INTERVAL_MIN, SCHEDULE_INTERVAL_MAX = 1, 10080  # minutes


def _clean_resource(v):
    if not isinstance(v, str) or not v.strip() or len(v) > 512 \
            or any(ord(c) < 32 for c in v):
        raise ValueError("resource must be a string of 1-512 chars")
    return v.strip()


def _clean_ttl(v):
    if v is None:
        return LOCK_TTL_DEFAULT
    if type(v) is not int or not LOCK_TTL_MIN <= v <= LOCK_TTL_MAX:
        raise ValueError(
            f"ttl must be an integer {LOCK_TTL_MIN}-{LOCK_TTL_MAX} seconds")
    return v


class ExtrasStore:
    def __init__(self, db_path=None):
        self._lock = threading.RLock()
        if db_path and db_path != ":memory:":
            self._db = sqlite3.connect(db_path, check_same_thread=False)
        else:
            self._db = sqlite3.connect(":memory:", check_same_thread=False)
        self._db.executescript(_SCHEMA)
        self._db.commit()

    # ---- hub settings (owner token hash, v0.7.52) ------------------
    def owner_token_hash(self):
        with self._lock:
            row = self._db.execute(
                "SELECT value FROM hub_settings "
                "WHERE key='owner_token_hash'").fetchone()
            return row[0] if row else ""

    def get_setting(self, key):
        with self._lock:
            row = self._db.execute(
                "SELECT value FROM hub_settings WHERE key=?",
                (key,)).fetchone()
            return row[0] if row else ""

    def set_setting(self, key, value):
        with self._lock:
            self._db.execute(
                "INSERT OR REPLACE INTO hub_settings VALUES(?,?)",
                (key, value))
            self._db.commit()

    def set_owner_token_hash(self, value):
        with self._lock:
            self._db.execute(
                "INSERT OR REPLACE INTO hub_settings VALUES"
                "('owner_token_hash',?)", (value,))
            self._db.commit()

    # ---- auth requests (v0.7.75 authorization queue) ----------
    def _auth_state(self):
        import json as _j
        try: reqs=_j.loads(self.get_setting("auth_requests") or "[]")
        except Exception: reqs=[]
        try: approved=_j.loads(
            self.get_setting("allow_sites_approved") or "[]")
        except Exception: approved=[]
        return reqs, approved
    def _auth_save(self, reqs, approved):
        import json as _j
        # Both authorization facts must cross the SQLite commit boundary
        # together; otherwise a crash can expose an approving request
        # without its approved-site sediment (or vice versa).
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                self._db.execute(
                    "INSERT OR REPLACE INTO hub_settings VALUES(?,?)",
                    ("auth_requests", _j.dumps(reqs)))
                self._db.execute(
                    "INSERT OR REPLACE INTO hub_settings VALUES(?,?)",
                    ("allow_sites_approved", _j.dumps(approved)))
                self._db.commit()
            except Exception:
                self._db.rollback()
                raise
    @staticmethod
    def _clean_site(site):
        site=str(site or "").strip().lower()
        for pre in ("https://","http://"):
            if site.startswith(pre): site=site[len(pre):]
        site=site.split("/")[0].split(":")[0].strip(".")
        if not site or "." not in site or len(site)>253 or \
                any(c not in "abcdefghijklmnopqrstuvwxyz0123456789.-"
                    for c in site):
            raise ValueError("bad site domain")
        return site
    def auth_request(self, site, worker, task_id="", now=None):
        """Dedup by site: same site merges workers/task_ids."""
        site=self._clean_site(site); now=time.time() if now is None else now
        with self._lock:
            reqs, approved=self._auth_state()
            if site in approved:
                return {"site":site,"status":"approved",
                        "workers":[worker],"task_ids":[task_id] if task_id else []}, True
            for r in reqs:
                if r["site"]==site and r["status"] in ("pending", "approving"):
                    if worker and worker not in r["workers"]:
                        r["workers"].append(worker)
                    if task_id and task_id not in r["task_ids"]:
                        r["task_ids"].append(task_id)
                    # Stable audit id (v0.7.77 outbox): backfill legacy
                    # records so a lost auth_requested event can be
                    # replayed exactly once by request_id.
                    if not r.get("request_id"):
                        r["request_id"]="auth-req:"+site+":"+str(
                            r.get("created_at") or now)
                        r.setdefault("audit_recorded", False)
                    r["updated_at"]=now
                    self._auth_save(reqs, approved)
                    return r, False
            r={"site":site,"status":"pending",
               "workers":[worker] if worker else [],
               "task_ids":[task_id] if task_id else [],
               "request_id":"auth-req:"+site+":"+str(now),
               "audit_recorded":False,
               "created_at":now,"updated_at":now}
            reqs.append(r); self._auth_save(reqs, approved)
            return r, False
    def auth_list(self):
        with self._lock:
            reqs, approved=self._auth_state()
            return {"requests":reqs,"approved_sites":approved,
                    "pending":[r for r in reqs
                               if r["status"] in ("pending", "approving")]}
    def auth_approve(self, sites, now=None):
        """Begin/replay batch approval; task resumption is a durable saga.

        Requests remain ``approving`` until the caller has persisted all
        task transitions. Repeated calls return the same task ids so a
        crash between task persistence and completion can be replayed.
        """
        now=time.time() if now is None else now
        with self._lock:
            reqs, approved=self._auth_state()
            done=[]; resume=[]
            for raw in sites or []:
                try: site=self._clean_site(raw)
                except ValueError: continue
                if site not in approved: approved.append(site)
                done.append(site)
                for r in reqs:
                    if r["site"] != site or r.get("status") not in (
                            "pending", "approving"):
                        continue
                    if r.get("status") == "pending":
                        r["status"]="approving"
                        r["approval_id"] = "auth:" + site + ":" + str(
                            r.get("created_at") or now)
                        r["updated_at"]=now
                    resume.extend(r.get("task_ids") or [])
            self._auth_save(reqs, approved)
            return done, list(dict.fromkeys(resume))

    def auth_audit_pending(self):
        """Auth requests whose auth_requested audit event may be lost.

        The request row (with stable request_id) commits in the same
        transaction as the request itself, so it is the durable
        outbox: replay emits the event iff no event carries this
        request_id, then marks audit_recorded. Legacy rows without
        an id get one synthesized from site+created_at and persisted
        before any event is emitted for them.
        """
        with self._lock:
            reqs, approved=self._auth_state()
            dirty=False; out=[]
            for r in reqs:
                if r.get("audit_recorded"):
                    continue
                if not r.get("request_id"):
                    r["request_id"]="auth-req:"+r["site"]+":"+str(
                        r.get("created_at") or "")
                    dirty=True
                out.append(dict(r))
            if dirty:
                self._auth_save(reqs, approved)
            return out

    def auth_mark_audited(self, request_ids):
        wanted=set(request_ids or [])
        if not wanted:
            return
        with self._lock:
            reqs, approved=self._auth_state()
            for r in reqs:
                if r.get("request_id") in wanted:
                    r["audit_recorded"]=True
            self._auth_save(reqs, approved)

    def auth_pending_approvals(self, sites=None):
        """Return durable approval journal entries awaiting task replay."""
        wanted=set(sites or [])
        with self._lock:
            reqs, _ = self._auth_state()
            return [dict(r) for r in reqs
                    if r.get("status") == "approving" and
                    (not wanted or r.get("site") in wanted)]

    def auth_complete_approvals(self, sites=None, now=None):
        now=time.time() if now is None else now
        wanted=set(sites or [])
        with self._lock:
            reqs, approved=self._auth_state()
            for r in reqs:
                if r.get("status") == "approving" and (
                        not wanted or r.get("site") in wanted):
                    r["status"]="approved"; r["updated_at"]=now
            self._auth_save(reqs, approved)

    def auth_mark_resumed(self, site, task_ids=None):
        """Compat (muse-2 API): approving -> tasks_resumed/approved."""
        site=self._clean_site(site)
        with self._lock:
            reqs, approved=self._auth_state()
            hit=False
            for r in reqs:
                if r["site"]==site and r.get("status") in ("pending","approving"):
                    r["status"]="approved"; r["updated_at"]=time.time(); hit=True
            if hit: self._auth_save(reqs, approved)
            return hit
    def auth_mark_approved(self, site):
        return self.auth_mark_resumed(site)

    # ---- resource locks -------------------------------------------
    def _purge(self, now):
        self._db.execute(
            "DELETE FROM resource_locks WHERE expires_at<=?", (now,))

    @staticmethod
    def _lock_dict(row):
        return {"resource": row[0], "worker": row[1],
                "task_id": row[2] or "", "claimed_at": row[3],
                "expires_at": row[4]}

    def claim_lock(self, resource, worker, task_id="", ttl=None,
                   now=None):
        """-> (True, lock) claimed/renewed, (False, holder) conflict."""
        resource = _clean_resource(resource)
        ttl = _clean_ttl(ttl)
        now = time.time() if now is None else now
        with self._lock:
            self._purge(now)
            row = self._db.execute(
                "SELECT resource,worker,task_id,claimed_at,expires_at "
                "FROM resource_locks WHERE resource=?",
                (resource,)).fetchone()
            if row and row[1] != worker:
                self._db.commit()
                return False, self._lock_dict(row)
            claimed = row[3] if row else now
            self._db.execute(
                "INSERT OR REPLACE INTO resource_locks VALUES(?,?,?,?,?)",
                (resource, worker, str(task_id or "")[:128],
                 claimed, now + ttl))
            self._db.commit()
            return True, {"resource": resource, "worker": worker,
                          "task_id": str(task_id or "")[:128],
                          "claimed_at": claimed,
                          "expires_at": now + ttl,
                          "renewed": bool(row)}

    def release_lock(self, resource, worker, force=False, now=None):
        """-> (released, holder_or_None). Non-owner releasing
        someone else's lock is refused unless force (owner)."""
        resource = _clean_resource(resource)
        now = time.time() if now is None else now
        with self._lock:
            self._purge(now)
            row = self._db.execute(
                "SELECT resource,worker,task_id,claimed_at,expires_at "
                "FROM resource_locks WHERE resource=?",
                (resource,)).fetchone()
            if not row:
                self._db.commit()
                return False, None
            if row[1] != worker and not force:
                self._db.commit()
                return False, self._lock_dict(row)
            self._db.execute(
                "DELETE FROM resource_locks WHERE resource=?",
                (resource,))
            self._db.commit()
            return True, self._lock_dict(row)

    def release_all(self, worker, now=None):
        """Drop every lock held by worker (revoke path: a revoked
        member must not keep resources hostage until lease expiry).
        -> number of live locks released."""
        now = time.time() if now is None else now
        with self._lock:
            self._purge(now)
            cur = self._db.execute(
                "DELETE FROM resource_locks WHERE worker=?",
                (worker,))
            self._db.commit()
            return cur.rowcount

    def list_locks(self, now=None):
        now = time.time() if now is None else now
        with self._lock:
            self._purge(now)
            rows = self._db.execute(
                "SELECT resource,worker,task_id,claimed_at,expires_at "
                "FROM resource_locks ORDER BY claimed_at").fetchall()
            self._db.commit()
            return [self._lock_dict(r) for r in rows]

    # ---- interval schedules ---------------------------------------
    def create_schedule(self, body, now=None):
        now = time.time() if now is None else now
        title = body.get("title")
        prompt = body.get("prompt")
        interval = body.get("interval_minutes")
        if not isinstance(title, str) or not title.strip() \
                or len(title) > 500:
            raise ValueError("title must be a string of 1-500 chars")
        if not isinstance(prompt, str) or not prompt.strip() \
                or len(prompt) > 200000:
            raise ValueError("prompt must be a non-empty string")
        if type(interval) is not int or not \
                SCHEDULE_INTERVAL_MIN <= interval \
                <= SCHEDULE_INTERVAL_MAX:
            raise ValueError(
                "interval_minutes must be an integer "
                f"{SCHEDULE_INTERVAL_MIN}-{SCHEDULE_INTERVAL_MAX}")
        assigned = body.get("assigned_worker") or ""
        if not isinstance(assigned, str) or len(assigned) > 64:
            raise ValueError("assigned_worker must be a worker name")
        caps = body.get("required_capabilities") or []
        if not isinstance(caps, list) or len(caps) > 64 \
                or not all(isinstance(c, str) and len(c) <= 64
                           for c in caps):
            raise ValueError("required_capabilities must be a list")
        rec = {"id": secrets.token_hex(8), "title": title.strip(),
               "prompt": prompt, "interval_minutes": interval,
               "assigned_worker": assigned,
               "required_capabilities": caps,
               "enabled": body.get("enabled") is not False,
               "created_at": now, "last_run_at": 0,
               "next_run_at": now + interval * 60, "run_count": 0}
        with self._lock:
            self._db.execute("INSERT INTO schedules VALUES(?,?)",
                             (rec["id"], json.dumps(rec)))
            self._db.commit()
        return rec

    def list_schedules(self):
        with self._lock:
            rows = self._db.execute(
                "SELECT data FROM schedules").fetchall()
        out = [json.loads(r[0]) for r in rows]
        return sorted(out, key=lambda s: s["created_at"])

    def delete_schedule(self, sid):
        with self._lock:
            cur = self._db.execute(
                "DELETE FROM schedules WHERE id=?", (str(sid or ""),))
            self._db.commit()
            return cur.rowcount > 0

    def due_schedules(self, now=None):
        """Enabled templates whose next_run_at passed; advances
        next_run_at past now (missed slots collapse to one run)
        and returns them for materialization."""
        now = time.time() if now is None else now
        due = []
        with self._lock:
            for rec in self.list_schedules():
                if not rec.get("enabled") \
                        or rec["next_run_at"] > now:
                    continue
                slot = rec["next_run_at"]
                while rec["next_run_at"] <= now:
                    rec["next_run_at"] += rec["interval_minutes"] * 60
                rec["last_run_at"] = now
                rec["run_count"] = rec.get("run_count", 0) + 1
                self._db.execute(
                    "UPDATE schedules SET data=? WHERE id=?",
                    (json.dumps(rec), rec["id"]))
                due.append((rec, slot))
            self._db.commit()
        return due


    # ---- claim idempotency (v0.7.62 audit) -------------------------
    def claim_guard(self):
        """Serialize the complete HTTP claim workflow in this hub process.

        The caller holds this RLock across replay lookup, queue lease,
        and outcome persistence; individual DB-method locks alone are
        insufficient because they leave a check/claim/record race.
        """
        return self._lock

    def claim_replay(self, key, worker, now=None):
        """Recorded outcome for (worker, key) within 24h, else None.
        A claim POST retried after a gateway timeout replays the
        SAME outcome instead of claiming a second task."""
        now = time.time() if now is None else now
        with self._lock:
            self._db.execute(
                "DELETE FROM claim_idempotency WHERE created_at<?",
                (now - 86400,))
            row = self._db.execute(
                "SELECT worker, task_id FROM claim_idempotency "
                "WHERE key=?", (key,)).fetchone()
            self._db.commit()
        if row is None or row[0] != worker:
            return None
        return {"task_id": row[1] or ""}

    def claim_record(self, key, worker, task_id, now=None):
        now = time.time() if now is None else now
        with self._lock:
            self._db.execute(
                "INSERT OR IGNORE INTO claim_idempotency"
                "(key, worker, task_id, created_at) VALUES(?,?,?,?)",
                (key, worker, task_id or "", now))
            self._db.commit()
