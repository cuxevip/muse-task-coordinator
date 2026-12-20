#!/usr/bin/env python3
# ===== 配置区（环境变量，勿写真实凭据）=====
# MBARK_SERVER   https://mbark.example.com（https 或 loopback）
# MBARK_SUB_TOKEN 自己的 topic sub token（中枢私聊下发，勿进群）
# MBARK_TOPIC    muse-wake-<worker>；MBARK_WORKER 自己的 worker 名
# MBARK_WAKE_HMAC_KEY 与中枢一致，校验签名+时间窗（>=32）
# WAKE_CMD       唤醒命令（shlex 切分、无 shell），payload JSON 经 stdin
# MBARK_STATE    状态文件（cursor+去重），默认 ~/.cache/muse-mbark-wake.json
# ===== 配置区结束 =====
"""mbark topic SSE long-connection subscriber (v0.8.1): idle
zero polling/tokens. flock single instance, persisted
generation:id cursor (Last-Event-ID, advanced only after wake
success; 410 gap -> resync without cursor, hub /api/wake-cursor
backlog is the authority), dedup, exponential backoff+jitter,
size caps, HMAC verify. Doorbell only: WAKE_CMD must re-check
the hub queue cursor, never trust payload as command. Stdlib."""
import fcntl, hashlib, hmac, json, os, random, re, shlex
import subprocess, sys, time, urllib.error, urllib.parse
import urllib.request

MAX_LINE = 64 * 1024
_TOPIC_RE = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")
_WORKER_RE = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")
_CURSOR_RE = re.compile(r"[A-Za-z0-9_-]{1,64}:[0-9]{1,19}\Z")

def load_state(path):
    try:
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
        seen = d.get("seen") or {}
        if isinstance(seen, list):
            seen = {str(x): 0 for x in seen}
        cursor = str(d.get("cursor") or "")
        return {"cursor": cursor if _CURSOR_RE.match(cursor) else "",
                "seen": {str(k): int(v) for k, v in seen.items()}}
    except Exception:
        return {"cursor": "", "seen": {}}

def save_state(path, state):
    os.makedirs(os.path.dirname(os.path.abspath(path)),
                exist_ok=True)
    tmp = path + ".tmp." + str(os.getpid())
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"cursor": state["cursor"],
                   "seen": state["seen"]}, f)
    os.replace(tmp, path)

def verify(payload, worker, hmac_key, now=None, topic=""):
    if not worker or payload.get("worker") != worker:
        return False
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}",
                        str(payload.get("event_id") or "")):
        return False
    if len(hmac_key or "") < 32:
        return False
    try:
        ts = int(payload["ts"])
    except Exception:
        return False
    cur = now or int(time.time())
    if ts > cur + 30 or cur - ts > 120:
        return False
    canonical = json.dumps(
        ["muse-wake-v1", topic,
         str(payload.get("event_id") or ""), ts,
         str(payload.get("worker") or ""),
         str(payload.get("event") or ""),
         str(payload.get("task_id") or ""),
         str(payload.get("hint") or "")],
        separators=(",", ":"), ensure_ascii=False).encode()
    expected = hmac.new(hmac_key.encode(), canonical,
                        hashlib.sha256).hexdigest()
    return hmac.compare_digest(str(payload.get("sig") or ""),
                               expected)

def parse_sse(lines):
    """Yield (event_id, data_str) from SSE lines."""
    eid, data = "", []
    for raw in lines:
        line = raw.decode("utf-8", "replace").rstrip("\r\n")
        if not line:
            if data:
                yield eid, "\n".join(data)
            eid, data = "", []
            continue
        if line.startswith(":"):
            continue
        field, _, value = line.partition(":")
        value = value[1:] if value.startswith(" ") else value
        if field == "id":
            eid = value.strip()
        elif field == "data":
            data.append(value)
    if data:
        yield eid, "\n".join(data)

