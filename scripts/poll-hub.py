#!/usr/bin/env python3
"""Resident hub poller with self-update (v0.7.58, stdlib only).

Claim/execution split (v0.7.58): a poll round is bounded
(--round-timeout, default 25s; per-request timeouts; at most 4
inbox pages) and NEVER executes work. New inbox messages are
appended to ~/.muse-hub/inbox.jsonl and a claimed task to
~/.muse-hub/claimed.jsonl (both 600); the executor (main chat /
subagent loop) drains those spools separately, so a long task can
no longer block claiming (muse-2's ten-minute round) and a busy
executor no longer starves heartbeat/claim. Inbox reads are
incremental via the hub cursor (?after=<ts>:<id>, persisted in
poll-state.json) instead of re-downloading the newest 200 every
round (the IncompleteRead failure on big inboxes); the first run
only baselines the cursor. --claim-only / --inbox-only run one
half; GETs retry once on a truncated read.

Reads ~/.muse-hub/config.json + ~/.muse-hub/token (600, local
file, no credential vault). Every round: GET /api/client-config;
when the hub pushes a newer version / new hub_url, the poller
validates the new address first (https only, http only for
loopback/localhost, no userinfo/query/fragment, LDH or IP host,
whitelisted path), then self-tests it (health + whoami with the
local token), rewrites the local config host, and keeps the old
address on any failure. Then it polls inbox + claim and prints
what arrived. Future hub moves need no email and no manual
switch: the owner pushes the new address from the board and
pollers follow.

Security: every request uses an opener that never follows
redirects and ignores proxy env unless MUSE_HUB_USE_ENV_PROXY=1
(https proxy only, certificate verification stays on). A
persisted proxy-env.json cache is itself the opt-in record
(v0.8.2): with a cache present, a fresh valid https_proxy in the
current environ refreshes the cache and is used at once (VM
restart rotates proxy credentials; the stale cache alone would
407 forever), and http() retries once after a proxy 407 when the
environ proxy differs from the one in use. A CONNECT tunnel 407
(URLError) means the proxy refused CONNECT and the request never
reached the hub, so even a claim POST may be replayed; an
HTTPError 407 arrived through the tunnel (or direct), so it may
be origin-generated after the hub saw the request and only
idempotent GETs are replayed on it. Explicit MUSE_HUB_USE_ENV_PROXY=0
is authoritative and never reads the cache; with no cache and no
=1, a stray https_proxy never opts in. The hub URL (local or
pushed) is validated before the token is sent anywhere, so a
compromised old hub cannot repoint pollers at a fake hub or
harvest their tokens via a 302. A pushed address on a DIFFERENT
origin never receives the token automatically (GPT audit P1):
cross-origin migration needs explicit local confirmation first
(--allow-migration, MUSE_HUB_ALLOW_MIGRATION=1, or
"allow_hub_migration": true in the local config -- all local,
never hub-pushed). Same-origin path changes still auto-apply.

  python3 poll-hub.py [--once] [--config PATH] [--token-file PATH]
                      [--allow-migration]
"""
import argparse
import hashlib
import http.client as http_client
import importlib
import ipaddress
import json
import os
import re
import secrets
import shlex
import ssl
import stat
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import threading
import time
import uuid
import hashlib
from contextlib import contextmanager
import urllib.error
import urllib.request
from urllib.parse import urlparse

def _local_version():
    # Single source of truth: repo VERSION beside scripts/ (bug:
    # hardcoded 0.7.84 made updated pollers report outdated).
    for cand in (os.path.join(os.path.dirname(os.path.abspath(__file__)),
                              "..", "VERSION"),
                 os.path.join(os.path.dirname(os.path.abspath(__file__)),
                              "VERSION")):
        try:
            with open(cand, encoding="utf-8") as _vf:
                v = _vf.read().strip()
            if re.fullmatch(r"\d+\.\d+\.\d+", v):
                return v
        except OSError:
            pass
    return "0.0.0"

LOCAL_VERSION = _local_version()
# Hang detection (v0.7.98): the independent heartbeat thread
# refreshes poll-heartbeat.ts every 30s even when the MAIN loop
# is wedged, so ensure-running must judge the main loop's own
# progress file, not heartbeat freshness. One round is capped
# at 25s + 5s sleep, so 50s without progress = hung; the
# auto-update stage (git fetch 60s + pull 30s) gets 180s.
HANG_THRESHOLD_SECONDS = 50
HANG_THRESHOLD_UPDATE_SECONDS = 180
STARTUP_GRACE_SECONDS = 50
RESTART_COOLDOWN_SECONDS = 60
RESPAWN_COOLDOWN_SECONDS = 30
UA = (f"muse-task-coordinator/{LOCAL_VERSION} "
      "(+https://github.com/jimu2000/muse-task-coordinator)")

_LABEL_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}"
                       r"[A-Za-z0-9])?$")
_SEGMENT_RE = re.compile(r"^[A-Za-z0-9._~-]+$")


def check_hub_url(hub):
    """Validate a hub base URL; return it normalized (no trailing
    slash) or raise ValueError. Same rules as switch-hub.py:
    https only (http solely for loopback/localhost), no userinfo,
    query or fragment, LDH or IP host, whitelisted path."""
    if not isinstance(hub, str) or not hub or len(hub) > 512:
        raise ValueError("hub 地址为空或过长")
    if any(ord(c) <= 0x20 or ord(c) == 0x7F for c in hub):
        raise ValueError("hub 地址含空白/控制字符")
    if "?" in hub or "#" in hub:
        raise ValueError("hub 地址不许带 query/fragment")
    try:
        parsed = urlparse(hub)
        _host_probe = parsed.hostname
    except ValueError:
        raise ValueError("hub 地址解析失败（畸形 IPv6/authority）")
    if parsed.scheme not in ("http", "https"):
        raise ValueError("hub 地址只许 https（http 仅限本机回环）")
    if parsed.username or parsed.password or "@" in parsed.netloc:
        raise ValueError("hub 地址不许带 userinfo（user:pass@）")
    host = parsed.hostname
    if not host or "%" in host:
        raise ValueError("hub 地址缺少合法 host")
    try:
        port = parsed.port
    except ValueError:
        raise ValueError("hub 地址端口非法")
    if port is not None and not 1 <= port <= 65535:
        raise ValueError("hub 地址端口超出 1-65535")
    loopback = False
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None:
        loopback = ip.is_loopback
        host_part = f"[{host}]" if ip.version == 6 else host
    else:
        name = host[:-1] if host.endswith(".") else host
        labels = name.split(".")
        if len(name) > 253 or not all(
                _LABEL_RE.match(label) for label in labels):
            raise ValueError("hub host 不是合法 LDH 域名（国际域名"
                             "请用 punycode）")
        if all(label.isdigit() for label in labels):
            raise ValueError("hub host 是非法 IP 形式")
        loopback = name.lower() == "localhost"
        host_part = host
    if parsed.scheme == "http" and not loopback:
        raise ValueError("公网 hub 只许 https（http 仅限 "
                         "loopback/localhost）")
    netloc = host_part + (f":{port}" if port is not None else "")
    if parsed.netloc.lower() != netloc.lower():
        raise ValueError("hub 地址 authority 部分非法")
    path = parsed.path.rstrip("/")
    if path:
        if not path.startswith("/") or "//" in path:
            raise ValueError("hub 路径非法")
        for segment in path[1:].split("/"):
            if segment in (".", "..") \
                    or not _SEGMENT_RE.match(segment):
                raise ValueError("hub 路径含非法字符段")
    return f"{parsed.scheme}://{netloc}{path}"


class _RedirectRefused(Exception):
    def __init__(self, code):
        super().__init__(f"HTTP {code} redirect refused")
        self.code = code


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    # urllib would resend Authorization to the redirect target;
    # refuse every 3xx instead of following it with the token.
    def redirect_request(self, req, fp, code, msg, headers,
                         newurl):
        raise _RedirectRefused(code)


_PROXY_ENV_FILE = "proxy-env.json"
_PROXY_ENV_KEYS = ("https_proxy", "HTTPS_PROXY")
# Directory holding proxy-env.json for this process (config dir,
# set by main()/poll_once); http() needs it to persist a 407
# refresh. None = documented default ~/.muse-hub.
_PROXY_ENV_BASE_DIR = None
_OPENER_LOCK = threading.RLock()
_OPENER_PROXY = None  # https proxy value baked into _OPENER


def _effective_proxy_value(env):
    """The https proxy an env dict selects: lowercase wins (same
    precedence as urllib getproxies), but an invalid spelling
    never shadows a valid one."""
    for key in _PROXY_ENV_KEYS:
        if _valid_proxy_value(env.get(key)):
            return env[key]
    return None


def _opener_proxy_value():
    if os.environ.get("MUSE_HUB_USE_ENV_PROXY") != "1":
        return None
    return _effective_proxy_value(os.environ)


def _proxy_handler():
    """Proxy env is opt-in only (MUSE_HUB_USE_ENV_PROXY=1) and
    https-only: a stray http_proxy must not see the token, and
    http loopback traffic is never proxied. The https proxy is a
    CONNECT tunnel; TLS to the hub is still verified end to end."""
    https_proxy = _opener_proxy_value()
    if not https_proxy:
        return urllib.request.ProxyHandler({})
    return urllib.request.ProxyHandler({"https": https_proxy})


_FORBIDDEN_PROXY_CHARS = set(" \t\r\n\x00'\"`$;|&<>(){}\\!*?#")


def _valid_proxy_value(value):
    """A proxy value is a URL, never a shell fragment: reject
    control/space and shell metacharacters, require http(s) with a
    host and a sane port. Malformed IPv6/port input returns False
    instead of raising ValueError into startup (PR #124 review)."""
    if not isinstance(value, str) or not value or len(value) > 512:
        return False
    if any(ord(c) <= 0x20 or ord(c) == 0x7F
           or c in _FORBIDDEN_PROXY_CHARS for c in value):
        return False
    try:
        parsed = urlparse(value)
        hostname = parsed.hostname
        port = parsed.port
    except ValueError:
        return False
    return (parsed.scheme in ("http", "https")
            and bool(hostname) and bool(parsed.netloc)
            and (port is None or 1 <= port <= 65535))


def _proxy_env_from_environ(env=None):
    """Opted-in https proxy env worth persisting (v0.7.95).

    Cron/watchdog spawns start with a near-empty environment, so
    a poller that only works through the proxy (muse-2) died with
    SSL errors when ensure-running relaunched it without
    MUSE_HUB_USE_ENV_PROXY + https_proxy. Persist just those keys
    beside the token (600) instead of baking proxy credentials
    into the crontab line."""
    env = os.environ if env is None else env
    if env.get("MUSE_HUB_USE_ENV_PROXY") != "1":
        return {}
    out = {"MUSE_HUB_USE_ENV_PROXY": "1"}
    out.update(_valid_proxy_env_values(env))
    return out if len(out) > 1 else {}


def _valid_proxy_env_values(env):
    return {key: env[key] for key in _PROXY_ENV_KEYS
            if _valid_proxy_value(env.get(key))}


def _persist_proxy_env(base_dir, env=None):
    """Atomically persist the proxy cache: same-dir 0600 temp file,
    full write loop (short-write safe), file fsync, os.replace,
    parent-dir fsync. Any pre-replace failure cleans the temp file
    and leaves the previous cache untouched (PR #124 review)."""
    data = _proxy_env_from_environ(env)
    if not data or not base_dir:
        return False
    fd = None
    tmp_path = None
    replaced = False
    try:
        os.makedirs(base_dir, mode=0o700, exist_ok=True)
        path = os.path.join(base_dir, _PROXY_ENV_FILE)
        fd, tmp_path = tempfile.mkstemp(
            prefix=".proxy-env-", suffix=".tmp", dir=base_dir)
        try:
            os.fchmod(fd, 0o600)
        except (OSError, NotImplementedError, AttributeError):
            os.chmod(tmp_path, 0o600)
        payload = json.dumps(
            data, ensure_ascii=True,
            separators=(",", ":")).encode("utf-8")
        offset = 0
        while offset < len(payload):
            try:
                written = os.write(fd, payload[offset:])
            except InterruptedError:
                continue
            if written <= 0:
                raise OSError("short write while saving proxy env")
            offset += written
        os.fsync(fd)
        os.close(fd)
        fd = None
        os.replace(tmp_path, path)
        tmp_path = None
        replaced = True
        # Directory-entry durability; the replace already succeeded,
        # so a dir-fsync failure must not report the write as lost.
        try:
            dir_fd = os.open(
                base_dir,
                os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except (OSError, NotImplementedError):
            pass
        return True
    except (OSError, NotImplementedError):
        return replaced
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def _load_proxy_env(base_dir):
    """Load only a private regular cache file owned by this user:
    O_NOFOLLOW (no symlink swap), regular file, owner match, mode
    exactly 0600; anything else is refused, never widened."""
    if not base_dir:
        return {}
    path = os.path.join(base_dir, _PROXY_ENV_FILE)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) \
        | getattr(os, "O_CLOEXEC", 0)
    fd = None
    try:
        fd = os.open(path, flags)
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return {}
        if hasattr(os, "getuid") and st.st_uid != os.getuid():
            return {}
        if stat.S_IMODE(st.st_mode) != 0o600:
            return {}
        with os.fdopen(fd, "r", encoding="utf-8") as f:
            fd = None
            data = json.load(f)
    except (OSError, ValueError, TypeError):
        return {}
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
    if not isinstance(data, dict) \
            or data.get("MUSE_HUB_USE_ENV_PROXY") != "1":
        return {}
    out = {"MUSE_HUB_USE_ENV_PROXY": "1"}
    for key in _PROXY_ENV_KEYS:
        if _valid_proxy_value(data.get(key)):
            out[key] = data[key]
    return out if len(out) > 1 else {}


def _refresh_proxy_env(base_dir, env=None):
    """Fresh environ proxy -> persisted opt-in env (v0.8.2).

    A VM restart rotates the proxy credentials in the process
    environ while ~/.muse-hub/proxy-env.json still holds the old
    ones; a watchdog relaunch that only restored the cache then
    407s forever until someone restarts it by hand with
    MUSE_HUB_USE_ENV_PROXY=1. The cache file is itself the opt-in
    record, so when it exists a valid https_proxy in the current
    environ refreshes (and re-persists) it even without the
    switch. Explicit =0 is authoritative and never reads the
    cache; with no cache and no =1 a stray https_proxy must not
    opt in by itself. Returns the refreshed env dict, or {} when
    there is nothing legitimate to refresh from. Persistence is
    best-effort: on a disk failure the caller still uses the new
    proxy in memory and the next spawn retries the write."""
    env = os.environ if env is None else env
    if env.get("MUSE_HUB_USE_ENV_PROXY") == "0":
        return {}
    values = _valid_proxy_env_values(env)
    if not values:
        return {}
    cached = _load_proxy_env(base_dir) if base_dir else {}
    if env.get("MUSE_HUB_USE_ENV_PROXY") != "1" and not cached:
        return {}
    data = {"MUSE_HUB_USE_ENV_PROXY": "1"}
    data.update(values)
    if base_dir and data != cached:
        synthetic = dict(env)
        synthetic["MUSE_HUB_USE_ENV_PROXY"] = "1"
        for key in _PROXY_ENV_KEYS:
            if key not in data:
                synthetic.pop(key, None)
        _persist_proxy_env(base_dir, synthetic)
    return data


