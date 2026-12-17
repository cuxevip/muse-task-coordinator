#!/bin/sh
# Muse Task Coordinator — 安装完成弹出快速添加新 Muse 命令。
#
# 为每个名字先调本机 API 开预授权窗口（主人令牌），拿到一次性
# 领取码 claim_code 后再打印一条命令；把命令发给对应 Muse
# 粘贴执行即入驻（一步到位）。预授权失败（或响应里没有合法
# claim_code）绝不打印可用命令，只明说失败——无码领取已被关闭，
# 打印一条注定失败/可被冒领的命令没有意义。
#
# 安全（H6/M16）：worker 名单本地严格校验（正则 + 保留名），
# 非法整批拒绝、不打印任何命令；MUSE_HUB_URL 同 switch-hub 的
# check_hub_url 规则校验（https、http 仅回环、无 userinfo/
# query/fragment、LDH/IP host、路径白名单）；打印命令的每个
# 插值都做 shell 单引号引用；主人令牌只发往校验过的本机回环
# API 地址，请求禁重定向、禁代理 env。
#
# 环境变量：
# MUSE_HUB_URL=https://hub.example.com/muse 对外中枢地址（必填）
# MUSE_QUICK_ADD="muse-1 muse-2" 显式名单（优先）
# MUSE_QUICK_ADD_COUNT=3 数量 0-20（默认 3，
# 0=不生成；交互终端
# 未设时会问）
# MUSE_QUICK_ADD_TTL=30 预授权窗口分钟数
# MUSE_OWNER_TOKEN=... 主人令牌（或从
# MUSE_ENV_FILE=/etc/muse-coordinator.env env 文件读
# COORDINATOR_OWNER_TOKEN）
# MUSE_HUB_LOCAL=http://127.0.0.1:9529 本机 API 地址（只许回环）
# MUSE_QUICK_ADD_DRY_RUN=1 只打印不调 API（测试，领取码为占位符）
# MUSE_QUICK_ADD_API_CMD="..." 自定义预授权命令
# （测试桩，参数为名字，stdout 须输出含 claim_code 的 JSON
# 或裸领取码）
set -u
set -f  # 名单分词时禁止 glob 展开（名字含 * 不能变成文件名）

HUB_URL="${MUSE_HUB_URL:-}"
TTL="${MUSE_QUICK_ADD_TTL:-30}"
case "$TTL" in *[!0-9]*|"") TTL=30;; esac
[ "$TTL" -ge 1 ] && [ "$TTL" -le 1440 ] || TTL=30

if [ -z "$HUB_URL" ]; then
echo "未设置 MUSE_HUB_URL，跳过快速添加命令生成" >&2
exit 0
fi
HUB_URL="$(printf '%s' "$HUB_URL" | sed 's:/*$::')"

# ---- 地址校验（与 scripts/switch-hub.py check_hub_url 同规则）----
# $1=url $2=hub|local；hub=对外地址，local=本机 API（只许回环）。
# 校验通过把规范化地址打到 stdout，失败退出非 0。
check_url() {
CHECK_URL="$1" CHECK_KIND="$2" python3 - <<'PYEOF'
import ipaddress, os, re, sys
from urllib.parse import urlparse
url, kind = os.environ["CHECK_URL"], os.environ["CHECK_KIND"]
def fail(msg):
    print(f"地址校验未通过：{msg}", file=sys.stderr)
    raise SystemExit(1)
if not url or len(url) > 512:
    fail("为空或过长")
if any(ord(c) <= 0x20 or ord(c) == 0x7F for c in url):
    fail("含空白/控制字符")
if "?" in url or "#" in url:
    fail("不许带 query/fragment")
p = urlparse(url)
if p.scheme not in ("http", "https"):
    fail("只许 https（http 仅限本机回环）")
if p.username or p.password or "@" in p.netloc:
    fail("不许带 userinfo（user:pass@）")
host = p.hostname
if not host or "%" in host:
    fail("缺少合法 host")
try:
    port = p.port
except ValueError:
    fail("端口非法")
if port is not None and not 1 <= port <= 65535:
    fail("端口超出 1-65535")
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
    label_re = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    if len(name) > 253 or not all(
            re.fullmatch(label_re, x) for x in labels):
        fail("host 不是合法 LDH 域名")
    if all(x.isdigit() for x in labels):
        fail("host 是非法 IP 形式")
    loopback = name.lower() == "localhost"
    host_part = host
if kind == "local" and not loopback:
    fail("主人令牌只发往本机回环 API 地址（127.0.0.1/localhost/::1）")
if p.scheme == "http" and not loopback:
    fail("公网地址只许 https（http 仅限 loopback/localhost）")
netloc = host_part + (f":{port}" if port is not None else "")
if p.netloc.lower() != netloc.lower():
    fail("authority 部分非法")
path = p.path.rstrip("/")
if path:
    if not path.startswith("/") or "//" in path:
        fail("路径非法")
    for seg in path[1:].split("/"):
        if seg in (".", "..") or not re.fullmatch(
                r"[A-Za-z0-9._~-]+", seg):
            fail("路径含非法字符段")
print(f"{p.scheme}://{netloc}{path}")
PYEOF
}
if ! HUB_URL="$(check_url "$HUB_URL" hub)"; then
echo "MUSE_HUB_URL 非法，拒绝生成快速添加命令（未打印任何命令）" >&2
exit 1
fi

