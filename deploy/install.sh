#!/bin/sh
# VPS 一键部署（Debian/Ubuntu）：装到 /opt，systemd 托管，SQLite 持久化。
# 用法：sudo sh deploy/install.sh   （在仓库根目录执行）
set -eu
SRC="$(pwd)"; DST=/opt/muse-task-coordinator
id coordinator >/dev/null 2>&1 || useradd --system --home "$DST" --shell /usr/sbin/nologin coordinator
mkdir -p "$DST"
cp -r coordinator worker_client.py app.py "$DST"/
chown -R coordinator:coordinator "$DST"
if [ ! -f /etc/muse-coordinator.env ]; then
  cp deploy/muse-coordinator.env.example /etc/muse-coordinator.env
  chmod 600 /etc/muse-coordinator.env
  echo "请编辑 /etc/muse-coordinator.env 设置 COORDINATOR_TOKEN 后再启动"
fi
cp deploy/muse-coordinator.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable muse-coordinator
echo "启动：systemctl start muse-coordinator；看板默认 http://127.0.0.1:9529（经 nginx 反代对外）"
