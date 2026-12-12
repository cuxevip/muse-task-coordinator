#!/bin/sh
# Muse Task Coordinator — VPS 一键自动部署 / 更新（Debian/Ubuntu）
#
# 一键安装（在 VPS 上以 root 执行）：
#   curl -fsSL https://raw.githubusercontent.com/jimu2000/muse-task-coordinator/main/deploy/bootstrap.sh | sudo sh
# 再次运行同一条命令即为更新（git pull + 重装程序文件 + 重启 + 健康检查），
# 已有令牌与数据库不会被覆盖。
#
# 可选环境变量（配置区）：
#   COORDINATOR_TOKEN=<redacted>   # 预置令牌；不设则首次安装自动生成并只显示一次
#   MUSE_REPO_URL=...               # 仓库地址（默认官方仓库）
#   MUSE_BRANCH=main                # 分支
#   MUSE_SRC_DIR=/opt/muse-task-coordinator-src   # 源码检出目录
set -eu

REPO_URL="${MUSE_REPO_URL:-https://github.com/jimu2000/muse-task-coordinator.git}"
BRANCH="${MUSE_BRANCH:-main}"
SRC_DIR="${MUSE_SRC_DIR:-/opt/muse-task-coordinator-src}"

if [ "$(id -u)" -ne 0 ]; then
  echo "请以 root 运行：curl -fsSL <bootstrap.sh 地址> | sudo sh" >&2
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

# 2) 拉取 / 更新源码（只快进，避免覆盖本地改动）
if [ -d "$SRC_DIR/.git" ]; then
  echo "更新源码：$SRC_DIR ($BRANCH)"
  git -C "$SRC_DIR" fetch --quiet origin "$BRANCH"
  git -C "$SRC_DIR" checkout --quiet "$BRANCH"
  git -C "$SRC_DIR" merge --ff-only --quiet "origin/$BRANCH"
else
  echo "克隆源码：$REPO_URL -> $SRC_DIR ($BRANCH)"
  git clone --quiet --branch "$BRANCH" --depth 1 "$REPO_URL" "$SRC_DIR"
fi

# 3) 安装 / 更新服务（生成令牌、写配置、启用并启动、健康检查都在 install.sh）
cd "$SRC_DIR"
COORDINATOR_TOKEN="${COORDINATOR_TOKEN:-}" sh deploy/install.sh
