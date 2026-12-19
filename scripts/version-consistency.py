#!/usr/bin/env python3
"""Version consistency check: workers vs GitHub VERSION.

Zero-token script for cron/systemd-timer (hourly is plenty):
1. Fetch GitHub main VERSION with ETag/If-None-Match; unchanged
   answers 304 with no body (minimal cost). Bad cached version
   self-heals with one unconditional re-GET.
2. Read hub /api/workers (owner token from env/file, never printed,
   never follows redirects so the token cannot leak cross-host).
3. Every checked worker whose reported version != GitHub VERSION
   gets ONE directed update task (idempotency key
   ghupdate:<version>:<worker> + local dedupe, re-armed after
   VERSION_CONSISTENCY_REARM_HOURS, default 24). Consistent:
   silent exit 0. Offline/unknown/invalid reported: skipped.
   Any failure: exit 2 with a stage tag, no silent mis-dispatch.
Whole run holds an flock; corrupt state fails closed (never
overwritten). --dry-run is pure read-only (still takes the lock).

Env: HUB_URL (https; http only with VERSION_ALLOW_HTTP=1, e.g.
loopback), OWNER_TOKEN or OWNER_TOKEN_FILE (bare token or systemd
EnvironmentFile with COORDINATOR_OWNER_TOKEN=), GITHUB_REPO,
VERSION_WORKERS (default muse-2,muse-3,muse-4,muse-5),
VERSION_CONSISTENCY_STATE, VERSION_CONSISTENCY_REARM_HOURS.
GPT+Gemini three-cycle review consensus applied (v0.7.93).
"""
import argparse
import fcntl
import json
import math
import os
import re
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

# No leading zeros, exactly x.y.z.
VERSION_RE = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")
REPO_RE = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*$")
MAX_VERSION_BYTES = 64
MAX_BODY_BYTES = 1 << 20
SKEW_LIMIT = 7 * 86400


class Fail(Exception):
    def __init__(self, stage, **kw):
        self.stage, self.kw = stage, kw


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None  # 3xx surfaces as HTTPError: fail, no leak


_OPENER = urllib.request.build_opener(_NoRedirect)


def _http(method, url, token=None, body=None, headers=None,
          timeout=15):
    hdrs = {"User-Agent": "muse-version-consistency/1",
            "Accept": "application/json"}
    if token:
        hdrs["Authorization"] = "Bearer " + token
    if headers:
        hdrs.update(headers)
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=hdrs,
                                 method=method)
    try:
        with _OPENER.open(req, timeout=timeout) as r:
            raw = r.read(MAX_BODY_BYTES + 1)
            if len(raw) > MAX_BODY_BYTES:
                raise Fail("http", error="response_too_large")
            return r.status, dict(r.headers), raw
    except urllib.error.HTTPError as e:
        try:
            raw = e.read(4096)
        finally:
            e.close()
        return e.code, dict(e.headers or {}), raw


def parse_version(text):
    """Normalized version or None. Strips ONE leading v."""
    if not isinstance(text, str):
        return None
    t = text.strip()
    if t.startswith("v"):
        t = t[1:]
    return t if VERSION_RE.match(t) else None


def github_version(repo, state, opener=_http):
    if not REPO_RE.match(repo) or ".." in repo:
        raise Fail("config", error="bad_repo")
    url = ("https://api.github.com/repos/%s/contents/VERSION"
           "?ref=main" % repo)
    cached = parse_version(state.get("version"))
    etag = state.get("etag")
    headers = {"Accept": "application/vnd.github.raw+json"}
    if cached and isinstance(etag, str) and etag.strip():
        headers["If-None-Match"] = etag.strip()
    status, hdrs, raw = opener("GET", url, headers=headers)
    if status == 304:
        if cached:
            return cached, 304
        # Bad cache: self-heal with one unconditional re-GET.
        headers.pop("If-None-Match", None)
        status, hdrs, raw = opener("GET", url, headers=headers)
    if status != 200 or len(raw) > MAX_VERSION_BYTES:
        raise Fail("github", http=status)
    text = parse_version(raw.decode("utf-8", "replace"))
    if not text:
        raise Fail("github", http=status, error="bad_version")
    state["version"] = text
    new_etag = hdrs.get("ETag") or hdrs.get("etag")
    if new_etag:
        state["etag"] = new_etag.strip()
    else:
        state.pop("etag", None)
    return text, 200


