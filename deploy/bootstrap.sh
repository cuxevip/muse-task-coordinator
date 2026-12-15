#!/bin/sh
# Muse Task Coordinator — VPS 一键自动部署 / 更新（Debian/Ubuntu）
#
# 一键安装（在 VPS 上以 root 执行）：
#   curl -fsSLO https://raw.githubusercontent.com/jimu2000/muse-task-coordinator/main/deploy/bootstrap.sh && cat bootstrap.sh && sudo sh bootstrap.sh
# 再次运行同一条命令即为更新（git pull + 重装程序文件 + 重启 + 健康检查），
# 已有令牌与数据库不会被覆盖。
#
# 可选环境变量（配置区）：
#   COORDINATOR_TOKEN=<redacted>   # 预置令牌；不设则首次安装自动生成并只显示一次
#   MUSE_REPO_URL=...               # 仓库地址（默认官方仓库）
#   MUSE_BRANCH=main                # 分支
#   MUSE_COMMIT=<40位SHA>           # 锁定提交（推荐：防分支被改写后 root 执行）
#   MUSE_SRC_DIR=/opt/muse-task-coordinator-src   # 源码检出目录（须 root 所有）
#   MUSE_DOMAIN=hub.example.com   # 对外域名：自动配 nginx 反代子路径 /muse
#                                 # + 自动证书（CF 凭据在场走 DNS-01，
#                                 # 否则 certbot webroot；交互终端未设
#                                 # 时会问，留空=IP 自签回落）
#   MUSE_EMAIL=you@example.com    # certbot 邮箱（交互时可填）
#   CF_API_TOKEN=...              # Cloudflare DNS-01 凭据（可选）
#   MUSE_PATH=/muse               # 反代子路径
#   MUSE_NGINX=off                # 跳过 nginx 自动反代/适配
# 安全提示：先下载脚本看一眼再 sudo 执行，勿 curl | sudo sh 管道直喂；更新时会校验既有
# 检出的远程地址与预期一致，并禁用 git hooks/fsmonitor。
set -eu
umask 022

REPO_URL="${MUSE_REPO_URL:-https://github.com/jimu2000/muse-task-coordinator.git}"
BRANCH="${MUSE_BRANCH:-main}"
COMMIT="${MUSE_COMMIT:-}"
SRC_DIR="${MUSE_SRC_DIR:-/opt/muse-task-coordinator-src}"

