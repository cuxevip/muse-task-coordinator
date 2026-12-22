"""Pairing-code enrollment (v0.7.46; host-only switch v0.7.47).

The owner mints a short single-use code for one worker name
(POST /api/enroll/codes); the worker redeems it once
(POST /api/enroll) and receives a fresh >=32-char bearer token,
shown exactly once. Only SHA-256 hashes of codes and tokens are
stored, in two new tables in the hub's existing SQLite database
(created automatically on open, so upgrading needs no migration
step; in-memory hubs keep them in a private in-memory database).

Redeeming replaces that worker's previous *enrolled* token (the
old one stops working immediately). A token configured in
COORDINATOR_WORKER_TOKENS for the same name is untouched and keeps
working alongside the enrolled one until the operator removes it
from the environment.
"""
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import threading
import time

from .identity import (valid_worker_name, is_reserved_worker,
                       floor_concurrency, DEFAULT_MAX_CONCURRENCY)
from .queue import normalize_lone_surrogates

# Crockford base32: no I/L/O/U, so a code read aloud or copied by
# hand cannot be confused. 8 chars = 40 bits, grouped XXXX-XXXX.
CODE_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
CODE_LEN = 8
# One-time claim code for a preauthorization window (H1): 16
# Crockford chars = 80 bits, grouped XXXX-XXXX-XXXX-XXXX. The
# window alone must never mint a token -- whoever claims proves
# possession of this code, shown once to the owner.
CLAIM_CODE_LEN = 16
DEFAULT_TTL_MINUTES = 30
MAX_TTL_MINUTES = 1440
# Enrolled-token lifetime (v0.7.62 audit H1): tokens minted from
# now on carry an expiry (default 180 days; env
# COORDINATOR_TOKEN_TTL_DAYS overrides, 0 = never for new tokens,
# clamped 0-3650). Tokens enrolled before this column existed have
# token_expires_at NULL and keep working (no sudden lockout of
# existing members); whoami reports the expiry / legacy state so
# rotation happens before a hard 401. Owner/env tokens stay
# operator-managed (rotate in secrets / board settings).
DEFAULT_TOKEN_TTL_DAYS = 180


def token_ttl_days():
    raw = os.environ.get("COORDINATOR_TOKEN_TTL_DAYS", "")
    if raw == "":
        return DEFAULT_TOKEN_TTL_DAYS
    try:
        return max(0, min(3650, int(raw)))
    except ValueError:
        return DEFAULT_TOKEN_TTL_DAYS


def _token_expiry(now):
    days = token_ttl_days()
    return now + days * 86400 if days else None

_SCHEMA = """
CREATE TABLE IF NOT EXISTS enroll_codes(
 code_hash TEXT PRIMARY KEY, worker TEXT NOT NULL,
 capabilities TEXT, max_concurrency INTEGER NOT NULL,
 created_at REAL NOT NULL, expires_at REAL NOT NULL,
 used_at REAL, superseded_at REAL);
CREATE TABLE IF NOT EXISTS client_config(
 id INTEGER PRIMARY KEY CHECK(id=1), version INTEGER NOT NULL,
 hub_url TEXT NOT NULL, poll_seconds INTEGER NOT NULL,
 updated_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS enroll_workers(
 worker TEXT PRIMARY KEY, token_hash TEXT NOT NULL UNIQUE,
 capabilities TEXT, max_concurrency INTEGER NOT NULL,
 enrolled_at REAL NOT NULL, token_expires_at REAL);
CREATE TABLE IF NOT EXISTS enroll_preauth(
 worker TEXT PRIMARY KEY, capabilities TEXT,
 max_concurrency INTEGER NOT NULL, created_at REAL NOT NULL,
 expires_at REAL NOT NULL, claimed_at REAL, revoked_at REAL,
 claim_code_hash TEXT);
"""


def sha256_hex(text):
    return hashlib.sha256(str(text).encode()).hexdigest()


def normalize_code(raw, length=CODE_LEN):
    """Canonical code form for hashing, or None when malformed.

    Accepts the grouped/lowercase spelling and the usual Crockford
    confusables (O->0, I/L->1) so a hand-copied code still redeems.
    """
    if not isinstance(raw, str):
        return None
    code = raw.strip().upper().replace("-", "").replace(" ", "")
    code = code.replace("O", "0").replace("I", "1").replace("L", "1")
    if len(code) != length or any(c not in CODE_ALPHABET for c in code):
        return None
    return code


def generate_code():
    raw = "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LEN))
    return raw[:4] + "-" + raw[4:]


