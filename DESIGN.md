# 完整方案：多 Muse 共同创作协作系统

当前版本 v0.6.0 · [English](DESIGN.en.md) · [API](docs/API.md) · [架构](docs/ARCHITECTURE.md) · [部署](docs/DEPLOYMENT.md)

## 目标
把多个 Muse（子代理、其他账号、脚本、远程 agent）组织成一支可自动化分工的队伍：主 Muse 拆任务，中枢排队，协作者领取执行，结果自动汇总通知。任何协作者不需要共享记忆，任务自带完整背景。

## 架构
```
主 Muse ──建任务──▶ 协作中枢 ──领取──▶ 协作者 A（子代理）
                     │  ▲              协作者 B（worker_client+命令）
                     │  └──结果/心跳──  协作者 C（远程 Muse/脚本）
                     ▼
              看板 + 汇总 + Bark/TG/Webhook 通知
```
中枢两种部署，同一 API：
- **Cloudflare Worker**（推荐）：Durable Object 单写队列，免费 10 万请求/天，零运维。
- **VPS**：systemd + SQLite + nginx，数据自持。

## 核心机制
| 机制 | 规则 |
|---|---|
| 任务 | pending→running→done/failed；自带 context 背景；depends_on 依赖门控 |
| 优先级 | priority 整数，大的先领；同级按创建时间 FIFO |
| 领取 | POST /api/claim 原子领取最高优先级就绪任务，自动注册协作者 |
| 协作者注册 | POST /api/workers {worker, capabilities}；看板显示在线状态（120 秒内有活动）与完成/失败数 |
| 心跳重派 | 执行中周期发 heartbeat；超过 HEARTBEAT_TIMEOUT_SEC（默认 300 秒）无心跳视为协作者死亡，任务自动回 pending 重派 |
| 重试 | 失败自动重试 MAX_RETRIES 次，超限 failed；依赖失败级联标记 |
| 通知 | 任务 done/failed 触发 Bark / Telegram / 通用 Webhook（任选配置，失败不影响任务） |
| 鉴权 | Bearer 令牌；生产必须设置 |
| 持久化 | Worker 用 DO storage；VPS 用 SQLite，崩溃后 running 回 pending |

## 协作协议（JSON 信封）
- 建任务：`POST /api/tasks {title,prompt,context,depends_on,priority,idempotency_key,required_capabilities,artifacts}`（同 idempotency_key 重复返回原任务）
- 状态：`GET /health`（免鉴权）、`/api/summary`、`/api/state`、`/api/events?task_id=&type=&since=`、`/api/export.md`
- 注册：`POST /api/workers {worker,capabilities}` / `GET /api/workers`
- 领取：`POST /api/claim {worker,capabilities}` → task 信封（含 upstream_results）或 204；只领 required_capabilities 齐备的任务
- 心跳：`POST /api/message {type:"heartbeat",task_id,worker}`
- 结果：`POST /api/message {type:"result",task_id,worker,ok,result|error,artifacts,idempotency_key}`
- 任务契约字段（v0.6 已实现）：建任务 `role,expected_output,acceptance,budget,task_ledger,progress_ledger`；注册能力卡 `tools,model_tier,cost_level,max_concurrency`；状态 `input_required,canceled`；接口 approve/cancel/ledger/templates/maintenance-stalls

## 共同创作流程
1. 主 Muse 把大目标拆成带依赖与优先级的子任务，context 写清背景、约束、验收标准。
2. 协作者常驻领取（worker_client.py 或子代理适配器），长任务发心跳。
3. 中枢自动处理依赖、重试、死亡重派；主 Muse 只看汇总。
4. 全部完成 Bark/TG 通知，Markdown 汇总报告交付。

## 配置（占位符，勿提交真实凭据）
- 中枢令牌：Worker secret `COORDINATOR_TOKEN` / VPS env 同名
- 通知：`BARK_KEY`、`TELEGRAM_BOT_TOKEN`+`TELEGRAM_CHAT_ID`、`NOTIFY_WEBHOOK_URL`
- Worker 通知走 `NOTIFY_WEBHOOK_URL`（可指向 Bark/TG 中转）

