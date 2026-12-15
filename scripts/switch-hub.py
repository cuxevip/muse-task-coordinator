#!/usr/bin/env python3
"""One-click hub switch for a worker (v0.7.49, stdlib only).

  python3 switch-hub.py --hub https://hub.example.com/muse \
      --worker muse-2 [--code XXXX-XXXX]

Default is host-only: the existing token is kept as-is and only
the hub address changes. Steps: back up -> point config at the
new hub -> health + whoami with the existing token -> update the
credential host binding (token unchanged) -> claim wake task ->
group-chat report. A pairing code (--code) is only a fallback
for a lost/invalid token (whoami 401): then it is redeemed for
a fresh token. Any failure rolls back and prints the
four-element report; exit code 1.

Paths are parameters: --config (default ~/.muse-hub/config.json),
--credentials (default ~/.muse-hub/credentials.json) and
--token-file (default ~/.muse-hub/token, plain token, mode 600).
The token always lands in the local token file so polling scripts
read it locally instead of depending on a credential vault; future
hub moves then only change the host.
"""
import argparse
import datetime
import json
import os
import shutil
import sys
import urllib.error
import urllib.request
from urllib.parse import urlparse

UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")


class StepFailure(Exception):
    def __init__(self, step, phenomenon, root_cause, evidence, next_step):
        super().__init__(phenomenon)
        self.step = step
        self.phenomenon = phenomenon
        self.root_cause = root_cause
        self.evidence = evidence
        self.next_step = next_step


