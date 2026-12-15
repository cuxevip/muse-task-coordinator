# 部署指南 / Deployment

<div align="center">

<a href="https://deploy.workers.cloudflare.com/?url=https://github.com/jimu2000/muse-task-coordinator/tree/main/cloudflare-worker"><img src="https://deploy.workers.cloudflare.com/button" alt="Deploy to Cloudflare" width="360"></a>

**🚀 Cloudflare Worker 一键部署 / One-click deploy to Cloudflare**

</div>

当前版本 v0.6.0。两种中枢同一 API：Cloudflare Worker（零运维）或 VPS Python 版（标准库零依赖，systemd / Docker 二选一）。以下均为占位符，勿把真实令牌、域名、IP 提交进仓库。

## 方式一：Cloudflare Worker

```bash
cd cloudflare-worker
npx wrangler secret put COORDINATOR_TOKEN   # 输入随机长令牌，勿提交
npx wrangler deploy
npm test                                    # node --test，无需 wrangler
```

Durable Object 单写队列，通知走 `NOTIFY_WEBHOOK_URL` secret（可指向 Bark/Telegram 中转）。细节见 `cloudflare-worker/README.md`。

**聚合几个 Muse（Worker 方案）**：只部署这一个 Worker，几个 Muse 都连同一个 `*.workers.dev` 地址、共用同一把令牌、各自唯一 `--worker` 名字与 `--caps` 跑 `worker_client.py`；主 Muse 建任务汇总。见 [MULTI-MUSE.md](MULTI-MUSE.md)。

## 方式二：VPS + systemd

```bash
git clone https://github.com/jimu2000/muse-task-coordinator.git
cd muse-task-coordinator
sudo sh deploy/install.sh                   # 装到 /opt/muse-task-coordinator，建系统用户
sudoedit /etc/muse-coordinator.env          # 设置 COORDINATOR_TOKEN（文件 600）
sudo systemctl start muse-coordinator
curl http://127.0.0.1:9529/health
curl -H "Authorization: Bearer <token>" http://127.0.0.1:9529/api/tasks
```

入口为 `python3 -m coordinator.server`，环境变量：`HOST`（默认 `127.0.0.1`）、`PORT`（默认 `9529`）、`DB_PATH`（默认 `coordinator.db`，systemd 版为 `/opt/muse-task-coordinator/data/coordinator.db`）、`COORDINATOR_TOKEN`，可选通知 `BARK_KEY` / `TELEGRAM_BOT_TOKEN`+`TELEGRAM_CHAT_ID` / `NOTIFY_WEBHOOK_URL`。对外访问用 `deploy/nginx.conf.example` 反代 + HTTPS，令牌走 Bearer，勿裸奔公网 HTTP。

**聚合几个 Muse（systemd 方案）**：只装这一个中枢，几个 Muse 连同一个地址、共用同一把令牌、各自唯一 `--worker` 名字与 `--caps` 跑 `worker_client.py`；同机/内网可用本机/内网地址，外网 Muse 走 HTTPS 反代域名。见 [MULTI-MUSE.md](MULTI-MUSE.md)。

## 方式三：VPS + Docker Compose

```bash
cd deploy
cp muse-coordinator.env.example .env
chmod 600 .env                              # 先收紧权限，再写入令牌
# 编辑 .env：改 COORDINATOR_TOKEN 为随机长令牌；.env 勿提交
docker compose up -d --build
curl http://127.0.0.1:9529/health
```

`deploy/Dockerfile` 基于 `python:3.12-slim`，只复制 `coordinator/` 包，入口 `python3 -m coordinator.server`，无第三方依赖（不引入 FastAPI 等框架）。容器内 `HOST=0.0.0.0`、`PORT=9529`、`DB_PATH=/data/coordinator.db`，SQLite 持久化在命名卷 `coordinator-data`；compose 默认只绑 `127.0.0.1:9529`，对外仍应经 HTTPS 反代。通知变量同 systemd 版，写进 `.env` 即可。

**聚合几个 Muse（Docker 方案）**：与 systemd 相同，只跑这一个中枢容器，几个 Muse 连同一个地址、共用同一把令牌、各自唯一 `--worker` 名字与 `--caps` 跑 `worker_client.py`；同机/内网可用本机/内网地址，外网 Muse 走 HTTPS 反代域名。见 [MULTI-MUSE.md](MULTI-MUSE.md)。

## 协作者接入

