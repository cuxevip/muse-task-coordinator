# 架构说明

当前版本 v0.6.0。完整方案与借鉴来源见 [../DESIGN.md](../DESIGN.md)，接口细节见 [API.md](API.md)。

## 中枢职责边界

中枢只做协调：存任务信封、依赖边、协作者注册与能力、领取/心跳状态、事件 Trace、产物引用，汇总与通知。它不跑模型推理、不执行协作者命令、不托管或转发任何凭据。协作者自带工具与运行时，凭能力声明领取任务，凭心跳保活，凭结构化结果回传。

```
主 Muse ──建任务──▶ 协作中枢 ──领取──▶ 协作者 A（子代理）
                     │  ▲              协作者 B（worker_client.py + 本地命令）
                     │  └──结果/心跳──  协作者 C（远程 Muse / 脚本）
                     ▼
              看板 + Markdown 汇总 + Bark/Telegram/Webhook 通知
```

## 两种部署，同一 API

| | Cloudflare Worker | VPS（Python） |
|---|---|---|
| 入口 | `cloudflare-worker/src/worker.js` | `coordinator/server.py`（`python3 -m coordinator.server`） |
| 运行时 | Workers + Durable Object | Python 3 标准库，零第三方依赖 |
| 存储 | Durable Object storage | SQLite（`DB_PATH`，默认 `coordinator.db`） |
| 并发模型 | 单个 DO 实例单写串行化 | 单进程 + 锁，状态变更后落盘 |
| 适合 | 零运维、免费额度内 | 数据自持、内网部署、Docker/systemd |

单写语义是刻意的：领取、心跳重派、结果回传都是对同一队列的状态迁移，串行化保证原子领取与去重正确，不做水平分片。这是小团队/个人规模的协调器，不是高吞吐多租户队列。

## 核心机制

- **任务状态机**：`pending → running → done/failed`。依赖未 `done` 不可领取；失败重试上限 `MAX_RETRIES=2`，超限 `failed` 并级联依赖任务；心跳超时（默认 300 秒）`running` 回 `pending` 重派。
- **调度**：`priority` 大的先领，同级 FIFO；`required_capabilities` 必须被领取者能力全部覆盖。
- **无共享记忆**：任务自带 `context`；领取信封带 `upstream_results`（上游结论与产物引用）。只下发最小必要背景，敏感信息不进信封。
- **幂等**：建任务与结果回传都可带 `idempotency_key`，重复只生效一次，编排脚本可安全重跑。
- **事件 Trace**：append-only 事件日志（建/领/重试/完成/重派/去重/注册），可按任务回放全过程；保留上限见队列配置。
- **产物引用**：结果只带 `artifacts:[{name,url}]` 引用，大结果外置；中枢不提供文件存储。
- **通知**：`done`/`failed` 触发 Bark / Telegram / 通用 Webhook（任选配置），best-effort，通知失败不回滚任务状态。
- **持久化与恢复**：VPS 版 SQLite 落盘，崩溃重启后 `running` 回 `pending` 断点续跑；Worker 版靠 DO storage。备份见 [DEPLOYMENT.md](DEPLOYMENT.md)。

## 编排模式

- **调用式委托（默认）**：子任务结果回主 Muse 验收，不合格退回重做；整段接管才用转交式。
- **实现/审查分离**：审查者不用同一协作者，避免自己验自己。
- **SOP 流水线**：调研 → 实现 → 审查 → 汇总，或多方独立方案 → 审查 → 聚合；角色与交接约定见 [SOP_TEMPLATES.json](SOP_TEMPLATES.json)，交接只认结构化产物，不靠自由聊天传话。
- **双账本（v0.6 结构化）**：`task_ledger`（已知事实/待查/猜测/计划）与 `progress_ledger`（完成度/是否打转/下一步），ledger 接口合并更新。
- **停滞处理**：`POST /api/maintenance/stalls` 标记超时 running 任务并记事件；重规划仍由主 Muse 更新账本后重派。

## 边界与未实现

补偿任务（Saga）、多中枢联邦与任务迁移、A2A 兼容层、停滞自动重规划均为路线图项（见 [../DESIGN.md](../DESIGN.md) 路线图），当前版本不要依赖。能力声明只是声明，不是沙箱；协作者命令只在协作者本机执行，中枢从不执行任意命令。