# shell 单引号引用：打印命令的每个插值都走这里。
sq() {
printf "'%s'" "$(printf '%s' "$1" | sed "s/'/'\\\\''/g")"
}

# worker 名严格校验：^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$ 且非保留名。
valid_worker() {
case "$1" in
""|*[!A-Za-z0-9._-]*) return 1;;
[!A-Za-z0-9]*) return 1;;
esac
[ "${#1}" -le 64 ] || return 1
_lower="$(printf '%s' "$1" | tr 'A-Z' 'a-z')"
case "$_lower" in owner|all|system) return 1;; esac
return 0
}
# claim_code 字符集校验（内嵌进命令前最后一道）。
valid_claim_code() {
case "$1" in
""|*[!A-Za-z0-9._~-]*|[!A-Za-z0-9]*) return 1;;
esac
[ "${#1}" -ge 4 ] && [ "${#1}" -le 128 ]
}

# ---- 名单解析：显式名单 > 数量 > 交互问 > 默认 3 ----
NAMES="${MUSE_QUICK_ADD:-}"
if [ -z "$NAMES" ]; then
COUNT="${MUSE_QUICK_ADD_COUNT:-}"
if [ -z "$COUNT" ] && [ -t 0 ]; then
_try=0
while [ "$_try" -lt 3 ]; do
printf '要添加几个新 Muse？（默认 3，0=不生成，最多 20）：'
read -r COUNT || COUNT=""
[ -z "$COUNT" ] && COUNT=3
case "$COUNT" in
*[!0-9]*) echo "请输入 0-20 的整数" >&2; COUNT=""; _try=$((_try+1));;
*) if [ "$COUNT" -le 20 ]; then break; fi
echo "最多 20 个" >&2; COUNT=""; _try=$((_try+1));;
esac
done
if [ -z "$COUNT" ]; then
echo "输入无效，回落默认 3 个" >&2; COUNT=3
fi
fi
[ -z "$COUNT" ] && COUNT=3
case "$COUNT" in
*[!0-9]*)
echo "MUSE_QUICK_ADD_COUNT=$COUNT 非法，回落默认 3" >&2; COUNT=3;;
esac
if [ "$COUNT" -gt 20 ]; then
echo "MUSE_QUICK_ADD_COUNT=$COUNT 超过上限 20，按 20 生成" >&2
COUNT=20
fi
if [ "$COUNT" -eq 0 ]; then
echo "快速添加：数量 0，不生成命令（后期去看板「添加新 Muse」随时加）"
exit 0
fi
i=1
while [ "$i" -le "$COUNT" ]; do
NAMES="$NAMES muse-$i"; i=$((i+1))
done
fi

# 名单整批先校验：任一非法 -> 报错退出，不调 API、不打印命令。
for name in $NAMES; do
if ! valid_worker "$name"; then
echo "worker 名非法（须 ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}\$ 且非保留名 owner/all/system）：$name" >&2
echo "拒绝生成快速添加命令（未打印任何命令、未开预授权）" >&2
exit 1
fi
done

# ---- 主人令牌（不打印）----
OWNER_TOKEN="${MUSE_OWNER_TOKEN:-${COORDINATOR_OWNER_TOKEN:-}}"
if [ -z "$OWNER_TOKEN" ]; then
_env_file="${MUSE_ENV_FILE:-/etc/muse-coordinator.env}"
if [ -f "$_env_file" ]; then
OWNER_TOKEN="$(sed -n 's/^COORDINATOR_OWNER_TOKEN=//p' \
"$_env_file" | head -n 1)"
fi
fi
HUB_LOCAL="${MUSE_HUB_LOCAL:-http://127.0.0.1:9529}"
HUB_LOCAL="$(printf '%s' "$HUB_LOCAL" | sed 's:/*$::')"
# 真要带主人令牌调 API 时，本机地址先校验（只许回环）；校验
# 不过整批拒绝，令牌绝不发往未校验地址。
if [ "${MUSE_QUICK_ADD_DRY_RUN:-}" != "1" ] \
   && [ -z "${MUSE_QUICK_ADD_API_CMD:-}" ]; then
if ! HUB_LOCAL="$(check_url "$HUB_LOCAL" local)"; then
echo "MUSE_HUB_LOCAL 非法，拒绝把主人令牌发往该地址（未打印任何命令）" >&2
exit 1
fi
fi

# 从预授权响应里取 claim_code：JSON 的 claim_code 字段，或裸码。
extract_claim_code() {
printf '%s' "$1" | python3 -c '
import json, sys
raw = sys.stdin.read(65536).strip()
try:
    data = json.loads(raw)
except Exception:
    data = None
if isinstance(data, dict) and isinstance(data.get("claim_code"), str):
    print(data["claim_code"])
elif raw and all(c.isalnum() or c in "._~-" for c in raw):
    print(raw)
' 2>/dev/null
}