几个 Muse 聚合做任务的方法（三种部署通用）：一个中枢、同一地址、同一把令牌、各自唯一名字与能力，主 Muse 拆活汇总；完整教程见 [MULTI-MUSE.md](MULTI-MUSE.md) / [MULTI-CLAUDE.en.md](MULTI-CLAUDE.en.md)。

```bash
COORDINATOR_TOKEN=<token> python3 worker_client.py --hub https://coordinator.example.com \
  --worker muse-2 --caps research,coding --command '<agent 命令>' [--once]
```

命令从 stdin 读任务信封 JSON，stdout 作结果（stdout 为 `{"result":..,"artifacts":[...]}` 时附产物引用），非零退出回传失败触发重试；执行中每 60 秒发心跳。只对可信任务与命令使用。编排演示：`MUSE_HUB_URL=<中枢地址> COORDINATOR_TOKEN=<token> python3 orchestrator_demo.py [--wait]`（幂等 DAG，可重跑）。

## 备份与恢复（VPS SQLite）

```bash
# systemd 版（默认路径）
sudo sh deploy/backup_sqlite.sh
# Docker 版：在容器内对活动库在线备份（勿先拷贝运行中的 .db 主文件，
# 事务未提交时拷出的副本可能不一致），再把备份快照拷出卷。
# 整链 && 且只处理本次快照：先捕获备份脚本打印的本次文件名
# （备份失败整链即停，卷内旧快照不会冒充本次），只拷这一个
# 文件，卷内源与宿主机副本 sha256 必须一致，才删卷内这一个
# 文件——并发备份在复制后发布的新快照不在删除范围内，
# 任一步失败都保留卷内快照，绝不先删后验。
backup_out=$(docker compose -f deploy/docker-compose.yml exec -T \
  -e DB_PATH=/data/coordinator.db -e BACKUP_DIR=/data/backups \
  coordinator sh -s < deploy/backup_sqlite.sh) && \
snapshot=${backup_out##*/} && \
case "$snapshot" in coordinator-*.db) ;; *) \
  echo "unexpected backup name: $snapshot" >&2; false;; esac && \
case "$snapshot" in *[!A-Za-z0-9._-]*) false;; *) true;; esac && \
mkdir -p muse-coordinator-backups && \
chmod 700 muse-coordinator-backups && \
docker compose -f deploy/docker-compose.yml cp \
  "coordinator:/data/backups/$snapshot" \
  "./muse-coordinator-backups/$snapshot" && \
src_hash=$(docker compose -f deploy/docker-compose.yml exec -T \
  coordinator sh -c 'test ! -L /data/backups && test ! -L "$1" \
  && sha256sum "$1"' sh "/data/backups/$snapshot") && \
dst_hash=$(sha256sum "./muse-coordinator-backups/$snapshot") && \
test "${src_hash%% *}" = "${dst_hash%% *}" && \
docker compose -f deploy/docker-compose.yml exec -T coordinator \
  sh -c 'test ! -L /data/backups && rm -f "$1"' \
  sh "/data/backups/$snapshot"
```

脚本用 Python 标准库 `sqlite3` 在线备份 API（一致性快照，无需停服、不依赖 `sqlite3` CLI；`umask 077` 使备份目录/文件创建即 700/600），产物 `coordinator-<UTC时间戳>.db`，默认保留 14 天（`BACKUP_KEEP_DAYS` 可调）。若只能拷文件，必须先停止容器再拷。

恢复必须防符号链接：`data/`（Docker 的 `/data` 卷）由服务账号可写，若服务账号曾被攻陷，`coordinator.db` 可能已被替换成指向宿主机其他文件的符号链接，停服不会清除它，此时 `sudo cp <备份> .../coordinator.db` 会跟随链接覆盖目标文件。正确流程：先把备份放进 root 独占的暂存位置并验证完整性，再在数据目录内以 `O_EXCL|O_NOFOLLOW` 新建临时文件、写入并改属主/权限，最后用 `rename` 原子替换目标名（替换的是链接本身，永不跟随；检查与写入之间没有可利用的竞态窗口），并核对替换后的 inode 与写入的临时文件一致。不要用 `cp`/`install` 直接写目标路径，也不要先 `rm` 再写（两步之间可被抢占）。

