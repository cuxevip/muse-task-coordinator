# 更新日志
## v0.6.0
- 新增双语安装使用教程：`docs/WORKER.md` / `docs/WORKER.en.md`（Cloudflare 登录、配置、Secret、部署、验证、协作者接入、更新回滚与排障）与 `docs/VPS.md` / `docs/VPS.en.md`（systemd/Docker 安装、HTTPS 反代、协作者接入、备份恢复、更新与排障）；README 中英入口同步。
- 文档与部署（合并 FULL 包优点，按本项目 API 改写）：新增 `docs/API.md`（中英双语，路由/信封/状态/事件全表，含 v0.6 新接口）、`docs/ARCHITECTURE.md`（中枢边界、单写语义、编排模式）、`docs/DEPLOYMENT.md`（中英双语，Worker/systemd/Docker 三种部署、备份恢复、安全清单）、`docs/EXAMPLES.md`、`docs/SOP_TEMPLATES.json`（角色/SOP/双账本约定模板）。
- Docker 部署：`deploy/Dockerfile`（python:3.12-slim，非 root，/health 健康检查）+ `deploy/docker-compose.yml`（入口 `coordinator/server.py`，`DB_PATH=/data/coordinator.db` 命名卷，只绑 127.0.0.1:9529），标准库零依赖，不引入 FastAPI。
- `deploy/backup_sqlite.sh`：Python 标准库在线备份 API 一致性快照，默认保留 14 天。
- 代码合并 FULL 包优点（Python 与 Worker 同步）：`input_required`/`canceled` + approve/cancel/ledger/templates/maintenance-stalls 接口、role/expected_output/acceptance/budget、结果护栏（验收须 acceptance_passed、50KB 上限、凭据模式拒绝）、双账本、能力卡并发领取、停滞检测；SQLite/DO 持久化新字段、旧数据自动补默认。Python 测试 39/39，Worker 测试 12/12。
## v0.5.0
- 合并 Node 版优点：事件 Trace（append-only，`/api/events` 按任务/类型/序号查）、`idempotency_key` 去重（建任务与结果回传，重复只生效一次）、`artifacts` 产物引用（结果/汇总/看板）、`/health` 免鉴权存活、`/api/summary` JSON 汇总；SQLite/DO 持久化事件与去重键，重启不丢。
- 合并 multi-muse-coordinator 优点：看板导出 Markdown（`/api/export.md`）、`/api/state` 一站式状态、`orchestrator_demo.py` 编排演示（幂等 DAG）、caps 能力领取（任务 `required_capabilities` 过滤、worker_client `--caps`、领取信封带 upstream_results）。
- Python 与 Worker 中枢同步实现。Python 测试 26/26，Worker 测试 5/5。
## v0.4.0
- 完整方案文档 DESIGN.md/DESIGN.en.md；任务优先级、协作者注册与在线状态、heartbeat 过期重派、 Bark/Telegram/Webhook 完成通知；Python 与 Worker 中枢同步实现，worker_client 心跳。Python 测试 16/16，Worker 测试 3/3。
## v0.3.0
- 协作中枢部署：Cloudflare Worker 版队列 API（Durable Object、Bearer 鉴权、看板）与 VPS 部署（systemd/SQLite/nginx/一键安装），协作者客户端 worker_client.py。Python 测试 12/12，Worker 测试 2/2，生产中枢真机全链路验证。
## v0.2.0
- 共同协作：分发协议（task/claim/heartbeat/result）、子代理/命令/HTTP 适配器、SQLite 持久化断点续跑、Web 看板与协作 API。测试 10/10。
## v0.1.0
- 骨架：任务队列、并行分发、重试、依赖门控、Markdown 汇总，测试 5/5。