CLAIM_CODE=""
preauthorize() { # $1=worker -> 0 成功且 CLAIM_CODE 已填
CLAIM_CODE=""
if [ "${MUSE_QUICK_ADD_DRY_RUN:-}" = "1" ]; then
CLAIM_CODE="DRY-RUN-NOT-A-REAL-CODE"
return 0
fi
if [ -n "${MUSE_QUICK_ADD_API_CMD:-}" ]; then
_out="$(sh -c "$MUSE_QUICK_ADD_API_CMD \"\$@\"" muse-preauth "$1" \
2>/dev/null)" || return 1
CLAIM_CODE="$(extract_claim_code "$_out")"
valid_claim_code "$CLAIM_CODE"
return $?
fi
[ -n "$OWNER_TOKEN" ] || return 1
_out="$(WORKER="$1" TTL="$TTL" HUB_LOCAL="$HUB_LOCAL" \
OWNER_TOKEN="$OWNER_TOKEN" python3 - <<'PYEOF' 2>/dev/null
import json, os, sys, urllib.error, urllib.parse, urllib.request
token = os.environ["OWNER_TOKEN"]
if any(ord(c) <= 0x20 or ord(c) == 0x7F for c in token):
    raise SystemExit(1)  # 令牌含空白/控制字符：拒绝拼进请求头
# Origin 必须与实际请求 Host 同源（本机 API 地址），
# 填对外域名会被服务端跨源校验 403。HUB_LOCAL 已在 shell 层
# 校验为回环地址，这里不再重复信任任何外部输入。
_hub = urllib.parse.urlparse(os.environ["HUB_LOCAL"])
req = urllib.request.Request(
os.environ["HUB_LOCAL"] + "/api/enroll/preauthorize",
method="POST",
data=json.dumps({"worker": os.environ["WORKER"],
"ttl_minutes": int(os.environ["TTL"])}).encode(),
headers={"Content-Type": "application/json",
"Authorization": "Bearer " + token,
"Origin": _hub.scheme + "://" + _hub.netloc,
"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
"(KHTML, like Gecko) Chrome/120.0 Safari/537.36"})
class NoRedirect(urllib.request.HTTPRedirectHandler):
    # 3xx 不跟随：主人令牌不能被重定向带到第二跳。
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise SystemExit(1)
_opener = urllib.request.build_opener(
urllib.request.ProxyHandler({}), NoRedirect())  # 不走代理 env
try:
    with _opener.open(req, timeout=10) as r:
        if r.status not in (200, 201):
            raise SystemExit(1)
        sys.stdout.write(r.read(65536).decode("utf-8", "replace"))
except SystemExit:
    raise
except Exception:
    raise SystemExit(1)
PYEOF
)" || return 1
CLAIM_CODE="$(extract_claim_code "$_out")"
valid_claim_code "$CLAIM_CODE"
}

EXPIRES="$(TTL="$TTL" python3 -c "
import os, time
print(time.strftime('%Y-%m-%d %H:%M',
time.localtime(time.time() + int(os.environ['TTL']) * 60)))" \
2>/dev/null || echo "${TTL} 分钟后")"

echo ""
echo "════════════════════════════════════════════════════════"
echo " 快速添加新 Muse：把对应一条命令发给那个 Muse，"
echo " 它粘贴执行即入驻报到（预授权窗口 ${TTL} 分钟，${EXPIRES} 过期）"
echo "════════════════════════════════════════════════════════"
FAILED=""
for name in $NAMES; do
if preauthorize "$name"; then
echo ""
echo "预授权已开（${EXPIRES} 过期）：$name"
echo "curl -fsSL https://raw.githubusercontent.com/jimu2000/muse-task-coordinator/main/scripts/switch-hub.py -o /tmp/switch-hub.py && curl -fsSL https://raw.githubusercontent.com/jimu2000/muse-task-coordinator/main/scripts/poll-hub.py -o /tmp/poll-hub.py && python3 /tmp/switch-hub.py --hub $(sq "$HUB_URL") --claim --claim-code $(sq "$CLAIM_CODE") --worker $(sq "$name") --poll-script /tmp/poll-hub.py"
else
FAILED="$FAILED $name"
echo ""
echo "预授权失败：$name 未生成可用命令（本机 API 未通/无主人令牌/响应无合法领取码）。先去看板「添加新 Muse」勾预授权生成带领取码的命令，或修好后重跑本脚本；不要把无领取码的旧命令发出去。"
fi
done
echo ""
echo "过期没领：看板「添加新 Muse」填名字重新生成即可；撤销窗口/令牌：看板「管理 Muse」。"
if [ -n "$FAILED" ]; then
echo "注意：以下预授权未开成功、未打印命令：$FAILED" >&2
exit 1
fi
exit 0
