#!/bin/sh
# 一致性备份中枢 SQLite（Python 标准库在线备份 API，无需停服、不依赖 sqlite3 CLI）。
# 用法：sh deploy/backup_sqlite.sh
# 环境变量：DB_PATH（默认 /opt/muse-task-coordinator/data/coordinator.db，systemd 版路径；
#           Docker 版勿先拷贝运行中的库文件，须在容器内对活动库在线备份，见 docs/DEPLOYMENT.md）
#           BACKUP_DIR（默认 /var/backups/muse-coordinator）
#           BACKUP_KEEP_DAYS（默认 14，超期备份自动删除）
set -eu
umask 077  # 备份目录/文件创建即 700/600，不留 0644 读取窗口
DB_PATH="${DB_PATH:-/opt/muse-task-coordinator/data/coordinator.db}"
BACKUP_DIR="${BACKUP_DIR:-/var/backups/muse-coordinator}"
BACKUP_KEEP_DAYS="${BACKUP_KEEP_DAYS:-14}"

if [ ! -f "$DB_PATH" ]; then
  echo "database not found: $DB_PATH" >&2
  exit 1
fi
mkdir -p "$BACKUP_DIR"
chmod 700 "$BACKUP_DIR"  # tighten pre-existing dirs too
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
OUT="$BACKUP_DIR/coordinator-$STAMP.db"
TMP="$(mktemp "$BACKUP_DIR/.coordinator-$STAMP.XXXXXX.db")"
trap 'rm -f "$TMP"' EXIT

DB_PATH="$DB_PATH" OUT="$TMP" python3 - <<'PY'
import os, sqlite3, urllib.parse
uri = "file:" + urllib.parse.quote(os.environ["DB_PATH"]) + "?mode=ro"
src = sqlite3.connect(uri, uri=True)
dst = sqlite3.connect(os.environ["OUT"])
with dst:
    src.backup(dst)
dst.close(); src.close()
PY
chmod 600 "$TMP"
mv "$TMP" "$OUT"  # atomic publish; concurrent runs never share a file
trap - EXIT
find "$BACKUP_DIR" -type f -name 'coordinator-*.db' -mtime +"$BACKUP_KEEP_DAYS" -delete
echo "backup written: $OUT"