def validate_workers(payload):
    if not isinstance(payload, dict):
        raise Fail("workers", error="root_not_dict")
    workers = payload.get("workers")
    if not isinstance(workers, list):
        raise Fail("workers", error="workers_not_list")
    seen = set()
    for w in workers:
        if not isinstance(w, dict):
            raise Fail("workers", error="entry_not_dict")
        name = w.get("name")
        if not isinstance(name, str) or not name:
            raise Fail("workers", error="bad_name")
        if name in seen:
            raise Fail("workers", error="duplicate_name")
        seen.add(name)
        meta = w.get("meta")
        if meta is not None and not isinstance(meta, dict):
            raise Fail("workers", error="bad_meta")
        online = w.get("online")
        if online is not None and not (
                isinstance(online, bool) or online in (0, 1)):
            raise Fail("workers", error="bad_online")
    return workers


def _prev_at(prev):
    at = prev.get("at")
    if (isinstance(at, bool) or not isinstance(at, (int, float))
            or not math.isfinite(at) or at < 0):
        raise Fail("state", error="bad_dispatched_at",
                   hint="backup state, check hub tasks, rebuild")
    return float(at)


def plan(workers, target, wanted, state, now, rearm_hours,
         include_offline=False):
    if not isinstance(workers, list):
        raise Fail("workers", error="workers_not_list")
    dispatched = state.get("dispatched") or {}
    if not isinstance(dispatched, dict):
        raise Fail("state", error="bad_dispatched")
    by_name = {w["name"]: w for w in workers}
    out = []
    for name in wanted:
        w = by_name.get(name)
        if not w:
            continue
        if not include_offline and not w.get("online"):
            continue
        reported = parse_version(
            w.get("version")
            or (w.get("meta") or {}).get("version"))
        if not reported or reported == target:
            continue  # unknown/invalid: skip, never mis-dispatch
        prev = dispatched.get(name) or {}
        if not isinstance(prev, dict):
            raise Fail("state", error="bad_dispatched_entry")
        if prev.get("version") == target and "at" in prev:
            at = _prev_at(prev)
            if at - now > SKEW_LIMIT:
                raise Fail("state", error="clock_skew_gt_7d")
            if now - at < rearm_hours * 3600:
                continue  # incl. clock rollback: stay suppressed
        out.append((name, reported))
    return out


def load_state(path):
    if not os.path.exists(path):
        return {}
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        raise Fail("state", error="corrupt",
                   hint="backup state, check hub tasks, rebuild")
    if not isinstance(data, dict):
        raise Fail("state", error="root_not_dict",
                   hint="backup state, check hub tasks, rebuild")
    return data


def save_state(path, state):
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".vc-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(state, f)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def owner_token():
    tok = (os.environ.get("OWNER_TOKEN", "").strip()
           or os.environ.get("COORDINATOR_OWNER_TOKEN",
                             "").strip())
    if tok:
        return tok
    path = os.environ.get("OWNER_TOKEN_FILE", "").strip()
    if path:
        try:
            with open(os.path.expanduser(path),
                      encoding="utf-8") as f:
                text = f.read().strip()
        except Exception:
            return ""
        for line in text.splitlines():
            line = line.strip()
            if line.startswith("COORDINATOR_OWNER_TOKEN="):
                return line.split("=", 1)[1].strip().strip('"\'')
        return text if "\n" not in text else ""
    return ""


def check_hub_url(hub):
    u = urllib.parse.urlsplit(hub)
    allow_http = os.environ.get("VERSION_ALLOW_HTTP") == "1"
    if (u.scheme not in ("https", "http") or not u.hostname
            or u.username or u.password or u.query or u.fragment
            or ";" in u.path):
        raise Fail("config", error="bad_hub_url")
    if u.scheme == "http" and not allow_http:
        raise Fail("config", error="hub_http_not_allowed")
    return hub.rstrip("/")


