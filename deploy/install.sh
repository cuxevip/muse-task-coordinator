#!/bin/sh
# VPS 一键部署 / 更新（Debian/Ubuntu）：装到 /opt，systemd 托管，SQLite 持久化。
# 用法（仓库根目录）：sudo sh deploy/install.sh
# 幂等：重复运行即更新程序文件并重启；已有真实令牌与数据库不覆盖。
# 安全：程序代码归 root 只读，服务用户只能写 $DST/data（数据库）；
# 协作者与主人令牌都自动生成 32 字节随机值（只显示一次），预置令牌
# 必须 >=32 字符且两者不同，占位符/弱令牌拒绝。
# 运行时：systemd ExecStart 的解释器必须 Python >= 3.12（README 徽章/
# Docker 镜像同为 3.12+；凭据扫描的占有量词本身需 3.11+）。安装前先
# 检查该解释器版本，不合格直接退出、绝不覆盖旧程序/旧服务。
# 可选环境变量：COORDINATOR_TOKEN / COORDINATOR_OWNER_TOKEN 预置令牌；
# MUSE_INSTALL_DIR / MUSE_ENV_FILE 覆盖路径；MUSE_SKIP_SYSTEMD=1 测试模式。
set -eu
umask 077
# 显式设空也拒绝（不用 :- 默认值吞掉空串）：DST 会进 rm -rf/
# chown/sed，空值或系统目录是灾难级误操作（M12）。
DST="${MUSE_INSTALL_DIR-/opt/muse-task-coordinator}"
ENV_FILE="${MUSE_ENV_FILE-/etc/muse-coordinator.env}"
SKIP_SYSTEMD="${MUSE_SKIP_SYSTEMD:-0}"

# ---- 入口校验 fail-closed（H7/M12）：写任何文件之前 ----
die_invalid() {
  echo "入口校验未通过：$1 $2，拒绝继续（未做任何修改）" >&2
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
valid_ipv4() {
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
valid_hub_path() {
  [ "${#1}" -ge 2 ] && [ "${#1}" -le 128 ] || return 1
  case "$1" in /*) : ;; *) return 1 ;; esac
  case "$1" in
    *[!A-Za-z0-9._~/-]*|*//*|*/|*/./*|*/../*|*/.|*/..) return 1 ;;
  esac
  return 0
}
valid_port() {
  case "$1" in ""|*[!0-9]*|0*) return 1 ;; esac
  [ "${#1}" -le 5 ] && [ "$1" -ge 1 ] && [ "$1" -le 65535 ]
}
valid_no_ws() {  # 令牌含换行/空白/控制字符一律拒绝（防 env 注入）
  case "$1" in *[[:space:]]*|*[[:cntrl:]]*) return 1 ;; esac
  return 0
}
valid_install_dir() {  # DST 防呆：非空、绝对、非系统目录、至少两级
  [ -n "$1" ] && [ "${#1}" -le 256 ] || return 1
  case "$1" in /*) : ;; *) return 1 ;; esac
  case "$1" in
    *[!A-Za-z0-9._/-]*|*//*|*/|*/../*|*/..) return 1 ;;
    /|/etc|/etc/*|/usr|/usr/*|/bin|/bin/*|/sbin|/sbin/*|\
    /lib|/lib/*|/lib64|/lib64/*|/proc|/proc/*|/sys|/sys/*|\
    /dev|/dev/*|/boot|/boot/*|/root|/home|/opt|/srv|/var|/tmp)
      return 1 ;;
  esac
  case "${1#/}" in */*) : ;; *) return 1 ;; esac
  return 0
}
valid_env_file() {  # 绝对路径、字符白名单、不是系统关键文件
  [ -n "$1" ] && [ "${#1}" -le 256 ] || return 1
  case "$1" in /*) : ;; *) return 1 ;; esac
  case "$1" in
    *[!A-Za-z0-9._/-]*|*//*|*/|*/../*|*/..) return 1 ;;
    /etc/passwd|/etc/shadow|/etc/group|/etc/gshadow|/etc/hosts|\
    /etc/sudoers|/etc/fstab|/etc/crontab|/bin/*|/sbin/*|\
    /usr/bin/*|/usr/sbin/*|/proc/*|/sys/*|/dev/*) return 1 ;;
  esac
  case "${1#/}" in */*) : ;; *) return 1 ;; esac
  return 0
}
valid_hub_url() {  # https（http 仅回环）、无 userinfo/query/fragment
  valid_no_ws "$1" || return 1
  case "$1" in *[\?\#]*) return 1 ;; esac
  case "$1" in
    https://*) _vh_rest="${1#https://}"; _vh_scheme=https ;;
    http://*) _vh_rest="${1#http://}"; _vh_scheme=http ;;
    *) return 1 ;;
  esac
  _vh_auth="${_vh_rest%%/*}"
  case "$_vh_auth" in ""|*@*) return 1 ;; esac
  _vh_loopback=0
  case "$_vh_auth" in
    \[*\]*)
      _vh_host="${_vh_auth#\[}"; _vh_host="${_vh_host%%\]*}"
      case "$_vh_host" in ""|*[!0-9A-Fa-f:]*) return 1 ;; esac
      [ "$_vh_host" = "::1" ] && _vh_loopback=1
      _vh_tail="${_vh_auth#*\]}"
      case "$_vh_tail" in
        "") : ;;
        :*) valid_port "${_vh_tail#:}" || return 1 ;;
        *) return 1 ;;
      esac
      ;;
    *)
      _vh_host="${_vh_auth%%:*}"
      case "$_vh_auth" in
        *:*)
          case "${_vh_auth#*:}" in *:*) return 1 ;; esac
          valid_port "${_vh_auth##*:}" || return 1 ;;
      esac
      if [ "$_vh_host" = "localhost" ] \
         || valid_ipv4 "$_vh_host"; then
        case "$_vh_host" in localhost|127.*) _vh_loopback=1 ;; esac
      else
        valid_domain "$_vh_host" || return 1
      fi
      ;;
  esac
  [ "$_vh_scheme" = "https" ] || [ "$_vh_loopback" -eq 1 ] \
    || return 1
  case "$_vh_rest" in
    */*)
      _vh_path="/${_vh_rest#*/}"
      _vh_path="$(printf '%s' "$_vh_path" | sed 's:/*$::')"
      [ -z "$_vh_path" ] || valid_hub_path "$_vh_path" \
        || return 1
      ;;
  esac
  return 0
}