def generate_claim_code():
    raw = "".join(secrets.choice(CODE_ALPHABET)
                  for _ in range(CLAIM_CODE_LEN))
    return "-".join(raw[i:i + 4] for i in range(0, CLAIM_CODE_LEN, 4))


def normalize_claim_code(raw):
    return normalize_code(raw, CLAIM_CODE_LEN)


def valid_token_hash(raw):
    """Client-supplied SHA-256 of a locally generated token.

    The switch script generates and persists its token BEFORE
    claiming, then sends only the hash. If the claim response is
    lost (502/503 during a deploy), retrying with the same hash
    is idempotent: the server recognises the already-enrolled
    hash and returns ok without minting or revealing a token.
    A different hash after the window is consumed is refused.
    """
    return isinstance(raw, str) and bool(
        re.fullmatch(r"[0-9a-f]{64}", raw))


def parse_enroll_params(body):
    """Validate a create-code body -> (worker, ttl_minutes, caps, mc).

    Raises ValueError with an owner-facing message. capabilities
    None means "no ceiling" (the worker declares its own, like an
    env identity without a ceiling); max_concurrency defaults to
    5 and is floored at 5, same rule as env identities.
    """
    if not isinstance(body, dict):
        raise ValueError("body must be a JSON object")
    worker = body.get("worker")
    if not valid_worker_name(worker) or is_reserved_worker(worker):
        raise ValueError("worker must be a valid worker name "
                         "(letters/digits/._-, max 64 chars, not reserved)")
    ttl = body.get("ttl_minutes", DEFAULT_TTL_MINUTES)
    if ttl is None:
        ttl = DEFAULT_TTL_MINUTES
    if type(ttl) is not int or not 1 <= ttl <= MAX_TTL_MINUTES:
        raise ValueError(f"ttl_minutes must be an integer 1-{MAX_TTL_MINUTES}")
    caps = body.get("capabilities", body.get("caps"))
    if caps is not None:
        if isinstance(caps, str):
            caps = caps.split(",")
        if not isinstance(caps, (list, tuple)):
            raise ValueError("capabilities must be a list of strings")
        cleaned = []
        for c in caps:
            if not isinstance(c, str):
                raise ValueError("capabilities must be a list of strings")
            c = normalize_lone_surrogates(c.strip())
            if c and c not in cleaned:
                cleaned.append(c)
        if len(cleaned) > 64 or any(len(c) > 128 for c in cleaned):
            raise ValueError("capabilities: at most 64 labels of 128 chars")
        caps = cleaned
    mc = body.get("max_concurrency", DEFAULT_MAX_CONCURRENCY)
    if mc is None:
        mc = DEFAULT_MAX_CONCURRENCY
    if type(mc) is not int or not 1 <= mc <= 32:
        raise ValueError("max_concurrency must be an integer 1-32")
    return worker, ttl, caps, floor_concurrency(mc)


def _caps_out(raw):
    if raw is None:
        return None
    try:
        caps = json.loads(raw)
    except Exception:
        return None
    return caps if isinstance(caps, list) else None