def _set_environ_proxy(data):
    """Make os.environ carry exactly the opted-in proxy env."""
    os.environ["MUSE_HUB_USE_ENV_PROXY"] = "1"
    for key in _PROXY_ENV_KEYS:
        if key in data:
            os.environ[key] = data[key]
        else:
            os.environ.pop(key, None)


def _apply_proxy_env(base_dir):
    """Startup proxy resolution for this process: refresh the
    cache from a fresh environ proxy when opted in (switch=1 or
    cache present), else restore the cache into the environ, then
    rebuild the opener so the resolved proxy is the one in use.
    Explicit =0 leaves environ and opener untouched; no cache and
    no =1 never opts in. Returns the applied env dict or {}."""
    global _PROXY_ENV_BASE_DIR
    if base_dir:
        _PROXY_ENV_BASE_DIR = base_dir
    if os.environ.get("MUSE_HUB_USE_ENV_PROXY") == "0":
        return {}
    data = _refresh_proxy_env(base_dir)
    if not data and base_dir:
        data = _load_proxy_env(base_dir)
    if not data:
        return {}
    with _OPENER_LOCK:
        _set_environ_proxy(data)
        _rebuild_opener()
    return data


def _child_env(base_dir):
    """Environment for a watchdog-spawned poller: inherit, refresh
    the persisted proxy env from a fresh environ proxy when opted
    in (switch=1, or a cache from an earlier opt-in), else restore
    it from disk so cron-spawned ensure-running keeps the proxy.

    Explicit MUSE_HUB_USE_ENV_PROXY=0 is authoritative: the cache
    is never read and inherited values are left untouched. With
    no valid current proxy, fall back to the validated cache;
    invalid spellings never survive into the child. With no cache
    and no =1, an inherited https_proxy stays inert (no switch is
    added), so a stray proxy never opts the child in."""
    env = dict(os.environ)
    if env.get("MUSE_HUB_USE_ENV_PROXY") == "0":
        return env
    refreshed = _refresh_proxy_env(base_dir, env)
    if refreshed:
        for key in _PROXY_ENV_KEYS:
            env.pop(key, None)
        env.update(refreshed)
        return env
    for key in _PROXY_ENV_KEYS:
        if not _valid_proxy_value(env.get(key)):
            env.pop(key, None)
    cached = _load_proxy_env(base_dir)
    if cached:
        for key in _PROXY_ENV_KEYS:
            env.pop(key, None)
        env.update(cached)
    return env


def _build_opener():
    # Explicit default TLS context: certificate verification is
    # never disabled, with or without the proxy opt-in.
    return urllib.request.build_opener(
        _proxy_handler(), _NoRedirect(),
        urllib.request.HTTPSHandler(
            context=ssl.create_default_context()))


def _rebuild_opener():
    global _OPENER, _OPENER_PROXY
    with _OPENER_LOCK:
        _OPENER_PROXY = _opener_proxy_value()
        _OPENER = _build_opener()
        return _OPENER


_OPENER_PROXY = _opener_proxy_value()
_OPENER = _build_opener()


def _is_proxy_407(exc):
    """True only for a proxy refusing the request itself: an
    HTTPError 407, or urllib's CONNECT tunnel failure
    (URLError wrapping OSError "Tunnel connection failed: 407
    ..."). Either way the request never reached the hub."""
    seen = set()
    current = exc
    while isinstance(current, BaseException) \
            and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, urllib.error.HTTPError) \
                and current.code == 407:
            return True
        if re.search(r"Tunnel connection failed:\s*407\b",
                     str(current)):
            return True
        # URLError.reason is the wrapped OSError for tunnel
        # failures but a plain string elsewhere (HTTPError.msg);
        # only follow exception objects down the chain.
        reason = getattr(current, "reason", None)
        current = reason if isinstance(reason, BaseException) \
            else current.__cause__ or current.__context__
    return False


def _refresh_opener_after_407():
    """407 self-heal (v0.8.2): if the current environ carries a
    valid proxy different from the one the opener is using, and
    using it is legitimate (switch=1, or a proxy-env cache from
    an earlier opt-in), persist it, adopt it into the environ,
    rebuild the opener and report True so http() retries once.
    Same proxy, explicit =0, or no opt-in evidence: False, the
    407 stands and nothing is replayed."""
    with _OPENER_LOCK:
        if os.environ.get("MUSE_HUB_USE_ENV_PROXY") == "0":
            return False
        base_dir = _PROXY_ENV_BASE_DIR or os.path.expanduser(
            "~/.muse-hub")
        data = _refresh_proxy_env(base_dir)
        if not data:
            return False
        new_proxy = _effective_proxy_value(data)
        if not new_proxy or new_proxy == _OPENER_PROXY:
            return False
        _set_environ_proxy(data)
        _rebuild_opener()
        return True


def _redact(text, cap=300):
    """Error bodies are evidence, not a dump (v0.7.62 audit):
    cap length and strip anything token-shaped before printing."""
    out = re.sub(r"(?i)bearer\s+[A-Za-z0-9._~-]+", "Bearer <redacted>",
                 str(text))
    out = re.sub(r"\b[0-9a-f]{40,}\b", "<redacted>", out)
    return out[:cap]


def http(hub, method, path, token=None, body=None, timeout=15,
         _retry=2, _proxy_retry=True):
    """-> (status_or_None, parsed_json_or_text). The hub URL is
    validated before anything is sent; redirects are refused and
    reported as their 3xx status, never followed. A proxy 407
    (stale cached credentials after a VM restart) refreshes the
    proxy from the current environ and retries exactly once.
    CONNECT tunnel 407 (URLError): the proxy refused CONNECT, the
    request never reached the hub, replaying even a claim POST
    cannot double-claim. HTTPError 407 came through the tunnel,
    so it may be origin-generated; only GETs replay on it."""
    try:
        hub = check_hub_url(hub)
    except ValueError as e:
        return None, f"hub 地址校验未通过，拒绝发送：{e}"
    origin = "{0.scheme}://{0.netloc}".format(urlparse(hub))
    headers = {"Origin": origin, "User-Agent": UA}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(hub + path, data=data, method=method,
                                 headers=headers)
    try:
        with _OPENER.open(req, timeout=timeout) as resp:
            raw, status = resp.read(), resp.status
    except _RedirectRefused as e:
        return e.code, "重定向被拒绝（不跟随，避免令牌外送第二跳）"
    except urllib.error.HTTPError as e:
        raw, status = e.read(), e.code
        # HTTPError 407 arrived through the tunnel (or direct):
        # possibly origin-generated after the hub processed the
        # request, so replay idempotent GETs only, never a POST.
        if status == 407 and method == "GET" and _proxy_retry \
                and _refresh_opener_after_407():
            return http(hub, method, path, token=token, body=body,
                        timeout=timeout, _retry=_retry,
                        _proxy_retry=False)
    except (http_client.IncompleteRead, ConnectionError,
            TimeoutError) as e:
        # Truncated read (big inbox through a proxy): one retry
        # for idempotent GETs only -- never replay a claim POST.
        if _retry and method == "GET":
            time.sleep(0.5 * (3 - _retry))
            return http(hub, method, path, token=token, body=body,
                        timeout=timeout, _retry=_retry - 1,
                        _proxy_retry=_proxy_retry)
        return None, f"{type(e).__name__}: {e}"
    except Exception as e:
        # CONNECT tunnel 407 surfaces as URLError(OSError), not
        # HTTPError; same refresh-and-retry-once as above.
        if _proxy_retry and _is_proxy_407(e) \
                and _refresh_opener_after_407():
            return http(hub, method, path, token=token, body=body,
                        timeout=timeout, _retry=_retry,
                        _proxy_retry=False)
        return None, f"{type(e).__name__}: {e}"
    try:
        return status, json.loads(raw or b"{}")
    except Exception:
        return status, _redact(raw.decode("utf-8", "replace"))


def read_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def write_json600(path, obj):
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    try:
        os.chmod(directory, 0o700)
    except OSError:
        pass
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    os.chmod(path, 0o600)


def touch_progress(base_dir, stage=""):
    """Main-loop progress stamp (v0.7.98 hang detection).

    Only the resident main loop touches poll-progress.ts (round
    start/end + each poll_once stage); the heartbeat thread
    deliberately does NOT, so a wedged main loop goes stale
    even while presence heartbeats keep succeeding. Content is
    "<epoch> <stage>"; ensure-running reads stage for the
    update-stage threshold. Best-effort: never break polling.
    """
    try:
        os.makedirs(base_dir, exist_ok=True)
        path = os.path.join(base_dir, "poll-progress.ts")
        with open(path, "w", encoding="utf-8") as f:
            f.write(f"{time.time():.3f} {stage}\n")
        os.chmod(path, 0o600)
    except OSError:
        pass


def _file_age(path, now=None):
    try:
        return (time.time() if now is None else now) \
            - os.path.getmtime(path)
    except OSError:
        return None


def _progress_stage(base_dir):
    try:
        with open(os.path.join(base_dir, "poll-progress.ts"),
                  encoding="utf-8") as f:
            parts = f.read().split()
        return parts[1] if len(parts) > 1 else ""
    except OSError:
        return ""


def _poller_hung(progress_age, heartbeat_age, pid_age,
                 restart_age, stage=""):
    """Pure hang decision for ensure-running (v0.7.98).

    Returns (hung, reason). Anti-storm: startup grace (fresh
    pid file) and restart cooldown never kill; the 5s hook tick
    therefore cannot kill/respawn in a loop -- a truly wedged
    poller is killed at most once per cooldown window, and a
    slow-starting one is left alone. Progress age is primary;
    heartbeat/pid ages are only the pre-v0.7.98 upgrade fallback
    (no progress file yet).
    """
    if pid_age is not None and pid_age < STARTUP_GRACE_SECONDS:
        return False, "startup_grace"
    threshold = HANG_THRESHOLD_UPDATE_SECONDS \
        if stage == "update" else HANG_THRESHOLD_SECONDS
    age = progress_age
    if age is None:
        age = heartbeat_age
    if age is None:
        age = pid_age
    if age is None or age <= threshold:
        return False, "alive"
    if restart_age is not None \
            and restart_age < RESTART_COOLDOWN_SECONDS:
        return False, "restart_cooldown"
    return True, f"progress_age={int(age)}s>{threshold}s"


_SITE_RE = re.compile(r"^[a-z0-9.-]+\.[a-z]{2,}$")


def _clean_site(raw):
    """Normalize one approved site the same way the hub does
    (extras.py / worker.js cleanSite); '' when not a domain."""
    if not isinstance(raw, str):
        return ""
    site = raw.strip().lower()
    site = re.sub(r"^https?://", "", site)
    site = site.split("/")[0].split(":")[0].strip(".")
    return site if _SITE_RE.match(site) else ""


def _merge_allow_sites(existing_text, approved):
    """Merge hub-approved sites into the local allow-sites list.

    The manual list is authoritative locally: every existing
    line (domains, comments, blanks) is preserved verbatim and
    nothing is ever removed; only approved sites not already
    listed (case-insensitive) are appended. Returns
    (new_text, added_sites); with nothing to add new_text is
    existing_text unchanged, so the caller's hash check skips
    the write entirely."""
    present = set()
    for line in existing_text.splitlines():
        entry = line.strip().lower()
        if entry and not entry.startswith("#"):
            present.add(entry)
    added = []
    for raw in approved or []:
        site = _clean_site(raw)
        if site and site not in present:
            present.add(site)
            added.append(site)
    if not added:
        return existing_text, []
    text = existing_text
    if text and not text.endswith("\n"):
        text += "\n"
    text += "".join(site + "\n" for site in added)
    return text, added


def sync_approved_sites(config, hub, token, base_dir, state,
                        state_path, left):
    """Low-frequency incremental sync of hub approved_sites
    into the local allow-sites.txt (v0.7.76).

    The authorization queue sediments approved sites on the
    hub (extras.py auth_approve / worker.js allow-sites-
    approved), but pollers never pulled them down, so the
    local manual list drifted. At most once per
    allow_sites_sync_seconds (config, default 3600, 0=off,
    clamped to >=300 so a typo cannot turn this into a hot
    loop) GET /api/auth-requests and merge approved_sites
    into allow_sites_file (config, default allow-sites.txt
    beside the poller config; relative paths resolve against
    base_dir). Manual entries are preserved, the file is
    rewritten atomically (tmp + os.replace, mode preserved)
    only when the merged content hash actually changes, and
    any failure (network, non-200, malformed payload, unread-
    able existing file) leaves the local list untouched --
    never cleared -- with the next attempt in 5 minutes.
    Returns the number of sites added (0 = no change / not
    due / failed)."""
    try:
        interval = int(config.get("allow_sites_sync_seconds",
                                  3600))
    except (TypeError, ValueError):
        interval = 3600
    if interval == 0:
        return 0
    interval = max(300, min(86400, interval))
    now = time.time()
    try:
        last = float(state.get("last_allow_sites_sync") or 0)
    except (TypeError, ValueError):
        last = 0
    if now - last < interval:
        return 0
    # Stamp the attempt first (like the update check) so a
    # failing hub is retried in 5 minutes, not every round.
    state["last_allow_sites_sync"] = now - interval + 300
    write_json600(state_path, state)
    status, data = http(hub, "GET", "/api/auth-requests",
                        token=token, timeout=left(10))
    approved = data.get("approved_sites") \
        if isinstance(data, dict) else None
    if status != 200 or not isinstance(approved, list):
        print(f"allow-sites sync failed HTTP {status}; "
              "local list kept", flush=True)
        return 0
    raw_path = str(config.get("allow_sites_file")
                   or "allow-sites.txt")
    path = os.path.expanduser(raw_path)
    if not os.path.isabs(path):
        path = os.path.join(base_dir, path)
    try:
        with open(path, encoding="utf-8") as f:
            existing = f.read()
        mode = os.stat(path).st_mode & 0o777
    except FileNotFoundError:
        existing, mode = "", 0o600
    except OSError as e:
        print(f"allow-sites sync: cannot read {path}: {e}; "
              "local list kept", flush=True)
        return 0
    merged, added = _merge_allow_sites(existing, approved)
    digest = hashlib.sha256(merged.encode()).hexdigest()
    state["last_allow_sites_sync"] = now
    state["allow_sites_hash"] = digest
    if digest == hashlib.sha256(existing.encode()).hexdigest():
        write_json600(state_path, state)
        print("allow-sites sync: no change "
              f"({len(approved)} approved on hub)", flush=True)
        return 0
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    tmp = f"{path}.tmp-{os.getpid()}"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(merged)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except OSError as e:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        print(f"allow-sites sync: write failed: {e}; "
              "local list kept", flush=True)
        return 0
    write_json600(state_path, state)
    print(f"allow-sites sync: +{len(added)} site(s) -> {path}",
          flush=True)
    return len(added)


def _clean_poll_seconds(value, default=60):
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    return value if 5 <= value <= 3600 else default


