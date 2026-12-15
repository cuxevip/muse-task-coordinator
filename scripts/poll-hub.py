#!/usr/bin/env python3
"""Resident hub poller with self-update (v0.7.48, stdlib only).

Reads ~/.muse-hub/config.json + ~/.muse-hub/token (600, local
file, no credential vault). Every round: GET /api/client-config;
when the hub pushes a newer version / new hub_url, the poller
self-tests the new address (health + whoami with the local
token), rewrites the local config host, and rolls back on
failure. Then it polls inbox + claim and prints what arrived.
Future hub moves need no email and no manual switch: the owner
pushes the new address from the board and pollers follow.

  python3 poll-hub.py [--once] [--config PATH] [--token-file PATH]
"""
import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from urllib.parse import urlparse

UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")


def http(hub, method, path, token=None, body=None, timeout=15):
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
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw, status = resp.read(), resp.status
    except urllib.error.HTTPError as e:
        raw, status = e.read(), e.code
    except Exception as e:
        return None, f"{type(e).__name__}: {e}"
    try:
        return status, json.loads(raw or b"{}")
    except Exception:
        return status, raw.decode("utf-8", "replace")[:300]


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


def self_update(config, config_path, token):
    """Apply hub-pushed config; return (config, note)."""
    hub = (config.get("hub_url") or "").rstrip("/")
    if not hub or not token:
        return config, "本地配置/令牌缺失，跳过自更新"
    status, pushed = http(hub, "GET", "/api/client-config",
                          token=token)
    if status != 200 or not isinstance(pushed, dict):
        return config, f"配置下发读取失败 HTTP {status}，保持旧配置"
    version = pushed.get("version") or 0
    new_hub = (pushed.get("hub_url") or "").rstrip("/")
    if version <= (config.get("config_version") or 0) or not new_hub:
        return config, f"配置已最新 v{version}"
    if new_hub == hub and pushed.get("poll_seconds") == \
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
                  poll_seconds=pushed.get("poll_seconds") or 60)
    try:
        write_json600(config_path, config)
    except OSError as e:
        write_json600(config_path, old)
        return old, f"写本地配置失败已回滚：{e}"
    return config, f"自更新完成：{hub} -> {new_hub}（配置 v{version}）"


def poll_once(config, config_path, token):
    config, note = self_update(config, config_path, token)
    print(note, flush=True)
    hub = (config.get("hub_url") or "").rstrip("/")
    worker = config.get("worker") or ""
    status, inbox = http(hub, "GET", "/api/chat/inbox", token=token)
    msgs = inbox.get("messages") if isinstance(inbox, dict) else None
    print(f"inbox HTTP {status} messages={len(msgs or [])}",
          flush=True)
    status, claim = http(hub, "POST", "/api/claim", token=token,
                         body={"worker": worker, "capabilities": []})
    task = claim.get("task") if isinstance(claim, dict) else None
    print(f"claim HTTP {status} "
          f"task={(task or {}).get('id', '')[:8] or 'none'}",
          flush=True)
    return config


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--config",
                    default=os.path.expanduser(
                        "~/.muse-hub/config.json"))
    ap.add_argument("--token-file",
                    default=os.path.expanduser("~/.muse-hub/token"))
    ap.add_argument("--once", action="store_true")
    args = ap.parse_args(argv)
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
    while True:
        config = poll_once(config, config_path, token)
        if args.once:
            return 0
        time.sleep(max(10, int(config.get("poll_seconds") or 60)))


if __name__ == "__main__":
    sys.exit(main())