class EnrollStore:
    """Codes + enrolled token hashes, in the hub DB (or memory)."""

    def __init__(self, db_path=None):
        self._lock = threading.RLock()
        if db_path and db_path != ":memory:":
            self._db = sqlite3.connect(db_path, check_same_thread=False)
            try:
                os.chmod(db_path, 0o600)
            except OSError:
                pass
        else:
            self._db = sqlite3.connect(":memory:", check_same_thread=False)
        with self._lock:
            self._db.executescript(_SCHEMA)
            # Old DBs predate the claim code: add the column in
            # place. Rows without a hash fail closed at claim
            # time; the owner re-preauthorizes to mint a code.
            cols = {r[1] for r in self._db.execute(
                "PRAGMA table_info(enroll_preauth)")}
            cc_cols = {r[1] for r in self._db.execute(
                "PRAGMA table_info(client_config)")}
            if "migrate" not in cc_cols:
                self._db.execute(
                    "ALTER TABLE client_config "
                    "ADD COLUMN migrate INTEGER NOT NULL DEFAULT 0")
            if "claim_code_hash" not in cols:
                self._db.execute(
                    "ALTER TABLE enroll_preauth "
                    "ADD COLUMN claim_code_hash TEXT")
            ew_cols = {r[1] for r in self._db.execute(
                "PRAGMA table_info(enroll_workers)")}
            if "token_expires_at" not in ew_cols:
                # Legacy rows keep NULL = no expiry (grace).
                self._db.execute(
                    "ALTER TABLE enroll_workers "
                    "ADD COLUMN token_expires_at REAL")
            self._db.commit()

    def client_config(self):
        with self._lock:
            row=self._db.execute("SELECT version,hub_url,poll_seconds,updated_at,migrate FROM client_config WHERE id=1").fetchone()
        if not row: return {"version":0,"hub_url":"","poll_seconds":60,"updated_at":None,"migrate":False}
        return {"version":row[0],"hub_url":row[1],"poll_seconds":row[2],"updated_at":row[3],"migrate":bool(row[4])}

    def set_client_config(self, hub_url, poll_seconds, migrate=False):
        now=time.time()
        with self._lock:
            cur=self.client_config()
            ver=cur["version"]+1
            self._db.execute("INSERT INTO client_config(id,version,hub_url,poll_seconds,updated_at,migrate) VALUES(1,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET version=excluded.version,hub_url=excluded.hub_url,poll_seconds=excluded.poll_seconds,updated_at=excluded.updated_at,migrate=excluded.migrate",(ver,hub_url,poll_seconds,now,1 if migrate else 0))
            self._db.commit()
        return {"version":ver,"hub_url":hub_url,"poll_seconds":poll_seconds,"updated_at":now,"migrate":bool(migrate)}

    def create_code(self, worker, ttl_minutes, capabilities,
                    max_concurrency, now=None):
        """Mint a code; any still-unused code for this worker dies."""
        now = time.time() if now is None else now
        expires_at = now + ttl_minutes * 60
        caps_json = (json.dumps(capabilities, ensure_ascii=False)
                     if capabilities is not None else None)
        with self._lock:
            for _ in range(8):  # hash collision: regenerate
                code = generate_code()
                code_hash = sha256_hex(normalize_code(code))
                try:
                    self._db.execute("BEGIN IMMEDIATE")
                    self._db.execute(
                        "UPDATE enroll_codes SET superseded_at=? "
                        "WHERE worker=? AND used_at IS NULL "
                        "AND superseded_at IS NULL", (now, worker))
                    self._db.execute(
                        "INSERT INTO enroll_codes(code_hash, worker, "
                        "capabilities, max_concurrency, created_at, "
                        "expires_at) VALUES(?,?,?,?,?,?)",
                        (code_hash, worker, caps_json, max_concurrency,
                         now, expires_at))
                    # Bound the table: terminal codes older than
                    # 30 days are audit noise, not state.
                    self._db.execute(
                        "DELETE FROM enroll_codes WHERE created_at<? "
                        "AND (used_at IS NOT NULL "
                        "OR superseded_at IS NOT NULL OR expires_at<?)",
                        (now - 30 * 86400, now))
                    self._db.commit()
                    return code, expires_at
                except sqlite3.IntegrityError:
                    self._db.rollback()
            raise RuntimeError("could not mint a unique pairing code")

    def redeem(self, raw_code, worker, now=None, token_hash=None):
        """-> (token, spec) on success, (None, reason) on failure.

        reason is for the owner's event trace only; the HTTP reply
        is one generic refusal so a wrong code never reveals
        whether the worker name exists.
        """
        now = time.time() if now is None else now
        code = normalize_code(raw_code)
        if code is None or not valid_worker_name(worker):
            return None, "invalid_code"
        if token_hash is not None and not valid_token_hash(token_hash):
            return None, "invalid_token_hash"
        code_hash = sha256_hex(code)
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                row = self._db.execute(
                    "SELECT worker, capabilities, max_concurrency, "
                    "expires_at, used_at, superseded_at FROM "
                    "enroll_codes WHERE code_hash=?",
                    (code_hash,)).fetchone()
                if row is None:
                    self._db.rollback()
                    return None, "invalid_code"
                (code_worker, caps_json, mc, expires_at,
                 used_at, superseded_at) = row
                if used_at is not None and token_hash:
                    # Idempotent retry: same locally persisted
                    # token already enrolled by the lost response.
                    enrolled = self._db.execute(
                        "SELECT token_hash FROM enroll_workers "
                        "WHERE worker=?", (code_worker,)).fetchone()
                    if enrolled and hmac.compare_digest(
                            enrolled[0], token_hash) \
                            and code_worker == worker:
                        self._db.rollback()
                        return "", {"worker": worker,
                            "capabilities": _caps_out(caps_json),
                            "max_concurrency":
                                floor_concurrency(mc),
                            "enrolled_at": used_at,
                            "idempotent": True}
                    reason = "already_used"
                elif used_at is not None:
                    reason = "already_used"
                elif superseded_at is not None:
                    reason = "superseded"
                elif now >= expires_at:
                    reason = "expired"
                elif code_worker != worker:
                    reason = "worker_mismatch"
                else:
                    reason = None
                if reason:
                    self._db.rollback()
                    return None, reason
                token = "" if token_hash else secrets.token_hex(32)
                self._db.execute(
                    "UPDATE enroll_codes SET used_at=? "
                    "WHERE code_hash=?", (now, code_hash))
                # Replace the worker's enrolled token: the old
                # hash row is overwritten, so the old token dies
                # in the same commit. Env tokens are not here.
                token_expires_at = _token_expiry(now)
                self._db.execute(
                    "INSERT INTO enroll_workers(worker, token_hash, "
                    "capabilities, max_concurrency, enrolled_at, "
                    "token_expires_at) "
                    "VALUES(?,?,?,?,?,?) ON CONFLICT(worker) DO UPDATE "
                    "SET token_hash=excluded.token_hash, "
                    "capabilities=excluded.capabilities, "
                    "max_concurrency=excluded.max_concurrency, "
                    "enrolled_at=excluded.enrolled_at, "
                    "token_expires_at=excluded.token_expires_at",
                    (worker, token_hash or sha256_hex(token),
                     caps_json, mc, now, token_expires_at))
                self._db.commit()
            except Exception:
                self._db.rollback()
                raise
        return token, {"worker": worker,
                       "capabilities": _caps_out(caps_json),
                       "max_concurrency": floor_concurrency(mc),
                       "enrolled_at": now,
                       "token_expires_at": _token_expiry(now)}

    def preauthorize(self, worker, ttl_minutes, capabilities,
                     max_concurrency, now=None, no_code=False):
        """Owner pre-authorizes one claim for this worker (v0.7.49).

        -> (expires_at, claim_code). The claim code is the secret
        that proves the claim: only its hash is stored, it is
        returned exactly once here, and claiming without it (or
        with a wrong one) is refused even inside the window --
        worker names are predictable, so the window alone must
        never mint a token. Re-preauthorizing replaces any
        unclaimed/revoked row and rotates the code.
        """
        now = time.time() if now is None else now
        expires_at = now + ttl_minutes * 60
        # no_code: owner opened a code-free window (v0.7.57);
        # single-use + short TTL + rate limit still apply.
        claim_code = None if no_code else generate_claim_code()
        code_hash = (None if no_code else
                     sha256_hex(normalize_claim_code(claim_code)))
        caps_json = (json.dumps(capabilities, ensure_ascii=False)
                     if capabilities is not None else None)
        with self._lock:
            self._db.execute(
                "INSERT INTO enroll_preauth(worker, capabilities, "
                "max_concurrency, created_at, expires_at, "
                "claimed_at, revoked_at, claim_code_hash) "
                "VALUES(?,?,?,?,?,NULL,NULL,?) "
                "ON CONFLICT(worker) DO UPDATE SET "
                "capabilities=excluded.capabilities, "
                "max_concurrency=excluded.max_concurrency, "
                "created_at=excluded.created_at, "
                "expires_at=excluded.expires_at, "
                "claimed_at=NULL, revoked_at=NULL, "
                "claim_code_hash=excluded.claim_code_hash",
                (worker, caps_json, max_concurrency, now, expires_at,
                 code_hash))
            self._db.commit()
        return expires_at, claim_code

    def revoke_preauth(self, worker, now=None):
        now = time.time() if now is None else now
        with self._lock:
            cur = self._db.execute(
                "UPDATE enroll_preauth SET revoked_at=? "
                "WHERE worker=? AND claimed_at IS NULL "
                "AND revoked_at IS NULL", (now, worker))
            self._db.commit()
            return cur.rowcount > 0

    def revoke_enrolled(self, worker, now=None):
        """Owner revokes a worker, thoroughly, in one transaction:
        delete the enrolled token hash (token dies immediately),
        void any pending preauthorization and supersede any unused
        pairing codes -- otherwise an anonymous claim/redeem right
        after revocation would mint a fresh token and resurrect
        the worker. Env-configured tokens
        (COORDINATOR_WORKER_TOKENS) are not here and keep working;
        the web layer reports that separately.
        -> {"revoked": bool, "preauth_revoked": bool,
            "codes_revoked": int}"""
        now = time.time() if now is None else now
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                cur = self._db.execute(
                    "DELETE FROM enroll_workers WHERE worker=?",
                    (worker,))
                revoked = cur.rowcount > 0
                cur = self._db.execute(
                    "UPDATE enroll_preauth SET revoked_at=? "
                    "WHERE worker=? AND claimed_at IS NULL "
                    "AND revoked_at IS NULL", (now, worker))
                preauth_revoked = cur.rowcount > 0
                cur = self._db.execute(
                    "UPDATE enroll_codes SET superseded_at=? "
                    "WHERE worker=? AND used_at IS NULL "
                    "AND superseded_at IS NULL", (now, worker))
                codes_revoked = cur.rowcount
                self._db.commit()
            except Exception:
                self._db.rollback()
                raise
        return {"revoked": revoked,
                "preauth_revoked": preauth_revoked,
                "codes_revoked": codes_revoked}

    def claim(self, worker, claim_code=None, now=None,
              token_hash=None):
        """-> (token, spec) once inside a preauth window when the
        one-time claim code matches, else (None, reason) with
        reason for the audit trace only. A missing/wrong code is
        refused exactly like no window at all."""
        now = time.time() if now is None else now
        if not valid_worker_name(worker) or is_reserved_worker(worker):
            return None, "invalid_worker"
        if token_hash is not None and not valid_token_hash(token_hash):
            return None, "invalid_token_hash"
        normalized = normalize_claim_code(claim_code)
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                row = self._db.execute(
                    "SELECT capabilities, max_concurrency, "
                    "expires_at, claimed_at, revoked_at, "
                    "claim_code_hash FROM "
                    "enroll_preauth WHERE worker=?",
                    (worker,)).fetchone()
                if row is None:
                    self._db.rollback()
                    return None, "not_preauthorized"
                (caps_json, mc, expires_at, claimed_at, revoked_at,
                 code_hash) = row
                # No hash = owner opened a code-free window
                # (v0.7.57): claim by worker name inside the
                # single-use window. Hash present: code required,
                # constant-time compare.
                if code_hash and (normalized is None or
                        not hmac.compare_digest(
                            code_hash, sha256_hex(normalized))):
                    self._db.rollback()
                    return None, "invalid_claim_code"
                if claimed_at is not None and token_hash:
                    enrolled = self._db.execute(
                        "SELECT token_hash FROM enroll_workers "
                        "WHERE worker=?", (worker,)).fetchone()
                    if enrolled and hmac.compare_digest(
                            enrolled[0], token_hash):
                        self._db.rollback()
                        return "", {"worker": worker,
                            "capabilities": _caps_out(caps_json),
                            "max_concurrency":
                                floor_concurrency(mc),
                            "enrolled_at": claimed_at,
                            "idempotent": True}
                    reason = "already_claimed"
                elif claimed_at is not None:
                    reason = "already_claimed"
                elif revoked_at is not None:
                    reason = "revoked"
                elif now >= expires_at:
                    reason = "expired"
                else:
                    reason = None
                if reason:
                    self._db.rollback()
                    return None, reason
                token = "" if token_hash else secrets.token_hex(32)
                self._db.execute(
                    "UPDATE enroll_preauth SET claimed_at=? "
                    "WHERE worker=?", (now, worker))
                token_expires_at = _token_expiry(now)
                self._db.execute(
                    "INSERT INTO enroll_workers(worker, token_hash, "
                    "capabilities, max_concurrency, enrolled_at, "
                    "token_expires_at) "
                    "VALUES(?,?,?,?,?,?) ON CONFLICT(worker) DO UPDATE "
                    "SET token_hash=excluded.token_hash, "
                    "capabilities=excluded.capabilities, "
                    "max_concurrency=excluded.max_concurrency, "
                    "enrolled_at=excluded.enrolled_at, "
                    "token_expires_at=excluded.token_expires_at",
                    (worker, token_hash or sha256_hex(token),
                     caps_json, mc, now, token_expires_at))
                self._db.commit()
            except Exception:
                self._db.rollback()
                raise
        return token, {"worker": worker,
                       "capabilities": _caps_out(caps_json),
                       "max_concurrency": floor_concurrency(mc),
                       "enrolled_at": now,
                       "token_expires_at": _token_expiry(now)}

    def principal_for_token(self, token, now=None):
        """-> (worker, spec) for an enrolled bearer token, else None.
        An expired enrolled token (token_expires_at in the past) is
        refused exactly like a revoked one; legacy NULL never
        expires (grace for pre-v0.7.62 members)."""
        if not token:
            return None
        now = time.time() if now is None else now
        with self._lock:
            row = self._db.execute(
                "SELECT worker, capabilities, max_concurrency, "
                "enrolled_at, token_expires_at FROM enroll_workers "
                "WHERE token_hash=?",
                (sha256_hex(token),)).fetchone()
        if row is None:
            return None
        if row[4] is not None and now >= row[4]:
            return None
        return row[0], {"capabilities": _caps_out(row[1]),
                        "max_concurrency": floor_concurrency(row[2]),
                        "enrolled_at": row[3],
                        "token_expires_at": row[4]}

    def spec_for_worker(self, worker):
        with self._lock:
            row = self._db.execute(
                "SELECT capabilities, max_concurrency, enrolled_at, "
                "token_expires_at FROM enroll_workers WHERE worker=?",
                (worker,)).fetchone()
        if row is None:
            return None
        return {"capabilities": _caps_out(row[0]),
                "max_concurrency": floor_concurrency(row[1]),
                "enrolled_at": row[2],
                "token_expires_at": row[3]}

    def enrolled_names(self):
        with self._lock:
            rows = self._db.execute(
                "SELECT worker FROM enroll_workers").fetchall()
        return {r[0] for r in rows}

    def status(self, now=None):
        """Owner view: code states + enrolled workers, no hashes."""
        now = time.time() if now is None else now
        with self._lock:
            code_rows = self._db.execute(
                "SELECT worker, capabilities, max_concurrency, "
                "created_at, expires_at, used_at, superseded_at "
                "FROM enroll_codes ORDER BY created_at DESC "
                "LIMIT 200").fetchall()
            worker_rows = self._db.execute(
                "SELECT worker, capabilities, max_concurrency, "
                "enrolled_at, token_expires_at FROM enroll_workers "
                "ORDER BY worker").fetchall()
            preauth_rows = self._db.execute(
                "SELECT worker, capabilities, max_concurrency, "
                "created_at, expires_at, claimed_at, revoked_at "
                "FROM enroll_preauth ORDER BY worker").fetchall()
        codes = []
        for (worker, caps_json, mc, created_at, expires_at,
             used_at, superseded_at) in code_rows:
            if used_at is not None:
                state = "used"
            elif superseded_at is not None:
                state = "superseded"
            elif now >= expires_at:
                state = "expired"
            else:
                state = "pending"
            codes.append({
                "worker": worker, "state": state,
                "used": used_at is not None,
                "created_at": created_at, "expires_at": expires_at,
                "used_at": used_at,
                "capabilities": _caps_out(caps_json),
                "max_concurrency": floor_concurrency(mc)})
        enrolled = [{
            "worker": worker, "enrolled_at": enrolled_at,
            "token_expires_at": token_expires_at,
            "capabilities": _caps_out(caps_json),
            "max_concurrency": floor_concurrency(mc)}
            for (worker, caps_json, mc, enrolled_at,
                 token_expires_at) in worker_rows]
        preauth = []
        for (worker, caps_json, mc, created_at, expires_at,
             claimed_at, revoked_at) in preauth_rows:
            if claimed_at is not None:
                state = "claimed"
            elif revoked_at is not None:
                state = "revoked"
            elif now >= expires_at:
                state = "expired"
            else:
                state = "pending"
            preauth.append({
                "worker": worker, "state": state,
                "created_at": created_at, "expires_at": expires_at,
                "claimed_at": claimed_at,
                "capabilities": _caps_out(caps_json),
                "max_concurrency": floor_concurrency(mc)})
        return {"codes": codes, "enrolled": enrolled,
                "preauth": preauth}