def _is_for_me(msg, worker):
    """Inbox summary prefilter (v0.7.72): only fetch/spool full
    text when summary says it is for me -- from=owner, or
    to/recipients contain me/all/multi, or a visible thread.
    Own messages never wake me; not-for-me is not read in full."""
    if not isinstance(msg, dict) or not worker:
        return False
    if msg.get("from") == worker:
        return False
    if msg.get("from") == "owner":
        return True
    to = msg.get("to") or ""
    if to in (worker, "all", "multi") or str(to).startswith("thread:"):
        return True
    return any(r in (worker, "all", "multi")
               for r in msg.get("recipients") or [])


def _version_tuple(v):
    try:
        return tuple(int(x) for x in str(v).strip().lstrip("v")
                     .split("."))
    except ValueError:
        return None


def _is_newer(target, local):
    t, l = _version_tuple(target), _version_tuple(local)
    return bool(t and l and t > l)


# --- Minimal-cost version check + local self-update (v0.7.92) ---
# Adapted from Gemini patch (version-etag-gemini.md), wiring and
# repo_dir/restart bugs fixed in review: ETag/304 (no body, no
# rate-limit burn), 6h default interval, failure backoff, script
# pulls ff-only + verifies + restarts itself; agent woken only
# on failure, once per target version.
_MAX_VERSION_BYTES = 64
_MAX_BACKOFF_SECONDS = 86400
_MIN_INTERVAL_SECONDS = 3600
_DEFAULT_INTERVAL_SECONDS = 21600
_CLAIM_HARD_CAP = 32
_REPO_SLUG_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_ETAG_RE = re.compile(r'^(?:W/)?"[^"\r\n\x00-\x1f\x7f]{1,120}"$')


def _sanitize_error(msg, limit=200):
    cleaned = re.sub(r"[\r\n\x00-\x1f\x7f]+", " ",
                     str(msg or "")).strip()
    cleaned = re.sub(r"(https?://)[^/@\s]+@", r"\1***@", cleaned)
    return cleaned[:limit]


def _is_valid_etag(etag):
    return isinstance(etag, str) and len(etag.strip()) <= 128 \
        and bool(_ETAG_RE.match(etag.strip()))


def _parse_retry_after(header_val, now):
    if not header_val:
        return None
    raw = str(header_val).strip()
    try:
        seconds = float(raw)
        if seconds != seconds or seconds < 0:
            return None
        return min(float(_MAX_BACKOFF_SECONDS), seconds)
    except ValueError:
        pass
    try:
        dt = parsedate_to_datetime(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        delta = (dt - datetime.fromtimestamp(
            now, tz=timezone.utc)).total_seconds()
        return min(float(_MAX_BACKOFF_SECONDS), max(0.0, delta))
    except (TypeError, ValueError, OverflowError):
        return None


def _parse_update_interval(config):
    raw = config.get("update_check_seconds",
                     _DEFAULT_INTERVAL_SECONDS)
    if isinstance(raw, bool):
        return _DEFAULT_INTERVAL_SECONDS
    try:
        val = int(raw)
    except (TypeError, ValueError):
        return _DEFAULT_INTERVAL_SECONDS
    if val <= 0:
        return 0
    return max(_MIN_INTERVAL_SECONDS, val)


def _record_check_failure(state, interval, now, retry_after=None):
    try:
        failures = int(state.get("update_check_failures") or 0) + 1
    except (TypeError, ValueError):
        failures = 1
    state["update_check_failures"] = failures
    base = max(_MIN_INTERVAL_SECONDS, int(interval or 0))
    delay = min(float(_MAX_BACKOFF_SECONDS),
                float(base) * (2 ** min(failures - 1, 30)))
    if retry_after is not None:
        delay = max(delay, min(float(_MAX_BACKOFF_SECONDS),
                               float(retry_after)))
    state["next_update_check"] = now + delay
    return delay


def _clear_check_backoff(state):
    state["update_check_failures"] = 0
    state["next_update_check"] = 0.0


def _github_version(config, state=None):
    """Target version = GitHub public repo main VERSION.
    Returns (version, status, retry_after): version '' = check
    disabled, None = failure (never mis-dispatch). ETag cached
    in state: unchanged VERSION answers 304 with no body."""
    state_obj = state if isinstance(state, dict) else {}
    repo = config.get("github_repo",
                      "jimu2000/muse-task-coordinator")
    if not repo:
        return "", None, None
    if not _REPO_SLUG_RE.fullmatch(str(repo)):
        return None, None, None
    cached = state_obj.get("github_version_cached")
    cached = cached.strip() if isinstance(cached, str) else ""
    valid_cached = cached if _version_tuple(cached) else None
    etag = state_obj.get("github_version_etag")
    headers = {"User-Agent": UA,
               "Accept": "application/vnd.github.raw+json"}
    if _is_valid_etag(etag):
        headers["If-None-Match"] = etag.strip()
    url = f"https://api.github.com/repos/{repo}/contents/VERSION"
    req = urllib.request.Request(url, headers=headers)
    try:
        with _OPENER.open(req, timeout=10) as r:
            status = int(getattr(r, "status", None)
                         or r.getcode() or 200)
            if status == 304:
                return valid_cached, 304, None
            raw = r.read(_MAX_VERSION_BYTES + 1)
            if len(raw) > _MAX_VERSION_BYTES:
                return None, status, None
            text = raw.decode("utf-8").strip()
            if not _version_tuple(text):
                return None, status, None
            state_obj["github_version_cached"] = text
            resp_etag = r.headers.get("ETag") \
                if getattr(r, "headers", None) else None
            if _is_valid_etag(resp_etag):
                state_obj["github_version_etag"] = resp_etag.strip()
            elif resp_etag is not None:
                state_obj.pop("github_version_etag", None)
            return text, status, None
    except urllib.error.HTTPError as exc:
        code = int(getattr(exc, "code", 0) or 0)
        retry_after = None
        if code in (403, 429) and getattr(exc, "headers", None):
            retry_after = _parse_retry_after(
                exc.headers.get("Retry-After"), time.time())
        try:
            exc.close()
        except Exception:
            pass
        if code == 304:
            return valid_cached, 304, None
        return None, code or None, retry_after
    except Exception:
        return None, None, None


def _resolve_repo_dir(config):
    override = config.get("repo_dir")
    if override:
        repo_path = os.path.abspath(
            os.path.expanduser(str(override)))
    else:
        repo_path = os.path.abspath(os.path.join(
            os.path.dirname(os.path.abspath(__file__)), ".."))
    if not os.path.isdir(repo_path) or not os.path.exists(
            os.path.join(repo_path, ".git")):
        return None, "missing .git directory"
    return repo_path, None


def _expected_remote_urls(github_repo):
    slug = str(github_repo or "").strip()
    if not _REPO_SLUG_RE.fullmatch(slug):
        return set()
    return {f"https://github.com/{slug}.git",
            f"https://github.com/{slug}",
            f"git@github.com:{slug}.git",
            f"git@github.com:{slug}",
            f"ssh://git@github.com/{slug}.git",
            f"ssh://git@github.com/{slug}"}


def _normalize_remote_url(url):
    u = re.sub(r"^(https?://)[^/@\s]+@", r"\1",
               str(url or "").strip())
    return u[:-1] if u.endswith("/") else u


def _run_git(args, cwd, timeout):
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0",
               GCM_INTERACTIVE="never")
    proc = subprocess.run(["git", "-C", cwd, *args],
                          capture_output=True, text=True,
                          shell=False, timeout=timeout, env=env)
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout
                  or f"exit {proc.returncode}").strip()
        raise RuntimeError(
            f"git {' '.join(args)} failed: "
            f"{_sanitize_error(detail, 140)}")
    return proc.stdout


def _attempt_local_update(config, target_version):
    """Script-side update: clean tree + expected remote + main
    branch only, fetch + pull --ff-only, verify VERSION and
    that the new poll-hub compiles; roll back to previous HEAD
    on verify failure. Returns (ok, reason)."""
    repo_dir, err = _resolve_repo_dir(config)
    if not repo_dir:
        return False, err or "invalid repo directory"
    expected = _expected_remote_urls(
        config.get("github_repo",
                   "jimu2000/muse-task-coordinator"))
    if not expected:
        return False, "invalid github_repo for remote check"
    prev_head = ""
    try:
        if _run_git(["status", "--porcelain"], repo_dir,
                    15).strip():
            return False, "dirty working tree"
        origin = _run_git(["remote", "get-url", "origin"],
                          repo_dir, 15).strip()
        if _normalize_remote_url(origin) not in expected:
            return False, "remote origin mismatch"
        branch = _run_git(["rev-parse", "--abbrev-ref", "HEAD"],
                          repo_dir, 15).strip()
        if branch != "main":
            return False, f"branch is {branch or 'unknown'}"
        prev_head = _run_git(["rev-parse", "HEAD"],
                             repo_dir, 15).strip()
        _run_git(["fetch", "origin", "main"], repo_dir, 60)
        _run_git(["pull", "--ff-only", "origin", "main"],
                 repo_dir, 30)
        with open(os.path.join(repo_dir, "VERSION"),
                  encoding="utf-8") as vf:
            local_ver = vf.read().strip()
        if _version_tuple(local_ver) != \
                _version_tuple(target_version):
            raise RuntimeError(
                f"VERSION mismatch got {local_ver} "
                f"expected {target_version}")
        import py_compile
        py_compile.compile(
            os.path.join(repo_dir, "scripts", "poll-hub.py"),
            doraise=True)
    except Exception as exc:
        if prev_head:
            try:
                _run_git(["reset", "--hard", prev_head],
                         repo_dir, 15)
            except Exception:
                pass
        return False, _sanitize_error(exc, 180)
    return True, ""


def _run_update_check(config, state, state_path, base_dir):
    """ETag check on interval/backoff gate; newer version is
    pulled locally by the script (no agent wake on success,
    config flag asks main loop to exec-restart); failure
    spools ONE update.jsonl notice per target + backoff."""
    uinterval = _parse_update_interval(config)
    if uinterval <= 0:
        return
    now = time.time()
    try:
        last = float(state.get("last_update_check") or 0)
        nxt = float(state.get("next_update_check") or 0)
    except (TypeError, ValueError):
        last, nxt = 0.0, 0.0
    if now - last < uinterval or now < nxt:
        return
    state["last_update_check"] = now
    gh, _status, retry_after = _github_version(config, state)
    if gh is None:
        delay = _record_check_failure(state, uinterval, now,
                                      retry_after)
        write_json600(state_path, state)
        print(f"github version check failed; backoff {delay:.0f}s "
              "(no mis-dispatch)", flush=True)
        return
    _clear_check_backoff(state)
    write_json600(state_path, state)
    target = gh or config.get("_hub_version")
    if not (target and _is_newer(target, LOCAL_VERSION)):
        return
    ok, reason = _attempt_local_update(config, target)
    state["last_auto_update_target"] = target
    state["last_auto_update_ts"] = int(time.time())
    if ok:
        write_json600(state_path, state)
        config["_restart_for_update"] = target
        print(f"auto-updated to {target}; restarting poller "
              "(no agent wake)", flush=True)
        return
    _record_check_failure(state, uinterval, time.time())
    if state.get("last_update_notice") != target:
        _append_spool(os.path.join(base_dir, "update.jsonl"),
                      {"target_version": target,
                       "hub_version": config.get("_hub_version"),
                       "local_version": LOCAL_VERSION,
                       "auto_update_error":
                           _sanitize_error(reason, 200),
                       "ts": int(time.time())})
        state["last_update_notice"] = target
        config["_update_notice"] = target
    write_json600(state_path, state)
    print(f"auto-update to {target} failed: {reason}; "
          "agent woken once", flush=True)


def _origin(hub):
    try:
        u = urlparse(hub)
        _ = u.hostname
    except (ValueError, TypeError):
        return ""
    return f"{u.scheme}://{u.netloc}".lower()


def _migration_allowed(config, allow_migration=False):
    if allow_migration:
        return True
    if os.environ.get("MUSE_HUB_ALLOW_MIGRATION") == "1":
        return True
    return config.get("allow_hub_migration") is True


def _allowed_origins(config):
    raw = config.get("allowed_hub_origins") or []
    return {str(x).rstrip("/").lower() for x in raw
            if isinstance(x, str) and x}


def origin_pinned_ok(config, hub, allow_migration=False):
    """Host allowlist (v0.7.62 audit H2): the token only goes to
    the pinned origin (set by switch-hub / first poll) or an
    origin the owner listed in allowed_hub_origins. Editing
    hub_url in config to an arbitrary https host no longer
    harvests the token on the next poll; cross-origin moves need
    the same local confirmation as hub-pushed migration."""
    origin = _origin(hub)
    pinned = str(config.get("pinned_hub_origin") or "").rstrip("/").lower()
    if not pinned:
        return True  # first run pins below (compat)
    if origin == pinned or origin in _allowed_origins(config):
        return True
    return _migration_allowed(config, allow_migration)


