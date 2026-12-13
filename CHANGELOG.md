# 更新日志
## v0.7.1
- 安全加固审计（Python / Worker / 部署三路，无 P0，P1 全修）：worker 卡片字段限长（caps/tools 64×128、model/cost ≤64、meta 对象深度≤8/≤4KiB，双端）防深嵌套 meta 毒化 hub 与 workers 值撑爆；密钥扫描补齐 heartbeat next_action、worker 卡片、approve response（此前可随信封广播给下一领取者）；限流改主体主桶（换出口 IP 不再绕过）+ 未鉴权 IP 桶；Python anon 模式强制 Host 回环校验防 DNS rebinding，连接数全局/per-IP 上限防慢速耗尽线程；Markdown 产物名/URL 控制字符折叠/百分号编码防注入。
- 性能型 DoS 收敛：Worker 上游信封按领取扫描缓存父任务计量（保留量以 4MiB 封顶、超限 413 仍报精确字节）、级联失败改迭代邻接表（长链不再递归 O(N²)）、相同拒绝事件 60 秒合并计数（刷拒绝不再挤掉审计）、notified/recovery 改按任务批量 get、无操作 heartbeat 不重写 tasks 值、webhook 5 秒超时+失败 3 次后 60 秒重放冷却；Python 持久化按变更范围保存（未变记录不复制/不哈希/不重写，心跳不再重写归档）。
- 部署：install/bootstrap 拒绝符号链接路径（root 不再跟随服务可写目录里的链接改写目标属主）、代码权限修 755/644（此前 umask 077 使服务用户读不了代码）、生成令牌非终端不回显（防进代理/CI 日志）、bootstrap 源码目录属主+组/其他可写校验与 MUSE_COMMIT 完整 40 位 SHA 全等；文档取消 curl|sudo sh 改下载检查后执行；Docker compose 补 COORDINATOR_WORKER_TOKENS 透传且主人令牌必填（此前独立身份被静默丢弃）；.gitignore/.dockerignore 补令牌文件/二维码/.env.*；备份文档补 chmod 700+异机加密、恢复路径改 data/coordinator.db。测试 Python 243/243、Worker 137/137。
- PR #5 首轮 CodeRabbit 审查修复（12 条 inline + 架构审查，双端同步）：能力/工具/model/cost 限长按 Unicode 码点计（Worker 此前按 UTF-16 单位误拒非 BMP 标签），超限拒绝统一返回受控 400 而非未处理异常；Python meta 大小改紧凑 JS JSON 字节计量与 Worker 一致；Worker 产物名/URL 规范化同步 Python（控制字符折叠/百分号编码）；身份能力上限与请求卡片上限分离（更宽的既有上限升级后仍可解析/领取/维护，请求卡片仍 64×128）；限流键按角色+绑定名隔离（名为 owner/unauth 的执行者不再占用主人/未鉴权额度）；旧未确认通知显式补发失败后持久化撤销尝试记录并转待补发（读取/回滚盘点/归档口径一致），未确认/待恢复任务不可归档，已归档遗留未确认仍可盘点并按 ID 显式补发，补发响应补 `persistence_pending` 双端字段；部署命令改 `cat` 审阅（不再依赖 `less`），数据库恢复改防符号链接流程（暂存验证+`O_EXCL|O_NOFOLLOW`+rename 原子替换），Docker 备份拷出后清卷内明文快照，回滚文档补未确认通知对账。
- PR #5 第二轮 CodeRabbit 审查修复（9 条 inline + 3 条架构，双端同步）：卡片凭据扫描覆盖 Worker `/api/claim` 与 Python `/api/claim`、`/api/message` 的 `type=register`（与 `/api/workers` 同口径 422）；Worker 让位后缀最大值改一次倒序遍历 O(n)；Python 回滚盘点纳入已归档未结清通知且可按 ID 补发（归档不计 `pending_count`、批量不处理，文档明示）；无渠道结清持久区分送达（Worker `settled_no_channel:true` 记录、Python `notification_settled_no_channel` 列，绝不冒充 `confirmed:true`，仍进待通知清单、配置渠道后可补发）；新增主人对账登记 `POST /api/maintenance/confirm-notifications`（接收方证实已送达时不重发登记确认、释放归档，双端）；备份文档固定复制布局（先建目录拷内容、重复不嵌套）且复制/核验/删卷内快照 `&&` 链式、任一步失败保留卷内快照；Worker 能力要求上限（64 标签×128 码点）升级迁移文档（创建方升级前同步调整要求与执行者能力、不截短）。测试 Python 246/246、Worker 139/139。
## v0.7.0
- 编排模式层 `coordinator/patterns.py`（向同类项目借机制不搬运行时，见 `docs/PATTERNS.md`）：Sequential/Parallel 屏障/Loop maker-checker（ADK/MAF）、architect/editor（Aider）、Saga 补偿与错误分类（Restate/Temporal）、per-key 并发公平与 Retry-After 退避（Hatchet）、ManagedAgent 卡与按触发词注入知识片段（smolagents/OpenHands）；纯函数产出任务 spec，`enqueue()` 解析符号依赖且 run_id 幂等，不改协议/存储/鉴权。
- 独立身份权限（审计 P0/P1 收尾，Python 与 Worker 双端同步）：新增 `COORDINATOR_WORKER_TOKENS`（JSON：每个 worker 一把自己的令牌，可带服务端分配的能力上限与 `max_concurrency`）；令牌绑定 worker 名，冒名注册/领取/回传 403，自报能力钳制到分配上限，配置独立身份后旧共享令牌立即失效，撤销单个 worker 只删其一条、其余不轮换。弱/占位/重复令牌（含与主人令牌相同）双端拒绝启动/500 fail-closed；Worker 的 `ALLOW_NO_AUTH` 只认 localhost 主机名。
- 强制 claim 下沉协议层：`apply_message` 直调同样要求 `claim_id` 与当前领取一致（作用域幂等重放除外）；幂等键作用域化——建任务按创建者、结果按（任务，执行者），猜键/跨任务复用不再窃取信封或吞掉合法结果；上游结果信封标 `upstream_trusted:false`。
- 防护补齐：POST 必须 `application/json` 且 Origin 同 Host（CSRF/DNS rebinding）；按主体限流 429；任务/协作者配额；标题/优先级等类型校验与优先级钳制 [-1000,1000]；任务 id 改完整 UUID 防碰撞覆盖；worker 名白名单（`__proto__` 等拒绝）；Python 事件 detail 限 4KiB；心跳 progress 白名单（completion/next_action）不能改写任意账本；维护超时校验 [0,86400]；密钥扫描扩面（赋值式 password/api_key、Telegram/JWT）并覆盖建任务/账本/输入请求与中枢自身令牌；Markdown 导出转义且产物只链 http(s)；worker_client/CommandAdapter 子进程剥离中枢凭据环境变量、输出限长读取。破坏性：回传不带 `claim_id` 一律拒绝；短于 32 字符的令牌拒绝；POST 非 JSON 拒绝。
- 有界读取与领取护栏（兼容变化）：Worker 中枢 `GET /api/tasks`/`/api/summary`/`/api/state`/看板一页同时受任务数（默认 100、上限 200）与累计正文字节（4 MiB）双重预算，响应带 `page_bytes`/`page_byte_budget`，`next_offset` 指向下一条未返回任务——**一页可以少于 `limit` 条，客户端必须按 `next_offset` 翻页、不能假设首页即全部**；单条超预算任务仍单独完整返回。`orchestrator_demo.py --wait` 已同步：遍历 `next_offset` 直到找到本批三项任务，报告只报本批 DAG，不再把 `/api/summary` 首页当完整报告。普通领取跳过上游超 4 MiB 的候选、继续领取未超限的就绪任务（全部候选超限才 413，按 id 直领仍拒）。`/api/export.md` 流式导出途中拆分载荷缺失/损坏（如回滚转换删除）时中止报错，不再以空正文成功交付不完整报告。回滚文档补齐：部署旧版后分发新共享令牌、回滚前删/换 GitHub Actions `COORDINATOR_TOKEN` Secret、`retry-notifications` 确认 `pending_count=0`、等 Durable Object 切换代码（最长 300 秒）再恢复写入。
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