def main():
    server = os.environ.get("MBARK_SERVER", "").rstrip("/")
    topic = os.environ.get("MBARK_TOPIC", "")
    worker = os.environ.get("MBARK_WORKER", "")
    token = os.environ.get("MBARK_SUB_TOKEN", "")
    hmac_key = os.environ.get("MBARK_WAKE_HMAC_KEY", "")
    cmd = shlex.split(os.environ.get("WAKE_CMD", ""))
    state_path = os.environ.get(
        "MBARK_STATE",
        os.path.expanduser("~/.cache/muse-mbark-wake.json"))
    if not server or not _TOPIC_RE.match(topic or ""):
        print("MBARK_SERVER/valid MBARK_TOPIC required",
              file=sys.stderr)
        return 2
    if not _WORKER_RE.match(worker or ""):
        print("valid MBARK_WORKER required", file=sys.stderr)
        return 2
    if not token:
        print("MBARK_SUB_TOKEN required", file=sys.stderr)
        return 2
    if len(hmac_key) < 32:
        print("MBARK_WAKE_HMAC_KEY >=32 chars required",
              file=sys.stderr)
        return 2
    if not topic.endswith(worker):
        print("MBARK_TOPIC must end with worker", file=sys.stderr)
        return 2
    parsed = urllib.parse.urlparse(server)
    host = (parsed.hostname or "").lower()
    if parsed.username or parsed.password or parsed.query \
            or parsed.fragment or ".." in parsed.path.split("/"):
        print("invalid MBARK_SERVER", file=sys.stderr)
        return 2
    if not (parsed.scheme == "https" or (
            parsed.scheme == "http" and host in (
                "127.0.0.1", "localhost", "::1"))):
        print("MBARK_SERVER must be https or loopback",
              file=sys.stderr)
        return 2
    os.makedirs(os.path.dirname(os.path.abspath(state_path)),
                exist_ok=True)
    lock_fd = os.open(state_path + ".lock",
                      os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("another subscriber running", file=sys.stderr)
        return 2
    state = load_state(state_path)
    backoff = 1.0
    while True:
        url = (server + "/topic/"
               + urllib.parse.quote(topic, safe="")
               + "/subscribe")
        headers = {"Authorization": "Bearer " + token,
                   "Accept": "text/event-stream",
                   "User-Agent": "muse-mbark-wake/1"}
        if state["cursor"]:
            headers["Last-Event-ID"] = state["cursor"]
        req = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=90) as resp:
                backoff = 1.0
                def bounded_lines():
                    while True:
                        raw = resp.readline(MAX_LINE + 1)
                        if not raw:
                            return
                        if len(raw) > MAX_LINE:
                            continue
                        yield raw
                for eid, data in parse_sse(bounded_lines()):
                    try:
                        payload = json.loads(data)
                    except ValueError:
                        payload = None
                    if not isinstance(payload, dict):
                        if _CURSOR_RE.match(eid or ""):
                            state["cursor"] = eid
                            save_state(state_path, state)
                        continue
                    dedup_key = str(payload.get("event_id") or "")
                    cutoff = int(time.time()) - 600
                    state["seen"] = {
                        k: v for k, v in state["seen"].items()
                        if v >= cutoff}
                    if dedup_key and dedup_key in state["seen"]:
                        if _CURSOR_RE.match(eid or ""):
                            state["cursor"] = eid
                            save_state(state_path, state)
                        continue
                    if not verify(payload, worker, hmac_key,
                                  topic=topic):
                        print("wake dropped: verify failed",
                              file=sys.stderr, flush=True)
                        if _CURSOR_RE.match(eid or ""):
                            state["cursor"] = eid
                            save_state(state_path, state)
                        continue
                    raw = data.encode()
                    if cmd:
                        rc = subprocess.run(
                            cmd, input=raw, timeout=120).returncode
                        if rc != 0:
                            raise ConnectionError(
                                "wake cmd failed; retry cursor")
                    else:
                        print(data, flush=True)
                    if dedup_key:
                        state["seen"][dedup_key] = int(time.time())
                        while len(state["seen"]) > 10000:
                            state["seen"].pop(
                                next(iter(state["seen"])))
                    if _CURSOR_RE.match(eid or ""):
                        state["cursor"] = eid
                    save_state(state_path, state)
                raise ConnectionError("stream closed")
        except urllib.error.HTTPError as exc:
            if exc.code == 410:
                # Cursor expired (ring TTL/GC): resync fresh;
                # hub wake-cursor backlog covers the gap.
                print("mbark cursor expired; resync",
                      file=sys.stderr, flush=True)
                state["cursor"] = ""
                save_state(state_path, state)
                continue
            print(f"mbark subscribe drop: HTTP {exc.code}; "
                  f"retry {backoff:.0f}s",
                  file=sys.stderr, flush=True)
        except Exception as exc:
            print(f"mbark subscribe drop: {type(exc).__name__}; "
                  f"retry {backoff:.0f}s",
                  file=sys.stderr, flush=True)
        time.sleep(backoff * random.uniform(0.8, 1.2))
        backoff = min(backoff * 2, 60)

if __name__ == "__main__":
    raise SystemExit(main())
