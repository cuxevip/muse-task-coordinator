# 更新日志
## v0.6.1
- 安全审计全链加固：主人令牌最小权限（设主人令牌后协作者只能注册/领取/回传，不能注入任务/读他人上下文/改写任务）；`claim_id` 回传必填且不在列表/事件中泄露（幂等键同）；无令牌默认拒绝、占位/弱/相同令牌拒绝启动；令牌常数时间比较、响应安全头、看板不存令牌到 localStorage；worker_client 令牌走环境变量、强制 HTTPS（回环除外）、拒绝重定向；通知/适配器外发同样校验；VPS 代码 root 只读+`data/` 状态目录隔离、双令牌自动生成、数据库 600、systemd/Docker 沙箱收紧；bootstrap 校验远程/属主并可锁定 commit；Actions 密钥只进部署步骤、checkout 不持久化凭据。
- 安全默认：两端中枢未设置任何令牌时 API 一律 401（`/health` 除外），本地开发须显式 `ALLOW_NO_AUTH=1` 才放行。
- README 中英双语徽章（版本/许可证/Python/Cloudflare Worker/Stars/问题/讨论评论/最后提交）与讨论评论入口；GitHub Discussions 评论已打开。
- 多 Muse 聚合教程：新增 `docs/MULTI-MUSE.md` / `.en.md`（一个中枢、同一地址同一令牌、唯一名字与能力、主 Muse 拆活汇总、只能发消息的 Muse 的 API 加入提示词、验证清单与排障）；Worker / VPS（systemd+Docker）/ 一键部署提示词三个方案与 README、部署总览均补「怎么把几个 Muse 聚在一起」说明，中英同步。
- Worker 自动部署：`docs/WORKER.md` / `.en.md` 顶部醒目大按钮一键自动部署；一键 Deploy to Cloudflare 按钮（子目录 `cloudflare-worker/`，`.dev.vars.example` 声明 `COORDINATOR_TOKEN`、package.json 绑定说明，Durable Object 自动开通）、GitHub Actions 工作流 `deploy-worker.yml` 完整内容（教程内嵌，网页端创建后测试+自动部署，缺 Cloudflare Secret 时跳过不报红）、Workers Builds 连 Git 说明；README 与 WORKER 教程中英同步。
- 发给 Muse 的一键部署提示词：新增 `docs/DEPLOY-PROMPT.md` / `.en.md` 三段可复制提示词（Worker / VPS / 让 Muse 判断），含令牌安全边界与部署后验证要求；README 与两教程入口同步。
- VPS 一键自动部署：新增 `deploy/bootstrap.sh`（curl 一条命令装依赖、克隆/更新源码），`deploy/install.sh` 升级为幂等自动部署（自动生成随机令牌只显示一次、已有令牌/数据库保留、启服务并健康检查，重跑即更新）；README 与 VPS 教程中英同步。
## v0.6.0
- PR #1 第二轮 CodeRabbit 审查修复（16 条 inline + 架构审查，Python 与 Worker 同步）：`max_concurrency` 只收 JSON 整数（字符串 `"2"` 两端 400）；事件 detail 摘要本身限 4096 字节；Worker 凭据扫描改原始字符串（换行/制表分隔的 Bearer 不再绕过）；Worker `depends_on` 建任务前校验、旧坏记录保留有效父依赖不阻断他人；旧协作者心跳不能刷新新领取租约；直接领取补能力卡回退、依赖门控、worker 必填且不覆盖能力卡；本地 Dispatcher 结果过同一护栏（产物凭据/验收/超限）、取消后迟到结果不覆盖、等待审批的依赖链不判失败；通知按锁内快照发送、崩溃后重放补发且不重复；领取信封带 `claim_id` 防同名重领后旧尝试误动；可选 `COORDINATOR_OWNER_TOKEN` 保护 approve/cancel/ledger；`worker_client.py` 退出码 0 不再自动声明验收（命令 JSON 声明或 `--attest-acceptance`）、413 与 422 同样回传脱敏失败并核验补偿提交；Docker 轮换令牌文档改 `--force-recreate` 并验证旧令牌 401。Python 测试 66/66，Worker 测试 33/33。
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