```bash
# systemd 版：备份先暂存到 root 独占目录并验证。整段在
# set -eu 子 shell 里：暂存 cp 失败立即停（暂存目录里的旧
# 备份绝不会被拿去恢复，先删旧暂存再拷），停服/恢复任一步
# 失败也绝不继续启动服务——服务保持停止、人工排查后再启。
(
set -eu
sudo systemctl stop muse-coordinator
sudo install -d -o root -g root -m 700 /root/muse-restore
sudo rm -f /root/muse-restore/coordinator.db
sudo cp <备份文件> /root/muse-restore/coordinator.db
sudo chmod 600 /root/muse-restore/coordinator.db
sudo python3 - <<'PYEOF'
import hashlib, os, pwd, sqlite3, stat
src, data = "/root/muse-restore/coordinator.db", \
    "/opt/muse-task-coordinator/data"
con = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
assert con.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
con.close()
dfd = os.open(data, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY)
tmp = f".restore-{os.getpid()}"
fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL |
             os.O_NOFOLLOW, 0o600, dir_fd=dfd)
digest = hashlib.sha256()
with open(src, "rb") as f, os.fdopen(fd, "wb") as out:
    for chunk in iter(lambda: f.read(1 << 20), b""):
        digest.update(chunk); out.write(chunk)
    out.flush(); os.fsync(out.fileno())
    inode = os.fstat(out.fileno()).st_ino
    pw = pwd.getpwnam("coordinator")
    os.fchown(out.fileno(), pw.pw_uid, pw.pw_gid)
    os.fchmod(out.fileno(), 0o600)
for sidecar in ("coordinator.db-wal", "coordinator.db-shm",
                "coordinator.db-journal"):
    try: os.unlink(sidecar, dir_fd=dfd)
    except FileNotFoundError: pass
os.rename(tmp, "coordinator.db", src_dir_fd=dfd, dst_dir_fd=dfd)
st = os.stat("coordinator.db", dir_fd=dfd, follow_symlinks=False)
assert stat.S_ISREG(st.st_mode) and st.st_ino == inode
os.fsync(dfd)
print("restored sha256", digest.hexdigest(), "inode", inode)
PYEOF
sudo systemctl start muse-coordinator
curl http://127.0.0.1:9529/health
# 用主人/共享令牌核对任务计数与备份时一致，确认服务打开的正是恢复副本
curl -H "Authorization: Bearer <token>" http://127.0.0.1:9529/api/tasks
)

# Docker 版：备份以只读挂载进容器（不先拷进服务可写卷），同一套
# O_EXCL|O_NOFOLLOW + rename 替换，属主/600 在容器内完成。
# 同样 set -eu 子 shell：停服/恢复失败绝不启动旧库。
# compose 服务 cap_drop: [ALL]，--user root 不会恢复被删的
# capability：/data 属 coordinator 且 0700，恢复进程须显式
# --cap-add DAC_OVERRIDE（进目录/写临时文件/rename）+
# CHOWN（fchown）+ FOWNER（fchmod），仅这一次 run 容器，
# 服务本身的 compose 沙箱不变。
(
set -eu
docker compose -f deploy/docker-compose.yml stop coordinator
docker compose -f deploy/docker-compose.yml run --rm -T --user root \
  --cap-add DAC_OVERRIDE --cap-add CHOWN --cap-add FOWNER \
  -v "$PWD/<备份文件>:/tmp/restore.db:ro" coordinator python3 - <<'PYEOF'
import hashlib, os, pwd, sqlite3, stat
src, data = "/tmp/restore.db", "/data"
con = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
assert con.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
con.close()
dfd = os.open(data, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY)
tmp = f".restore-{os.getpid()}"
fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL |
             os.O_NOFOLLOW, 0o600, dir_fd=dfd)
digest = hashlib.sha256()
with open(src, "rb") as f, os.fdopen(fd, "wb") as out:
    for chunk in iter(lambda: f.read(1 << 20), b""):
        digest.update(chunk); out.write(chunk)
    out.flush(); os.fsync(out.fileno())
    inode = os.fstat(out.fileno()).st_ino
    pw = pwd.getpwnam("coordinator")
    os.fchown(out.fileno(), pw.pw_uid, pw.pw_gid)
    os.fchmod(out.fileno(), 0o600)
for sidecar in ("coordinator.db-wal", "coordinator.db-shm",
                "coordinator.db-journal"):
    try: os.unlink(sidecar, dir_fd=dfd)
    except FileNotFoundError: pass
os.rename(tmp, "coordinator.db", src_dir_fd=dfd, dst_dir_fd=dfd)
st = os.stat("coordinator.db", dir_fd=dfd, follow_symlinks=False)
assert stat.S_ISREG(st.st_mode) and st.st_ino == inode
os.fsync(dfd)
print("restored sha256", digest.hexdigest(), "inode", inode)
PYEOF
docker compose -f deploy/docker-compose.yml start coordinator
curl http://127.0.0.1:9529/health
curl -H "Authorization: Bearer <token>" http://127.0.0.1:9529/api/tasks
)
```