## 借鉴其他多 Agent 项目的优点

原则：只借机制，不搬重框架。本项目定位仍是轻量中枢（Worker/VPS + 任意协作者），不绑定某个模型厂商的 Agent 运行时；能用状态机、协议字段、模板解决的，不引入新依赖。

| 来源项目 | 优点 | 融入本方案 | 状态 |
|---|---|---|---|
| CrewAI | 角色/目标/工具分工，任务写清 `expected_output`；顺序与层级两种流程；护栏、人工反馈、记忆/知识分层 | 角色模板（调研/实现/审查/汇总）；任务必填验收标准与期望产出格式；关键节点加审查任务或人工确认 | 角色与验收先行，护栏列入 v0.5 |
| MetaGPT / ChatDev | SOP 流水线，角色按标准作业程序交接结构化文档，不靠自由聊天传话 | 预置 SOP 模板：需求→方案→实现→测试→审查→发布；交接只认结构化产物（文件/JSON/报告），聊天只作通知 | 模板列入 v0.5 |
| LangGraph | 显式状态图、条件边与循环、每步检查点、人工中断后恢复、可回放调试 | 任务状态机扩展 `input_required`（等主人确认）与 `canceled`；事件日志 append-only，可按任务回放全过程；条件路由：审查不通过自动退回实现任务 | 状态与事件日志列入 v0.5 |
| AutoGen / Magentic-One | 群聊式探索；Orchestrator 双账本：任务账本（已知事实/待查/猜测/计划）+ 进度账本（是否完成/是否打转/下一步派谁）；停滞超阈值就反思重规划 | 主 Muse 维护双账本并随任务下发；连续失败或无进展达阈值时不盲目重试，先更新事实与计划再重派；开放问题可开“讨论任务”多方发言后由汇总者收口 | 双账本格式列入 v0.5，重规划列入 v0.6 |
| Anthropic 多 Agent 研究系统 | Orchestrator-Worker 并行探索，各子代理独立上下文，最后压缩汇总；按问题规模缩放子代理数量与投入 | 只对可并行、宽口径任务开多协作者；强依赖、需共享同一上下文的任务保持单线；子任务 brief 写清目标、输出格式、工具与边界，结果先压缩再汇总；给每项任务设投入预算（协作者数/轮次上限）防成本失控 | 写入共同创作流程（见下） |
| OpenAI Agents SDK | Handoff（整段转交）与 Agent-as-Tool（调用后收回控制权）两种委托；输入/输出/工具护栏；全程 tracing；会话持久化 | 区分两种委托：子任务用“调用式”（结果回主 Muse 验收），整段接管才用“转交式”；结果回传前过护栏校验（格式/脱敏/验收标准）；每任务保留 trace（领取、心跳、重试、结果、审查） | 护栏与 trace 列入 v0.5 |
| A2A 协议 | Agent Card 能力发现；任务生命周期 submitted/working/input-required/completed/failed/canceled；消息与产物分离；流式更新与推送 | 协作者注册升级为能力卡：`capabilities`、工具、模型层级、并发上限、成本等级；领取按能力匹配；大结果走产物（artifact）引用，不塞进消息体；状态命名与 A2A 对齐便于日后互通 | 能力匹配列入 v0.6，产物列入 v0.6 |
| MCP | Agent 与工具/数据的标准接口，与 A2A 的 Agent 间协作互补 | 协作者自带工具即可，中枢不托管工具；任务 context 只声明所需工具与权限边界，凭据不进中枢、不进任务信封 | 已采用（边界原则） |
| CAMEL / AgentVerse | 角色扮演双人协作、按任务动态组队、执行中调整成员 | 动态组队：先派 1 名，卡住或范围扩大再增援；审查者与实现者不用同一协作者，避免自己验自己 | 写入共同创作流程 |
| Temporal 等持久化工作流 | 持久执行、事件历史、幂等键、重试策略、人工审批可等数天、补偿动作（Saga） | 每个有副作用的动作带幂等键（任务 id + 步骤名），重试不重复发信/推送/部署；不可逆动作先预览后确认，确认绑定动作内容且有有效期；失败可登记补偿任务 | 幂等键列入 v0.5，补偿列入 v0.7 |
| 辩论 / Mixture-of-Agents | 多方独立作答后交叉审阅、聚合者综合，适合高价值判断题 | 重要方案类任务可开“多方独立方案 + 聚合”模式；普通执行任务不用，避免成本翻倍 | 可选模式，v0.6 |

