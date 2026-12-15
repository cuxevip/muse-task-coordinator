#!/usr/bin/env python3
"""Resident hub poller with self-update (v0.7.48, stdlib only).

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
redirects and never uses proxy env, and the hub URL (local or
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
import ipaddress
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from urllib.parse import urlparse

UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")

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
    parsed = urlparse(hub)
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


# No proxy env either: a stray http_proxy must not see the token.
_OPENER = urllib.request.build_opener(
    urllib.request.ProxyHandler({}), _NoRedirect())


def http(hub, method, path, token=None, body=None, timeout=15):
    """-> (status_or_None, parsed_json_or_text). The hub URL is
    validated before anything is sent; redirects are refused and
    reported as their 3xx status, never followed."""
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


def _clean_poll_seconds(value, default=60):
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    return value if 10 <= value <= 3600 else default


def _origin(hub):
    u = urlparse(hub)
    return f"{u.scheme}://{u.netloc}".lower()


def _migration_allowed(config, allow_migration=False):
    if allow_migration:
        return True
    if os.environ.get("MUSE_HUB_ALLOW_MIGRATION") == "1":
        return True
    return config.get("allow_hub_migration") is True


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
    status, pushed = http(hub, "GET", "/api/client-config",
                          token=token)
    if status != 200 or not isinstance(pushed, dict):
        return config, f"配置下发读取失败 HTTP {status}，保持旧配置"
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
                  poll_seconds=poll_seconds)
    try:
        write_json600(config_path, config)
    except OSError as e:
        write_json600(config_path, old)
        return old, f"写本地配置失败已回滚：{e}"
    return config, f"自更新完成：{hub} -> {new_hub}（配置 v{version}）"


def poll_once(config, config_path, token, allow_migration=False):
    config, note = self_update(config, config_path, token,
                               allow_migration)
    print(note, flush=True)
    hub = (config.get("hub_url") or "").rstrip("/")
    worker = config.get("worker") or ""
    # Heartbeat first (v0.7.52): presence must not depend on a
    # connector/browser login session -- the local token file is
    # the only credential, and this refreshes last_seen even when
    # inbox/claim have nothing, so the hub offline watchdog
    # (>10 min, red alert) measures the poller, not the login.
    if worker:
        hs, _hb = http(hub, "POST", "/api/workers", token=token,
                       body={"worker": worker})
        print(f"heartbeat HTTP {hs}", flush=True)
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
    ap.add_argument("--print-cron", action="store_true",
                    help="只打印 crontab 一行（每分钟 --once，"
                         "不依赖连接器/浏览器登录态）后退出")
    ap.add_argument("--allow-migration", action="store_true",
                    help="本地确认：允许下发配置把 poller 迁到"
                         "跨 origin 新地址（令牌会发往新地址）")
    args = ap.parse_args(argv)
    if args.print_cron:
        script = os.path.abspath(__file__)
        print(f"* * * * * /usr/bin/python3 {script} --once "
              f">> ~/.muse-hub/poll.log 2>&1")
        return 0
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
        config = poll_once(config, config_path, token,
                           args.allow_migration)
        if args.once:
            return 0
        time.sleep(max(10, _clean_poll_seconds(
            config.get("poll_seconds"))))


if __name__ == "__main__":
    sys.exit(main())
