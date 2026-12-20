#!/usr/bin/env python3
"""One-click hub switch for a worker (v0.7.49, stdlib only).

  python3 switch-hub.py --hub https://hub.example.com/muse \
      --worker muse-2 [--code XXXX-XXXX]
  python3 switch-hub.py --hub https://hub.example.com/muse \
      --worker muse-2 --claim --claim-code XXXX-XXXX

Default is host-only: the existing token is kept as-is and only
the hub address changes. Steps: back up -> health + whoami probe
against the new hub (config untouched until the probe passes) ->
write config/credentials/token -> claim wake task -> group-chat
report. A pairing code (--code) is only a fallback for a
lost/invalid token (whoami 401): then it is redeemed for a fresh
token. --claim redeems an owner preauthorization and requires the
claim code from the owner's command (--claim-code); without it the
script refuses before sending anything. Any failure rolls back
and prints the four-element report; exit code 1.

Security: the hub URL is strictly validated (https only, http
only for loopback/localhost, no userinfo/query/fragment, LDH or
IP host, whitelisted path segments) and every request uses an
opener that never follows redirects, so the bearer token cannot
be bounced to a second hop. Proxy env is ignored unless
MUSE_HUB_USE_ENV_PROXY=1, and even then only the https proxy is
used (CONNECT tunnel; certificate verification stays on, http
loopback is never proxied).

Polling honesty (v0.7.78): writing poll_seconds to config is NOT
polling. After the switch this script tries to install (copy to
the config dir) and start poll-hub.py and verifies the process
is still alive; only then may it report "polling every Ns" and
complete the wake task with ok:true. If no poller could be
started it says so plainly (waiting-to-start + exact command)
and parks the wake task with input_required instead of claiming
success for work that never ran.

Paths are parameters: --config (default ~/.muse-hub/config.json),
--credentials (default ~/.muse-hub/credentials.json) and
--token-file (default ~/.muse-hub/token, plain token, mode 600).
The token always lands in the local token file so polling scripts
read it locally instead of depending on a credential vault; future
hub moves then only change the host.
"""
import argparse
import hashlib
import secrets
import time
import datetime
import ipaddress
import json
import os
import re
import shlex
import shutil
import ssl
import subprocess
import sys
import urllib.error
import urllib.request
from urllib.parse import urlparse

UA = ("muse-task-coordinator/0.7.78 "
      "(+https://github.com/jimu2000/muse-task-coordinator)")

_LABEL_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}"
                       r"[A-Za-z0-9])?$")
_SEGMENT_RE = re.compile(r"^[A-Za-z0-9._~-]+$")


def check_hub_url(hub):
    """Validate a hub base URL; return it normalized (no trailing
    slash) or raise ValueError with a human-readable reason.

    Only https (http solely for loopback/localhost), no userinfo,
    query or fragment, host must be an LDH hostname or an IP
    literal, path segments whitelisted. This is the single gate
    every token-bearing request goes through: a compromised or
    mistyped address must not harvest worker tokens.
    """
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


def _proxy_handler():
    """Proxy env is opt-in only (MUSE_HUB_USE_ENV_PROXY=1) and
    https-only: a stray http_proxy must not see the token, and
    http loopback traffic is never proxied. The https proxy is a
    CONNECT tunnel; TLS to the hub is still verified end to end."""
    if os.environ.get("MUSE_HUB_USE_ENV_PROXY") != "1":
        return urllib.request.ProxyHandler({})
    https_proxy = urllib.request.getproxies().get("https")
    if not https_proxy:
        return urllib.request.ProxyHandler({})
    return urllib.request.ProxyHandler({"https": https_proxy})


def _build_opener():
    # Explicit default TLS context: certificate verification is
    # never disabled, with or without the proxy opt-in.
    return urllib.request.build_opener(
        _proxy_handler(), _NoRedirect(),
        urllib.request.HTTPSHandler(
            context=ssl.create_default_context()))


_OPENER = _build_opener()


class StepFailure(Exception):
    keep_local = False
    def __init__(self, step, phenomenon, root_cause, evidence, next_step,
                 keep_local=False):
        self.keep_local = keep_local
        super().__init__(phenomenon)
        self.step = step
        self.phenomenon = phenomenon
        self.root_cause = root_cause
        self.evidence = evidence
        self.next_step = next_step


