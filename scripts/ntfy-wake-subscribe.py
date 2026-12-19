#!/usr/bin/env python3
# ===== 配置区（环境变量，勿写真实凭据）=====
# NTFY_SERVER   https://ntfy.example.com（自建，https 或 loopback）
# NTFY_TOKEN    订阅 token（Bearer，只读自己 topic）
# NTFY_TOPIC    muse-wake-<worker>；NTFY_WORKER 自己的 worker 名
# NTFY_WAKE_HMAC_KEY 可选，与中枢一致则校验签名+时间窗
# WAKE_CMD      唤醒命令（shlex 切分、无 shell），消息 JSON 经 stdin
# NTFY_STATE    状态文件（last_id+去重），默认 ~/.cache/muse-ntfy-wake.json
# ===== 配置区结束 =====
"""Long-connection ntfy subscriber (Gemini+GPT reviewed): zero
polling/tokens idle. flock single instance, persisted dedup +
since cursor (advanced only after wake success), exponential
backoff with jitter, size caps, optional HMAC verify. The wake
is a doorbell: WAKE_CMD must re-check the hub queue (idempotent),
never trust payload fields as commands/paths. Stdlib only."""
import fcntl, hashlib, hmac, json, os, random, re, shlex
import subprocess, sys, time, urllib.parse, urllib.request

MAX_LINE = 64 * 1024
_TOPIC_RE = re.compile(r"[A-Za-z0-9_-]{1,120}\Z")
_WORKER_RE = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")

def load_state(path):
    try:
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
        seen = d.get("seen") or {}
        if isinstance(seen, list):  # migrate v1 list -> {id: ts}
            seen = {str(x): 0 for x in seen}
        return {"last_id": str(d.get("last_id") or ""),
                "seen": {str(k): int(v) for k, v in seen.items()}}
    except Exception:
        return {"last_id": "", "seen": {}}

def save_state(path, state):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + ".tmp." + str(os.getpid())
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"last_id": state["last_id"],
                   "seen": state["seen"]}, f)
    os.replace(tmp, path)

def verify(payload, worker, hmac_key, now=None, topic=""):
    if not worker or payload.get("worker") != worker:
        return False
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", str(payload.get("event_id") or "")):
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
    canonical = json.dumps(["muse-wake-v1", topic,
        str(payload.get("event_id") or ""), ts,
        str(payload.get("worker") or ""), str(payload.get("event") or ""),
        str(payload.get("task_id") or ""),
        str(payload.get("hint") or "")],
        separators=(",", ":"), ensure_ascii=False).encode()
    expected = hmac.new(hmac_key.encode(), canonical,
                        hashlib.sha256).hexdigest()
    return hmac.compare_digest(str(payload.get("sig") or ""), expected)

def main():
    server = os.environ.get("NTFY_SERVER", "").rstrip("/")
    topic = os.environ.get("NTFY_TOPIC", "")
    worker = os.environ.get("NTFY_WORKER", "")
    token = os.environ.get("NTFY_TOKEN", "")
    hmac_key = os.environ.get("NTFY_WAKE_HMAC_KEY", "")
    cmd = shlex.split(os.environ.get("WAKE_CMD", ""))
    state_path = os.environ.get(
        "NTFY_STATE",
        os.path.expanduser("~/.cache/muse-ntfy-wake.json"))
    if not server or not _TOPIC_RE.match(topic or ""):
        print("NTFY_SERVER/valid NTFY_TOPIC required", file=sys.stderr)
        return 2
    if not _WORKER_RE.match(worker or ""):
        print("valid NTFY_WORKER required", file=sys.stderr); return 2
    if len(hmac_key) < 32:
        print("NTFY_WAKE_HMAC_KEY >=32 chars required", file=sys.stderr); return 2
    if not topic.endswith(worker):
        print("NTFY_TOPIC must end with worker", file=sys.stderr); return 2
    host = urllib.parse.urlparse(server).hostname or ""
    if not server.startswith("https://") and host not in (
            "127.0.0.1", "localhost", "::1"):
        print("NTFY_SERVER must be https or loopback", file=sys.stderr)
        return 2
    os.makedirs(os.path.dirname(os.path.abspath(state_path)),
                exist_ok=True)
    lock_fd = os.open(state_path + ".lock",
                      os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("another subscriber running", file=sys.stderr); return 2
    state = load_state(state_path)
    backoff, last_run = 1.0, 0.0
    while True:
        url = f"{server}/{urllib.parse.quote(topic, safe='')}/json"
        if state["last_id"]:
            url += "?since=" + urllib.parse.quote(state["last_id"])
        req = urllib.request.Request(url, headers={
            **({"Authorization": "Bearer " + token} if token else {}),
            "User-Agent": "muse-ntfy-wake/2"})
        try:
            with urllib.request.urlopen(req, timeout=90) as resp:
                backoff = 1.0
                while True:
                    raw = resp.readline(MAX_LINE + 1)
                    if not raw:
                        raise ConnectionError("stream closed")
                    if len(raw) > MAX_LINE:
                        continue
                    try:
                        msg = json.loads(raw)
                    except ValueError:
                        continue
                    if msg.get("event") != "message":
                        continue
                    mid = str(msg.get("id") or "")
                    try:
                        payload = json.loads(msg.get("message") or "")
                    except ValueError:
                        payload = None
                    if not isinstance(payload, dict):
                        if mid: state["last_id"] = mid
                        save_state(state_path, state); continue
                    dedup_key = str(payload.get("event_id") or "")
                    cutoff = int(time.time()) - 600
                    state["seen"] = {k: v for k, v in state["seen"].items() if v >= cutoff}
                    if dedup_key and dedup_key in state["seen"]:
                        if mid: state["last_id"] = mid
                        save_state(state_path, state); continue
                    if not verify(payload, worker, hmac_key, topic=topic):
                        print("wake dropped: verify failed",
                              file=sys.stderr, flush=True)
                        if mid: state["last_id"] = mid
                        save_state(state_path, state); continue
                    if cmd:
                        rc = subprocess.run(
                            cmd, input=raw, timeout=120).returncode
                        if rc != 0:
                            raise ConnectionError(
                                "wake cmd failed; retry cursor")
                    else:
                        print(raw.decode("utf-8", "replace").strip(),
                              flush=True)
                    # cursor/dedup commit only after wake success
                    if dedup_key:
                        state["seen"][dedup_key] = int(time.time())
                        while len(state["seen"]) > 10000:
                            state["seen"].pop(next(iter(state["seen"])))
                    if mid: state["last_id"] = mid
                    save_state(state_path, state)
        except Exception as exc:
            print(f"ntfy subscribe drop: {type(exc).__name__}; "
                  f"retry {backoff:.0f}s", file=sys.stderr, flush=True)
            time.sleep(backoff * random.uniform(0.8, 1.2))
            backoff = min(backoff * 2, 60)

if __name__ == "__main__":
    raise SystemExit(main())