### 不借鉴的
- 不做自由群聊当主干：无结构对话容易重复、跑偏、难验收；只在探索阶段用，结论必须落成结构化任务/产物。
- 不引入重型图运行时或厂商 SDK 当中枢：中枢保持 Worker/VPS 轻量部署，协作者可替换。
- 不共享全部记忆给所有协作者：任务自带最小必要 context，敏感信息不进信封；共享区只放产物与事实账本。

## 共同创作流程（升级版）
1. **先判断要不要多 Agent**：可并行拆分、需要不同专长、或单上下文装不下，才开多协作者；强耦合顺序任务单线做。
2. **建双账本**：任务账本写已知事实、待查事项、猜测与计划；进度账本随执行更新（完成度、是否打转、下一步派谁）。
3. **按 SOP 拆任务**：每项任务写清角色、目标、context、验收标准、期望产出格式、依赖、优先级、投入预算。
4. **能力匹配领取**：协作者凭能力卡领取；实现与审查分离；长任务发心跳。
5. **护栏验收**：结果回传先校验格式、脱敏与验收标准，不过关退回重做并说明原因；不可逆动作进 `input_required` 等主人确认。
6. **停滞重规划**：连续失败/无进展达阈值，停重试，先更新双账本、改计划再重派；必要时增援或换协作者。
7. **压缩汇总**：子结果先压缩成结论与证据，主 Muse 综合成最终报告；全部完成 Bark/TG 通知。

## 路线图
- [x] 队列/依赖/重试/并行分发
- [x] 协作协议/适配器/SQLite/Web 看板
- [x] Worker/VPS 中枢部署
- [x] 优先级、heartbeat 重派、协作者注册、完成通知
- [x] v0.5：事件日志与 trace、幂等键、产物（artifact）引用、能力匹配领取、/health 与 /api/summary、/api/state、看板导出 Markdown、orchestrator_demo
- [x] v0.6（文档与部署）：API/架构/部署/示例文档（docs/）、角色与 SOP 模板及双账本格式约定（docs/SOP_TEMPLATES.json，role/expected_output/acceptance/budget/双账本为建任务顶层字段）、Docker Compose 部署与 SQLite 备份脚本（deploy/）
- [x] v0.6（代码）：验收标准/期望产出结构化字段、结果护栏校验、`input_required`/`canceled` 状态、双账本结构化字段、能力卡与并发校验、停滞检测
- [ ] 停滞反思重规划（自动改计划）、多方独立方案聚合模式
- [ ] v0.7：补偿任务（Saga）、多中枢联邦与任务迁移、A2A 兼容层评估

## 参考来源
- Anthropic 多 Agent 研究系统：https://www.anthropic.com/research/multi-agent-research-system
- Magentic-One（Microsoft Research）：https://www.microsoft.com/en-us/research/uploads/prod/2024/11/MagenticOne.pdf?lang=fr_ca
- Temporal 持久化编排：https://temporal.io/blog/who-needs-workflows-when-you-have-agents
- CrewAI / LangGraph / AutoGen 对比：https://dev.to/devtoaaron/crewai-vs-langgraph-vs-autogen-multi-agent-compared-f4o
- A2A 协议指南：https://fast.io/resources/a2a-protocol-google-agents/
- OpenAI Agents SDK 概览：https://resources.rework.com/libraries/ai-terms/what-is-the-openai-agents-sdk