def http(hub, method, path, token=None, body=None, timeout=15):
    """-> (status, parsed_json_or_text). Never raises for HTTP errors.

    The hub URL is re-validated here so no caller can send the
    token to an unchecked address; redirects are refused (3xx is
    returned as the status, never followed)."""
    try:
        hub = check_hub_url(hub)
    except ValueError as e:
        raise StepFailure(
            "hub-url", "中枢地址校验未通过，拒绝发送任何请求",
            str(e), f"hub={hub!r}",
            "用主人一键切换包里的地址原样重试")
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
            raw = resp.read()
            status = resp.status
    except _RedirectRefused as e:
        return e.code, "重定向被拒绝（不跟随，避免令牌外送第二跳）"
    except urllib.error.HTTPError as e:
        raw = e.read()
        status = e.code
    except Exception as e:  # DNS/connect/TLS/timeout
        raise StepFailure(
            "network", f"{method} {path} 连不上新中枢",
            "新地址不可达（DNS/反代/证书/服务未起）或本机网络问题",
            f"{type(e).__name__}: {e}",
            "核对新地址与 health 是否可达；不要退回旧地址乱试，"
            "把本报告发给主人")
    try:
        return status, json.loads(raw or b"{}")
    except Exception:
        return status, re.sub(r"(?i)bearer\s+[A-Za-z0-9._~-]+", "Bearer <redacted>", raw.decode("utf-8", "replace"))[:300]


TRANSIENT = {502, 503, 504}


def http_retry(hub, method, path, token=None, body=None, timeout=15,
               attempts=5, retry_base=1.0):
    """http() with backoff on transient gateway/network failure.

    A deploy restart makes nginx answer 502/503 for a few
    seconds; that must never abort a claim whose window the
    server may already have consumed. Retrying the claim POST
    is safe: it carries the hash of the locally persisted
    token, and the server answers idempotently for that hash.
    """
    delay = retry_base
    for i in range(attempts):
        try:
            status, resp = http(hub, method, path, token=token,
                                body=body, timeout=timeout)
        except StepFailure as e:
            if e.step != "network" or i == attempts - 1:
                raise
            time.sleep(delay); delay = min(delay * 2, 8)
            continue
        if status not in TRANSIENT or i == attempts - 1:
            return status, resp
        time.sleep(delay); delay = min(delay * 2, 8)


def atomic_write_json(path, obj, mode=0o600):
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
    os.chmod(tmp, mode)
    os.replace(tmp, path)
    os.chmod(path, mode)


def atomic_write_text(path, text, mode=0o600):
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    try:
        os.chmod(directory, 0o700)
    except OSError:
        pass
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.chmod(tmp, mode)
    os.replace(tmp, path)
    os.chmod(path, mode)


