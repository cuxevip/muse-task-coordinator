#!/usr/bin/env python3
# ===== 配置区（环境变量，勿写真实凭据）=====
# NTFY_SERVER   https://ntfy.example.com（自建）
# NTFY_TOKEN    订阅 token（Bearer，只读 topic 权限）
# NTFY_TOPIC    muse-wake-<worker>
# WAKE_CMD      收到唤醒后执行的命令（预筛/claim 脚本），
#               消息 JSON 经 stdin 传入；空则只打印
# ===== 配置区结束 =====
"""Long-connection ntfy subscriber: zero polling, zero tokens
while idle. Holds GET /<topic>/json open; each message event
runs WAKE_CMD once (debounced). Reconnects with backoff and
resumes via since=<last message id> so a drop does not lose
wakes (ntfy server cache). Stdlib only."""
import json, os, subprocess, sys, time, urllib.request

def main():
    server = os.environ.get("NTFY_SERVER", "").rstrip("/")
    topic = os.environ.get("NTFY_TOPIC", "")
    token = os.environ.get("NTFY_TOKEN", "")
    cmd = os.environ.get("WAKE_CMD", "")
    if not server or not topic:
        print("NTFY_SERVER/NTFY_TOPIC required", file=sys.stderr)
        return 2
    last_id = ""
    backoff = 1
    last_run = 0.0
    while True:
        url = f"{server}/{topic}/json"
        if last_id:
            url += f"?since={last_id}"
        req = urllib.request.Request(url, headers={
            **({"Authorization": "Bearer " + token} if token else {}),
            "User-Agent": "muse-ntfy-wake/1"})
        try:
            with urllib.request.urlopen(req, timeout=90) as resp:
                backoff = 1
                for raw in resp:
                    line = raw.decode("utf-8", "replace").strip()
                    if not line:
                        continue
                    try:
                        msg = json.loads(line)
                    except ValueError:
                        continue
                    if msg.get("event") != "message":
                        continue  # open/keepalive
                    last_id = msg.get("id") or last_id
                    now = time.time()
                    if now - last_run < 5:
                        continue  # debounce burst wakes
                    last_run = now
                    if cmd:
                        subprocess.run(cmd, shell=True,
                                       input=line.encode(),
                                       timeout=120)
                    else:
                        print(line, flush=True)
        except Exception as exc:  # reconnect, never exit on drop
            print(f"ntfy subscribe drop: {exc}; retry {backoff}s",
                  file=sys.stderr, flush=True)
            time.sleep(backoff)
            backoff = min(backoff * 2, 60)

if __name__ == "__main__":
    raise SystemExit(main())