def run(args, opener, now):
    hub = check_hub_url(os.environ.get(
        "HUB_URL", "https://muse.136137.xyz/muse"))
    repo = os.environ.get("GITHUB_REPO",
                          "jimu2000/muse-task-coordinator")
    wanted = [s.strip() for s in os.environ.get(
        "VERSION_WORKERS",
        "muse-2,muse-3,muse-4,muse-5").split(",") if s.strip()]
    try:
        rearm = float(os.environ.get(
            "VERSION_CONSISTENCY_REARM_HOURS", "24"))
    except ValueError:
        rearm = 24.0
    if not math.isfinite(rearm) or not 0 < rearm <= 720:
        rearm = 24.0
    state_path = os.path.expanduser(os.environ.get(
        "VERSION_CONSISTENCY_STATE",
        "~/.cache/muse-version-consistency/state.json"))
    os.makedirs(os.path.dirname(state_path) or ".", exist_ok=True)
    lock_path = state_path + ".lock"  # never deleted (inode race)
    lock_fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        state = load_state(state_path)
        target, gh_status = github_version(repo, state, opener)
        token = owner_token()
        if not token:
            raise Fail("token")
        try:
            status, _h, raw = opener("GET", hub + "/api/workers",
                                     token=token)
        except Fail:
            raise
        except Exception:
            raise Fail("workers", http=0)
        if status != 200:
            raise Fail("workers", http=status)
        try:
            payload = json.loads(raw)
        except Exception:
            raise Fail("workers", http=status, error="bad_json")
        workers = validate_workers(payload)
        todo = plan(workers, target, wanted, state, now, rearm,
                    args.include_offline)
        if args.dry_run:  # pure read-only: no save, no dispatch
            print(json.dumps({"ok": True, "target": target,
                              "github_http": gh_status,
                              "mismatch": todo},
                             ensure_ascii=False))
            return 0
        dispatched = state.setdefault("dispatched", {})
        sent, failed = [], []
        for name, reported in todo:
            body = {
                "title": "版本更新 v" + target,
                "prompt": ("目标版本 v%s（GitHub VERSION，当前"
                           "上报 v%s）。验收：本地 VERSION 与"
                           "目标一致，群报版本号。版本不一致"
                           "先报告。" % (target, reported)),
                "context": "github_version_consistency v" + target,
                "idempotency_key": "ghupdate:%s:%s" % (target, name),
                "assigned_worker": name,
                "priority": 500,
            }
            try:
                st, _h, _r = opener("POST", hub + "/api/tasks",
                                    token=token, body=body)
            except Exception:
                st = 0
            if st in (200, 201):
                dispatched[name] = {"version": target, "at": now}
                sent.append(name)
            else:
                failed.append({"worker": name, "http": st})
        # Optional cleanup: keep > rearm window (30d floor).
        keep = max(rearm * 2 * 3600, 30 * 86400)
        for name in list(dispatched):
            prev = dispatched[name]
            if (isinstance(prev, dict)
                    and isinstance(prev.get("at"), (int, float))
                    and not isinstance(prev.get("at"), bool)
                    and now - prev["at"] > keep):
                del dispatched[name]
        try:
            save_state(state_path, state)
        except Exception:
            raise Fail("state", error="save_failed",
                       woken=sent, failed=failed)
        if sent or failed:
            print(json.dumps({"ok": not failed, "target": target,
                              "github_http": gh_status,
                              "woken": sent, "failed": failed},
                             ensure_ascii=False))
        return 2 if failed else 0
    finally:
        os.close(lock_fd)


def main(argv=None, opener=_http, now=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--include-offline", action="store_true")
    args = ap.parse_args(argv)
    try:
        return run(args, opener,
                   time.time() if now is None else now)
    except Fail as e:
        print(json.dumps({"ok": False, "stage": e.stage, **e.kw},
                         ensure_ascii=False))
        return 2


if __name__ == "__main__":
    sys.exit(main())