# ---- 入口校验 fail-closed（H7）----
# 在 root 检查/装包/克隆之前校验全部外部输入：域名/路径/邮箱/
# IP 会直插 nginx 配置与 cron，分支/仓库地址会进 git 参数，
# 含换行/;}/空格/参数注入一律拒绝退出。纯 sh 实现（此时
# python3 可能还没装）；PUBLIC_IP 的 ipaddress 终检在
# nginx-auto.sh，这里做等价的 IPv4 段校验。
die_invalid() {
  echo "入口校验未通过：$1 $2，拒绝继续（未克隆、未安装）" >&2
  exit 1
}
valid_domain() {
  [ -n "$1" ] && [ "${#1}" -le 253 ] || return 1
  case "$1" in
    *[!A-Za-z0-9.-]*|.*|*.|*..*|-*|*-|*.-*|*-.*) return 1 ;;
  esac
  _vd_oldifs=$IFS; IFS=.; set -f; set -- $1; IFS=$_vd_oldifs; set +f
  for _vd_label in "$@"; do
    [ "${#_vd_label}" -ge 1 ] && [ "${#_vd_label}" -le 63 ] \
      || return 1
  done
  case "${_vd_label}" in *[!0-9]*) : ;; *) return 1 ;; esac
  return 0
}
valid_hub_path() {
  [ "${#1}" -ge 2 ] && [ "${#1}" -le 128 ] || return 1
  case "$1" in /*) : ;; *) return 1 ;; esac
  case "$1" in
    *[!A-Za-z0-9._~/-]*|*//*|*/|*/./*|*/../*|*/.|*/..) return 1 ;;
  esac
  return 0
}
valid_email() {
  [ -n "$1" ] && [ "${#1}" -le 254 ] || return 1
  case "$1" in
    *[!A-Za-z0-9._%+@-]*|*@*@*|@*|*@|.*|*.|*..*) return 1 ;;
  esac
  _ve_local="${1%%@*}"; _ve_dom="${1##*@}"
  [ "${#_ve_local}" -ge 1 ] && [ "${#_ve_local}" -le 64 ] \
    || return 1
  case "$_ve_local" in .*|*.|*..*) return 1 ;; esac
  case "$_ve_dom" in *.*) : ;; *) return 1 ;; esac
  valid_domain "$_ve_dom" || return 1
  case "${_ve_dom##*.}" in *[!A-Za-z]*|?) return 1 ;; esac
  return 0
}
valid_ipv4() {  # 四段十进制 0-255，无前导零，非 0.0.0.0/组播
  case "$1" in *[!0-9.]*|.*|*.|*..*) return 1 ;; esac
  _vi_oldifs=$IFS; IFS=.; set -f; set -- $1; IFS=$_vi_oldifs; set +f
  [ "$#" -eq 4 ] || return 1
  for _vi_octet in "$@"; do
    case "$_vi_octet" in ""|*[!0-9]*|0?*) return 1 ;; esac
    [ "${#_vi_octet}" -le 3 ] && [ "$_vi_octet" -le 255 ] \
      || return 1
  done
  [ "$1" -ge 1 ] && [ "$1" -le 223 ] || return 1
  return 0
}
valid_no_ws() {
  case "$1" in *[[:space:]]*|*[[:cntrl:]]*) return 1 ;; esac
  return 0
}
valid_branch() {  # git 分支名白名单，防参数注入（- 开头等）
  [ -n "$1" ] && [ "${#1}" -le 128 ] || return 1
  case "$1" in
    *[!A-Za-z0-9._/-]*|[!A-Za-z0-9]*|*..*|*//*|*/|*.|*.lock)
      return 1 ;;
  esac
  return 0
}
valid_repo_url() {  # 只许 https/ssh/git@，拒 ext::/file/参数注入
  valid_no_ws "$1" || return 1
  case "$1" in -*|*[\?\#]*) return 1 ;; esac
  case "$1" in
    https://*|ssh://*)
      _vr_rest="${1#*://}"
      _vr_auth="${_vr_rest%%/*}"
      case "$_vr_rest" in */*) : ;; *) return 1 ;; esac
      case "$1" in
        https://*) case "$_vr_auth" in *@*) return 1 ;; esac ;;
        ssh://*)
          case "$_vr_auth" in
            *@*) _vr_user="${_vr_auth%%@*}"
                 _vr_auth="${_vr_auth##*@}"
                 case "$_vr_user" in
                   ""|*[!A-Za-z0-9._-]*) return 1 ;;
                 esac ;;
          esac ;;
      esac
      _vr_host="${_vr_auth%%:*}"
      case "$_vr_auth" in
        *:*)
          _vr_port="${_vr_auth##*:}"
          case "$_vr_port" in ""|*[!0-9]*|0*) return 1 ;; esac
          [ "${#_vr_port}" -le 5 ] && [ "$_vr_port" -le 65535 ] \
            || return 1 ;;
      esac
      valid_domain "$_vr_host" || valid_ipv4 "$_vr_host" \
        || return 1
      case "${_vr_rest#*/}" in
        ""|*[!A-Za-z0-9._~/-]*|*//*) return 1 ;;
      esac
      ;;
    git@*:*)
      _vr_host="${1#git@}"; _vr_host="${_vr_host%%:*}"
      valid_domain "$_vr_host" || valid_ipv4 "$_vr_host" \
        || return 1
      case "${1#*:}" in
        ""|*[!A-Za-z0-9._~/-]*|*//*|/*) return 1 ;;
      esac
      ;;
    *) return 1 ;;
  esac
  return 0
}
valid_src_dir() {  # 绝对路径、字符白名单、非系统目录、至少两级
  [ -n "$1" ] && [ "${#1}" -le 256 ] || return 1
  case "$1" in /*) : ;; *) return 1 ;; esac
  case "$1" in
    *[!A-Za-z0-9._/-]*|*//*|*/|*/../*|*/..) return 1 ;;
    /|/etc|/etc/*|/usr|/usr/*|/bin|/bin/*|/sbin|/sbin/*|\
    /lib|/lib/*|/lib64|/lib64/*|/proc|/proc/*|/sys|/sys/*|\
    /dev|/dev/*|/boot|/boot/*) return 1 ;;
  esac
  case "${1#/}" in */*) : ;; *) return 1 ;; esac
  return 0
}