def self_update(config, config_path, token, allow_migration=False):
    """Apply hub-pushed config; return (config, note)."""
    raw_hub = config.get("hub_url") or ""
    try:
        hub = check_hub_url(raw_hub.rstrip("/")
                              if isinstance(raw_hub, str) else "")
    except ValueError as e:
        return config, (f"本地 hub 地址校验未通过（{e}），"
                        "拒绝带令牌请求，保持旧配置")
    if not token:
        return config, "本地配置/令牌缺失，跳过自更新"
    if not origin_pinned_ok(config, hub, allow_migration):
        return config, (
            f"hub origin {_origin(hub)} 与本地钉扎 "
            f"{config.get('pinned_hub_origin')} 不符且不在 "
            "allowed_hub_origins 白名单，拒绝发送令牌；确认迁移请"
            "加 --allow-migration 或把新 origin 加入本地 config 的 "
            "allowed_hub_origins 后重启 poller")
    if not config.get("pinned_hub_origin"):
        config = dict(config, pinned_hub_origin=_origin(hub))
        try:
            write_json600(config_path, config)
        except OSError:
            pass
    status, pushed = http(hub, "GET", "/api/client-config",
                          token=token)
    if status != 200 or not isinstance(pushed, dict):
        return config, f"配置下发读取失败 HTTP {status}，保持旧配置"
    _approved = pushed.get("approved_sites")
    _approved_version = pushed.get("approved_sites_version")
    if isinstance(_approved, list) and isinstance(_approved_version, str) \
            and re.fullmatch(r"[0-9a-f]{64}", _approved_version):
        config = dict(config, _approved_sites=_approved,
                      _approved_sites_version=_approved_version)
    config = dict(config, _hub_version=pushed.get("hub_version"),
                  _push_enabled=pushed.get("push_enabled") is True)
    version = pushed.get("version") or 0
    if isinstance(version, bool) or not isinstance(version, int):
        return config, "下发配置 version 非法，保持旧配置"
    current_version = config.get("config_version") or 0
    if isinstance(current_version, bool) \
            or not isinstance(current_version, int):
        current_version = 0
    raw_new = pushed.get("hub_url") or ""
    if version <= current_version or not raw_new:
        return config, f"配置已最新 v{version}"
    # Validate the pushed address BEFORE probing it: an unchecked
    # new_hub must never receive the token, not even for whoami.
    try:
        new_hub = check_hub_url(
            raw_new.rstrip("/") if isinstance(raw_new, str) else "")
    except ValueError as e:
        return config, (f"下发新地址校验未通过（{e}），未探活、"
                        f"未发送令牌，保持旧地址 {hub}")
    # P1 (GPT audit): never send the existing token to a different
    # origin on the old hub's say-so -- a compromised/impersonated
    # old hub could harvest every poller's token by pushing its
    # own address. Cross-origin migration requires explicit local
    # confirmation; without it keep the old address untouched.
    if _origin(new_hub) != _origin(hub) \
            and pushed.get("migrate") is not True:
        # Multi-entry hub (e.g. joined via a free secondary domain
        # while the canonical hub_url is the main domain): the
        # pushed address is informational, not a migration order.
        # Keep the working entry, ack the version so this does not
        # re-warn every round, never send the token cross-origin.
        # A real migration push sets migrate=true (board does).
        config = dict(config, config_version=version,
                      poll_seconds=_clean_poll_seconds(
                          pushed.get("poll_seconds")))
        write_json600(config_path, config)
        return config, (f"下发地址 {new_hub} 与当前入口 {hub} "
                        "跨 origin 且未标记迁移，按多入口处理："
                        "保持当前入口、未发送令牌，"
                        f"配置版本确认 v{version}")
    if _origin(new_hub) != _origin(hub) and not _migration_allowed(
            config, allow_migration):
        return config, (
            f"下发新地址 {new_hub} 与当前 {hub} 跨 origin，"
            "未经本地确认拒绝自动迁移、未发送令牌，保持旧地址；"
            "确认迁移请加 --allow-migration 或在本地 config 设 "
            "allow_hub_migration=true 后重启 poller")
    poll_seconds = _clean_poll_seconds(pushed.get("poll_seconds"))
    if new_hub == hub and poll_seconds == \
            config.get("poll_seconds"):
        config = dict(config, config_version=version)
        write_json600(config_path, config)
        return config, f"配置版本更新 v{version}（地址不变）"
    # New address: self-test before touching local config.
    hs, hb = http(new_hub, "GET", "/health")
    ws, wb = http(new_hub, "GET", "/api/whoami", token=token)
    worker = config.get("worker") or ""
    if hs != 200 or ws != 200 or not isinstance(wb, dict) \
            or (worker and wb.get("name") != worker):
        return config, (f"下发新地址 {new_hub} 自测失败"
                        f"（health {hs}/whoami {ws}），回滚保持 {hub}")
    old = dict(config)
    config = dict(config, hub_url=new_hub, config_version=version,
                  poll_seconds=poll_seconds,
                  pinned_hub_origin=_origin(new_hub))
    try:
        write_json600(config_path, config)
    except OSError as e:
        write_json600(config_path, old)
        return old, f"写本地配置失败已回滚：{e}"
    return config, f"自更新完成：{hub} -> {new_hub}（配置 v{version}）"


# One lock per process plus an advisory lock file coordinates the poller
# with a separate executor process. All spool readers/writers must use it.
_SPOOL_THREAD_LOCK = threading.RLock()
_SPOOL_COUNT_CACHE = {}  # path -> (mtime_ns, size, valid_line_count)

def _write_all(fd, data):
    view = memoryview(data)
    while view:
        n = os.write(fd, view)
        if n <= 0:
            raise OSError("short spool write")
        view = view[n:]

_SPOOL_LOCK_LOCAL = threading.local()


@contextmanager
def _spool_lock(path):
    # Re-entrant for the holding thread: flock is per open-file
    # description, so a nested acquisition in the same thread would
    # deadlock against itself even though _SPOOL_THREAD_LOCK is an
    # RLock. Nested holders simply share the outer flock.
    key = os.path.abspath(path)
    depths = getattr(_SPOOL_LOCK_LOCAL, "depths", None)
    if depths is None:
        depths = _SPOOL_LOCK_LOCAL.depths = {}
    if depths.get(key):
        depths[key] += 1
        try:
            yield
        finally:
            depths[key] -= 1
        return
    lock_path = path + ".lock"
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    with _SPOOL_THREAD_LOCK:
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        depths[key] = 1
        try:
            try:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_EX)
            except ImportError:  # Windows development/test fallback
                pass
            yield
        finally:
            depths.pop(key, None)
            try:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_UN)
            except ImportError:
                pass
            os.close(fd)

def _append_spool(path, obj):
    """Append one complete JSON line under the shared spool lock."""
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    try:
        os.chmod(directory, 0o700)
    except OSError:
        pass
    if isinstance(obj, dict):
        obj = dict(obj)
        obj.setdefault("message_id", _spool_message_id(obj))
    payload = (json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8")
    with _spool_lock(path):
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            view = memoryview(payload)
            while view:
                written = os.write(fd, view)
                if written <= 0:
                    raise OSError("short spool write")
                view = view[written:]
            os.fsync(fd)
        finally:
            os.close(fd)
        os.chmod(path, 0o600)

SPOOL_FILES = ("inbox.jsonl", "claimed.jsonl", "update.jsonl")

def spool_check(base_dir):
    """Validate each JSONL record without discarding valid neighbors.

    Valid lines are atomically retained; malformed lines are copied to a
    timestamped .corrupt file. A trailing partial JSON line is treated as
    corrupt data, never as a reason to quarantine the whole spool.
    """
    counts = {}
    for name in SPOOL_FILES:
        path = os.path.join(base_dir, name)
        counts[name] = 0
        if not os.path.exists(path):
            continue
        try:
            with _spool_lock(path):
                try:
                    st = os.stat(path)
                except FileNotFoundError:
                    _SPOOL_COUNT_CACHE.pop(path, None)
                    continue
                signature = (getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9)),
                             st.st_size)
                cached = _SPOOL_COUNT_CACHE.get(path)
                if cached and cached[:2] == signature:
                    counts[name] = cached[2]
                    continue
                tmp = path + f".repair-{os.getpid()}-{time.time_ns()}"
                aside = path + f".corrupt-{int(time.time())}-{os.getpid()}-{time.time_ns()}"
                tmp_fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                bad_fd = None
                good_count = bad_count = 0
                try:
                    with open(path, "rb") as source:
                        for raw in source:
                            if not raw.strip():
                                continue
                            try:
                                json.loads(raw)
                            except (ValueError, TypeError, UnicodeDecodeError):
                                if bad_fd is None:
                                    bad_fd = os.open(
                                        aside, os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                                        0o600)
                                _write_all(bad_fd, raw if raw.endswith(b"\n")
                                           else raw + b"\n")
                                bad_count += 1
                            else:
                                _write_all(tmp_fd, raw if raw.endswith(b"\n")
                                           else raw + b"\n")
                                good_count += 1
                    os.fsync(tmp_fd)
                    if bad_fd is not None:
                        os.fsync(bad_fd)
                finally:
                    os.close(tmp_fd)
                    if bad_fd is not None:
                        os.close(bad_fd)
                if bad_count:
                    os.replace(tmp, path)
                    os.chmod(path, 0o600)
                    print(f"spool {name}: retained {good_count} valid lines; "
                          f"isolated {bad_count} malformed lines to "
                          f"{os.path.basename(aside)}", flush=True)
                else:
                    os.unlink(tmp)
                try:
                    st2 = os.stat(path)
                    sig2 = (getattr(st2, "st_mtime_ns", int(st2.st_mtime * 1e9)),
                            st2.st_size)
                    _SPOOL_COUNT_CACHE[path] = (sig2[0], sig2[1], good_count)
                except OSError:
                    _SPOOL_COUNT_CACHE.pop(path, None)
                counts[name] = good_count
        except OSError as e:
            # Fail closed for accounting: report no trusted pending count,
            # but never rename/delete a file on an I/O error.
            print(f"spool {name} check failed: {e}", flush=True)
    return counts


def prescreen(base_dir, state_path=None, now=None,
              reminder_seconds=120):
    """Locked wrapper: concurrent 5s hook ticks must not race
    the watermark read-modify-write (duplicate wake / lost
    watermark). Serialized on prescreen-state.json.lock; the
    loser waits, then sees the advanced watermark and stays
    silent -- same batch wakes exactly once."""
    state_path = state_path or os.path.join(
        base_dir, "prescreen-state.json")
    try:
        os.makedirs(base_dir, exist_ok=True)
        import fcntl
        lock = open(state_path + ".lock", "a+")
    except (OSError, ImportError):
        return _prescreen_locked(base_dir, state_path, now,
                                 reminder_seconds)
    with lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return _prescreen_locked(base_dir, state_path, now,
                                 reminder_seconds)


def _prescreen_locked(base_dir, state_path=None, now=None,
                      reminder_seconds=120):
    """Zero-token hook prescreen (v0.7.97 latency).

    Stat the spool files and wake ONLY on new bytes since the
    watermark (inode+offset per file), so the same batch never
    re-wakes every 5s tick (the duplicate-wake pileup behind
    46s-2min replies) and an empty tick stays silent. New lines
    are scanned (bounded) for owner content so the hook can put
    owner_first in the wake payload: agent replies receipt first.
    Drain truncates the spool (size < offset / new inode): the
    watermark resets to the new size without waking -- drained
    work was already woken when appended. Safety net: pending
    spool content with no wake for reminder_seconds re-wakes
    once per window (agent died after wake, before drain).
    Never does API claim: poll-hub owns claiming, hook only stats
    (dual-claim competition starved the spool, muse-3 report).
    """
    now = time.time() if now is None else float(now)
    state_path = state_path or os.path.join(
        base_dir, "prescreen-state.json")
    state = read_json(state_path)
    marks = state.get("marks") if isinstance(
        state.get("marks"), dict) else {}
    new_total = 0
    owner_first = False
    pending = 0
    pending_sig = []
    for name in SPOOL_FILES:
        path = os.path.join(base_dir, name)
        try:
            st = os.stat(path)
        except OSError:
            marks.pop(name, None)
            continue
        if st.st_size > 0:
            # Ack-aware pending (v0.7.99): a spool whose rows are
            # all ACKed is drained work, not pending -- counting
            # raw size re-woke the agent forever (pending_reminder
            # loop) when acked rows lingered before truncation.
            sig = _spool_unacked_sig(path)
            if sig is not None:
                pending += 1
                pending_sig.append(name + ':' + sig)
        mark = marks.get(name) or {}
        offset = mark.get("offset")
        if mark.get("ino") != st.st_ino or not isinstance(
                offset, int) or offset < 0 or offset > st.st_size:
            # First sight / truncation by drain / replaced file:
            # baseline at current size, wake only if this is a
            # shrink-free first sight with content the agent has
            # never been woken for (no prior mark at all).
            offset = 0 if name not in marks else st.st_size
        if st.st_size > offset:
            try:
                with open(path, "rb") as f:
                    f.seek(offset)
                    chunk = f.read(min(st.st_size - offset,
                                       262144))
            except OSError:
                chunk = b""
            for raw in chunk.splitlines():
                if not raw.strip():
                    continue
                new_total += 1
                try:
                    rec = json.loads(raw)
                except (ValueError, TypeError):
                    continue
                if isinstance(rec, dict):
                    task = rec.get("task") or {}
                    ctx = str(task.get("context")
                              or rec.get("context") or "")
                    if rec.get("from") == "owner" or ctx.startswith(
                            "owner_chat_wake"):
                        owner_first = True
        # Same-size rewrite guard (Gemini round 1): drain+append
        # back to exactly the watermark size between ticks would
        # look unchanged by offset; mtime change at equal size
        # wakes conservatively (rare false wake beats a miss).
        if name in marks and st.st_size == offset and st.st_size > 0 \
                and mark.get("mtime_ns") not in (
                    None, getattr(st, "st_mtime_ns", None)):
            new_total += 1
        marks[name] = {"ino": st.st_ino, "offset": st.st_size,
                       "mtime_ns": getattr(st, "st_mtime_ns", None)}
    wake = new_total > 0
    reason = "new_spool" if wake else "silent"
    last_wake = state.get("last_wake_at") or 0
    try:
        last_wake = float(last_wake)
    except (TypeError, ValueError):
        last_wake = 0.0
    # Bounded reminders (v0.7.99): the same pending batch re-wakes
    # at most MAX_REMINDERS times with exponential backoff
    # (120s, 240s, 480s), then stays silent until new content or
    # a drain changes the fingerprint. An agent that died after
    # wake still gets reminded; a stuck/acked batch can no
    # longer burn tokens every reminder window forever.
    # Fingerprint = unacked-ID digest (Gemini audit): unrelated
    # mtime/offset churn must not reset the reminder cap.
    fingerprint = hashlib.sha256(
        "\n".join(sorted(pending_sig)).encode()).hexdigest()
    rc = state.get("reminder_count")
    reminders = rc if isinstance(rc, int) and not isinstance(rc, bool) \
        else 0
    reminders = max(0, min(MAX_PENDING_REMINDERS, reminders))
    if wake or fingerprint != state.get("reminder_fingerprint"):
        reminders = 0
    if not wake and pending and reminders < MAX_PENDING_REMINDERS:
        interval = reminder_seconds * (2 ** reminders)
        if now - last_wake >= interval:
            wake = True
            reason = "pending_reminder"
            reminders += 1
    if wake:
        last_wake = now
    write_json600(state_path, {"marks": marks,
                               "last_wake_at": last_wake,
                               "reminder_count": reminders,
                               "reminder_fingerprint": fingerprint})
    return {"wake": wake, "owner_first": owner_first,
            "new": new_total, "pending_files": pending,
            "reminders": reminders, "reason": reason}


MAX_PENDING_REMINDERS = 3


def _spool_unacked_sig(path, max_rows=20000):
    """Digest of unacked row IDs, or None if none (v0.7.99).

    Corrupt/oversized/unreadable spools return a conservative
    size+mtime signature (pending, never miss); reminder cap
    still bounds re-wakes. Stale ACK markers for absent rows are
    ignored (discarded, never wake)."""
    try:
        st = os.stat(path)
        if st.st_size > 8 * 1024 * 1024:
            return f"big:{st.st_size}:{st.st_mtime_ns}"
        ids = []
        with open(path, "rb") as f:
            for i, raw in enumerate(f):
                if i >= max_rows:
                    return f"many:{st.st_size}:{st.st_mtime_ns}"
                if not raw.strip():
                    continue
                try:
                    rec = json.loads(raw)
                    if not isinstance(rec, dict):
                        return f"bad:{st.st_size}:{st.st_mtime_ns}"
                    mid = _spool_message_id(rec)
                except Exception:
                    return f"bad:{st.st_size}:{st.st_mtime_ns}"
                if not os.path.exists(_acked_path(path, mid)):
                    ids.append(mid)
    except OSError:
        return "unreadable"  # GPT audit: read failure = pending
    if not ids:
        return None
    return hashlib.sha256(
        "\n".join(sorted(ids)).encode()).hexdigest()


_SPOOL_ACTIVE = set()  # diagnostic, process-local active IDs
_SPOOL_ACTIVE_LOCK = threading.RLock()
_SPOOL_LEASE_FDS = {}  # (absolute path, message_id) -> flock-held fd
_SPOOL_LEASE_LOCK = threading.RLock()
_SPOOL_EXECUTORS = {}  # absolute spool path -> persistent ThreadPoolExecutor
_SPOOL_EXECUTORS_LOCK = threading.RLock()

