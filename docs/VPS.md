# VPS 使用与安装教程

[English](VPS.en.md) · [部署总览](DEPLOYMENT.md) · [API](API.md) · [Worker 教程](WORKER.md) · [多 Muse 聚合教程](MULTI-MUSE.md)

VPS 版与 Cloudflare Worker 版使用同一套 API，适合需要自托管数据、内网部署或完全控制备份的场景。中枢是 Python 标准库程序，零第三方依赖，SQLite 保存队列；生产部署二选一：

- **systemd**：直接装到 Debian/Ubuntu VPS，系统用户运行。
- **Docker Compose**：容器运行，SQLite 放在命名卷。

两种方式默认都只监听本机 `127.0.0.1:9529`。对外访问必须经 HTTPS 反向代理，不要把无令牌或明文 HTTP 的中枢裸露公网。下文全部使用占位符，真实令牌、域名与 IP 不要提交进仓库。

## 1. 准备

- 一台 Debian/Ubuntu VPS，具备 `sudo` 权限。
- systemd 方式需要 Python 3.12+（与 README 徽章、Docker 镜像一致；凭据扫描的占有量词本身需 3.11+）；`deploy/install.sh` 会在覆盖旧程序前检查 systemd `ExecStart` 实际使用的解释器版本，不合格直接退出、旧服务原样保留。Docker 方式需要 Docker Engine 与 Compose 插件。
- 若对外提供服务，准备已解析到 VPS 的域名与 HTTPS 证书。

```bash
git clone https://github.com/jimu2000/muse-task-coordinator.git
cd muse-task-coordinator
python3 -m unittest discover -s tests
```

## 2. 方式一：systemd 安装

### 一键自动部署（推荐）

不想自己操作？把 [发给 Muse 的一键部署提示词](DEPLOY-PROMPT.md) 整段复制发给 Muse，它会替你部署并验证。

在 VPS 上以 root 运行一条命令即可：自动装 git/python3、克隆源码、生成随机令牌（只显示一次，请存入密码管理器）、安装并启动 systemd 服务、做健康检查。再次运行同一条命令即更新（拉最新代码、重装、重启），已有令牌与数据库不覆盖：

```bash
curl -fsSLO https://raw.githubusercontent.com/jimu2000/muse-task-coordinator/main/deploy/bootstrap.sh && cat bootstrap.sh && sudo sh bootstrap.sh
```

也可运行命令时用环境变量 COORDINATOR_TOKEN 预置自己的令牌（不要写进脚本或仓库）。脚本源码在 `deploy/bootstrap.sh` + `deploy/install.sh`，介意管道执行可先下载审阅再运行。部署后按下面「启动并验证」检查，并配 HTTPS 反向代理对外。

### 手动安装

在仓库根目录运行安装脚本：

```bash
sudo sh deploy/install.sh
```

脚本会：

- 创建系统用户 `coordinator`（无登录 shell）；
- 把 `coordinator/`、`worker_client.py` 与 `app.py` 复制到 `/opt/muse-task-coordinator/`；
- 首次安装时把示例配置复制为 `/etc/muse-coordinator.env` 并设为 `600`，令牌为空/占位符时自动生成随机令牌并只显示一次（已有真实令牌保留）；
- 安装、启用并启动 `muse-coordinator` systemd 服务，最后做 `/health` 健康检查。

生成随机长令牌并存入密码管理器，再编辑配置：

```bash
openssl rand -hex 32   # 示例；输出不要贴到聊天或提交到 Git
sudoedit /etc/muse-coordinator.env
sudo chmod 600 /etc/muse-coordinator.env
```

配置示例（把占位符换成自己的令牌）：

```ini
HOST=127.0.0.1
PORT=9529
DB_PATH=/opt/muse-task-coordinator/data/coordinator.db
COORDINATOR_TOKEN=<your-random-token>
```

可选通知变量也可写入同一文件：`BARK_KEY`、`TELEGRAM_BOT_TOKEN` + `TELEGRAM_CHAT_ID`、`NOTIFY_WEBHOOK_URL`。它们与令牌同等敏感，不要提交。通知 webhook 不跟随重定向（3xx 不算送达、通知体不转发重定向目标）：`NOTIFY_WEBHOOK_URL` 必须是直接接受 POST 并返回 2xx 的最终地址，切换接收端时先改指向新最终地址、再用 `retry-notifications` 补发，不要靠旧地址重定向。