[ -z "${MUSE_DOMAIN:-}" ] || valid_domain "$MUSE_DOMAIN" \
  || die_invalid "MUSE_DOMAIN" "不是合法 LDH 域名"
if [ -n "${MUSE_PATH:-}" ]; then
  _path="$MUSE_PATH"
  case "$_path" in /*) : ;; *) _path="/$_path" ;; esac
  _path="$(printf '%s' "$_path" | sed 's:/*$::')"
  [ -n "$_path" ] || _path="/muse"
  valid_hub_path "$_path" \
    || die_invalid "MUSE_PATH" "不是合法子路径（段字符 [A-Za-z0-9._~-]）"
  MUSE_PATH="$_path"; export MUSE_PATH
fi
[ -z "${MUSE_EMAIL:-}" ] || valid_email "$MUSE_EMAIL" \
  || die_invalid "MUSE_EMAIL" "不是单行邮箱格式"
[ -z "${CF_EMAIL:-}" ] || valid_email "$CF_EMAIL" \
  || die_invalid "CF_EMAIL" "不是单行邮箱格式"
[ -z "${MUSE_PUBLIC_IP:-}" ] || valid_ipv4 "$MUSE_PUBLIC_IP" \
  || die_invalid "MUSE_PUBLIC_IP" "不是合法 IPv4 地址"
[ -z "${CF_API_TOKEN:-}" ] || valid_no_ws "$CF_API_TOKEN" \
  || die_invalid "CF_API_TOKEN" "含空白/控制字符"
[ -z "${CF_API_KEY:-}" ] || valid_no_ws "$CF_API_KEY" \
  || die_invalid "CF_API_KEY" "含空白/控制字符"
[ -z "${COORDINATOR_TOKEN:-}" ] || valid_no_ws "$COORDINATOR_TOKEN" \
  || die_invalid "COORDINATOR_TOKEN" "含空白/控制字符（令牌不许含换行）"
[ -z "${COORDINATOR_OWNER_TOKEN:-}" ] \
  || valid_no_ws "$COORDINATOR_OWNER_TOKEN" \
  || die_invalid "COORDINATOR_OWNER_TOKEN" "含空白/控制字符（令牌不许含换行）"
valid_branch "$BRANCH" \
  || die_invalid "MUSE_BRANCH" "不是合法分支名"
valid_repo_url "$REPO_URL" \
  || die_invalid "MUSE_REPO_URL" "只许 https://、ssh:// 或 git@host:path 形式"
valid_src_dir "$SRC_DIR" \
  || die_invalid "MUSE_SRC_DIR" "必须是至少两级的绝对路径且不在系统目录下"

if [ "$(id -u)" -ne 0 ]; then
  echo "请以 root 运行：sudo sh bootstrap.sh（先下载并检查脚本，勿管道直喂 root shell）" >&2
  exit 1
fi

# 1) 依赖：git + python3（缺失时用 apt 安装；其他发行版请先自行安装）
missing=""
command -v git >/dev/null 2>&1 || missing="$missing git"
command -v python3 >/dev/null 2>&1 || missing="$missing python3"
if [ -n "$missing" ]; then
  if command -v apt-get >/dev/null 2>&1; then
    echo "安装依赖:$missing"
    apt-get update -qq
    # shellcheck disable=SC2086
    DEBIAN_FRONTEND=noninteractive apt-get install -y -qq $missing ca-certificates
  else
    echo "缺少依赖:$missing，请先用系统包管理器安装后重试" >&2
    exit 1
  fi
fi

# 2) 拉取 / 更新源码（只快进；校验远程、禁用 hooks，防 root 执行被植入代码）
GIT="git -c core.hooksPath=/dev/null -c core.fsmonitor=false"
# MUSE_COMMIT, when given, must be a full 40-hex SHA (prefixes can
# collide / be guessed short); equality is checked after checkout.
case "$COMMIT" in
  "") ;;
  *[!0-9a-f]*)
    echo "MUSE_COMMIT 必须是 40 位小写十六进制完整 SHA" >&2; exit 1;;
  ????????????????????????????????????????) ;;
  *) echo "MUSE_COMMIT 必须是 40 位完整 SHA（当前 ${#COMMIT} 位）" >&2; exit 1;;
esac
if [ -L "$SRC_DIR" ] || [ -L "$SRC_DIR/.git" ]; then
  echo "源码目录 $SRC_DIR 或其 .git 是符号链接，拒绝以 root 执行" >&2
  exit 1
fi
if [ -d "$SRC_DIR/.git" ]; then
  for d in "$SRC_DIR" "$SRC_DIR/.git"; do
    owner="$(stat -c %u "$d" 2>/dev/null || echo x)"
    mode="$(stat -c %a "$d" 2>/dev/null || echo 777)"
    if [ "$owner" != "0" ]; then
      echo "源码目录 $d 不是 root 所有，拒绝以 root 执行其中脚本" >&2
      exit 1
    fi
    # group/other write bit: last two octal digits in {2,3,6,7}
    case "$mode" in
      *[2367]?|*?[2367])
        echo "源码目录 $d 组/其他可写（$mode），拒绝以 root 执行其中脚本" >&2
        exit 1;;
    esac
  done
  remote="$($GIT -C "$SRC_DIR" remote get-url origin 2>/dev/null || echo '')"
  if [ "$remote" != "$REPO_URL" ]; then
    echo "既有检出远程地址不符（$remote != $REPO_URL），拒绝更新" >&2
    exit 1
  fi
  echo "更新源码：$SRC_DIR ($BRANCH)"
  $GIT -C "$SRC_DIR" fetch --quiet origin "$BRANCH"
  if [ -n "$COMMIT" ]; then
    $GIT -C "$SRC_DIR" checkout --quiet "$COMMIT"
  else
    $GIT -C "$SRC_DIR" checkout --quiet "$BRANCH"
    $GIT -C "$SRC_DIR" merge --ff-only --quiet "origin/$BRANCH"
  fi
else
  if [ -e "$SRC_DIR" ]; then
    owner="$(stat -c %u "$SRC_DIR" 2>/dev/null || echo x)"
    if [ "$owner" != "0" ]; then
      echo "源码目录 $SRC_DIR 已存在且不是 root 所有，拒绝克隆进预置目录" >&2
      exit 1
    fi
  fi
  echo "克隆源码：$REPO_URL -> $SRC_DIR ($BRANCH)"
  $GIT clone --quiet --branch "$BRANCH" "$REPO_URL" "$SRC_DIR"
  [ -z "$COMMIT" ] || $GIT -C "$SRC_DIR" checkout --quiet "$COMMIT"
fi
if [ -n "$COMMIT" ]; then
  head="$($GIT -C "$SRC_DIR" rev-parse HEAD)"
  if [ "$head" != "$COMMIT" ]; then
    echo "检出提交 $head 与锁定 $COMMIT 不符，拒绝安装" >&2; exit 1
  fi
fi

# 3) 安装 / 更新服务（生成令牌、写配置、启用并启动、健康检查都在 install.sh）
cd "$SRC_DIR"
COORDINATOR_TOKEN="${COORDINATOR_TOKEN:-}" COORDINATOR_OWNER_TOKEN="${COORDINATOR_OWNER_TOKEN:-}" sh deploy/install.sh

# 4) 访问方式二选一（照搬 M_Bot）：绑定域名 / 用 IP。
# 环境变量优先：MUSE_DOMAIN=域名 或 MUSE_USE_IP=1 预设非交互；
# 交互终端未预设时明确二选一。IP 路线自动探测公网 IP、尝试
# Let's Encrypt IP 证书（lego），失败回落自签。
if [ "${MUSE_NGINX:-auto}" != "off" ] && [ -z "${MUSE_DOMAIN:-}" ] \
   && [ "${MUSE_USE_IP:-}" != "1" ] && [ -t 0 ]; then
  echo "访问方式：1) 绑定域名（自动正式证书）  2) 用 IP（IP 证书/自签回落）"
  printf '请选择 [1/2，默认 1]：'
  read -r _choice || _choice=""
  case "$_choice" in
    2) MUSE_USE_IP=1 ;;
    *) printf '面板域名（如 hub.example.com，留空改用 IP）：'
       read -r MUSE_DOMAIN || MUSE_DOMAIN=""
       if [ -z "$MUSE_DOMAIN" ]; then
         MUSE_USE_IP=1
       elif ! valid_domain "$MUSE_DOMAIN"; then
         echo "入口校验未通过：域名不是合法 LDH 域名，拒绝继续（中枢已安装，修好后带 MUSE_DOMAIN 重跑）" >&2
         exit 1
       elif [ -z "${MUSE_EMAIL:-}" ]; then
         printf '证书邮箱（留空用 admin@%s）：' "$MUSE_DOMAIN"
         read -r MUSE_EMAIL || MUSE_EMAIL=""
         if [ -n "$MUSE_EMAIL" ] && ! valid_email "$MUSE_EMAIL"; then
           echo "入口校验未通过：证书邮箱不是单行邮箱格式，拒绝继续（中枢已安装，修好后重跑）" >&2
           exit 1
         fi
       fi ;;
  esac
  export MUSE_DOMAIN MUSE_EMAIL MUSE_USE_IP
fi
if [ "${MUSE_USE_IP:-}" = "1" ] && [ -z "${MUSE_PUBLIC_IP:-}" ]; then
  for _svc in https://api.ipify.org https://ifconfig.me/ip; do
    MUSE_PUBLIC_IP="$(curl -fsS --proto '=https' \
      --proto-redir '=https' --max-time 5 "$_svc" 2>/dev/null \
      || true)"
    # 探测结果同样过 IPv4 校验（999.999.999.999 之类不算数，
    # 更不能带着注入字符进 nginx 配置/cron）。
    if valid_ipv4 "$MUSE_PUBLIC_IP"; then
      break
    fi
    MUSE_PUBLIC_IP=""
  done
  if [ -n "$MUSE_PUBLIC_IP" ]; then
    echo "公网 IP：$MUSE_PUBLIC_IP（访问 https://$MUSE_PUBLIC_IP${MUSE_PATH:-/muse}/）"
  else
    echo "警告：公网 IP 自动探测失败，自签证书 SAN 不含公网 IP；可设 MUSE_PUBLIC_IP 重跑" >&2
  fi
  export MUSE_PUBLIC_IP
  # IP 路线默认尝试 LE IP 证书，失败回落自签（nginx-auto 内）
  MUSE_IP_CERT="${MUSE_IP_CERT:-on}"; export MUSE_IP_CERT
fi
if [ "${MUSE_NGINX:-auto}" != "off" ]; then
  if ! sh deploy/nginx-auto.sh; then
    echo "警告：nginx 自动反代未完成，中枢本身已安装；按上方提示手动处理后可重跑" >&2
    echo "  MUSE_DOMAIN=你的域名 sh deploy/nginx-auto.sh" >&2
  fi
fi

# 5) 装完自检：本机 health + 证书信息（失败只警告）
if command -v curl >/dev/null 2>&1; then
  if curl -fsS --max-time 10 "http://127.0.0.1:9529/health" \
       >/dev/null 2>&1; then
    echo "自检 health ✓ http://127.0.0.1:9529/health"
  else
    echo "自检 health 未通：systemctl status muse-coordinator 看日志" >&2
  fi
fi
if [ -n "${MUSE_DOMAIN:-}" ] && \
   [ -f "/etc/letsencrypt/live/$MUSE_DOMAIN/fullchain.pem" ] && \
   command -v openssl >/dev/null 2>&1; then
  echo "证书：$(openssl x509 -in "/etc/letsencrypt/live/$MUSE_DOMAIN/fullchain.pem" -noout -issuer -enddate 2>/dev/null | tr '\n' ' ')"
  echo "看板：https://$MUSE_DOMAIN${MUSE_PATH:-/muse}/"
elif [ -z "${MUSE_DOMAIN:-}" ]; then
  echo "看板（自签回落）：https://<服务器IP>${MUSE_PATH:-/muse}/（浏览器提示证书不受信任属预期）"
fi

# 6) 快速添加新 Muse：开预授权窗口 + 打印一条命令/人。
# 数量交互问（默认 3，0=不生成）；MUSE_QUICK_ADD 名单或
# MUSE_QUICK_ADD_COUNT 预设非交互。--hub 随域名/IP 选择自动填。
if [ -n "${MUSE_DOMAIN:-}" ]; then
  MUSE_HUB_URL="https://$MUSE_DOMAIN${MUSE_PATH:-/muse}"
elif [ -n "${MUSE_PUBLIC_IP:-}" ]; then
  MUSE_HUB_URL="https://$MUSE_PUBLIC_IP${MUSE_PATH:-/muse}"
else
  MUSE_HUB_URL=""
fi
if [ -n "$MUSE_HUB_URL" ]; then
  MUSE_HUB_URL="$MUSE_HUB_URL" sh deploy/quick-add.sh || true
else
  echo "快速添加：无域名/IP 地址，装好反代后去看板「添加新 Muse」生成命令"
fi