def read_text(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read().strip()
    except Exception:
        return ""


def read_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def backup(path, stamp):
    if not os.path.exists(path):
        return None
    dest = f"{path}.bak-{stamp}"
    shutil.copy2(path, dest)
    os.chmod(dest, 0o600)
    return dest


def rollback(pairs):
    """pairs: [(path, backup_path_or_None)] restore pre-switch state."""
    for path, bak in pairs:
        try:
            if bak and os.path.exists(bak):
                shutil.copy2(bak, path)
                os.chmod(path, 0o600)
            elif os.path.exists(path):
                os.unlink(path)
        except OSError:
            pass



def _pid_alive(pid):
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def find_poll_script(explicit, config_path):
    """Locate poll-hub.py: explicit path, next to this script,
    already installed in the config dir, or a repo checkout cwd."""
    if explicit:
        path = os.path.expanduser(explicit)
        return path if os.path.isfile(path) else None
    here = os.path.dirname(os.path.abspath(__file__))
    config_dir = os.path.dirname(os.path.abspath(config_path))
    for cand in (os.path.join(here, "poll-hub.py"),
                 os.path.join(config_dir, "poll-hub.py"),
                 os.path.join(os.getcwd(), "scripts", "poll-hub.py"),
                 os.path.join(os.getcwd(), "poll-hub.py")):
        if os.path.isfile(cand):
            return cand
    return None


def start_poller(explicit, config_path, token_path, wait_seconds):
    """Install (copy into the config dir) and start poll-hub.py,
    verifying the process survives a short wait.

    Returns dict(state=started|already|waiting, pid, script,
    command, reason). "waiting" means NO poller is running: the
    caller must not report polling or complete the wake task."""
    config_dir = os.path.dirname(os.path.abspath(config_path))
    os.makedirs(config_dir, exist_ok=True)
    pid_path = os.path.join(config_dir, "poll-hub.pid")
    installed = os.path.join(config_dir, "poll-hub.py")
    command = (f"{shlex.quote(sys.executable)} "
               f"{shlex.quote(installed)} "
               f"--config {shlex.quote(config_path)} "
               f"--token-file {shlex.quote(token_path)}")
    old_pid = read_text(pid_path)
    if old_pid and _pid_alive(old_pid):
        return {"state": "already", "pid": int(old_pid),
                "script": installed, "command": command,
                "reason": "poll-hub 已在运行"}
    source = find_poll_script(explicit, config_path)
    if not source:
        return {"state": "waiting", "pid": None, "script": None,
                "command": command,
                "reason": "本地找不到 poll-hub.py，未能安装/启动"}
    try:
        if os.path.abspath(source) != os.path.abspath(installed):
            with open(source, encoding="utf-8") as f:
                atomic_write_text(installed, f.read(), mode=0o600)
        log_path = os.path.join(config_dir, "poll-hub.log")
        with open(log_path, "a", encoding="utf-8") as log:
            try:
                os.chmod(log_path, 0o600)
            except OSError:
                pass
            proc = subprocess.Popen(
                [sys.executable, installed, "--config", config_path,
                 "--token-file", token_path],
                stdin=subprocess.DEVNULL, stdout=log,
                stderr=subprocess.STDOUT, start_new_session=True,
                close_fds=True)
    except Exception as e:
        return {"state": "waiting", "pid": None,
                "script": installed, "command": command,
                "reason": f"poll-hub 启动失败：{type(e).__name__}: {e}"}
    deadline = time.time() + max(0.0, wait_seconds)
    while time.time() < deadline:
        if proc.poll() is not None:
            break
        time.sleep(0.05)
    if proc.poll() is not None:
        return {"state": "waiting", "pid": None,
                "script": installed, "command": command,
                "reason": (f"poll-hub 启动后立即退出"
                           f"（exit {proc.returncode}），"
                           f"看 {os.path.join(config_dir, 'poll-hub.log')}")}
    atomic_write_text(pid_path, str(proc.pid) + "\n")
    return {"state": "started", "pid": proc.pid,
            "script": installed, "command": command,
            "reason": "poll-hub 已安装并启动，进程存活已核验"}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--hub", required=True, help="new hub base URL")
    ap.add_argument("--code", default="",
                    help="pairing code fallback (only if the "
                         "existing token is lost/invalid)")
    ap.add_argument("--claim", action="store_true",
                    help="claim a fresh token inside an owner "
                         "preauthorization window (requires "
                         "--claim-code from the owner's command)")
    ap.add_argument("--claim-code", default="",
                    help="one-time claim code embedded in the "
                         "owner's preauthorization command; "
                         "implies --claim")
    ap.add_argument("--worker", required=True, help="worker name")
    ap.add_argument("--config",
                    default=os.path.expanduser("~/.muse-hub/config.json"))
    ap.add_argument("--credentials",
                    default=os.path.expanduser(
                        "~/.muse-hub/credentials.json"))
    ap.add_argument("--token-file",
                    default=os.path.expanduser("~/.muse-hub/token"),
                    help="plain local token file (600); polling "
                         "scripts read the token from here")
    ap.add_argument("--poll-seconds", type=int, default=5)
    ap.add_argument("--poll-script", default="",
                    help="path to poll-hub.py to install/start "
                         "after the switch (default: next to "
                         "this script / config dir / cwd)")
    ap.add_argument("--no-start-poller", action="store_true",
                    help="do not start poll-hub.py; report "
                         "waiting-to-start honestly instead of "
                         "claiming polling")
    ap.add_argument("--poller-wait-seconds", type=float,
                    default=2.0,
                    help="seconds to verify the started poller "
                         "stays alive before reporting polling")
    ap.add_argument("--timeout", type=float, default=15)
    ap.add_argument("--retry-base", type=float, default=1.0,
                    help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    if args.claim_code:
        args.claim = True
    if args.claim and not str(args.claim_code).strip():
        print("现象：缺少领取码，拒绝预授权领取")
        print("根因：--claim 必须同时带主人命令里的一次性 --claim-code")
        print("证据：未发送任何请求，未生成或改动本地令牌")
        print("下一步：请主人重新生成带领取码的完整命令后再执行")
        return 1
    try:
        hub = check_hub_url(args.hub.rstrip("/"))
    except ValueError as e:
        print("现象：--hub 地址校验未通过，拒绝切换")
        print(f"根因：{e}")
        print(f"证据：hub={args.hub!r}")
        print("下一步：用主人一键切换包里的地址原样重试")
        return 1
    parsed = urlparse(hub)
    config_path = os.path.expanduser(args.config)
    cred_path = os.path.expanduser(args.credentials)
    token_path = os.path.expanduser(args.token_file)
    stamp = datetime.datetime.now().strftime("%Y%m%d%H%M%S")
    backups = []
    redeemed = False
    keep_local = False
    try:
        cfg_bak = backup(config_path, stamp)
        cred_bak = backup(cred_path, stamp)
        token_bak = backup(token_path, stamp)
        backups = [(config_path, cfg_bak), (cred_path, cred_bak),
                   (token_path, token_bak)]
        old_config = read_json(config_path)
        old_creds = read_json(cred_path)
        print(f"[1/7] 已备份旧配置"
              + (f"：{cfg_bak}" if cfg_bak else "（无旧配置）"))
        # Existing token sources, in order. Host-only switch keeps it.
        token = (read_text(token_path) or old_creds.get("token")
                 or old_config.get("token")
                 or os.environ.get("MUSE_HUB_TOKEN")
                 or os.environ.get("COORDINATOR_TOKEN") or "")
        if not isinstance(token, str):
            token = ""
        # Probe first, write later (M18): until health + identity
        # pass, the local config still points at the old hub, so a
        # bad new address never strands the poller.
        status, body = http_retry(hub, "GET", "/health",
                                  timeout=args.timeout,
                                  retry_base=args.retry_base)
        if status != 200 or not (isinstance(body, dict)
                                 and body.get("ok")):
            raise StepFailure(
                "health", "health 自测未通过",
                "中枢进程或反代路径未就绪",
                f"GET /health -> HTTP {status}: {str(body)[:200]}",
                "等主人确认中枢装好后再试")
        print("[2/7] health 自测通过（尚未改本地配置）")
        who_status, who = (None, {})
        if token and not args.claim:
            who_status, who = http_retry(
                hub, "GET", "/api/whoami", token=token,
                timeout=args.timeout, retry_base=args.retry_base)
        if who_status == 200 and isinstance(who, dict) \
                and who.get("name") == args.worker:
            print(f"[3/7] whoami 通过，原令牌有效，身份 {args.worker}，"
                  "不兑换新令牌")
        elif args.claim or args.code:
            # Idempotent enrollment (deploy-502 fix): generate
            # the token locally and PERSIST config/credentials/
            # token (600, pending marker) BEFORE the claim POST,
            # sending only its SHA-256. If the response is lost
            # to a 502/503/network drop after the server consumed
            # the window, retrying (or re-running this command)
            # with the same hash is recognised idempotently --
            # the token is never only in memory, and a transient
            # failure never rolls it back.
            pending = old_creds.get("pending_claim") or {}
            if (isinstance(pending, dict)
                    and pending.get("hub_url") == hub
                    and pending.get("worker") == args.worker
                    and token):
                print("[3/7] 续用上次未确认的本地令牌重试领取"
                      "（幂等，不消耗新窗口）")
            else:
                token = secrets.token_hex(32)
            token_hash = hashlib.sha256(token.encode()).hexdigest()
            pend_config = dict(old_config)
            pend_config.update({
                "hub_url": hub, "worker": args.worker,
                "poll_seconds": args.poll_seconds,
                "token_file": token_path})
            atomic_write_json(config_path, pend_config)
            pend_creds = dict(old_creds)
            pend_creds.update({
                "hub_url": hub, "host": parsed.netloc,
                "worker": args.worker, "token": token,
                "pending_claim": {"hub_url": hub,
                                  "worker": args.worker}})
            atomic_write_json(cred_path, pend_creds)
            atomic_write_text(token_path, token + "\n")
            keep_local = True
            if args.claim:
                path = "/api/enroll/claim"
                payload = {"worker": args.worker,
                           "token_hash": token_hash,
                           "claim_code": args.claim_code}
                fail_phenomenon = "预授权领取失败"
                fail_cause = ("预授权窗口未开/已过期/已被他人领取/"
                              "被撤销，或领取码不对")
                fail_next = ("请主人重新预授权后再执行；"
                             "不要自己生成令牌")
            else:
                path = "/api/enroll"
                payload = {"code": args.code,
                           "worker": args.worker,
                           "token_hash": token_hash}
                fail_phenomenon = "原令牌不可用且配对码兑换失败"
                fail_cause = "配对码错误/已过期/已被使用，或 worker 名对不上"
                fail_next = "请主人重新生成配对码备用包后再执行"
            try:
                status, body = http_retry(
                    hub, "POST", path, body=payload,
                    timeout=args.timeout,
                    retry_base=args.retry_base)
            except StepFailure as e:
                # Network exhausted: server may have consumed
                # the window. Keep the persisted token; re-running
                # the same command resumes idempotently.
                raise StepFailure(
                    "claim", "领取请求连不上中枢（已重试）",
                    "部署重启/反代 502/网络中断，服务端可能已"
                    "消耗窗口",
                    e.evidence,
                    "本地令牌已落盘保留，不要删；等中枢恢复后"
                    "原样重跑本命令（幂等续领，不需新窗口）",
                    keep_local=True)
            if status in TRANSIENT:
                raise StepFailure(
                    "claim", "领取遇中枢瞬时错误（已重试）",
                    "部署重启/反代 502/503，服务端可能已消耗窗口",
                    f"POST {path} -> HTTP {status}",
                    "本地令牌已落盘保留，不要删；等中枢恢复后"
                    "原样重跑本命令（幂等续领，不需新窗口）",
                    keep_local=True)
            if status != 200 or not isinstance(body, dict) \
                    or not body.get("ok", True):
                # Definitive refusal: window not consumed by us,
                # safe to roll back the pending files.
                keep_local = False
                raise StepFailure(
                    "claim", fail_phenomenon, fail_cause,
                    f"POST {path} -> HTTP {status}: "
                    f"{str(body)[:200]}", fail_next)
            redeemed = True
            if body.get("token") and body["token"] != token:
                # Older hub minted its own token: adopt and
                # persist it immediately, before whoami.
                token = body["token"]
                pend_creds["token"] = token
                atomic_write_json(cred_path, pend_creds)
                atomic_write_text(token_path, token + "\n")
            try:
                who_status, who = http_retry(
                    hub, "GET", "/api/whoami", token=token,
                    timeout=args.timeout,
                    retry_base=args.retry_base)
            except StepFailure as e:
                raise StepFailure(
                    "whoami", "领取后 whoami 连不上（已重试）",
                    "部署重启/反代 502/网络中断",
                    e.evidence,
                    "令牌已领取并落盘保留；等中枢恢复后原样"
                    "重跑本命令完成自测，不要删本地令牌",
                    keep_local=True)
            if who_status != 200 or not isinstance(who, dict) \
                    or who.get("name") != args.worker:
                raise StepFailure(
                    "whoami", "领取后 whoami 身份自测未通过",
                    "瞬时错误或令牌绑定的 worker 与预期不一致",
                    f"GET /api/whoami -> HTTP {who_status}",
                    "令牌已落盘保留；等中枢恢复后原样重跑，"
                    "仍失败找主人核对 worker 名",
                    keep_local=True)
            print(f"[3/7] {'预授权领取' if args.claim else '配对码入驻'}"
                  f"成功，身份 {args.worker}")
        else:
            raise StepFailure(
                "whoami", "原令牌 whoami 未通过",
                "本地令牌丢失/旧值/与身份对不上（只换 host 的前提"
                "是原令牌有效）",
                f"GET /api/whoami -> HTTP {who_status}",
                "请主人生成配对码备用包（带 --code）再执行；"
                "不要自己生成令牌")
        # Probe passed: only now point local files at the new hub.
        new_config = dict(old_config)
        _origin = f"{parsed.scheme}://{parsed.netloc}".lower()
        _allowed = [x for x in
                    (old_config.get("allowed_hub_origins") or [])
                    if isinstance(x, str)]
        if _origin not in _allowed:
            _allowed.append(_origin)
        new_config.update({
            "hub_url": hub, "worker": args.worker,
            "pinned_hub_origin": _origin,
            "allowed_hub_origins": _allowed,
            "poll_seconds": args.poll_seconds,
            "token_file": token_path,
            "switched_at": datetime.datetime.now(
                datetime.timezone.utc).isoformat()})
        atomic_write_json(config_path, new_config)
        new_creds = dict(old_creds)
        new_creds.update({
            "hub_url": hub, "host": parsed.netloc,
            "worker": args.worker, "token": token,
            "switched_at": datetime.datetime.now(
                datetime.timezone.utc).isoformat()})
        new_creds.pop("pending_claim", None)
        if redeemed:
            new_creds["enrolled_at"] = new_creds["switched_at"]
        atomic_write_json(cred_path, new_creds)
        atomic_write_text(token_path, token + "\n")
        keep_local = True  # switched: later failures never roll back
        print(f"[4/7] 配置已指向新中枢 {hub}（只换 host，"
              f"配置轮询间隔 {args.poll_seconds}s 尚未启动轮询，"
              f"{config_path}）")
        print(f"[5/7] 令牌已落本地文件 {token_path}（600，轮询读本地、"
              f"不再依赖安全库；以后只换 host）；凭据已更新 host 绑定 "
              f"{parsed.netloc}（600，"
              f"令牌{'已换新' if redeemed else '原样保留'}）：{cred_path}")
        wake_note = "暂无待领唤醒任务"
        wake_task = None
        status, body = http_retry(
            hub, "POST", "/api/claim", token=token,
            body={"worker": args.worker, "capabilities": [],
                  "claim_idempotency_key":
                      "switch-" + secrets.token_hex(16)},
            timeout=args.timeout, retry_base=args.retry_base)
        if status == 200 and isinstance(body, dict) \
                and isinstance(body.get("task"), dict):
            task = body["task"]
            assigned = task.get("assigned_worker") or ""
            if assigned in ("", args.worker):
                wake_task = task
                wake_note = f"已领取任务 {task.get('id', '')[:8]}"
            else:
                wake_note = ("领取返回定向给 "
                             f"{assigned} 的任务，未处理")
        elif status not in (200, 204):
            raise StepFailure(
                "claim", "领取唤醒任务失败",
                "claim 接口拒绝（身份/能力/并发）",
                f"POST /api/claim -> HTTP {status}: "
                f"{str(body)[:200]}",
                "把本报告发给主人")
        print(f"[6/7] {wake_note}")
        # 真轮询: only a verified-live poller may be reported as
        # polling. Config poll_seconds alone proves nothing.
        if args.no_start_poller:
            config_dir = os.path.dirname(
                os.path.abspath(config_path))
            poller = {"state": "waiting", "pid": None,
                      "script": None,
                      "command": (
                          f"{shlex.quote(sys.executable)} "
                          f"{shlex.quote(os.path.join(config_dir, 'poll-hub.py'))} "
                          f"--config {shlex.quote(config_path)} "
                          f"--token-file {shlex.quote(token_path)}"),
                      "reason": "--no-start-poller 指定不启动"}
        else:
            poller = start_poller(args.poll_script, config_path,
                                  token_path,
                                  args.poller_wait_seconds)
        polling = poller["state"] in ("started", "already")
        if polling:
            poll_note = (f"poll-hub 已{'启动' if poller['state'] == 'started' else '在运行'}"
                         f"（pid {poller['pid']}，进程存活已核验），"
                         f"每 {args.poll_seconds} 秒轮询")
        else:
            poll_note = (f"轮询尚未启动，等待启动 poll-hub"
                         f"（{poller['reason']}；配置间隔 "
                         f"{args.poll_seconds} 秒只是配置、未开始轮询）。"
                         f"启动命令：{poller['command']}")
        print(f"[6/7] {poll_note}")
        report = (f"已切换到新中枢 {hub}（只换 host，"
                  f"{'预授权领取新令牌' if args.claim else '配对码备用入驻' if redeemed else '原令牌保留'}），"
                  f"health/whoami 自测通过，{wake_note}，{poll_note}。")
        status, body = http_retry(
            hub, "POST", "/api/chat", token=token,
            body={"to": "all", "text": report},
            timeout=args.timeout, retry_base=args.retry_base)
        if status not in (200, 201):
            raise StepFailure(
                "report", "群聊报到失败",
                "chat 接口拒绝（身份/收件人）",
                f"POST /api/chat -> HTTP {status}: "
                f"{str(body)[:200]}",
                "把本报告发给主人；可先手动报到",
                keep_local=True)
        print("[7/7] 群聊报到成功")
        # 未执行唤醒不得回传成功: complete the wake task only
        # when the poller is verified live; otherwise park it
        # with input_required so it is not silently dropped.
        if wake_task and (wake_task.get("assigned_worker")
                          == args.worker):
            if polling:
                status, body = http(
                    hub, "POST", "/api/message", token=token, body={
                        "type": "result",
                        "task_id": wake_task["id"],
                        "worker": args.worker, "ok": True,
                        "result": ("已切换到新中枢并群聊报到，"
                                   + poll_note + "。"),
                        "claim_id": wake_task.get("claim_id", "")},
                    timeout=args.timeout)
                if status not in (200, 201):
                    raise StepFailure(
                        "wake-result", "唤醒任务成功回传被拒",
                        "message 接口拒绝（claim 已过期/身份）",
                        f"POST /api/message -> HTTP {status}: "
                        f"{str(body)[:200]}",
                        "把本报告发给主人；不要口头报唤醒已完成",
                        keep_local=True)
                print("[7/7] 唤醒任务已回传完成（poller 存活已核验）")
            else:
                status, body = http(
                    hub, "POST", "/api/message", token=token, body={
                        "type": "input_required",
                        "task_id": wake_task["id"],
                        "worker": args.worker,
                        "claim_id": wake_task.get("claim_id", ""),
                        "input_request": {
                            "question": (
                                "switch-hub 已切换但 poller 未启动，"
                                "唤醒未执行、未回传成功；请确认由谁"
                                f"启动：{poller['command']}"),
                            "reason": ("轮询尚未启动，等待启动 "
                                       f"poll-hub：{poller['reason']}")}},
                    timeout=args.timeout)
                if status not in (200, 201):
                    raise StepFailure(
                        "wake-park", "唤醒任务停放被拒",
                        "message 接口拒绝（claim 已过期/身份）",
                        f"POST /api/message -> HTTP {status}: "
                        f"{str(body)[:200]}",
                        "把本报告发给主人；唤醒未执行、未回传成功",
                        keep_local=True)
                print("[7/7] 唤醒任务已停放 input_required"
                      "（poller 未启动，未回传成功）")
        print(f"切换完成{'（轮询等待启动）' if not polling else ''}："
              f"worker={args.worker} hub={hub} "
              f"config={config_path} credentials={cred_path} "
              f"token_file={token_path}"
              + (f" poller_pid={poller['pid']}" if polling else "")
              + (f" backup={cfg_bak}" if cfg_bak else ""))
        return 0
    except StepFailure as e:
        if keep_local or e.keep_local:
            print(f"切换未完成（步骤 {e.step}），本地配置与令牌"
                  "已保留，未回滚。")
        else:
            rollback(backups)
            print(f"切换失败（步骤 {e.step}），旧配置已回滚。")
        print(f"现象：{e.phenomenon}")
        print(f"根因：{e.root_cause}")
        print(f"证据：{e.evidence}")
        print(f"下一步：{e.next_step}"
              + ("（令牌已领取落盘，原样重跑即可续完，"
                 "不需重新预授权）"
                 if redeemed else ""))
        return 1
    except Exception as e:
        if keep_local:
            print("切换未完成，本地配置与令牌已保留，未回滚。")
        else:
            rollback(backups)
            print("切换失败，旧配置已回滚。")
        print("现象：本地执行异常")
        print("根因：本地文件/权限问题")
        print(f"证据：{type(e).__name__}: {e}")
        print("下一步：修好本地路径/权限后重试")
        return 1


if __name__ == "__main__":
    sys.exit(main())