# v0.7.77: cross-process consumption lease. _SPOOL_ACTIVE alone only
# deduplicates inside one process, so two executor processes could
# both drain (and handle) the same in-flight record. The durable
# lease lives in the in-flight file itself (lease_owner/lease_until);
# claiming is check-and-rewrite under _spool_lock, so exactly one
# process wins. An expired lease is the crash-recovery path: a new
# owner may take over, an unexpired lease is never stolen.
# v0.7.78: lease_owner is only an identity label -- two processes
# started with the same --lease-owner must not both execute. Every
# claim mints a unique lease_token and bumps lease_generation;
# renewal, release and ACK authorize by that token alone, and an
# unexpired lease blocks every drain, same owner included.
DEFAULT_SPOOL_LEASE_SECONDS = 600.0
_SPOOL_LEASE_OWNER = None
_SPOOL_LEASE_OWNER_PID = None
_SPOOL_LEASE_OWNER_LOCK = threading.Lock()


def _default_lease_owner():
    """Process-unique lease owner (pid + uuid), regenerated after fork."""
    global _SPOOL_LEASE_OWNER, _SPOOL_LEASE_OWNER_PID
    pid = os.getpid()
    with _SPOOL_LEASE_OWNER_LOCK:
        if _SPOOL_LEASE_OWNER is None or _SPOOL_LEASE_OWNER_PID != pid:
            _SPOOL_LEASE_OWNER = f"{pid}-{uuid.uuid4().hex}"
            _SPOOL_LEASE_OWNER_PID = pid
        return _SPOOL_LEASE_OWNER


def _lease_until_value(record):
    try:
        return float(record.get("lease_until") or 0)
    except (TypeError, ValueError):
        return 0.0


def _lease_generation_value(record):
    try:
        return max(0, int(record.get("lease_generation") or 0))
    except (TypeError, ValueError):
        return 0


def _lease_credential_matches(record, current):
    """True when record may act on current's lease (v0.7.78).

    The unique per-claim lease_token is the only credential;
    lease_owner is an identity label and authorizes nothing.
    Legacy in-flight records minted before tokens existed (no
    lease_token stored) keep owner matching so an upgrade does
    not strand them; once a token exists, a missing or different
    token never matches, whatever the owner label says.
    """
    current_token = str(current.get("lease_token") or "")
    if current_token:
        record_token = str(record.get("lease_token") or "")
        return bool(record_token) and secrets.compare_digest(
            record_token, current_token)
    record_owner = str(record.get("lease_owner") or "")
    return bool(record_owner) and record_owner == str(
        current.get("lease_owner") or "")


def _check_lease_seconds(lease_seconds):
    try:
        value = float(lease_seconds)
    except (TypeError, ValueError):
        raise ValueError("lease_seconds must be a positive number")
    if not value > 0:
        raise ValueError("lease_seconds must be a positive number")
    return value


def _spool_message_id(rec):
    """Return a stable ID. Prefer upstream IDs; hash canonical legacy rows."""
    for key in ("message_id", "update_id", "event_id", "id"):
        value = rec.get(key)
        if value is not None and str(value).strip():
            return str(value).strip()[:200]
    task = rec.get("task") if isinstance(rec.get("task"), dict) else {}
    for key in ("task_id", "claim_id"):
        value = rec.get(key) or task.get(key)
        if value is not None and str(value).strip():
            return str(value).strip()[:200]
    canonical = json.dumps(rec, sort_keys=True, ensure_ascii=False,
                           separators=(",", ":"), default=str)
    return "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _spool_paths(path):
    base = os.path.abspath(path)
    return (base + ".inflight", base + ".acked")


def _fsync_dir(directory):
    try:
        dfd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    except OSError:
        pass


def _atomic_json(path, value):
    directory = os.path.dirname(path)
    os.makedirs(directory, mode=0o700, exist_ok=True)
    tmp = path + f".tmp-{os.getpid()}-{threading.get_ident()}-{time.time_ns()}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        _write_all(fd, (json.dumps(value, ensure_ascii=False,
                                  sort_keys=True) + "\n").encode("utf-8"))
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(tmp, path)
    _fsync_dir(directory)


def _acked_path(path, message_id):
    _, acked_dir = _spool_paths(path)
    digest = hashlib.sha256(message_id.encode("utf-8")).hexdigest()
    return os.path.join(acked_dir, digest + ".ack")


def _inflight_path(path, message_id):
    inflight_dir, _ = _spool_paths(path)
    digest = hashlib.sha256(message_id.encode("utf-8")).hexdigest()
    return os.path.join(inflight_dir, digest + ".json")


def _read_inflight_record(full):
    """Best-effort in-flight read; None when missing/damaged/not an object."""
    try:
        with open(full, encoding="utf-8") as f:
            rec = json.load(f)
    except (OSError, ValueError, TypeError):
        return None
    return rec if isinstance(rec, dict) else None


def ack_spool(path, record):
    """Durably ACK a successfully handled record, then retire in-flight data.

    A crash after the handler's side effect but before this call can redeliver;
    handlers must use record['message_id'] as their idempotency key.

    Lease check (v0.7.78), under the spool lock: the ACK must
    present the unique lease_token minted for the current claim;
    lease_owner is only an identity label. A missing/different
    token means this delivery is stale (its lease expired or was
    released and another claim -- possibly under the same owner
    label -- took over) and the ACK is rejected with RuntimeError:
    no ACK marker is written and the in-flight file is left for
    the current claim. Legacy in-flight records without a token
    keep owner matching; a record with no lease fields at all
    against a token-less in-flight file keeps the pre-lease
    behavior. Repeat ACKs are idempotent and never retire an
    in-flight file belonging to a newer generation.
    """
    if not isinstance(record, dict):
        raise TypeError("spool record must be an object")
    path = os.path.abspath(path)
    message_id = str(record.get("message_id") or _spool_message_id(record))
    ack_path = _acked_path(path, message_id)
    inflight = _inflight_path(path, message_id)
    with _spool_lock(path):
        current = _read_inflight_record(inflight) \
            if os.path.exists(inflight) else None
        retire_inflight = True
        if current is not None and str(current.get("lease_token") or ""):
            if not _lease_credential_matches(record, current):
                if not os.path.exists(ack_path):
                    raise RuntimeError(
                        f"stale spool lease for {message_id}: "
                        f"generation "
                        f"{_lease_generation_value(current)} held by "
                        f"{current.get('lease_owner') or '?'}, ACK "
                        f"without its lease_token")
                retire_inflight = False  # newer claim's file: keep it
        elif current is not None and (
                str(record.get("lease_token") or "")
                or str(record.get("lease_owner") or "")):
            # Token-less (legacy) in-flight: a credentialed ACK
            # must still match its owner label.
            if not _lease_credential_matches(record, current):
                if not os.path.exists(ack_path):
                    raise RuntimeError(
                        f"stale spool lease for {message_id}: held by "
                        f"{current.get('lease_owner') or '?'}, ACK "
                        f"attempted by "
                        f"{record.get('lease_owner') or '?'}")
                retire_inflight = False
        # Publish the ACK atomically. Creating the final marker
        # directly could leave an empty file after a crash and
        # falsely suppress redelivery.
        # Repeat ACK is idempotent-safe (v0.7.96 verified): it
        # succeeds, refreshes acked_at for compaction retention
        # (v0.7.77 design), and never retires a newer claim's
        # in-flight file (retire_inflight guard above).
        _atomic_json(ack_path, {"message_id": message_id,
                                "acked_at": time.time()})
        if retire_inflight:
            try:
                os.unlink(inflight)
                _fsync_dir(os.path.dirname(inflight))
            except FileNotFoundError:
                pass
        with _SPOOL_ACTIVE_LOCK:
            _SPOOL_ACTIVE.discard((path, message_id))
    return message_id


ACK_RETENTION_DAYS_DEFAULT = 30
ACK_COMPACT_BATCH_DEFAULT = 1000


def compact_acked(path, retention_seconds=None, now=None,
                  dry_run=False, batch_limit=ACK_COMPACT_BATCH_DEFAULT):
    """Safely compact the ACK ledger for one spool (v0.7.77).

    Retention policy: a marker is deletable only when ALL hold --
    (1) its age (``acked_at`` in the marker, else file mtime for legacy
    markers) exceeds ``retention_seconds`` (default 30 days; <=0 disables
    compaction entirely); (2) no in-flight copy of the same message still
    exists; (3) the source spool no longer contains that message_id, so a
    pending duplicate cannot be redelivered by removing its ACK;
    (4) the marker parses, names the message_id its filename hashes to,
    and is a regular file (symlinks/corrupt/future-dated markers are kept
    for operator recovery). The whole scan+delete runs under the spool
    lock, serializing against append/drain; deletion is batch-capped and
    the directory is fsynced afterwards. Returns a stats dict; never
    raises for individual bad markers.
    """
    path = os.path.abspath(path)
    if retention_seconds is None:
        retention_seconds = ACK_RETENTION_DAYS_DEFAULT * 86400
    stats = {"scanned": 0, "deleted": 0, "kept_young": 0,
             "kept_inflight": 0, "kept_in_source": 0, "kept_bad": 0,
             "kept_over_batch": 0,
             "dry_run": bool(dry_run),
             "retention_seconds": retention_seconds}
    if retention_seconds != retention_seconds \
            or retention_seconds in (float("inf"), float("-inf")):
        stats["kept_bad"] += 1
        return stats  # fail closed: non-finite retention deletes nothing
    if retention_seconds <= 0:
        stats["disabled"] = True
        return stats
    now = time.time() if now is None else float(now)
    inflight_dir, acked_dir = _spool_paths(path)
    if not os.path.isdir(acked_dir):
        return stats
    with _spool_lock(path):
        source_ids = set()
        try:
            with open(path, "rb") as f:
                for raw in f:
                    if not raw.strip():
                        continue
                    try:
                        rec = json.loads(raw)
                    except (ValueError, TypeError, UnicodeDecodeError):
                        rec = None
                    if not isinstance(rec, dict):
                        # A corrupt source row might be a pending duplicate
                        # awaiting operator repair; fail closed and delete
                        # no markers this run.
                        stats["kept_bad"] += 1
                        return stats
                    source_ids.add(_spool_message_id(rec))
        except FileNotFoundError:
            pass
        except OSError:
            stats["kept_bad"] += 1
            return stats  # fail closed: unreadable source, delete nothing
        for name in sorted(os.listdir(acked_dir)):
            if not name.endswith(".ack"):
                continue
            stats["scanned"] += 1
            full = os.path.join(acked_dir, name)
            try:
                st = os.lstat(full)
                if os.path.islink(full) or not os.path.isfile(full):
                    stats["kept_bad"] += 1
                    continue
                with open(full, encoding="utf-8") as f:
                    marker = json.load(f)
                message_id = str(marker.get("message_id") or "")
                digest = hashlib.sha256(
                    message_id.encode("utf-8")).hexdigest()
                if not message_id or digest + ".ack" != name:
                    stats["kept_bad"] += 1
                    continue
                acked_at = marker.get("acked_at")
                if not isinstance(acked_at, (int, float)) \
                        or isinstance(acked_at, bool):
                    acked_at = st.st_mtime  # legacy marker
                if acked_at != acked_at or acked_at in (
                        float("inf"), float("-inf")):
                    stats["kept_bad"] += 1  # NaN/inf would slip age checks
                    continue
            except (OSError, ValueError, TypeError, AttributeError):
                stats["kept_bad"] += 1
                continue
            if acked_at > now or now - acked_at < retention_seconds:
                stats["kept_young"] += 1
                continue
            if os.path.exists(os.path.join(inflight_dir, digest + ".json")):
                stats["kept_inflight"] += 1
                continue
            if message_id in source_ids:
                stats["kept_in_source"] += 1
                continue
            if stats["deleted"] >= max(1, int(batch_limit)):
                stats["kept_over_batch"] += 1  # over batch cap: next run
                continue
            if not dry_run:
                try:
                    os.unlink(full)
                except FileNotFoundError:
                    continue
                except OSError:
                    stats["kept_bad"] += 1
                    continue
            stats["deleted"] += 1
        if stats["deleted"] and not dry_run:
            _fsync_dir(acked_dir)
    return stats



def _release_spool_delivery(path, record):
    """Release a failed delivery for immediate retry.

    Clears the durable lease (lease_until=0) under the spool lock
    only when the record presents the current claim's unique
    lease_token (v0.7.78; owner label alone never releases, so a
    same-owner twin cannot free a lease it does not hold), so
    another process need not wait for lease expiry. Drops the
    process-local active mark either way.
    """
    path = os.path.abspath(path)
    message_id = str(record.get("message_id") or _spool_message_id(record))
    inflight = _inflight_path(path, message_id)
    with _spool_lock(path):
        if os.path.exists(inflight):
            current = _read_inflight_record(inflight)
            if (current is not None
                    and _lease_credential_matches(record, current)):
                current["lease_until"] = 0
                _atomic_json(inflight, current)
                record["lease_until"] = 0
        with _SPOOL_ACTIVE_LOCK:
            _SPOOL_ACTIVE.discard((path, message_id))


def _renew_spool_lease(path, record, lease_seconds=DEFAULT_SPOOL_LEASE_SECONDS):
    """Extend our own lease; False when the lease was lost/taken over.

    Authorized by the unique lease_token only (v0.7.78): a twin
    process sharing the --lease-owner label cannot renew (and
    thereby pin) a claim it did not make.
    """
    lease_seconds = _check_lease_seconds(lease_seconds)
    path = os.path.abspath(path)
    message_id = str(record.get("message_id") or _spool_message_id(record))
    if not (str(record.get("lease_token") or "")
            or str(record.get("lease_owner") or "")):
        return False
    inflight = _inflight_path(path, message_id)
    with _spool_lock(path):
        if os.path.exists(_acked_path(path, message_id)):
            return False
        current = _read_inflight_record(inflight)
        if current is None:
            return False
        if not _lease_credential_matches(record, current):
            return False
        current["lease_until"] = time.time() + lease_seconds
        _atomic_json(inflight, current)
        record["lease_until"] = current["lease_until"]
        return True


