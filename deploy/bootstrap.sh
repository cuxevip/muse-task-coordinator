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
#                                 # + certbot HTTPS（不填只生成反代片段）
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

# 4) nginx 自动反代 / 自动适配（已装不覆盖现有站点，失败不中断中枢）
if [ "${MUSE_NGINX:-auto}" != "off" ]; then
  if ! sh deploy/nginx-auto.sh; then
    echo "警告：nginx 自动反代未完成，中枢本身已安装；按上方提示手动处理后可重跑" >&2
    echo "  MUSE_DOMAIN=你的域名 sh deploy/nginx-auto.sh" >&2
  fi
fi