重启后 `running` 任务自动回 `pending`。Worker 版数据在 Durable Object storage，备份策略取决于 Cloudflare 账号工具，本项目不内置导出。

建议用 cron/systemd timer 每日跑一次备份，并把备份同步到异机；只备在本机不算备份。备份含全部任务内容：拷出后立刻 `chmod 700 muse-coordinator-backups` 并按上面命令清掉卷内明文快照，异机同步前用 `age`/`gpg` 加密，不要把明文备份留在服务可写的卷里。

## 安全清单

- `COORDINATOR_TOKEN` 用随机长令牌（32 字节以上），只放 env 文件（600）/ Worker secret / compose `.env`，不进仓库、不进任务 context、不进产物。
- 中枢只绑本机或内网，对外一律 HTTPS 反代；看板与 API 同等鉴权，不要把无令牌实例暴露公网。
- 通知密钥（Bark/Telegram/Webhook）同令牌管理；任务信封与结果里不放任何凭据、私钥。
- 协作者能力声明只是声明，不是沙箱证明；`worker_client.py --command` 只跑可信命令。
- 定期备份 SQLite 并验证可恢复；升级前先备份。

---

## English summary

Two hubs, one API. Cloudflare: `cd cloudflare-worker && npx wrangler secret put COORDINATOR_TOKEN && npx wrangler deploy`. VPS systemd: `sudo sh deploy/install.sh`, set `COORDINATOR_TOKEN` in `/etc/muse-coordinator.env` (mode 600), `systemctl start muse-coordinator`. VPS Docker: `cd deploy && cp muse-coordinator.env.example .env && chmod 600 .env` (chmod before writing the token; then set a long random token in `.env`), `docker compose up -d --build` — stdlib-only image (`python:3.12-slim`, entrypoint `python3 -m coordinator.server`, no FastAPI), SQLite on the `coordinator-data` volume at `/data/coordinator.db`, bound to `127.0.0.1:9529`. Env: `HOST`, `PORT` (9529), `DB_PATH`, `COORDINATOR_TOKEN`, optional `BARK_KEY` / `TELEGRAM_BOT_TOKEN`+`TELEGRAM_CHAT_ID` / `NOTIFY_WEBHOOK_URL`. Back up with `deploy/backup_sqlite.sh` (Python stdlib online backup against the live DB, `umask 077`, 14-day retention) — for Docker, one `&&` chain handling only this run's snapshot (full commands in the Chinese section above): capture the filename the in-container backup prints (a failed backup stops the chain; an older in-volume snapshot never poses as this run's), copy just that file into a pre-created `700` host dir, require the in-volume source and host copy `sha256` to match, and only then delete that one in-volume file -- a snapshot a concurrent backup publishes after the copy is never deleted, and any failure keeps the in-volume snapshot; never copy the live `.db` file first (stop the container if you must copy files). Restore is symlink-safe and fail-stop (full commands above): run it in a `set -eu` subshell so a failed staging copy (stale staged backup removed first), stop, or restore never proceeds to start the service on the old database; stage and integrity-check the backup in a root-only location (Docker: read-only mount, and because compose drops all capabilities `--user root` alone cannot open the `0700` coordinator-owned `/data` or `fchown`/`fchmod` -- the one-off restore container adds `--cap-add DAC_OVERRIDE --cap-add CHOWN --cap-add FOWNER`, the service sandbox itself unchanged), create the replacement inside the data dir with `O_EXCL|O_NOFOLLOW`, write it, set `coordinator` ownership and mode `600`, remove stale `-wal`/`-shm`/`-journal` sidecars, `rename` it over `coordinator.db` (replacing any planted symlink itself, never following it), verify the inode, then start and confirm `/health` plus the authenticated task counts — never `cp`/`install` straight onto the target path in the service-writable dir. Always put HTTPS in front for external access and never commit real tokens, domains, or IPs.

Gathering several Muse agents (all three options): deploy exactly one hub; every Muse connects to the same hub URL (`*.workers.dev` for Worker, HTTPS domain for a remote VPS, localhost/private address locally), shares one token, and runs `worker_client.py` under a unique `--worker` name and `--caps`, while the lead Muse creates tasks and collects results. See [MULTI-CLAUDE.en.md](MULTI-CLAUDE.en.md).