valid_install_dir "$DST" \
  || die_invalid "MUSE_INSTALL_DIR" \
       "必须是至少两级的绝对路径且不在系统目录下（拒绝 /、空、系统目录）"
valid_env_file "$ENV_FILE" \
  || die_invalid "MUSE_ENV_FILE" \
       "必须是至少两级的绝对路径且不是系统关键文件"
[ -z "${COORDINATOR_TOKEN:-}" ] || valid_no_ws "$COORDINATOR_TOKEN" \
  || die_invalid "COORDINATOR_TOKEN" "含空白/控制字符（令牌不许含换行）"
[ -z "${COORDINATOR_OWNER_TOKEN:-}" ] \
  || valid_no_ws "$COORDINATOR_OWNER_TOKEN" \
  || die_invalid "COORDINATOR_OWNER_TOKEN" "含空白/控制字符（令牌不许含换行）"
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
if [ -n "${MUSE_HUB_URL:-}" ]; then
  _hub_url="$(printf '%s' "$MUSE_HUB_URL" | sed 's:/*$::')"
  valid_hub_url "$_hub_url" \
    || die_invalid "MUSE_HUB_URL" \
         "只许 https（http 仅回环）、无 userinfo/query/fragment、路径白名单"
  MUSE_HUB_URL="$_hub_url"; export MUSE_HUB_URL
fi

# Refuse symlinks on every path root will write/chown: data/ is writable
# by the service user, so a planted link (data/coordinator.db ->
# /etc/muse-coordinator.env) must never be followed by root chown/cp.
refuse_symlink() {
  if [ -L "$1" ]; then
    echo "拒绝符号链接路径 $1（防服务用户植入链接让 root 改写目标），请先人工核查" >&2
    exit 1
  fi
}
refuse_symlink "$DST"
refuse_symlink "$DST/data"
refuse_symlink "$DST/data/coordinator.db"
refuse_symlink "$ENV_FILE"