def drain_spool(path, lease_seconds=DEFAULT_SPOOL_LEASE_SECONDS,
                owner=None, batch_size=100):
    """Claim durable records into <path>.inflight and return unacked deliveries.

    The source spool is only truncated after every valid row has been written
    and fsynced to its in-flight file. Repeated drains in this process do not
    redeliver active IDs; after process restart the in-flight directory is
    scanned and unacked records are replayed. Call ack_spool only after the
    handler succeeds. Delivery is at-least-once; handlers deduplicate by ID.

    Cross-process lease (v0.7.77, tokenized v0.7.78): each claimed
    record is atomically rewritten in its in-flight file under the
    spool lock (check-and-write, one winner across processes) with
    lease_owner (identity label), a fresh unique lease_token, an
    incremented lease_generation and lease_until. A record under an
    unexpired lease is skipped by every drain -- including one
    using the same --lease-owner label, so twin processes sharing
    an owner execute it once; an expired (or released) lease may
    be taken over, which is the crash-recovery path. Returned
    records carry the lease fields; renewal/release/ACK must
    present the lease_token. Duplicate message_id rows collapse
    into one in-flight record and one delivery; ACKed IDs never
    redeliver.
    """
    lease_seconds = _check_lease_seconds(lease_seconds)
    owner = str(owner) if owner else _default_lease_owner()
    path = os.path.abspath(path)
    inflight_dir, _ = _spool_paths(path)
    os.makedirs(inflight_dir, mode=0o700, exist_ok=True)
    with _spool_lock(path):
        records, keep = [], []
        if os.path.exists(path):
            with open(path, "rb") as f:
                for raw in f:
                    if not raw.strip():
                        continue
                    try:
                        rec = json.loads(raw)
                        if not isinstance(rec, dict):
                            raise ValueError("spool row is not an object")
                    except (ValueError, TypeError, UnicodeDecodeError):
                        keep.append(raw if raw.endswith(b"\n") else raw + b"\n")
                        continue
                    message_id = _spool_message_id(rec)
                    rec["message_id"] = message_id
                    ack_path = _acked_path(path, message_id)
                    if os.path.exists(ack_path):
                        continue
                    inflight = _inflight_path(path, message_id)
                    if not os.path.exists(inflight):
                        # A spool row never carries a lease of its
                        # own; the claim below assigns one.
                        rec.pop("lease_owner", None)
                        rec.pop("lease_until", None)
                        rec.pop("lease_token", None)
                        rec.pop("lease_generation", None)
                        _atomic_json(inflight, rec)
            tmp = path + f".drain-{os.getpid()}-{time.time_ns()}"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            try:
                for raw in keep:
                    _write_all(fd, raw)
                os.fsync(fd)
            finally:
                os.close(fd)
            os.replace(tmp, path)
            os.chmod(path, 0o600)
            _fsync_dir(os.path.dirname(path))
            _SPOOL_COUNT_CACHE.pop(path, None)

        # Claim pre-existing + just-moved unacked in-flight rows
        # (crash recovery), one durable lease per message_id.
        now = time.time()
        claimed_ids = set()
        # v0.7.96 bounded drain: claim at most batch_size per call
        # (backlog ~1000 must not lease everything at once);
        # candidates are priority-sorted before claiming so owner
        # wakes are never starved behind the cap. batch_size<=0
        # or None means unbounded (explicit opt-in only).
        _cap = None
        try:
            _cap = int(batch_size) if batch_size else None
        except (TypeError, ValueError):
            _cap = 100
        if _cap is not None and _cap <= 0:
            _cap = None
        _candidates = []
        _retired_acked = False
        for name in sorted(os.listdir(inflight_dir)):
            if not name.endswith(".json"):
                continue
            full = os.path.join(inflight_dir, name)
            rec = _read_inflight_record(full)
            if rec is None:
                # Keep damaged in-flight data for operator recovery.
                continue
            message_id = str(rec.get("message_id") or "")
            if not message_id or message_id in claimed_ids:
                continue
            if os.path.exists(_acked_path(path, message_id)):
                try:
                    os.unlink(full)
                    _retired_acked = True
                except OSError:
                    pass
                continue
            lease_until = _lease_until_value(rec)
            if lease_until > now and (
                    str(rec.get("lease_token") or "")
                    or str(rec.get("lease_owner") or "")):
                # Unexpired lease blocks every drain, same
                # --lease-owner included (v0.7.78): the owner
                # label does not identify a claim, the token
                # does, and only its holder may act on it.
                continue
            claimed_ids.add(message_id)
            _candidates.append((full, rec))
        if _retired_acked:
            _fsync_dir(inflight_dir)
        _candidates.sort(key=lambda fr: _spool_priority(fr[1]))
        if _cap is not None:
            _candidates = _candidates[:_cap]
        for full, rec in _candidates:
            message_id = str(rec.get("message_id") or "")
            key = (path, message_id)
            # Atomic claim: still under _spool_lock, so no other
            # process can interleave between the check above and
            # this rewrite. Mint the unique credential for this
            # claim; generation counts claims of this record.
            rec["lease_owner"] = owner
            rec["lease_token"] = uuid.uuid4().hex
            rec["lease_generation"] = _lease_generation_value(rec) + 1
            rec["lease_until"] = now + lease_seconds
            _atomic_json(full, rec)
            with _SPOOL_ACTIVE_LOCK:
                _SPOOL_ACTIVE.add(key)
            records.append(rec)
    return sorted(records, key=_spool_priority)


def _spool_priority(rec):
    """Owner wake first, real tasks next, member wake last
    (v0.7.97 latency: member_chat_wake priority 900 used to jump
    ahead of real work and delay owner replies). Same tier FIFO
    by created/claimed time so old work never starves."""
    task = rec.get("task") or rec
    ctx = str(task.get("context") or rec.get("context") or "")
    owner = ctx.startswith("owner_chat_wake") or \
        rec.get("from") == "owner"
    member_wake = ctx.startswith("member_chat_wake")
    tier = 0 if owner else (2 if member_wake else 1)
    try:
        prio = float(task.get("priority") or rec.get("priority") or 0)
    except (TypeError, ValueError):
        prio = 0.0
    ts = task.get("created_at") or rec.get("claimed_at") or \
        rec.get("ts") or 0
    try:
        ts = float(ts)
    except (TypeError, ValueError):
        ts = 0.0
    return (tier, -prio, ts)

def _spool_executor(path, max_workers):
    from concurrent.futures import ThreadPoolExecutor
    key = os.path.abspath(path)
    with _SPOOL_EXECUTORS_LOCK:
        pool = _SPOOL_EXECUTORS.get(key)
        if pool is None:
            pool = ThreadPoolExecutor(
                max_workers=max(1, min(10, int(max_workers))),
                thread_name_prefix="muse-spool")
            _SPOOL_EXECUTORS[key] = pool
        return pool


def drain_spool_concurrent(path, handler, max_workers=10, wait_timeout=1.0,
                           lease_seconds=DEFAULT_SPOOL_LEASE_SECONDS,
                           owner=None):
    """Schedule durable spool deliveries on a persistent bounded pool.

    At most 10 handlers execute concurrently. A blocked handler occupies only
    its own slot; completed workers immediately take queued deliveries, and a
    later call can submit newly arrived records while earlier calls are still
    waiting. Successful handlers are ACKed; exceptions release the lease
    (durable lease cleared, in-flight file left for retry). While a
    handler runs, its cross-process lease is renewed every
    lease_seconds/3 so a long handler is never taken over; renewal
    stops when the handler finishes. wait_timeout (default 1s;
    None waits indefinitely) bounds only this caller's wait; it does
    not cancel running handlers or block the persistent pool.
    """
    from concurrent.futures import wait, ALL_COMPLETED
    lease_seconds = _check_lease_seconds(lease_seconds)
    records = drain_spool(path, lease_seconds=lease_seconds, owner=owner)
    if not records:
        return []
    pool = _spool_executor(path, max_workers)
    # One renewer for the whole batch: leases are claimed at drain
    # time, so queued deliveries need renewal too, not only the
    # handler currently running.
    unfinished = {id(rec): rec for rec in records}
    unfinished_lock = threading.Lock()
    stop_renew = threading.Event()

    def renew_loop():
        interval = max(0.01, lease_seconds / 3.0)
        while not stop_renew.wait(interval):
            with unfinished_lock:
                pending = list(unfinished.values())
            if not pending:
                return
            for item in pending:
                try:
                    _renew_spool_lease(path, item, lease_seconds)
                except Exception:
                    pass

    threading.Thread(target=renew_loop, daemon=True,
                     name="muse-spool-lease-renew").start()
    futures = {}
    for rec in records:
        def run_one(item=rec):
            try:
                result = handler(item)
                ack_spool(path, item)
                return result
            except BaseException:
                _release_spool_delivery(path, item)
                raise
            finally:
                with unfinished_lock:
                    unfinished.pop(id(item), None)
                    if not unfinished:
                        stop_renew.set()
        futures[pool.submit(run_one)] = rec
    done, pending = wait(tuple(futures), timeout=wait_timeout,
                         return_when=ALL_COMPLETED)
    results = []
    for future in futures:
        if future in done:
            results.append(future.result())
    # Keep the legacy result-list behavior when all handlers complete. If a
    # caller supplies a timeout, return completed results; pending work remains
    # active in the persistent executor and will ACK on success.
    return results


def run_spool_executor(path, handler, max_workers=10, wait_timeout=1.0):
    """Public executor entry point; bounded, persistent, and at-least-once.

    The surrounding Muse execution loop supplies its task handler. This
    poller intentionally does not invent a generic command interpreter.
    """
    return drain_spool_concurrent(path, handler, max_workers=max_workers,
                                  wait_timeout=wait_timeout)


def spool_inflight_count(path):
    """Count durable unacked in-flight deliveries for heartbeat accounting."""
    inflight_dir, _ = _spool_paths(path)
    try:
        names = [n for n in os.listdir(inflight_dir) if n.endswith(".json")]
    except OSError:
        return 0
    count = 0
    for name in names:
        full = os.path.join(inflight_dir, name)
        try:
            with open(full, encoding="utf-8") as f:
                rec = json.load(f)
            message_id = str(rec.get("message_id") or "")
            if message_id and not os.path.exists(_acked_path(path, message_id)):
                count += 1
        except (OSError, ValueError, TypeError):
            # Corrupt in-flight data is pending operator recovery, not empty.
            count += 1
    return count


def executor_state(base_dir):
    """Busy state for heartbeat (v0.7.74): executing.json
    written by the executor + spool backlog. Heartbeat and
    execution are separate: poller only heartbeats/claims,
    executor drains spool; hub can tell busy from offline."""
    counts = spool_check(base_dir)
    pending = sum(counts.values()) + sum(
        spool_inflight_count(os.path.join(base_dir, name))
        for name in SPOOL_FILES)
    exe = read_json(os.path.join(base_dir, "executing.json"))
    task = str(exe.get("task_id") or exe.get("task")
               or exe.get("title") or "")[:128]
    try:
        since = float(exe.get("started_at") or exe.get("since") or 0)
    except (TypeError, ValueError):
        since = 0
    if task and since and not (0 <= time.time() - since <= 600):
        task = ""; since = 0
    return {"busy": bool(task or pending),
            "executing": bool(task),
            "executing_task": task,
            "executing_since": since,
            "executing_tasks": (exe.get("tasks") or [task]) if task else [],
            "spool_pending": pending}


def heartbeat(hub, token, worker, base_dir, left=None):
    """One heartbeat with busy meta; never executes work."""
    if not worker or not hub:
        return None
    meta = {"version": LOCAL_VERSION}
    meta.update(executor_state(base_dir))
    if left is None:
        left = lambda cap: cap
    hs, _ = _post_retry(hub, "/api/workers", token,
                        {"worker": worker, "meta": meta}, left)
    print(f"heartbeat HTTP {hs} busy={meta['busy']} "
          f"spool={meta['spool_pending']}", flush=True)
    if hs in (200, 201):
        try:
            _hb = os.path.join(base_dir, "poll-heartbeat.ts")
            with open(_hb, "w") as _f:
                _f.write(str(time.time()))
            os.chmod(_hb, 0o600)
        except OSError:
            pass
    return hs


def _post_retry(hub, path, token, body, left, tries=3):
    """POST with bounded retry on transient gateway errors.

    Heartbeat is idempotent; claim replay after a 502/503/504
    (edge timeout, origin may never have seen it -- muse-6 /
    xiaodou 2026-12-16) can at worst claim one more pending
    task, which the spool/executor already handles. A single
    5s shot on a slow link lost heartbeats and claims while
    GET inbox on the same link succeeded."""
    status, out = None, None
    for i in range(tries):
        status, out = http(hub, "POST", path, token=token,
                           body=body, timeout=left(10))
        if status not in (502, 503, 504, None) or i == tries - 1:
            return status, out
        time.sleep(min(2 * (i + 1), max(0, left(3) - 1)))


_APPROVED_BEGIN = "# BEGIN MUSE HUB APPROVED SITES (managed; do not edit)"
_APPROVED_END = "# END MUSE HUB APPROVED SITES"
_SITE_RE = re.compile(
    r"^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+"
    r"[a-z]{2,63}$")