def http(hub, method, path, token=None, body=None, timeout=15):
    """-> (status, parsed_json_or_text). Never raises for HTTP errors."""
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
            raw = resp.read()
            status = resp.status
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
        return status, raw.decode("utf-8", "replace")[:300]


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


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--hub", required=True, help="new hub base URL")
    ap.add_argument("--code", default="",
                    help="pairing code fallback (only if the "
                         "existing token is lost/invalid)")
    ap.add_argument("--claim", action="store_true",
                    help="claim a fresh token inside an owner "
                         "preauthorization window (no code)")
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
    ap.add_argument("--poll-seconds", type=int, default=60)
    ap.add_argument("--timeout", type=float, default=15)
    args = ap.parse_args(argv)
    hub = args.hub.rstrip("/")
    parsed = urlparse(hub)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        print("现象：--hub 不是 http(s) 地址")
        print("根因：参数错误")
        print(f"证据：hub={hub!r}")
        print("下一步：用主人一键切换包里的地址原样重试")
        return 1
    config_path = os.path.expanduser(args.config)
    cred_path = os.path.expanduser(args.credentials)
    token_path = os.path.expanduser(args.token_file)
    stamp = datetime.datetime.now().strftime("%Y%m%d%H%M%S")
    backups = []
    redeemed = False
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
        new_config = dict(old_config)
        new_config.update({
            "hub_url": hub, "worker": args.worker,
            "poll_seconds": args.poll_seconds,
            "token_file": token_path,
            "switched_at": datetime.datetime.now(
                datetime.timezone.utc).isoformat()})
        atomic_write_json(config_path, new_config)
        print(f"[2/7] 配置已指向新中枢 {hub}（只换 host，令牌原样保留），"
              f"轮询间隔 {args.poll_seconds}s（{config_path}）")
        status, body = http(hub, "GET", "/health",
                            timeout=args.timeout)
        if status != 200 or not (isinstance(body, dict)
                                 and body.get("ok")):
            raise StepFailure(
                "health", "health 自测未通过",
                "中枢进程或反代路径未就绪",
                f"GET /health -> HTTP {status}: {str(body)[:200]}",
                "等主人确认中枢装好后再试")
        print("[3/7] health 自测通过")
        who_status, who = (None, {})
        if token and not args.claim:
            who_status, who = http(hub, "GET", "/api/whoami",
                                   token=token, timeout=args.timeout)
        if who_status == 200 and isinstance(who, dict) \
                and who.get("name") == args.worker:
            print(f"[4/7] whoami 通过，原令牌有效，身份 {args.worker}，"
                  "不兑换新令牌")
        elif args.claim:
            # Preauthorized claim: no code delivered anywhere; the
            # owner opened a one-time window for this worker name.
            status, body = http(hub, "POST", "/api/enroll/claim",
                                body={"worker": args.worker},
                                timeout=args.timeout)
            if status != 200 or not isinstance(body, dict) \
                    or not body.get("token"):
                raise StepFailure(
                    "claim", "预授权领取失败",
                    "预授权窗口未开/已过期/已领取/被撤销",
                    f"POST /api/enroll/claim -> HTTP {status}: "
                    f"{str(body)[:200]}",
                    "请主人重新预授权后再执行；不要自己生成令牌")
            redeemed = True
            token = body["token"]
            who_status, who = http(hub, "GET", "/api/whoami",
                                   token=token, timeout=args.timeout)
            if who_status != 200 or not isinstance(who, dict) \
                    or who.get("name") != args.worker:
                raise StepFailure(
                    "whoami", "领取后 whoami 身份自测未通过",
                    "令牌绑定的 worker 与预期不一致",
                    f"GET /api/whoami -> HTTP {who_status}",
                    "停下找主人核对 worker 名")
            print(f"[4/7] 预授权领取成功，身份 {args.worker}")
        elif args.code:
            # Fallback only: token lost/invalid -> redeem pairing code.
            status, body = http(hub, "POST", "/api/enroll", body={
                "code": args.code, "worker": args.worker},
                timeout=args.timeout)
            if status != 200 or not isinstance(body, dict) \
                    or not body.get("token"):
                raise StepFailure(
                    "redeem", "原令牌不可用且配对码兑换失败",
                    "配对码错误/已过期/已被使用，或 worker 名对不上",
                    f"POST /api/enroll -> HTTP {status}: "
                    f"{str(body)[:200]}",
                    "请主人重新生成配对码备用包后再执行")
            redeemed = True
            token = body["token"]
            who_status, who = http(hub, "GET", "/api/whoami",
                                   token=token, timeout=args.timeout)
            if who_status != 200 or not isinstance(who, dict) \
                    or who.get("name") != args.worker:
                raise StepFailure(
                    "whoami", "兑换后 whoami 身份自测未通过",
                    "令牌绑定的 worker 与预期不一致",
                    f"GET /api/whoami -> HTTP {who_status}",
                    "停下找主人核对 worker 名")
            print(f"[4/7] 原令牌不可用，已用配对码备用入驻，"
                  f"身份 {args.worker}")
        else:
            raise StepFailure(
                "whoami", "原令牌 whoami 未通过",
                "本地令牌丢失/旧值/与身份对不上（只换 host 的前提"
                "是原令牌有效）",
                f"GET /api/whoami -> HTTP {who_status}",
                "请主人生成配对码备用包（带 --code）再执行；"
                "不要自己生成令牌")
        new_creds = dict(old_creds)
        new_creds.update({
            "hub_url": hub, "host": parsed.netloc,
            "worker": args.worker, "token": token,
            "switched_at": datetime.datetime.now(
                datetime.timezone.utc).isoformat()})
        if redeemed:
            new_creds["enrolled_at"] = new_creds["switched_at"]
        atomic_write_json(cred_path, new_creds)
        atomic_write_text(token_path, token + "\n")
        print(f"[5/7] 令牌已落本地文件 {token_path}（600，轮询读本地、"
              f"不再依赖安全库；以后只换 host）；凭据已更新 host 绑定 "
              f"{parsed.netloc}（600，"
              f"令牌{'已换新' if redeemed else '原样保留'}）：{cred_path}")
        wake_note = "暂无待领唤醒任务"
        wake_task = None
        status, body = http(hub, "POST", "/api/claim", token=token,
                            body={"worker": args.worker,
                                  "capabilities": []},
                            timeout=args.timeout)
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
        report = (f"已切换到新中枢 {hub}（只换 host，"
                  f"{'预授权领取新令牌' if args.claim else '配对码备用入驻' if redeemed else '原令牌保留'}），"
                  f"health/whoami 自测通过，{wake_note}，"
                  f"开始每 {args.poll_seconds} 秒轮询。")
        status, body = http(hub, "POST", "/api/chat", token=token,
                            body={"to": "all", "text": report},
                            timeout=args.timeout)
        if status not in (200, 201):
            raise StepFailure(
                "report", "群聊报到失败",
                "chat 接口拒绝（身份/收件人）",
                f"POST /api/chat -> HTTP {status}: "
                f"{str(body)[:200]}",
                "把本报告发给主人；可先手动报到")
        if wake_task and (wake_task.get("assigned_worker")
                          == args.worker):
            http(hub, "POST", "/api/message", token=token, body={
                "type": "result", "task_id": wake_task["id"],
                "worker": args.worker, "ok": True,
                "result": "已切换到新中枢并群聊报到，开始每 "
                          f"{args.poll_seconds} 秒轮询。",
                "claim_id": wake_task.get("claim_id", "")},
                timeout=args.timeout)
        print("[7/7] 群聊报到成功")
        print(f"切换完成：worker={args.worker} hub={hub} "
              f"config={config_path} credentials={cred_path} "
              f"token_file={token_path}"
              + (f" backup={cfg_bak}" if cfg_bak else ""))
        return 0
    except StepFailure as e:
        rollback(backups)
        print(f"切换失败（步骤 {e.step}），旧配置已回滚。")
        print(f"现象：{e.phenomenon}")
        print(f"根因：{e.root_cause}")
        print(f"证据：{e.evidence}")
        print(f"下一步：{e.next_step}"
              + ("（预授权已消耗，重新切换须主人重新预授权）"
                 if redeemed and args.claim else
                 "（配对码已消耗，重新切换必须用新码）"
                 if redeemed else ""))
        return 1
    except Exception as e:
        rollback(backups)
        print("切换失败，旧配置已回滚。")
        print("现象：本地执行异常")
        print("根因：本地文件/权限问题")
        print(f"证据：{type(e).__name__}: {e}")
        print("下一步：修好本地路径/权限后重试")
        return 1


if __name__ == "__main__":
    sys.exit(main())