启动并验证：

```bash
sudo systemctl restart muse-coordinator
sudo systemctl status muse-coordinator --no-pager
curl http://127.0.0.1:9529/health

read -rsp 'Coordinator token: ' COORDINATOR_TOKEN; echo; export COORDINATOR_TOKEN
curl -H "Authorization: Bearer $COORDINATOR_TOKEN" http://127.0.0.1:9529/api/tasks
```

常用运维命令：

```bash
sudo systemctl restart muse-coordinator
sudo journalctl -u muse-coordinator -f
sudo systemctl stop muse-coordinator
```

服务以 `coordinator` 用户运行，带 `NoNewPrivileges`、`ProtectSystem=strict`、`PrivateTmp` 等加固；只有 `/opt/muse-task-coordinator` 可写。重启后，原 `running` 任务会自动回到 `pending` 等待重新领取。

## 3. 方式二：Docker Compose 安装

```bash
cd deploy
cp muse-coordinator.env.example .env
chmod 600 .env
# 再编辑 .env，把 COORDINATOR_TOKEN 换成随机长令牌；.env 不要提交
docker compose up -d --build
docker compose ps
curl http://127.0.0.1:9529/health
```

说明：

- 先 `chmod 600 .env` 再写入令牌，避免令牌短暂处于宽松权限。
- 镜像基于 `python:3.12-slim`，入口为 `python3 -m coordinator.server`，非 root 运行，零第三方依赖。
- 容器内监听 `0.0.0.0:9529`，但 Compose 只把宿主机 `127.0.0.1:9529` 映射进去；SQLite 在命名卷 `coordinator-data` 的 `/data/coordinator.db`。
- 通知变量写进 `.env` 即可，变量名与 systemd 方式相同。

常用运维命令（在 `deploy/` 目录执行）：

```bash
docker compose logs -f coordinator
docker compose restart coordinator
docker compose down        # 停止容器；命名卷默认保留
```

不要用 `docker compose down -v`，除非确认要删除 SQLite 数据卷。

## 4. 对外访问：HTTPS 反向代理

中枢本身只监听本机。需要协作者从外网接入时，用 nginx 等反向代理提供 HTTPS，中枢挂在子路径 `/muse` 下（看板 `https://你的域名/muse/`，健康检查 `https://你的域名/muse/health`）。示例文件是 `deploy/nginx.conf.example`，核心配置如下：

```nginx
server {
    listen 443 ssl;
    server_name coordinator.example.com;
    ssl_certificate     /etc/letsencrypt/live/coordinator.example.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/coordinator.example.com/privkey.pem;
    location = /muse { return 301 /muse/; }
    location /muse/ {
        proxy_pass http://127.0.0.1:9529/;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header X-Forwarded-Prefix /muse;
        proxy_set_header Accept-Encoding "";
        proxy_redirect / /muse/;
        sub_filter_once off;
        sub_filter '"/api/' '"/muse/api/';
        sub_filter '"/task/' '"/muse/task/';
        sub_filter '"/logout"' '"/muse/logout"';
        sub_filter '"/login"' '"/muse/login"';
        sub_filter 'action=/logout' 'action=/muse/logout';
        sub_filter 'action=/login' 'action=/muse/login';
        sub_filter 'action=/setup' 'action=/muse/setup';
    }
}
```

把域名与证书路径换成自己的，测试配置后再重载 nginx。

**自动反代/适配（推荐）**：一键安装（bootstrap）装完会自动跑 `deploy/nginx-auto.sh`：未装 nginx 时自动安装并生成 `/muse/` 反代；已装 nginx 时不重装、不覆盖现有站点——目标域名已有 server 块就把反代片段 include 插入/更新到该块，没有才新建独立站点文件；改前带时间戳备份，`nginx -t` 失败自动回滚。带域名安装：

