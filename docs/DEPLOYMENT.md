# 部署指南 / Deployment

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
# 事务未提交时拷出的副本可能不一致），再把备份快照拷出卷
docker compose -f deploy/docker-compose.yml exec -T \
  -e DB_PATH=/data/coordinator.db -e BACKUP_DIR=/data/backups \
  coordinator sh -s < deploy/backup_sqlite.sh
docker compose -f deploy/docker-compose.yml cp \
  coordinator:/data/backups ./muse-coordinator-backups
```

脚本用 Python 标准库 `sqlite3` 在线备份 API（一致性快照，无需停服、不依赖 `sqlite3` CLI；`umask 077` 使备份目录/文件创建即 700/600），产物 `coordinator-<UTC时间戳>.db`，默认保留 14 天（`BACKUP_KEEP_DAYS` 可调）。若只能拷文件，必须先停止容器再拷。

恢复（停服后拷回，并恢复服务账号属主与 600 权限，否则 `coordinator` 用户打不开恢复库）：

```bash
# systemd 版
sudo systemctl stop muse-coordinator
sudo cp <备份文件> /opt/muse-task-coordinator/data/coordinator.db
sudo rm -f /opt/muse-task-coordinator/data/coordinator.db-wal \
           /opt/muse-task-coordinator/data/coordinator.db-shm \
           /opt/muse-task-coordinator/data/coordinator.db-journal
sudo chown coordinator:coordinator /opt/muse-task-coordinator/data/coordinator.db
sudo chmod 600 /opt/muse-task-coordinator/data/coordinator.db
sudo systemctl start muse-coordinator

# Docker 版（拷入卷的文件默认属 root，须在容器内改回 coordinator 属主）
docker compose -f deploy/docker-compose.yml stop coordinator
docker compose -f deploy/docker-compose.yml cp \
  <备份文件> coordinator:/data/coordinator.db
docker compose -f deploy/docker-compose.yml run --rm --user root coordinator \
  sh -c 'rm -f /data/coordinator.db-wal /data/coordinator.db-shm /data/coordinator.db-journal \
         && chown coordinator:coordinator /data/coordinator.db \
         && chmod 600 /data/coordinator.db'
docker compose -f deploy/docker-compose.yml start coordinator
```

重启后 `running` 任务自动回 `pending`。Worker 版数据在 Durable Object storage，备份策略取决于 Cloudflare 账号工具，本项目不内置导出。

建议用 cron/systemd timer 每日跑一次备份，并把备份同步到异机；只备在本机不算备份。备份含全部任务内容：拷出后立刻 `chmod 700 muse-coordinator-backups`，异机同步前用 `age`/`gpg` 加密，不要把明文备份留在服务可写的卷里。

## 安全清单

- `COORDINATOR_TOKEN` 用随机长令牌（32 字节以上），只放 env 文件（600）/ Worker secret / compose `.env`，不进仓库、不进任务 context、不进产物。
- 中枢只绑本机或内网，对外一律 HTTPS 反代；看板与 API 同等鉴权，不要把无令牌实例暴露公网。
- 通知密钥（Bark/Telegram/Webhook）同令牌管理；任务信封与结果里不放任何凭据、私钥。
- 协作者能力声明只是声明，不是沙箱证明；`worker_client.py --command` 只跑可信命令。
- 定期备份 SQLite 并验证可恢复；升级前先备份。

---

## English summary

Two hubs, one API. Cloudflare: `cd cloudflare-worker && npx wrangler secret put COORDINATOR_TOKEN && npx wrangler deploy`. VPS systemd: `sudo sh deploy/install.sh`, set `COORDINATOR_TOKEN` in `/etc/muse-coordinator.env` (mode 600), `systemctl start muse-coordinator`. VPS Docker: `cd deploy && cp muse-coordinator.env.example .env && chmod 600 .env` (chmod before writing the token; then set a long random token in `.env`), `docker compose up -d --build` — stdlib-only image (`python:3.12-slim`, entrypoint `python3 -m coordinator.server`, no FastAPI), SQLite on the `coordinator-data` volume at `/data/coordinator.db`, bound to `127.0.0.1:9529`. Env: `HOST`, `PORT` (9529), `DB_PATH`, `COORDINATOR_TOKEN`, optional `BARK_KEY` / `TELEGRAM_BOT_TOKEN`+`TELEGRAM_CHAT_ID` / `NOTIFY_WEBHOOK_URL`. Back up with `deploy/backup_sqlite.sh` (Python stdlib online backup against the live DB, `umask 077`, 14-day retention) — for Docker run it inside the container (`docker compose -f deploy/docker-compose.yml exec -T -e DB_PATH=/data/coordinator.db -e BACKUP_DIR=/data/backups coordinator sh -s < deploy/backup_sqlite.sh`) and copy the snapshot out; never copy the live `.db` file first (stop the container if you must copy files). Restore while stopped, then restore ownership/permissions before starting (`chown coordinator:coordinator` + `chmod 600` on the DB file; for Docker do the chown inside the container via `docker compose run --rm --user root coordinator sh -c '...'`, since copied-in files are root-owned), and remove stale `-wal`/`-shm`/`-journal` sidecars. Always put HTTPS in front for external access and never commit real tokens, domains, or IPs.

Gathering several Muse agents (all three options): deploy exactly one hub; every Muse connects to the same hub URL (`*.workers.dev` for Worker, HTTPS domain for a remote VPS, localhost/private address locally), shares one token, and runs `worker_client.py` under a unique `--worker` name and `--caps`, while the lead Muse creates tasks and collects results. See [MULTI-CLAUDE.en.md](MULTI-CLAUDE.en.md).