SWITCH_SCRIPT_URL = ("https://raw.githubusercontent.com/jimu2000/"
                     "muse-task-coordinator/main/scripts/switch-hub.py")
POLL_SCRIPT_URL = ("https://raw.githubusercontent.com/jimu2000/"
                   "muse-task-coordinator/main/scripts/poll-hub.py")


def validate_hub_url(raw):
    """Normalize an owner-supplied hub base URL or raise ValueError.

    Strict on purpose (H6): this URL is interpolated into a shell
    command the worker pastes, pushed to every poller via
    client-config, and carries bearer tokens -- so https only
    (http only for loopback/localhost), no userinfo/query/
    fragment, host is an LDH name or an IP literal, port is a
    real port, and the path is [A-Za-z0-9._~/-] with no "..".
    Anything shell-shaped ($(id), spaces, --code tricks, ;) is
    refused here, and switch_package additionally shell-quotes.
    The returned URL is rebuilt from parsed parts (lowercased
    scheme/host), never the raw string.
    """
    import ipaddress
    import re
    from urllib.parse import urlparse
    if not isinstance(raw, str) or not raw.strip() or len(raw) > 512:
        raise ValueError("hub_url must be an https URL")
    url = raw.strip()
    # Whole-string charset first: urlparse would otherwise hide
    # a ";params" tail or %-escapes from the path check below.
    if not re.fullmatch(r"[A-Za-z0-9:/?#._~\[\]-]+", url) \
            or "?" in url or "#" in url:
        raise ValueError("hub_url must be an https URL without "
                         "credentials, query or fragment")
    parsed = urlparse(url)
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https") or not parsed.netloc \
            or "@" in parsed.netloc or parsed.query \
            or parsed.fragment:
        raise ValueError("hub_url must be an https URL without "
                         "credentials, query or fragment")
    host = parsed.hostname
    if not host:
        raise ValueError("hub_url must include a host")
    host = host.lower()
    try:
        port = parsed.port
    except ValueError:
        raise ValueError("hub_url port must be 1-65535")
    if port is not None and not 1 <= port <= 65535:
        raise ValueError("hub_url port must be 1-65535")
    # An explicit but empty/non-numeric port ("host:", "host:8x")
    # slips past urlparse in some shapes; check the netloc tail.
    netloc = parsed.netloc
    tail = netloc.rsplit("]", 1)[-1] if netloc.startswith("[") \
        else netloc
    if ":" in tail:
        port_text = tail.rsplit(":", 1)[1]
        if not port_text.isdigit() or not 1 <= int(port_text) <= 65535:
            raise ValueError("hub_url port must be 1-65535")
    is_loopback = host == "localhost" or host.endswith(".localhost")
    ip = None
    if ":" in host or re.fullmatch(r"[0-9.]+", host):
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            raise ValueError("hub_url host must be a domain name "
                             "or IP address")
        is_loopback = is_loopback or ip.is_loopback
        host_out = f"[{host}]" if ip.version == 6 else host
    else:
        if len(host) > 253 or host.endswith(".") \
                or not re.fullmatch(
                    r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?"
                    r"(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)*", host):
            raise ValueError("hub_url host must be a domain name "
                             "or IP address")
        host_out = host
    if scheme == "http" and not is_loopback:
        raise ValueError("hub_url must be https "
                         "(http only for loopback/localhost)")
    path = parsed.path or ""
    if path and (not re.fullmatch(r"[A-Za-z0-9._~/-]+", path)
                 or ".." in path or "//" in path
                 or any(seg.startswith("-")
                        for seg in path.split("/"))):
        raise ValueError("hub_url path may only contain "
                         "letters/digits/._~/- and no '..'")
    path = path.rstrip("/")
    return (f"{scheme}://{host_out}"
            + (f":{port}" if port is not None else "") + path)