```bash
# 交互安装会二选一：绑定域名（自动正式证书）或用 IP（IP 证书/自签回落），
# 装完问添加几个新 Muse 并弹出快速添加命令（预授权已开，逐条发给对应 Muse）
MUSE_DOMAIN=hub.example.com sudo -E sh bootstrap.sh
# 非交互预设：MUSE_USE_IP=1 用 IP；MUSE_QUICK_ADD_COUNT=5 生成 5 条；
# MUSE_QUICK_ADD="muse-1 muse-2" 显式名单优先；数量 0 不生成
# 或装完后单独跑：MUSE_DOMAIN=hub.example.com sudo -E sh deploy/nginx-auto.sh
```

参数：`MUSE_DOMAIN` 对外域名（交互安装时会问，留空走 IP 自签回落）、`MUSE_PATH` 子路径（默认 `/muse`）、`MUSE_EMAIL` certbot 邮箱、`MUSE_NGINX=off` 跳过、`MUSE_CERTBOT=off` 不自动签证书、`MUSE_SELF_SIGNED=off` 没域名时只出片段。

**自动证书三路（照搬 M_Bot 套路）**：①有域名 + Cloudflare 凭据（`CF_API_TOKEN`，或 `CF_API_KEY`+`CF_EMAIL`）→ certbot DNS-01 自动申请（凭据文件 600 临时落盘、用后删除，不依赖 80 端口）；②有域名无 CF 凭据 → `certbot certonly --webroot` http-01（不用 `--nginx` 插件，443 vhost 脚本自己写，续期 deploy hook 自动重载 nginx；80 被非 nginx 进程占时先检测并四要素提示）；③没域名 → 自签证书 IP 访问（`https://<服务器IP>/muse/`，浏览器提示不受信任属预期；`MUSE_IP_CERT=on` 且本机有 lego + `MUSE_PUBLIC_IP` 时尝试 Let's Encrypt IP 证书 shortlived，失败回落自签）。装完自检证书颁发者/有效期/域名匹配 + health。失败不中断中枢，修好后重跑幂等。防火墙只开放 SSH 与 HTTPS，不要直接开放 `9529` 到公网。看板与 API 同等敏感；不要把令牌放进 URL，长期浏览器访问应另加访问控制。

## 5. 创建任务与接入协作者

```bash
export HUB='https://coordinator.example.com/muse'
read -rsp 'Coordinator token: ' COORDINATOR_TOKEN; echo; export COORDINATOR_TOKEN

curl -H "Authorization: Bearer $COORDINATOR_TOKEN" -H 'Content-Type: application/json' \
  -X POST "$HUB/api/tasks" \
  -d '{"title":"调研","prompt":"查资料并汇总","context":"任务背景与验收标准","priority":10}'
```

协作者在任意机器上运行客户端（需有本仓库的 `worker_client.py` 与 Python 3）：

```bash
python3 worker_client.py \
  --hub "$HUB" \
  \
  --worker muse-2 \
  --caps research,coding \
  --tools git,web \
  --max-concurrency 1 \
  --command '<agent 命令>'
```

- 客户端自动注册能力卡、领取任务、每 60 秒发心跳并回传结果；先加 `--once` 验证单轮。
- 命令从标准输入读取任务信封 JSON，标准输出作为结果；非零退出回传失败并触发重试。
- 标准输出为 `{"result":"...","artifacts":[{"name":"报告","url":"https://example.com/report"}]}` 时附产物引用。命令退出码为 0 不自动声明验收通过：带 `acceptance` 的任务须由命令 JSON 输出 `"acceptance_passed":true`，或操作者确认命令本身会验收后加 `--attest-acceptance`。
- `--command` 只运行可信命令；能力声明不是沙箱或权限证明。
- 完整字段、状态与错误码见 [API.md](API.md)。

### 把几个 Muse 聚到这个 VPS 中枢

systemd 与 Docker 两种装法聚合方式相同：几个 Muse 连同一个中枢、共用同一把 `COORDINATOR_TOKEN`、各自取唯一名字，不要每个 Muse 各装一个中枢。区别只在地址：只有与中枢同机的 Muse 可用 `http://127.0.0.1:9529`；其他机器（包括内网机器）的 Muse 必须用第 4 节的 HTTPS 反代域名（如 `https://coordinator.example.com/muse`），不要直连 `9529`、不要明文 HTTP 传令牌。