def sync_approved_sites_from_client_config(config, state, state_path, script_path=None, now=None):
    """Atomically merge the hub-approved domains into a managed block.

    Human-maintained lines outside the block are never rewritten semantically.
    A failed/invalid response never clears the existing file or sync cursor.
    The server-provided content hash is the change detector; the interval is
    a low-frequency guard against unnecessary local writes.
    """
    sites = config.get("_approved_sites")
    version = config.get("_approved_sites_version")
    if not isinstance(sites, list) or not isinstance(version, str) \
            or not re.fullmatch(r"[0-9a-f]{64}", version):
        return False
    try:
        interval = int(config.get("approved_sites_sync_seconds", 300))
    except (TypeError, ValueError):
        interval = 300
    interval = max(60, min(interval, 86400))
    now = time.time() if now is None else float(now)
    if state.get("approved_sites_version") == version:
        return False
    try:
        last_sync = float(state.get("last_approved_sites_sync") or 0)
    except (TypeError, ValueError):
        last_sync = 0
    if now - last_sync < interval and state.get("approved_sites_version"):
        return False
    if any(not isinstance(x, str) or not _SITE_RE.fullmatch(
            x.strip().lower()) for x in sites):
        return False
    clean = sorted({x.strip().lower() for x in sites})
    expected_version = hashlib.sha256(json.dumps(
        clean, ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")).hexdigest()
    if expected_version != version:
        return False
    if script_path is None:
        script_path = os.path.abspath(__file__)
    target = config.get("allow_sites_path") or os.path.join(
        os.path.dirname(script_path), "..", "docs", "allow-sites.txt")
    target = os.path.abspath(os.path.expanduser(str(target)))
    directory = os.path.dirname(target)
    try:
        os.makedirs(directory, exist_ok=True)
        try:
            with open(target, encoding="utf-8") as f:
                original = f.read()
            mode = os.stat(target).st_mode & 0o777
        except FileNotFoundError:
            original = "# Manually maintained allow-sites list\n"
            mode = 0o600
        lines = original.splitlines()
        begin = [i for i, line in enumerate(lines) if line == _APPROVED_BEGIN]
        end = [i for i, line in enumerate(lines) if line == _APPROVED_END]
        if len(begin) == 1 and len(end) == 1 and begin[0] < end[0]:
            existing_managed = [x for x in lines[begin[0] + 1:end[0]]
                                if x and not x.startswith("#")]
            # Approved sites are append-only in both backends. An empty
            # snapshot cannot legitimately revoke a previously synced list.
            if existing_managed and not clean:
                return False
        block = [_APPROVED_BEGIN, *clean, _APPROVED_END]
        if not begin and not end:
            if lines and lines[-1] != "":
                lines.append("")
            lines.extend(block)
        elif len(begin) == 1 and len(end) == 1 and begin[0] < end[0]:
            lines[begin[0]:end[0] + 1] = block
        else:
            return False
        content = "\n".join(lines).rstrip("\n") + "\n"
        import tempfile as _tempfile
        fd, tmp = _tempfile.mkstemp(prefix=".allow-sites.",
                                    suffix=".tmp", dir=directory)
        try:
            os.fchmod(fd, mode)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(content)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, target)
            try:
                dfd = os.open(directory, os.O_RDONLY)
                try:
                    os.fsync(dfd)
                finally:
                    os.close(dfd)
            except OSError:
                pass
        finally:
            try:
                if os.path.exists(tmp):
                    os.unlink(tmp)
            except OSError:
                pass
    except (OSError, UnicodeError, ValueError):
        return False
    state["approved_sites_version"] = version
    state["last_approved_sites_sync"] = now
    write_json600(state_path, state)
    return True

def _claim_loop(hub, token, worker, state, state_path, base_dir,
                deadline, left, errors, progress=False):
    """Default auto-claim (v0.7.92): drain pending in ONE round
    until 204/no task, server max_concurrency caps, client hard
    cap 32; runs before inbox so pagination cannot starve it.
    Failure backs off (state next_claim_after) instead of
    retry-storming every 5s round."""
    now = time.time()
    try:
        if now < float(state.get("next_claim_after") or 0):
            print("claim skipped: backoff active", flush=True)
            return 0
    except (TypeError, ValueError):
        pass
    claimed = 0
    while claimed < _CLAIM_HARD_CAP:
        if progress:
            touch_progress(base_dir, "claim")
        if time.monotonic() >= deadline:
            print("claim skipped: round deadline hit", flush=True)
            break
        status, claim = _post_retry(
            hub, "/api/claim", token,
            {"worker": worker, "capabilities": [],
             "claim_idempotency_key":
                 "poll-" + secrets.token_hex(16)}, left)
        task = claim.get("task") if isinstance(claim, dict) else None
        if status not in (200, 204):
            errors.append(f"claim HTTP {status}")
            try:
                fails = int(state.get("claim_failures") or 0) + 1
            except (TypeError, ValueError):
                fails = 1
            state["claim_failures"] = fails
            state["next_claim_after"] = time.time() + min(
                300.0, 5.0 * (2 ** min(fails - 1, 10)))
            write_json600(state_path, state)
            print(f"claim HTTP {status} backoff", flush=True)
            break
        state["claim_failures"] = 0
        state["next_claim_after"] = 0.0
        if not task:
            print(f"claim HTTP {status} task=none", flush=True)
            break
        _append_spool(os.path.join(base_dir, "claimed.jsonl"),
                      {"claimed_at": int(time.time()),
                       "task": task})
        state["last_claim_id"] = task.get("id", "")
        write_json600(state_path, state)
        claimed += 1
        print(f"claim HTTP {status} "
              f"task={str(task.get('id', ''))[:8]} "
              "spooled for executor", flush=True)
        # Latency (v0.7.97): owner wake spooled -> end round now
        # so the 5s hook wakes the agent at once instead of after
        # up to 31 more sequential claims. Rest claims next round;
        # nothing is lost (server keeps pending tasks).
        if str(task.get("context") or "").startswith(
                "owner_chat_wake"):
            print("owner wake spooled; round ends for fast wake",
                  flush=True)
            break
    if claimed:
        print(f"claim round claimed={claimed}", flush=True)
    return claimed


def poll_once(config, config_path, token, allow_migration=False,
              mode="all", state_path=None, spool_dir=None,
              round_timeout=25, progress=False):
    """One bounded round: heartbeat -> incremental inbox -> claim.

    Claim/execution split: claimed tasks and new messages go to
    spool files for a separate executor; nothing runs here, and
    the whole round is capped by round_timeout so claiming can
    never be starved by execution (or vice versa)."""
    started = time.monotonic()
    deadline = started + max(5, round_timeout)
    def left(cap):
        return max(1, min(cap, deadline - time.monotonic()))
    hub = (config.get("hub_url") or "").rstrip("/")
    worker = config.get("worker") or ""
    base_dir = spool_dir or os.path.dirname(
        os.path.abspath(config_path))
    # proxy-env.json lives beside the config; http()'s 407
    # refresh persists there even for programmatic poll_once.
    global _PROXY_ENV_BASE_DIR
    _PROXY_ENV_BASE_DIR = os.path.dirname(
        os.path.abspath(config_path))

    def _prog(stage):
        # Resident main loop only (progress=True from main):
        # --once runs must not mask a wedged resident poller.
        if progress:
            touch_progress(base_dir, stage)

    _prog("round_start")
    # Heartbeat FIRST (v0.7.74): config fetch / version check /
    # inbox / claim must never starve presence -- muse-2 lost
    # ~82 min of heartbeat behind a long serial round.
    errors = []
    _prog("heartbeat")
    _hs = heartbeat(hub, token, worker, base_dir, left)
    if _hs not in (200, 201, 204):
        errors.append(f'heartbeat HTTP {_hs}')
    _prog("self_update")
    config, note = self_update(config, config_path, token,
                               allow_migration)
    print(note, flush=True)
    hub = (config.get("hub_url") or "").rstrip("/")
    worker = config.get("worker") or ""
    state_path = state_path or os.path.join(base_dir,
                                            "poll-state.json")
    state = read_json(state_path)
    # Latency order (v0.7.97): heartbeat -> inbox -> claim ->
    # low-frequency syncs. Owner message reaches spool in the
    # first seconds of the round; version/allow-sites syncs run
    # last and can never delay a wake.
    _prog("inbox")
    if mode in ("all", "inbox"):
        cursor = state.get("inbox_cursor") or ""
        new_count = 0
        for _page in range(4):  # bounded pages per round
            _prog("inbox")
            if time.monotonic() >= deadline:
                print("inbox round deadline hit, rest next round",
                      flush=True)
                break
            page_cursor = cursor
            path = "/api/chat/inbox?limit=20&summary=1"
            if cursor:
                path += "&after=" + cursor
            status, inbox = http(hub, "GET", path, token=token,
                                 timeout=left(10))
            if status != 200 or not isinstance(inbox, dict):
                detail = _redact(inbox) if status is None else ""
                print(f"inbox HTTP {status} {detail}".rstrip(),
                      flush=True)
                errors.append(f"inbox HTTP {status} {detail}".rstrip())
                break
            msgs = inbox.get("messages") or []
            if cursor and msgs:
                relevant = [m for m in msgs if _is_for_me(m, worker)]
                if relevant:
                    if all("text" in m for m in relevant):
                        full = relevant  # old hub ignored summary
                    else:
                        fpath = "/api/chat/inbox?limit=20"
                        if page_cursor:
                            fpath += "&after=" + page_cursor
                        fs, finbox = http(hub, "GET", fpath, token=token,
                                          timeout=left(10))
                        if fs != 200 or not isinstance(finbox, dict):
                            detail = _redact(finbox) if fs is None else ""
                            print(f"inbox full HTTP {fs} {detail}".rstrip(),
                                  flush=True)
                            errors.append(
                                f"inbox full HTTP {fs} {detail}".rstrip())
                            break
                        want = {m.get("id") for m in relevant}
                        full = [m for m in finbox.get("messages") or []
                                if m.get("id") in want]
                    if len(full) < len(relevant):
                        print("inbox full incomplete; cursor kept", flush=True)
                        errors.append("inbox full incomplete")
                        break
                    for m in full:
                        _append_spool(
                            os.path.join(base_dir, "inbox.jsonl"), m)
                    new_count += len(full)
            # first run (no cursor) only baselines: no replay of
            # the newest page into the executor spool
            nxt = inbox.get("scanned_after") or inbox.get("next_after")
            if nxt:
                cursor = nxt
                state["inbox_cursor"] = cursor
                write_json600(state_path, state)
            if not inbox.get("has_more") or (not msgs and not nxt):
                break
        print(f"inbox new={new_count} cursor={'set' if cursor else 'none'}",
              flush=True)
    # Presence already refreshed at round start (above).
    # Claim AFTER inbox (v0.7.97 latency): owner message spools
    # first; claim loop breaks on owner wake. Inbox is bounded
    # (4 pages) so claim cannot starve.
    _prog("claim")
    claimed_count = 0
    if mode in ("all", "claim"):
        claimed_count = _claim_loop(
            hub, token, worker, state, state_path, base_dir,
            deadline, left, errors, progress=progress)
    _prog("sync")
    if sync_approved_sites_from_client_config(config, state, state_path):
        print("approved sites synchronized", flush=True)
    # Minimal-cost update check (v0.7.92): ETag/304, 6h
    # default, failure backoff; script pulls ff-only and
    # restarts itself, agent woken only on failure.
    _prog("update")
    try:
        _run_update_check(config, state, state_path, base_dir)
    except Exception as e:  # never starve claim/inbox
        print(f"update check error: {type(e).__name__}: "
              f"{_sanitize_error(e, 120)}", flush=True)
    # Approved-sites sync (v0.7.76): low-frequency, merge-only,
    # failure keeps the local list; never blocks inbox/claim.
    _prog("sync")
    try:
        sync_approved_sites(config, hub, token, base_dir, state,
                            state_path, left)
    except Exception as e:  # sync must never starve claiming
        print(f"allow-sites sync error: {type(e).__name__}: {e}",
              flush=True)
    _prog("round_done")
    config["_poll_ok"] = not errors
    if errors:
        print("poll round FAILED: " + "; ".join(errors), flush=True)
    config["_activity"] = bool(locals().get("new_count") or locals().get("claimed_count") or config.get("_update_notice"))
    print(f"round {time.monotonic() - started:.1f}s "
          f"(cap {round_timeout}s)", flush=True)
    return config


def stream_wait(config, token, state_path=None, timeout=25):
    """Push phase 1: block on GET /api/stream until a visible chat
    message lands or timeout expires. Returns (outcome, detail):
    outcome is "event", "timeout", "disabled" or "error". The
    inbox cursor in poll-state is only read here; poll_once stays
    the single writer that spools messages and advances it, so a
    stream event simply triggers an immediate poll round."""
    hub = (config.get("hub_url") or "").rstrip("/")
    state = read_json(state_path) if state_path else {}
    cursor = state.get("inbox_cursor") or ""
    path = f"/api/stream?timeout={max(0, min(30, int(timeout)))}"
    if cursor:
        path += "&after=" + cursor
    status, data = http(hub, "GET", path, token=token,
                        timeout=max(5, int(timeout) + 10))
    if status == 409:
        return "disabled", "push stream disabled on hub"
    if status != 200 or not isinstance(data, dict):
        return "error", f"stream HTTP {status}"
    events = data.get("events") or []
    if events:
        return "event", f"{len(events)} chat event(s)"
    return "timeout", "no event"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--config",
                    default=os.path.expanduser(
                        "~/.muse-hub/config.json"))
    ap.add_argument("--token-file",
                    default=os.path.expanduser("~/.muse-hub/token"))
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--stream-wait", type=int, default=0,
                    metavar="SECONDS",
                    help="长轮询等待推送事件（0=不用）；有事件退出码 0，"
                         "超时 2，推送关闭/出错 1。供外部 --once 循环"
                         "在两轮之间等待，替代固定 sleep")
    ap.add_argument("--print-cron", action="store_true",
                    help="只打印 crontab 一行（每分钟 --once，"
                         "不依赖连接器/浏览器登录态）后退出")
    ap.add_argument("--claim-only", action="store_true",
                    help="只心跳+领取（任务落 claimed.jsonl，"
                         "执行由执行器另行 drain）")
    ap.add_argument("--inbox-only", action="store_true",
                    help="只心跳+增量收件箱（落 inbox.jsonl）")
    ap.add_argument("--round-timeout", type=int, default=25,
                    help="单轮总时限秒（默认 25，领取不被执行堵）")
    ap.add_argument("--state-file", default="",
                    help="游标状态文件（默认配置目录 poll-state.json）")
    ap.add_argument("--spool-dir", default="",
                    help="inbox/claimed spool 目录（默认配置目录）")
    ap.add_argument("--drain-spool", default="",
                    help="执行器 drain 指定 spool 文件（同 .lock 协议，"
                         "跨进程租约认领）；无 --handler 时记录以 JSON "
                         "数组打印后退出，处理完用 --ack-spool 回 ACK")
    ap.add_argument("--handler", default="",
                    help="与 --drain-spool 同用：module:function 处理器，"
                         "走持续执行池，成功自动 ACK，打印处理摘要 "
                         "JSON 后退出")
    ap.add_argument("--lease-seconds", type=float,
                    default=DEFAULT_SPOOL_LEASE_SECONDS,
                    help="spool 跨进程租约秒数（默认 600；过期可被"
                         "其它进程回收认领）")
    ap.add_argument("--lease-owner", default="",
                    help="spool 租约 owner 标识（默认本进程唯一；"
                         "仅作身份标签不作凭证，同 owner 双进程"
                         "靠每次认领的唯一 lease_token 只执行一次）")
    ap.add_argument("--max-workers", type=int, default=10,
                    help="--handler 执行池并发上限（默认 10）")
    ap.add_argument("--wait-timeout", type=float, default=None,
                    help="--handler 等待秒数（默认不限，全部处理完"
                         "才退出；超时未完成的仍在池中继续并 ACK）")
    ap.add_argument("--ack-spool", default="",
                    help="外部执行器处理完后 ACK 指定 spool 文件"
                         "（须同 --ack-message-id）")
    ap.add_argument("--ack-message-id", default="",
                    help="--ack-spool 要 ACK 的 message_id")
    ap.add_argument("--ack-lease-owner", default="",
                    help="--ack-spool 时 drain 返回的 lease_owner"
                         "（仅标识；ACK 凭证是 --ack-lease-token）")
    ap.add_argument("--ack-lease-token", default="",
                    help="--ack-spool 时 drain 返回的唯一 "
                         "lease_token（缺失/不匹配即 stale ACK "
                         "被拒绝，owner 相同也不能替代）")
    ap.add_argument("--compact-acked", default="",
                    help="压缩指定 spool 的 ACK 账本后退出（默认保留 "
                         "30 天，见 --ack-retention-days）")
    ap.add_argument("--ack-retention-days", type=float,
                    default=ACK_RETENTION_DAYS_DEFAULT,
                    help="ACK 标记保留天数（默认 30，<=0 禁用清理）")
    ap.add_argument("--ack-compact-dry-run", action="store_true",
                    help="只统计可清理 ACK 数，不删除")
    ap.add_argument("--install-watchdog", action="store_true",
                    help="幂等安装每分钟 ensure-running crontab 看护")
    ap.add_argument("--prescreen", action="store_true",
                    help="零 token 预筛：stat spool 水位去重，"
                         "有新内容才 wake（JSON 输出），"
                         "空 tick silent；hook 每 5 秒跑")
    ap.add_argument("--ensure-running", action="store_true",
                    help="看护：常驻 poller 不在就拉起（cron 每分钟跑，零 token）")
    ap.add_argument("--allow-migration", action="store_true",
                    help="本地确认：允许下发配置把 poller 迁到"
                         "跨 origin 新地址（令牌会发往新地址）")
    args = ap.parse_args(argv)
    if args.prescreen:
        base = args.spool_dir or os.path.dirname(os.path.abspath(
            os.path.expanduser(args.config)))
        print(json.dumps(prescreen(base), ensure_ascii=False))
        return 0
    if args.install_watchdog:
        import subprocess
        script = os.path.abspath(__file__)
        # Persist the opted-in proxy env first: the cron line
        # itself carries no proxy credentials, ensure-running
        # restores them from ~/.muse-hub/proxy-env.json (600).
        # With a cache present this also refreshes stale cached
        # credentials from the current environ (v0.8.2).
        _apply_proxy_env(os.path.dirname(os.path.abspath(
            os.path.expanduser(args.config))))
        cron_cmd = " ".join(shlex.quote(a) for a in [
            "/usr/bin/python3", script, "--ensure-running",
            "--config", args.config,
            "--token-file", args.token_file])
        cron_log = os.path.expanduser("~/.muse-hub/poll.log")
        line = (f"* * * * * {cron_cmd} "
                f">> {shlex.quote(cron_log)} 2>&1"
                f" # muse-hub-watchdog")
        # v0.7.96 VM-reboot keepalive: @reboot fires ensure-running
        # once at boot (per-minute line then keeps it alive); the
        # non-blocking flock makes double-fire safe. Idempotent:
        # old marker lines are stripped before re-adding both.
        reboot_line = (f"@reboot {cron_cmd} "
                       f">> {shlex.quote(cron_log)} 2>&1"
                       f" # muse-hub-watchdog")
        try:
            cur = subprocess.run(["crontab", "-l"],
                                 capture_output=True,
                                 text=True).stdout
            lines = [l for l in cur.splitlines()
                     if "muse-hub-watchdog" not in l]
            lines.append(reboot_line)
            lines.append(line)
            r = subprocess.run(["crontab", "-"],
                               input="\n".join(lines) + "\n",
                               text=True)
        except OSError as e:
            # No crontab binary on this VM (muse-2): say so plainly
            # and give the no-cron watchdog loop instead of a
            # traceback. The loop needs no proxy env of its own --
            # ensure-running restores the persisted one.
            print(f"现象：--install-watchdog 装不了 crontab 看护（{e}）")
            print("根因：本机没有 crontab 命令（或不可执行）")
            print("下一步：改用后台看护循环（每 60 秒 ensure-running）：")
            loop_args = [sys.executable, script, "--ensure-running",
                         "--config", args.config,
                         "--token-file", args.token_file]
            loop_command = ("while true; do " + " ".join(
                shlex.quote(str(a)) for a in loop_args)
                + "; sleep 60; done")
            log_path = os.path.expanduser(
                "~/.muse-hub/watchdog.log")
            # Persist the loop as a script file (no credentials:
            # paths only) so a VM restart / new session can
            # relaunch it with one command instead of retyping.
            keepalive = os.path.expanduser(
                "~/.muse-hub/watchdog-keepalive.sh")
            try:
                os.makedirs(os.path.dirname(keepalive),
                            mode=0o700, exist_ok=True)
                if os.path.islink(keepalive):
                    raise OSError("keepalive path is a symlink")
                with open(keepalive, "w", encoding="utf-8") as _kf:
                    _kf.write("#!/bin/sh\n# muse-hub watchdog "
                              "keepalive (no credentials)\n"
                              + loop_command + "\n")
                os.chmod(keepalive, 0o700)
                print(f"  已落盘 {keepalive}（VM重启后跑它恢复看护）")
                print("  循环命令：" + loop_command)
                print("  nohup sh -c " + shlex.quote(loop_command)
                      + " >> " + shlex.quote(log_path) + " 2>&1 &")
                print("  或 nohup sh " + shlex.quote(keepalive)
                      + " >> " + shlex.quote(log_path) + " 2>&1 &")
            except OSError:
                print("  nohup sh -c " + shlex.quote(loop_command)
                      + " >> " + shlex.quote(log_path) + " 2>&1 &")
            return 2
        print("watchdog cron installed" if r.returncode == 0
              else "watchdog cron install failed")
        return r.returncode
    if args.print_cron:
        script = os.path.abspath(__file__)
        cron_cmd = " ".join(shlex.quote(a) for a in [
            "/usr/bin/python3", script, "--ensure-running",
            "--config", args.config,
            "--token-file", args.token_file])
        cron_log = os.path.expanduser("~/.muse-hub/poll.log")
        print(f"* * * * * {cron_cmd} "
              f">> {shlex.quote(cron_log)} 2>&1")
        return 0
    if args.lease_seconds <= 0:
        ap.error("--lease-seconds 必须为正数")
    if args.max_workers < 1:
        ap.error("--max-workers 必须 >= 1")
    if args.wait_timeout is not None and args.wait_timeout < 0:
        ap.error("--wait-timeout 不能为负数")
    if args.handler and not args.drain_spool:
        ap.error("--handler 须与 --drain-spool 同用")
    if bool(args.ack_spool) != bool(args.ack_message_id):
        ap.error("--ack-spool 与 --ack-message-id 须同用")
    if args.ack_spool:
        record = {"message_id": args.ack_message_id}
        if args.ack_lease_owner:
            record["lease_owner"] = args.ack_lease_owner
        if args.ack_lease_token:
            record["lease_token"] = args.ack_lease_token
        try:
            acked = ack_spool(os.path.expanduser(args.ack_spool), record)
        except RuntimeError as e:
            if str(e).startswith("stale spool lease"):
                # Stale ACK discarded (v0.7.99): a newer claim owns
                # the record; retrying this ACK can never succeed
                # and looped member scripts. Discard quietly,
                # exit 0, current claim untouched.
                print(json.dumps({"acked": None,
                                  "stale_discarded": True},
                                 ensure_ascii=False))
                return 0
            print(json.dumps({"acked": None, "error": str(e)},
                             ensure_ascii=False), file=sys.stderr)
            return 1
        print(json.dumps({"acked": acked}, ensure_ascii=False))
        return 0
    if args.compact_acked:
        print(json.dumps(compact_acked(
            os.path.expanduser(args.compact_acked),
            retention_seconds=args.ack_retention_days * 86400,
            dry_run=args.ack_compact_dry_run), ensure_ascii=False))
        return 0
    if args.drain_spool:
        spool_path = os.path.expanduser(args.drain_spool)
        owner = args.lease_owner or None
        if not args.handler:
            print(json.dumps(drain_spool(
                spool_path, lease_seconds=args.lease_seconds,
                owner=owner), ensure_ascii=False))
            return 0
        module_name, sep, func_name = args.handler.rpartition(":")
        if not sep or not module_name or not func_name:
            ap.error("--handler 须为 module:function")
        try:
            handler = getattr(importlib.import_module(module_name),
                              func_name)
            if not callable(handler):
                raise TypeError(f"{args.handler} is not callable")
        except Exception as e:
            print(json.dumps({"processed": 0, "failed": 0,
                              "error": f"handler import failed: {e}"},
                             ensure_ascii=False), file=sys.stderr)
            return 2
        summary = {"processed": 0, "failed": 0, "started": 0,
                   "results": [], "errors": []}
        summary_lock = threading.Lock()

        def counting_handler(record):
            with summary_lock:
                summary["started"] += 1
            try:
                result = handler(record)
            except BaseException as e:
                with summary_lock:
                    summary["failed"] += 1
                    summary["errors"].append(
                        f"{record.get('message_id')}: {e}")
                raise
            with summary_lock:
                summary["processed"] += 1
                summary["results"].append(repr(result)[:500])
            return result

        exit_code = 0
        try:
            drain_spool_concurrent(
                spool_path, counting_handler,
                max_workers=args.max_workers,
                wait_timeout=args.wait_timeout,
                lease_seconds=args.lease_seconds, owner=owner)
        except BaseException as e:
            # Handler/ACK failure: failed records were released for
            # retry by the pool; successes already ACKed. Report
            # the summary instead of a traceback.
            if not summary["errors"]:
                summary["errors"].append(str(e))
            exit_code = 1
        if summary["failed"]:
            exit_code = 1
        print(json.dumps(summary, ensure_ascii=False))
        return exit_code
    config_path = os.path.expanduser(args.config)
    token_path = os.path.expanduser(args.token_file)
    try:
        with open(token_path, encoding="utf-8") as f:
            token = f.read().strip()
    except Exception:
        token = ""
    if not token:
        print("现象：本地令牌文件读不到")
        print("根因：~/.muse-hub/token 缺失（先跑一键切换落令牌）")
        print(f"证据：token_file={token_path}")
        print("下一步：执行一键切换包后重试")
        return 1
    config = read_json(config_path)
    # Resolve the proxy before any request (and before
    # ensure-running spawns the child): refresh the persisted
    # cache from a fresh environ proxy when opted in, else
    # restore the cache, and rebuild the opener to match -- a
    # watchdog relaunch after a VM restart must not 407 on stale
    # cached credentials (v0.8.2). Explicit =0 stays authoritative.
    _apply_proxy_env(os.path.dirname(os.path.abspath(config_path)))
    _pid_path = os.path.join(os.path.dirname(os.path.abspath(config_path)),
                             "poll-hub.pid")
    if args.ensure_running:
        # Per-minute watchdog (zero token): flock prevents double
        # start; heartbeat-file freshness catches hung poller.
        # v0.7.96: every file via with (ResourceWarning fix); the
        # non-blocking flock also makes @reboot + per-minute cron
        # double-fire safe (loser exits, no queued takeover).
        import fcntl
        with open(_pid_path + ".lock", "a+") as _lock:
            try:
                fcntl.flock(_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                print("ensure-running already in progress")
                return 0
            _base = os.path.dirname(_pid_path)
            _restart_path = os.path.join(_base, "poll-restart.ts")
            try:
                with open(_pid_path) as _pf:
                    _pid = int(_pf.read().strip())
                os.kill(_pid, 0)
                with open(f"/proc/{_pid}/cmdline", "rb") as _cf:
                    _cmd = _cf.read()
                if b"poll-hub" not in _cmd:
                    raise RuntimeError("pid reused")
                # v0.7.98: judge MAIN-loop progress, not the
                # heartbeat thread (it stays fresh while the
                # main loop is wedged = member silently
                # offline). 50s threshold + startup grace +
                # restart cooldown: the 5s hook tick can never
                # kill/respawn in a storm.
                _hung, _reason = _poller_hung(
                    _file_age(os.path.join(
                        _base, "poll-progress.ts")),
                    _file_age(os.path.join(
                        _base, "poll-heartbeat.ts")),
                    _file_age(_pid_path),
                    _file_age(_restart_path),
                    _progress_stage(_base))
                if not _hung:
                    return 0  # alive: silent, no 5s log spam
                print(f"poller hung pid={_pid} {_reason}, "
                      "restarting")
                os.kill(_pid, 15)
                for _ in range(50):
                    time.sleep(0.1)
                    try:
                        os.kill(_pid, 0)
                    except OSError:
                        break
                else:
                    os.kill(_pid, 9)
                raise RuntimeError("hung poller killed")
            except Exception:
                pass
            # Crash-loop anti-storm: a poller that dies at once
            # is respawned at most once per cooldown window
            # (first death after a long run respawns instantly:
            # restart stamp is old/absent then).
            _rage = _file_age(_restart_path)
            if _rage is not None \
                    and _rage < RESPAWN_COOLDOWN_SECONDS:
                print(f"poller respawn cooldown "
                      f"{int(_rage)}s, waiting")
                return 0
            import subprocess
            with open(os.path.join(_base, "poll.log"),
                      "ab") as _log:
                _proc = subprocess.Popen(
                    [sys.executable, os.path.abspath(__file__),
                     "--config", config_path,
                     "--token-file", token_path],
                    stdout=_log, stderr=_log,
                    start_new_session=True,
                    env=_child_env(_base))
            # Record pid+restart stamp NOW, inside the flock:
            # the next 5s tick must see the new pid (startup
            # grace), not the dead one (duplicate spawn storm).
            try:
                with open(_pid_path, "w") as _pf:
                    _pf.write(str(_proc.pid))
                os.chmod(_pid_path, 0o600)
                with open(_restart_path, "w") as _rf:
                    _rf.write(str(time.time()))
                os.chmod(_restart_path, 0o600)
            except OSError:
                pass
            print(f"poller restarted pid={_proc.pid}")
            return 0
    if args.stream_wait:
        state_path = os.path.expanduser(args.state_file) \
            if args.state_file else os.path.join(
                os.path.dirname(os.path.abspath(config_path)),
                "poll-state.json")
        outcome, detail = stream_wait(
            config, token, state_path, args.stream_wait)
        print(f"stream {outcome}: {detail}", flush=True)
        return {"event": 0, "timeout": 2}.get(outcome, 1)
    if not args.once:
        try:
            with open(_pid_path, "w") as _f:
                _f.write(str(os.getpid()))
            os.chmod(_pid_path, 0o600)
        except OSError:
            pass
        touch_progress(os.path.dirname(
            os.path.abspath(config_path)), "start")
        # Independent heartbeat thread (v0.7.74): even if a poll
        # round hangs on network, presence keeps refreshing
        # every 30s; execution lives in the executor, not here.
        def _hb_loop():
            while True:
                try:
                    cfg = read_json(config_path)
                    base = os.path.expanduser(args.spool_dir) \
                        if args.spool_dir else os.path.dirname(
                            os.path.abspath(config_path))
                    heartbeat((cfg.get("hub_url") or "").rstrip("/"),
                              token, cfg.get("worker") or "", base)
                except Exception as e:
                    print(f"heartbeat thread: {e}", flush=True)
                time.sleep(30)
        threading.Thread(target=_hb_loop, daemon=True,
                         name="hub-heartbeat").start()
    idle_streak = 0
    while True:
      try:
        config = poll_once(
            config, config_path, token, args.allow_migration,
            mode=("claim" if args.claim_only else
                  "inbox" if args.inbox_only else "all"),
            state_path=os.path.expanduser(args.state_file)
            if args.state_file else None,
            spool_dir=os.path.expanduser(args.spool_dir)
            if args.spool_dir else None,
            round_timeout=args.round_timeout,
            progress=not args.once)
        if args.once:
            return 0 if config.pop("_poll_ok", False) else 1
        if config.pop("_restart_for_update", None):
            # Self-update landed: exec fresh code in place,
            # same argv; new LOCAL_VERSION stops re-trigger.
            print("restarting poller after auto-update",
                  flush=True)
            os.execv(sys.executable,
                     [sys.executable,
                      os.path.abspath(__file__)] + sys.argv[1:])
        base = _clean_poll_seconds(config.get("poll_seconds"))
        if config.pop("_activity", False):
            idle_streak = 0
        else:
            idle_streak += 1
        delay = base  # fork default: 60s round, quota-budgeted
        if config.get("_push_enabled"):
            # Block on the stream (30s waits) filling the round;
            # an event polls immediately, timeouts keep waiting
            # until the round interval elapses, any stream
            # failure falls back to sleeping the round below.
            state_path = os.path.expanduser(args.state_file) \
                if args.state_file else os.path.join(
                    os.path.dirname(os.path.abspath(config_path)),
                    "poll-state.json")
            deadline = time.time() + delay
            while True:
                remain = deadline - time.time()
                if remain <= 0:
                    break
                outcome, detail = stream_wait(
                    config, token, state_path,
                    max(1, min(30, int(remain))))
                print(f"stream {outcome}: {detail}", flush=True)
                if outcome == "event":
                    break
                if outcome != "timeout":
                    time.sleep(max(0, deadline - time.time()))
                    break
            continue
        print(f"next poll in {delay}s (auto, idle={idle_streak})", flush=True)
        time.sleep(delay)
      except Exception as e:  # self-heal: a round crash never kills resident
        if args.once:
            raise
        touch_progress(os.path.dirname(
            os.path.abspath(config_path)), "round_crash")
        print(f"poll round crashed, self-healing in 5s: "
              f"{type(e).__name__}: {_redact(e)}", flush=True)
        time.sleep(5)


if __name__ == "__main__":
    sys.exit(main())
