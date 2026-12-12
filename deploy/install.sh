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
DST="${MUSE_INSTALL_DIR:-/opt/muse-task-coordinator}"
ENV_FILE="${MUSE_ENV_FILE:-/etc/muse-coordinator.env}"
SKIP_SYSTEMD="${MUSE_SKIP_SYSTEMD:-0}"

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

# 程序文件：先清旧程序再复制；数据库在 data/ 子目录，不受影响
mkdir -p "$DST" "$DST/data"
rm -rf "$DST/coordinator" "$DST/worker_client.py" "$DST/app.py" "$DST/orchestrator_demo.py"
cp -r coordinator "$DST"/
cp worker_client.py app.py orchestrator_demo.py "$DST"/
find "$DST/coordinator" -name __pycache__ -type d -exec rm -rf {} + 2>/dev/null || true
# umask 077 made the copy 700/600 root: the service user could not read
# its own code. Code is public: dirs 755, files 644 (data/ stays 700).
find "$DST/coordinator" -type d -exec chmod 755 {} +
find "$DST/coordinator" -type f -exec chmod 644 {} +
chmod 644 "$DST/worker_client.py" "$DST/app.py" "$DST/orchestrator_demo.py"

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
chown root:root "$DST/worker_client.py" "$DST/app.py" "$DST/orchestrator_demo.py"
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
    echo "部署完成：muse-coordinator 已启动，http://127.0.0.1:$port/health 正常"
    echo "看板默认只监听本机；对外请按 docs/VPS.md 配 HTTPS 反向代理，不要直接开放 $port"
    echo "协作者用 COORDINATOR_TOKEN 领取/回传；建任务/看板/汇总用 COORDINATOR_OWNER_TOKEN"
    exit 0
  fi
  i=$((i + 1)); sleep 1
done
echo "服务已启动但健康检查未通过，请看日志：journalctl -u muse-coordinator -n 50" >&2
exit 1