```bash
export HUB='https://coordinator.example.com/muse'   # 外网 Muse 用 HTTPS 域名；同机可用 http://127.0.0.1:9529
# Muse 1（调研机）：--worker muse-research --caps research,web
# Muse 2（编码机）：--worker muse-coder    --caps coding,testing
# Muse 3（审查机）：--worker muse-reviewer --caps review,security
python3 worker_client.py --hub "$HUB" \
  --worker muse-coder --caps coding,testing --max-concurrency 1 \
  --command '<agent 命令>'
```

主 Muse 用 `POST /api/tasks` 拆任务下发（写全 `context`、`required_capabilities`、`depends_on`、`acceptance`），各 Muse 按能力领取、心跳、回传，主 Muse 看 `/api/workers`、`/api/state`、`/api/summary` 汇总验收。只能发消息、不能常驻进程的 Muse 用 API 加入的提示词、聚合验证清单与排障见 [MULTI-MUSE.md](MULTI-MUSE.md)。

编排演示：

```bash
MUSE_HUB_URL="$HUB" COORDINATOR_TOKEN="$TOKEN" python3 orchestrator_demo.py --wait
```

## 6. 备份与恢复

使用在线备份脚本，不要在服务运行时直接复制 `.db` 主文件：

```bash
# systemd 版（默认备份 /opt/muse-task-coordinator/data/coordinator.db）
sudo sh deploy/backup_sqlite.sh

# Docker 版：在容器内在线备份，再把快照拷出。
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

脚本用 Python 标准库在线备份 API 生成一致性快照，默认保留 14 天（`BACKUP_KEEP_DAYS` 可调），备份目录与文件权限收紧。建议用 cron 或 systemd timer 每日备份，并同步到异机；只备在本机不算备份。备份含全部任务内容：拷出后立刻 `chmod 700 muse-coordinator-backups`，异机同步前用 `age`/`gpg` 加密，不要把明文备份留在服务可写的卷里。

恢复必须停服后进行，并恢复属主与 `600` 权限、删除旧的 `-wal`/`-shm`/`-journal` 附属文件。systemd 与 Docker 的完整恢复命令见 [DEPLOYMENT.md](DEPLOYMENT.md#备份与恢复vps-sqlite)。升级前先备份，并实际演练一次恢复。

## 7. 更新、回滚与令牌轮换

更新前先备份，再拉取新代码并跑测试：

```bash
git pull
python3 -m unittest discover -s tests
```

- systemd：重新运行 `sudo sh deploy/install.sh` 覆盖程序文件（已有 `/etc/muse-coordinator.env` 不会被覆盖），然后 `sudo systemctl restart muse-coordinator` 并检查 `/health`。注意安装脚本会把程序目录属主重置为 `coordinator`，数据库文件保留在原目录。
- Docker：在 `deploy/` 运行 `docker compose up -d --build` 重建并滚动重启，命名卷数据保留；随后检查 `/health` 与日志。
- 轮换令牌：把 env 文件中的 `COORDINATOR_TOKEN` 改为新随机值，再逐个更新协作者，预留短暂停机窗口。systemd 版执行 `sudo systemctl restart muse-coordinator` 即生效；Docker 版必须在 `deploy/` 执行 `docker compose up -d --force-recreate coordinator` 重建容器——`docker compose restart` 不会更新容器环境变量，旧令牌会继续有效。轮换后验证：用旧令牌请求 `/api/tasks` 应返回 `401`，用新令牌应返回 `200`。

### 回滚/降级前置条件：归档创建键与共享令牌轮换

Python/SQLite 中枢与 Worker 中枢口径一致：不支持归档的旧代码做创建去重时只查活跃集，完全看不到已归档任务及其创建幂等键；降级后只要有人重放某个仍归档任务的创建键，旧代码就会再建一个重复任务。启用独立身份后旧共享令牌即使仍留在 env 中也会失效，但不支持独立身份的旧代码会重新接受它——保留 env 直接降级等于把已撤销协作者的权限一并恢复。回滚到这类旧版之前必须先满足下面清单，启动旧版、恢复写入之前逐项核对：

1. 先确保主人令牌可用：若已配置独立身份（`COORDINATOR_WORKER_TOKENS`）却未配置 `COORDINATOR_OWNER_TOKEN`，先配置一把与共享/各协作者令牌都不同的主人令牌（>=32 字符随机）、重启服务，并确认它能通过 `POST /api/maintenance/rollback-payloads` 鉴权——否则共享令牌已失效（`401`）、协作者令牌调维护接口 `403`，第 2 步盘点无从执行。暂停创建方、协作者与一切写入，等待已发出的请求全部结束；按第 6 节做一次在线备份，并记录当前版本与备份位置。
2. 用主人令牌只读盘点（`POST /api/maintenance/rollback-payloads`，`{}`；不回收租约、不发送通知，不要用会回收租约的 `GET /api/tasks` 枚举）：报告按裸创建键比对活跃集与归档集的**全部**承载任务，只记任务 ID、不要回显或外发原始键。分两类：`archived_create_key_*` 只列无活跃承载且无冲突的归档键（missing，重放会重复建任务）；`create_key_conflict_*` 列同键异任务冲突——同一裸键被不同任务承载，归档-活跃、归档-归档、**活跃-活跃**均算（即使没有归档任务也要盘点活跃-活跃冲突：旧代码只按裸键索引，重放可能返回另一任务），冲突载体只列冲突、绝不双列进归档清单，且冲突存在时 `safe_to_rollback=false`。报告另列 `pending_notification_task_ids`（活跃 `done`/`failed` 中终态通知未送达者，从旧到新）：降级前先记录此清单，再按单次调用外部子请求限额分批提交互不重叠的 `task_ids` 调 `POST /api/maintenance/retry-notifications` 补发（Workers Free 每批至多 50 个、留余量可更小；Python 中枢同样分批核对），逐批核对 `delivered`/`settled`/`failed`/`skipped` 并集覆盖清单（`settled` 未发送、不计送达，单独记录需人工补发的渠道，即使 `pending_count=0`），无法清零则记录清单人工补发；报告另列 `unpersisted_notification_task_ids`（已送达未落盘：一并提交补发只补存不重发，确认 `persistence_pending` 为空）、`unconfirmed_notification_task_ids`（旧版尝试记录：与接收方对账后才显式补发）与 `archived_dependency_parent_task_ids`（归档 `done` 父任务：恢复仍可能被 `depends_on` 引用的，或确认父 ID 已退役）；补发前确认 `NOTIFY_WEBHOOK_URL` 指向直接接受 POST 并返回 2xx 的最终地址（webhook 不跟随重定向）。**未持久化通知补存细节**：`unpersisted_notification_task_ids` 非空时 `pending_notification_task_ids` 可为 `[]`，只读盘点不会自动保存；Worker 中枢无此内存状态、恒为 `[]`，Python 中枢可非空。补存须同样分批提交互不重叠的 `task_ids`，逐批确认保存成功且返回 `persistence_pending=[]`（Python 中枢），停进程/部署旧版前再只读复检确认该清单已清空。无法可靠盘点时按「仍有可重放归档创建键」处理。
3. 满足回滚部署门槛（二选一，与 Worker 中枢同口径）：①无承载归档键用 `POST /api/maintenance/unarchive` 把清单中的任务全部恢复回活跃集（受活跃配额与依赖约束，装不下就先归档活跃终态任务腾位、分批恢复），冲突先解除/退役，复检确认 `safe_to_rollback=true` 且 `archived_create_key_count=0` 且 `create_key_conflict_count=0`；或②暂停重放例外——复检唯一剩余问题是创建键冲突和/或无承载归档键（`blockers` 至多 `["create_key_conflicts_present"]`、警告至多含上述创建键两类与已按盘点处理/确认的 `archived_dependency_parents_present`/`unconfirmed_notifications_present`），且已确认所有创建方暂停一切创建键重放（清单键已退役或保证不重放），保持暂停直至重新升级到能读归档创建记录的版本、把清单任务恢复或解除冲突，此时冲突存在 `safe_to_rollback` 仍为 `false` 亦可降级。冲突键仅恢复归档载体不能解除（双活跃时旧裸键索引仍分不清，活跃-活跃冲突同理须暂停该键一切作用域重放或先解除/退役冲突）；冲突仍在且无法保证暂停重放的，不要降级、不要恢复该键重放。缺失/损坏/孤儿/仍未转换的拆分载荷及其他任何 blocker 不得用暂停例外。**恢复后复检**：所有 `unarchive` 完成后须重新枚举 `pending_notification_task_ids`（带旧格式通知标记的归档任务恢复后会重新进入待通知清单），按通知步骤补发或记录人工补发清单，然后再复检回滚部署门槛；恢复前的枚举/补发结果不得代替。
4. 两者都做不到就不要回滚、不要恢复创建重放。降级后仍需访问归档历史的，也须先按①恢复需要的任务：旧代码不会展示归档任务。
5. **启动旧版前轮换共享令牌**：把 env 文件中的旧 `COORDINATOR_TOKEN` 移除或替换为一把新的随机值（与旧共享令牌、主人令牌及各独立身份令牌都不同），绝不保留旧值让旧代码重新接受；新令牌只发给仍获授权的协作者，已撤销/离队协作者不发，没有仍授权协作者时新值不分发给任何人。旧代码不认识独立身份令牌，协作者改用这把新共享令牌接入。systemd 版改 env 后 `sudo systemctl restart muse-coordinator` 生效；Docker 版必须在 `deploy/` 执行 `docker compose up -d --force-recreate coordinator` 重建容器（`docker compose restart` 不更新容器环境变量，旧令牌会继续有效）。
6. 部署旧版后、恢复写入前逐项验证：`/health` 正常、主人令牌可读任务列表；用旧共享令牌请求协作者接口（如 `POST /api/workers` 注册）必须返回 `401`；用新令牌走一遍协作者流程——以仍授权协作者自己的名字注册成功、领取请求不返回 `401`（无可领任务返回 `204`，或领到预期任务后按正常心跳/回传处理，不要用假名字抢任务）。任一项不符就保持写入暂停、先排查，不要靠 `/health` 与主人令牌检查通过就恢复写入——这两项发现不了旧共享令牌权限恢复。恢复写入后若重新升级并再次归档带创建键的任务，下一次降级须重走本清单。

## 8. 常见问题

| 现象 | 检查 |
|---|---|
| 服务起不来 | `journalctl -u muse-coordinator` 或 `docker compose logs coordinator`；常见原因是 env 文件缺失、令牌未改、端口被占用、数据库目录不可写 |
| `/health` 正常但 API 未授权 | 请求头是否为 `Authorization: Bearer <token>`，令牌是否与 env 文件一致，改后是否重启 |
**换域名/换主地址（不用重装）**：新域名 DNS 指过来 → `MUSE_DOMAIN=新域名 sudo -E sh deploy/nginx-auto.sh` 自动证书写新站点 → 看板「配置下发」填新地址，worker 轮询自动跟随（离线成员回来后 `switch-hub.py --hub https://新域名/muse --worker <名字>` 只换 host）→ 令牌/数据不变。IP 版换域名同理。

