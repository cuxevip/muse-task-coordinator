#!/bin/sh
# VPS 一键部署 / 更新（Debian/Ubuntu）：装到 /opt，systemd 托管，SQLite 持久化。
# 用法（仓库根目录）：sudo sh deploy/install.sh
# 或免克隆一键：curl -fsSL https://raw.githubusercontent.com/jimu2000/muse-task-coordinator/main/deploy/bootstrap.sh | sudo sh
# 幂等：重复运行即更新程序文件并重启；已有真实令牌与数据库不覆盖。
# 可选环境变量：COORDINATOR_TOKEN 预置令牌；MUSE_INSTALL_DIR / MUSE_ENV_FILE
# 覆盖安装目录与配置文件路径；MUSE_SKIP_SYSTEMD=1 只装文件不碰 systemd（测试用）。
set -eu
DST="${MUSE_INSTALL_DIR:-/opt/muse-task-coordinator}"
ENV_FILE="${MUSE_ENV_FILE:-/etc/muse-coordinator.env}"
SKIP_SYSTEMD="${MUSE_SKIP_SYSTEMD:-0}"

if [ "$SKIP_SYSTEMD" != "1" ] && [ "$(id -u)" -ne 0 ]; then
  echo "请以 root 运行：sudo sh deploy/install.sh" >&2
  exit 1
fi
command -v python3 >/dev/null 2>&1 || { echo "缺少 python3，请先安装" >&2; exit 1; }

# 系统用户（跳过 systemd 的测试模式不建用户）
if [ "$SKIP_SYSTEMD" != "1" ]; then
  id coordinator >/dev/null 2>&1 || useradd --system --home "$DST" --shell /usr/sbin/nologin coordinator
fi

# 程序文件：先清旧程序再复制，避免已删除文件残留；数据库与备份保留
mkdir -p "$DST"
rm -rf "$DST/coordinator" "$DST/worker_client.py" "$DST/app.py" "$DST/orchestrator_demo.py"
cp -r coordinator "$DST"/
cp worker_client.py app.py orchestrator_demo.py "$DST"/
find "$DST/coordinator" -name __pycache__ -type d -exec rm -rf {} + 2>/dev/null || true

# 配置与令牌：无配置则生成；令牌为空/占位符则自动生成随机令牌
gen_token() { head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n'; }
mkdir -p "$(dirname "$ENV_FILE")"
if [ ! -f "$ENV_FILE" ]; then
  cp deploy/muse-coordinator.env.example "$ENV_FILE"
  # 首次生成配置：DB_PATH 跟随实际安装目录（已有配置不改，保留原数据库）
  sed -i "s|^DB_PATH=.*|DB_PATH=$DST/coordinator.db|" "$ENV_FILE"
fi
chmod 600 "$ENV_FILE"
cur_token="$(awk -F= '$1=="COORDINATOR_TOKEN"{print substr($0, index($0,"=")+1)}' "$ENV_FILE" | tail -n 1)"
# systemd EnvironmentFile 会去掉外层引号：解析时同样去掉，避免空引号被当非空令牌
case "$cur_token" in
  \"*\") cur_token="${cur_token#\"}"; cur_token="${cur_token%\"}" ;;
  \'*\') cur_token="${cur_token#\'}"; cur_token="${cur_token%\'}" ;;
esac
new_token=""
if [ -n "${COORDINATOR_TOKEN:-}" ]; then
  new_token="$COORDINATOR_TOKEN"
elif [ -z "$cur_token" ]; then
  new_token="$(gen_token)"
elif case "$cur_token" in change-me|change-me-*|changeme|replace-me|replace-me-*|your-token|your_token|example-token|placeholder) true;; *) false;; esac; then
  new_token="$(gen_token)"
fi
if [ -n "$new_token" ] && [ "$new_token" != "$cur_token" ]; then
  tmp_env="$(mktemp)"
  TOK="$new_token" awk 'BEGIN{done=0; tok=ENVIRON["TOK"]} /^COORDINATOR_TOKEN=/{print "COORDINATOR_TOKEN=" tok; done=1; next} {print} END{if(!done) print "COORDINATOR_TOKEN=" tok}' \
    "$ENV_FILE" > "$tmp_env"
  cat "$tmp_env" > "$ENV_FILE"
  rm -f "$tmp_env"
  chmod 600 "$ENV_FILE"
  if [ -z "${COORDINATOR_TOKEN:-}" ]; then
    echo "已自动生成 COORDINATOR_TOKEN（只显示这一次，请存入密码管理器）："
    echo "  $new_token"
  fi
fi

if [ "$SKIP_SYSTEMD" = "1" ]; then
  echo "已安装到 $DST（跳过 systemd）；配置 $ENV_FILE"
  exit 0
fi

chown -R coordinator:coordinator "$DST"
sed -e "s|/opt/muse-task-coordinator|$DST|g" -e "s|/etc/muse-coordinator.env|$ENV_FILE|g" \
  deploy/muse-coordinator.service > /etc/systemd/system/muse-coordinator.service
systemctl daemon-reload
systemctl enable muse-coordinator >/dev/null
systemctl restart muse-coordinator

# 健康检查：等 /health 返回（最多约 15 秒）
port="$(awk -F= '$1=="PORT"{print $2}' "$ENV_FILE" | tail -n 1)"
port="${port:-9529}"
i=0
while [ "$i" -lt 15 ]; do
  if python3 -c "import urllib.request,sys; urllib.request.urlopen('http://127.0.0.1:$port/health', timeout=2)" 2>/dev/null; then
    echo "部署完成：muse-coordinator 已启动，http://127.0.0.1:$port/health 正常"
    echo "看板默认只监听本机；对外请按 docs/VPS.md 配 HTTPS 反向代理，不要直接开放 $port"
    exit 0
  fi
  i=$((i + 1)); sleep 1
done
echo "服务已启动但健康检查未通过，请看日志：journalctl -u muse-coordinator -n 50" >&2
exit 1