if [ "$SKIP_SYSTEMD" != "1" ] && [ "$(id -u)" -ne 0 ]; then
  echo "请以 root 运行：sudo sh deploy/install.sh" >&2
  exit 1
fi
# 先查 systemd 实际要用的解释器（service 模板 ExecStart 第一个词），
# 不是 PATH 里的 python3：两者可能不同，旧解释器会在覆盖程序后才
# 在导入期因占有量词等新语法起不来，健康检查救不回旧服务。检查在
# 建用户/改安装目录之前，不合格时旧程序与旧服务原样保留。
EXEC_START="$(sed -n 's/^ExecStart=//p' deploy/muse-coordinator.service | head -n 1)"
PYTHON_BIN="$(printf '%s' "$EXEC_START" | awk '{print $1}')"
# 去掉 systemd ExecStart 前缀修饰符（- @ + ! !! : 等），只留命令本身
case "$PYTHON_BIN" in
  [-@+!:]*) PYTHON_BIN="$(printf '%s' "$PYTHON_BIN" | sed 's/^[-@+!:]*//')" ;;
esac
case "$PYTHON_BIN" in
  */*) : ;;  # 绝对/相对路径：原样检查
  *) PYTHON_BIN="$(command -v "$PYTHON_BIN" 2>/dev/null || true)" ;;
esac
if [ -z "$PYTHON_BIN" ] || [ ! -x "$PYTHON_BIN" ]; then
  echo "ExecStart 解释器不存在或不可执行：${EXEC_START:-（service 模板缺 ExecStart）}，未做任何修改" >&2
  exit 1
fi
if ! "$PYTHON_BIN" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 12) else 1)' 2>/dev/null; then
  echo "ExecStart 解释器 $PYTHON_BIN 版本过低（$("$PYTHON_BIN" --version 2>&1 | head -n 1)），需要 Python >= 3.12；未覆盖旧程序/旧服务，请先升级 Python 再重跑" >&2
  exit 1
fi

if [ "$SKIP_SYSTEMD" != "1" ]; then
  id coordinator >/dev/null 2>&1 || useradd --system --home "$DST/data" --shell /usr/sbin/nologin coordinator
fi

# 程序文件：暂存区组装+校验后原子切换，绝不原地删旧代码
# （原地 rm+cp 期间服务读不到模块，nginx 直接 502；tar 解包
# 带来的 2770/660 权限也会让服务用户读不了代码同样 502）。
# 数据库在 data/ 子目录，不受影响。旧代码保留到健康检查
# 通过，失败自动切回旧版重启。
mkdir -p "$DST" "$DST/data"
chmod 755 "$DST"
STAGE="$DST/.staging.$$"
OLD="$DST/.old.$$"
rm -rf "$STAGE" "$OLD"
mkdir -p "$STAGE" "$OLD"
cp -r coordinator "$STAGE"/
cp worker_client.py app.py orchestrator_demo.py VERSION "$STAGE"/
find "$STAGE/coordinator" -name __pycache__ -type d -exec rm -rf {} + 2>/dev/null || true
# umask 077 / tar modes made copies 700/600/2770: the service
# user could not read its own code (502). Code is public:
# dirs 755, files 644 (data/ stays 700, env stays 600).
find "$STAGE" -type d -exec chmod 755 {} +
find "$STAGE" -type f -exec chmod 644 {} +
# Normalize anything a tar deploy left in $DST itself too
# (top-level files/dirs only; data/ and symlinks untouched).
find "$DST" -maxdepth 1 -type f -exec chmod 644 {} +
find "$DST" -maxdepth 1 -mindepth 1 -type d \
  ! -name data ! -name ".staging.$$" ! -name ".old.$$" \
  -exec chmod 755 {} +
# Pre-flight: staged code must import with the service
# interpreter BEFORE the running service is touched.
if ! PYTHONPATH="$STAGE" "$PYTHON_BIN" -c \
    'import coordinator.server' 2>/dev/null; then
  echo "暂存代码导入校验失败，未切换、旧服务原样保留" >&2
  rm -rf "$STAGE" "$OLD"
  exit 1
fi
# Atomic swap: rename old aside, rename staged in. Each mv is
# a same-filesystem rename; there is no window with code absent.
for _f in coordinator worker_client.py app.py orchestrator_demo.py VERSION; do
  [ -e "$DST/$_f" ] && mv "$DST/$_f" "$OLD/$_f"
  mv "$STAGE/$_f" "$DST/$_f"
done
rmdir "$STAGE" 2>/dev/null || rm -rf "$STAGE"

gen_token() { head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n'; }
get_env() {  # $1=key -> value (systemd EnvironmentFile strips outer quotes)
  v="$(awk -F= -v k="$1" '$1==k{print substr($0, index($0,"=")+1)}' "$ENV_FILE" | tail -n 1)"
  case "$v" in
    \"*\") v="${v#\"}"; v="${v%\"}" ;;
    \'*\') v="${v#\'}"; v="${v%\'}" ;;
  esac
  printf '%s' "$v"
}
set_env() {  # $1=key $2=value
  tmp_env="$(mktemp)"
  K="$1" V="$2" awk 'BEGIN{done=0} $0 ~ "^" ENVIRON["K"] "=" {print ENVIRON["K"] "=" ENVIRON["V"]; done=1; next} {print} END{if(!done) print ENVIRON["K"] "=" ENVIRON["V"]}' \
    "$ENV_FILE" > "$tmp_env"
  cat "$tmp_env" > "$ENV_FILE"
  rm -f "$tmp_env"
  chmod 600 "$ENV_FILE"
}
is_placeholder() {
  case "$1" in change-me|change-me-*|changeme|replace-me|replace-me-*|your-token|your_token|example-token|placeholder) true;; *) false;; esac
}
# ensure_token KEY PRESET: generate when empty/placeholder, validate preset
ensure_token() {
  cur="$(get_env "$1")"
  if [ -n "$2" ]; then
    if is_placeholder "$2" || [ "${#2}" -lt 32 ]; then
      echo "$1 预置令牌太弱：须 >=32 字符随机值（openssl rand -hex 32）" >&2
      exit 1
    fi
    [ "$2" = "$cur" ] || set_env "$1" "$2"
  elif [ -z "$cur" ] || is_placeholder "$cur"; then
    new="$(gen_token)"
    set_env "$1" "$new"
    if [ -t 1 ]; then
      echo "已自动生成 $1（只显示这一次，请存入密码管理器）："
      echo "  $new"
    else
      echo "已自动生成 $1 并写入 $ENV_FILE（600）；非终端输出不回显令牌，请 sudo 查看并存入密码管理器"
    fi
  elif [ "${#cur}" -lt 32 ]; then
    echo "$1 现有令牌太弱（<32 字符），请轮换为 openssl rand -hex 32 的值" >&2
    exit 1
  fi
}

mkdir -p "$(dirname "$ENV_FILE")"
if [ ! -f "$ENV_FILE" ]; then
  cp deploy/muse-coordinator.env.example "$ENV_FILE"
  sed -i "s|^DB_PATH=.*|DB_PATH=$DST/data/coordinator.db|" "$ENV_FILE"
fi
chmod 600 "$ENV_FILE"
# env 文件里的 PORT 提前校验（别等服务重启后才发现非法）。
_env_port="$(get_env PORT)"
[ -z "$_env_port" ] || valid_port "$_env_port" \
  || die_invalid "PORT" "不是 1-65535 的端口数字（见 $ENV_FILE）"

# 旧版数据库在 $DST/coordinator.db：迁到 data/（代码目录将变只读）
db_path="$(get_env DB_PATH)"
if [ "$db_path" = "$DST/coordinator.db" ]; then
  if [ -f "$DST/coordinator.db" ] && [ ! -f "$DST/data/coordinator.db" ]; then
    mv "$DST/coordinator.db" "$DST/data/coordinator.db"
    for suf in -wal -shm -journal; do
      [ -f "$DST/coordinator.db$suf" ] && mv "$DST/coordinator.db$suf" "$DST/data/coordinator.db$suf"
    done
  fi
  set_env DB_PATH "$DST/data/coordinator.db"
fi

ensure_token COORDINATOR_TOKEN "${COORDINATOR_TOKEN:-}"
ensure_token COORDINATOR_OWNER_TOKEN "${COORDINATOR_OWNER_TOKEN:-}"
if [ "$(get_env COORDINATOR_TOKEN)" = "$(get_env COORDINATOR_OWNER_TOKEN)" ]; then
  echo "COORDINATOR_OWNER_TOKEN 与 COORDINATOR_TOKEN 相同，无权限分离；请改成不同令牌" >&2
  exit 1
fi

if [ "$SKIP_SYSTEMD" = "1" ]; then
  rm -rf "$OLD"
  echo "已安装到 $DST（跳过 systemd）；配置 $ENV_FILE"
  exit 0
fi

# 代码归 root 只读，服务用户只写 data/。不用 chown -R "$DST"：它会
# 跟随 data/ 里服务用户可植入的符号链接改写目标属主。逐项处理且
# 先复查链接（安装途中也可能被换）。
refuse_symlink "$DST"; refuse_symlink "$DST/data"
refuse_symlink "$DST/data/coordinator.db"; refuse_symlink "$ENV_FILE"
chown root:root "$DST"; chmod 755 "$DST"
find "$DST/coordinator" \( -type d -o -type f \) -exec chown root:root {} +
chown root:root "$DST/worker_client.py" "$DST/app.py" "$DST/orchestrator_demo.py" "$DST/VERSION"
chown coordinator:coordinator "$DST/data"
chmod 700 "$DST/data"
if [ -f "$DST/data/coordinator.db" ] && [ ! -L "$DST/data/coordinator.db" ]; then
  chown coordinator:coordinator "$DST/data/coordinator.db"
  chmod 600 "$DST/data/coordinator.db"
fi
sed -e "s|/opt/muse-task-coordinator|$DST|g" -e "s|/etc/muse-coordinator.env|$ENV_FILE|g" \
  deploy/muse-coordinator.service > /etc/systemd/system/muse-coordinator.service
systemctl daemon-reload
systemctl enable muse-coordinator >/dev/null
systemctl restart muse-coordinator

port="$(get_env PORT)"; port="${port:-9529}"
case "$port" in *[!0-9]*) echo "PORT 不是数字：$port" >&2; exit 1;; esac
i=0
while [ "$i" -lt 15 ]; do
  if PORT="$port" "$PYTHON_BIN" -c "import os,urllib.request; urllib.request.urlopen('http://127.0.0.1:'+os.environ['PORT']+'/health', timeout=2)" 2>/dev/null; then
    rm -rf "$OLD"
    echo "部署完成：muse-coordinator 已启动，http://127.0.0.1:$port/health 正常"
    echo "看板默认只监听本机；对外请按 docs/VPS.md 配 HTTPS 反向代理，不要直接开放 $port"
    echo "协作者用 COORDINATOR_TOKEN 领取/回传；建任务/看板/汇总用 COORDINATOR_OWNER_TOKEN"
    # 快速添加新 Muse（有对外地址时）：开预授权 + 打印命令。
    # bootstrap 路线会在 nginx/证书后带域名或 IP 地址再跑一次；
    # 单独跑 install.sh 时设 MUSE_HUB_URL 或 MUSE_DOMAIN 即打印。
    _hub_url="${MUSE_HUB_URL:-}"
    if [ -z "$_hub_url" ] && [ -n "${MUSE_DOMAIN:-}" ]; then
      _hub_url="https://$MUSE_DOMAIN${MUSE_PATH:-/muse}"
    fi
    if [ -n "$_hub_url" ] && [ -f deploy/quick-add.sh ]; then
      MUSE_HUB_URL="$_hub_url" MUSE_ENV_FILE="$ENV_FILE" \
        MUSE_HUB_LOCAL="http://127.0.0.1:$port" \
        sh deploy/quick-add.sh || true
    fi
    exit 0
  fi
  i=$((i + 1)); sleep 1
done
echo "新版健康检查未通过，自动切回旧版重启" >&2
for _f in coordinator worker_client.py app.py orchestrator_demo.py VERSION; do
  if [ -e "$OLD/$_f" ]; then
    rm -rf "$DST/$_f"
    mv "$OLD/$_f" "$DST/$_f"
  fi
done
rm -rf "$OLD"
systemctl restart muse-coordinator || true
echo "已切回旧版；新版失败日志：journalctl -u muse-coordinator -n 50" >&2
exit 1