| 外网打不开 | 中枢只监听本机是预期行为；检查 HTTPS 反代、域名解析、证书与防火墙，不要直接开放 `9529` |
| 领取返回 `204` | 没有满足依赖与能力的待领取任务，或协作者并发已满 |
| 任务反复重派 | 协作者未发心跳、执行超时，或结果被护栏拒绝；查看 `/api/events` 与任务状态 |
| 恢复后打不开数据库 | 恢复文件属主不是 `coordinator` 或权限不对；按部署文档恢复属主与 `600`，并清理旧附属文件 |

## 9. 安全清单

- 两把令牌都至少 32 字符随机、互不相同，只放 `600` 的 env 文件与密码管理器；install.sh 自动生成双令牌并只显示一次，占位符/弱令牌拒绝启动。协作者令牌只能注册/领取/回传；建任务、看板/汇总、approve/cancel/ledger 必须用主人令牌。程序代码归 root 只读、服务用户只写 `data/`，数据库 `600`。**独立身份（v0.7，推荐）**：在 env 文件加 `COORDINATOR_WORKER_TOKENS={"muse-2":{"token":"<>=32随机>","capabilities":["research"]}}` 并重启，每个 Muse 用自己的令牌+绑定名字接入，冒名 403、能力钳制到分配上限；配置后共享 `COORDINATOR_TOKEN` 立即失效，撤销只删一条。
- 中枢只绑本机或内网，对外一律 HTTPS；防火墙不开放 `9529`。
- 通知密钥与令牌同等管理；任务与结果中不放密码、私钥或长期凭据。
- 定期备份并验证可恢复；升级前先备份。
- 不想维护服务器时，改用 [Worker 教程](WORKER.md)。