def switch_package(worker, hub_url, code=None, expires_at=None,
                   mode="host"):
    """One-click switch prompt + command for the worker to paste.

    Default mode="host": only the hub address changes, the
    worker's existing token is kept (no code minted, nothing to
    redeem). mode="claim" carries the one-time claim code for a
    preauthorization window; mode="pairing" is the fallback for a
    lost/invalid token and carries a single-use pairing code.
    Every interpolated value in the command is shell-quoted: the
    command runs in the worker's shell, so an unquoted hub_url /
    worker / code would be cross-machine command injection.
    """
    import datetime
    import shlex
    q = lambda v: shlex.quote(str(v))
    if mode == "claim":
        expires_iso = datetime.datetime.fromtimestamp(
            expires_at, datetime.timezone.utc).strftime(
                "%Y-%m-%dT%H:%M:%SZ")
        command = (
            f"curl -fsSL {q(SWITCH_SCRIPT_URL)} -o /tmp/switch-hub.py && "
        f"curl -fsSL {q(POLL_SCRIPT_URL)} -o /tmp/poll-hub.py && "
            f"curl -fsSL {q(POLL_SCRIPT_URL)} -o /tmp/poll-hub.py && "
            f"python3 /tmp/switch-hub.py --hub {q(hub_url)} "
            f"--claim"
            + (f" --claim-code {q(code)}" if code else "")
            + f" --worker {q(worker)} --poll-script /tmp/poll-hub.py")
        prompt = (
            f"【一键切换中枢·预授权领取】worker={worker}\n"
            f"新中枢地址：{hub_url}\n"
            f"主人已预授权你领取新令牌（{expires_iso} 前有效，"
            f"单次领取"
            + (f"，一次性领取码：{code}" if code else "，无码领取")
            + f"）。\n"
            f"请执行这一条命令完成切换（自动备份旧配置→改地址→"
            f"带领取码领取新令牌写本地 ~/.muse-hub/token（600）→"
            f"health/whoami 自测→领取唤醒任务→群聊报到；"
            f"任一步失败自动回滚并输出四要素）：\n{command}\n"
            f"注意：令牌和领取码不要贴进聊天/群聊；脚本会安装并启动 poll-hub、核验进程存活后才报轮询；未启动会明说等待启动并停放唤醒，不得口头报已轮询；"
            f"预授权过期/已领取把四要素回报主人重新预授权，"
            f"不要自己生成令牌。")
        return {"prompt": prompt, "command": command, "mode": mode,
                "expires_at": expires_at,
                "expires_at_iso": expires_iso}
    if mode == "pairing":
        expires_iso = datetime.datetime.fromtimestamp(
            expires_at, datetime.timezone.utc).strftime(
                "%Y-%m-%dT%H:%M:%SZ")
        command = (
            f"curl -fsSL {q(SWITCH_SCRIPT_URL)} -o /tmp/switch-hub.py && "
        f"curl -fsSL {q(POLL_SCRIPT_URL)} -o /tmp/poll-hub.py && "
            f"curl -fsSL {q(POLL_SCRIPT_URL)} -o /tmp/poll-hub.py && "
            f"python3 /tmp/switch-hub.py --hub {q(hub_url)} "
            f"--code {q(code)} --worker {q(worker)} "
            f"--poll-script /tmp/poll-hub.py")
        prompt = (
            f"【一键切换中枢·配对码备用】worker={worker}\n"
            f"新中枢地址：{hub_url}\n"
            f"配对码：{code}（{expires_iso} 前有效，单次使用；"
            f"仅原令牌丢失/401 时用）\n"
            f"请执行这一条命令完成切换（自动备份旧配置→改地址→"
            f"原令牌先自测、不可用才兑换新令牌→health/whoami 自测→"
            f"领取唤醒任务→群聊报到；任一步失败自动回滚旧配置并"
            f"输出四要素）：\n{command}\n"
            f"注意：兑换/保留的令牌会写本地 ~/.muse-hub/token（600），轮询脚本读本地文件、不再依赖安全库，以后换中枢只换 host；令牌不要贴进聊天/群聊；切换成功后"
            f"脚本会安装并启动 poll-hub、核验进程存活后才报轮询；未启动会明说等待启动并停放唤醒，不得口头报已轮询；失败把脚本输出的四要素"
            f"（现象/根因/证据/下一步）回报，不要退回旧地址乱试、"
            f"不要自己生成令牌。")
        return {"prompt": prompt, "command": command, "mode": mode,
                "expires_at": expires_at,
                "expires_at_iso": expires_iso}
    command = (
        f"curl -fsSL {q(SWITCH_SCRIPT_URL)} -o /tmp/switch-hub.py && "
        f"curl -fsSL {q(POLL_SCRIPT_URL)} -o /tmp/poll-hub.py && "
        f"python3 /tmp/switch-hub.py --hub {q(hub_url)} "
        f"--worker {q(worker)} --poll-script /tmp/poll-hub.py")
    prompt = (
        f"【一键切换中枢】worker={worker}\n"
        f"新中枢地址：{hub_url}\n"
        f"只换 host：原令牌原样保留，不兑换、不重绑。\n"
        f"请执行这一条命令完成切换（自动备份旧配置→只改中枢地址→"
        f"health/whoami 用原令牌自测→领取唤醒任务→群聊报到；"
        f"任一步失败自动回滚旧配置并输出四要素）：\n{command}\n"
        f"注意：兑换/保留的令牌会写本地 ~/.muse-hub/token（600），轮询脚本读本地文件、不再依赖安全库，以后换中枢只换 host；令牌不要贴进聊天/群聊；切换成功后"
        f"脚本会安装并启动 poll-hub、核验进程存活后才报轮询；未启动会明说等待启动并停放唤醒，不得口头报已轮询；whoami 401 说明原令牌不可用，"
        f"把四要素回报主人走配对码备用，不要自己生成令牌。")
    return {"prompt": prompt, "command": command, "mode": "host",
            "expires_at": None, "expires_at_iso": None}
