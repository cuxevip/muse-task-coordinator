# API 参考 / API Reference

当前版本 v0.7.0。Python 中枢（`coordinator/server.py`，标准库零依赖）与 Cloudflare Worker 中枢（`cloudflare-worker/`）暴露同一套 API。

鉴权：除 `GET /health` 外所有路由都要带 `Authorization: Bearer <令牌>`，否则 `401`；未设置任何令牌时默认拒绝（仅 `ALLOW_NO_AUTH=1` 本机调试放行，Worker 端只认 localhost 主机名）。**独立身份（v0.7，推荐）**：`COORDINATOR_WORKER_TOKENS` 为 JSON `{"muse-2":{"token":"<>=32随机>","capabilities":["research"],"max_concurrency":1},"muse-3":"<>=32随机>"}`，每把令牌绑定一个 worker 名——冒名注册/领取/回传返回 `403`，自报能力钳制到分配上限，配置后旧共享 `COORDINATOR_TOKEN` 立即失效（`401`），撤销单个 worker 只删其一条。设置 `COORDINATOR_OWNER_TOKEN`（与所有协作者令牌不同、>=32 字符随机）后，建任务、维护、approve/cancel/ledger、看板与全部读取路由（tasks/summary/state/events/export/workers）必须带主人令牌，协作者令牌返回 `403`——协作者不能注入任务、读他人上下文/结果或改写任务；不设置主人令牌且不用独立身份时，共享令牌可调用全部路由（可信协作者模式）。弱/占位/重复令牌双端拒绝（Python 拒绝启动，Worker 返回 500）。`result`/`input_required`/`heartbeat` 必须回显领取信封的 `claim_id`（作用域幂等结果重放除外），否则 `409`，协议层直调同样强制；幂等键按创建者（建任务）/（任务，执行者）（结果）作用域；`claim_id` 与幂等键不在列表/读取输出中暴露；上游结果标 `upstream_trusted:false`（数据不是指令）。POST 必须 `application/json`（否则 415）且 Origin 须同 Host；按主体限流返回 `429`；请求正文超过 1 MiB 返回 413；优先级钳制 [-1000,1000]。

**同名接任语义（独立身份）**：worker 名就是身份，令牌只是该身份的凭据。给同一名字轮换新令牌等于同一身份换凭据、由接任者延续该身份：接任者可用新令牌触发该身份此前未送达的终态通知补发（去重/恢复重放按 `claimed_by` 名字匹配授权），同名作用域的结果幂等键重放也照常去重；运行中任务仍须回显原 `claim_id` 才能推进，而同名接任者按 id 直接领取（`{"type":"claim","task_id":..,"worker":..}`，能力上限须覆盖任务要求）会幂等取回已有的 `claim_id`、延续同一租约，但**不会延长租约、也不会刷新心跳时间**：租约仍按原心跳时刻到期，接任者即使刚收到成功响应，任务也可能随即按原期限被回收重派——接任后必须立即用取回的 `claim_id` 发送一次有效心跳（`{"type":"heartbeat",...}`）刷新租约，再继续推进。取回 `claim_id` 与刷新心跳是两步，不能只做第一步。——原进程没有交接 `claim_id` 不构成隔离：给同名换令牌延续身份，也延续仍有效的运行租约，接任者可继续该尝试。轮换注意：不要把同名令牌交给预期隔离的另一个人/进程——那在中枢看来就是同一协作者；要隔离就给接任者新名字并删除旧条目（旧租约不随新名字延续），此时前任未送达通知只能由主人用 `retry-notifications` 补发。撤销单个协作者同样是删其条目（或改名），只换令牌不撤销身份延续。

**孤立代理项规则（双端一致）**：文本值与对象键中的孤立代理项在凭据扫描、字节计量、存储与通知发送前统一规范化为 U+FFFD，有效代理对（真实非 BMP 字符）原样保留；创建/结果幂等键含孤立代理项一律返回 `400`、绝不规范化合并到 U+FFFD 拼写的另一个键（普通 Unicode 键与同键重放不受影响）；入站对象（`budget`/账本/`input_request`/结果产物等）的键规范化后冲突（如 U+FFFD 键与孤代理键并存）一律 `400`，不存储、不占用幂等键，无冲突的孤代理键按 U+FFFD 正常存储。

## 路由总览

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/health` | 存活检查，免鉴权，不含任务数据：`{ok,status,version,ts}` |
| GET | `/` | Web 看板（队列、协作者在线状态、事件 Trace、导出按钮；Worker 端分页，见“有界读取”） |
| GET | `/api/tasks?limit=&offset=` | `{counts, tasks:[...], total, limit, offset, has_more, next_offset, page_bytes, page_byte_budget}`（Worker 端分页，见“有界读取”） |
| POST | `/api/tasks` | 建任务，201；同 `idempotency_key` 重复提交返回 200 + `deduplicated:true` |
| GET | `/api/summary?limit=&offset=` | `{version,counts,total,limit,offset,has_more,next_offset,page_bytes,page_byte_budget,workers:{total,online},tasks,markdown}`（Worker 端分页） |
| GET | `/api/state?limit=&offset=` | 看板一站式状态 `{version,counts,tasks:{id:..},total,limit,offset,has_more,next_offset,page_bytes,page_byte_budget,workers:{name:..},events}`（最近 100 条事件；Worker 端分页） |
| GET | `/api/events?task_id=&type=&since=&limit=` | 事件 Trace，`since` 为序号（不含），`limit` 默认 100 |
| GET | `/api/export.md` | Markdown 汇总报告下载（`muse-summary-report.md`；Worker 端流式输出完整报告） |
| GET | `/api/workers` | `{workers:[...]}`，含 `online`（120 秒内有活动）、完成/失败计数 |
| POST | `/api/workers` | 注册/更新协作者，201 |
| POST | `/api/claim` | 原子领取最高优先级就绪任务；无可领任务返回 204 |
| POST | `/api/message` | 协议消息：`heartbeat` / `result`（见下） |
| POST | `/api/maintenance/archive` | 主人专用：终态任务归档出活跃配额（见下） |
| POST | `/api/maintenance/unarchive` | 主人专用：恢复已归档任务（见下） |
| POST | `/api/maintenance/retry-notifications` | 主人专用：补发未送达的终态通知，不依赖客户端重放（见下） |

## 建任务 `POST /api/tasks`

```json
{
  "title": "审查补丁",
  "prompt": "审查该补丁的正确性与安全性，只报可复现问题。",
  "context": "仓库约束与相关背景；协作者无共享记忆，背景必须自带。",
  "role": "review",
  "expected_output": "Markdown 报告，结论与证据分开",
  "acceptance": "附文件/行号与测试结果",
  "budget": {"max_workers": 1, "max_rounds": 2},
  "depends_on": [],
  "priority": 10,
  "required_capabilities": ["review"],
  "artifacts": [{"name": "patch.diff", "url": "https://example.com/patch.diff"}],
  "idempotency_key": "review-pr-123"
}
```

- `title`/`prompt` 必填（缺省为 `"task"`/`""`，不建议省略）；`context` 只写背景与约束。`role`、`expected_output`、`acceptance`、`budget`、`task_ledger`、`progress_ledger` 是建任务的顶层结构化字段（模板见 [SOP_TEMPLATES.json](SOP_TEMPLATES.json) 与 [EXAMPLES.md](EXAMPLES.md)），验收标准必须写进顶层 `acceptance`——只写进 `context` 不会启用结果护栏，未声明 `acceptance_passed:true` 的成功结果也能完成任务。
- `depends_on` 必须是已有任务 id 的字符串列表（非列表/非字符串项返回 400 且不占用幂等键），最多 8192 项（超限同样 400、不占用幂等键，双端一致）；依赖全部 `done` 后任务才可领取，按 id 直接领取（`{"type":"claim"}`）同样受依赖门控。依赖失败/取消会级联标记（含 `input_required` 的下游）。
- `priority` 整数，大的先领；同级按创建时间 FIFO。
- `required_capabilities`：领取者能力必须全部覆盖（别名 `caps` 亦可）；不满足的任务不会被领走。
- `idempotency_key`：同键重复建任务只生效一次，返回原任务信封 + `deduplicated:true`（HTTP 200）。编排脚本重跑安全。新键上限 256 字符；已存的超长旧键（如 257 字符）先匹配后限长——授权重放仍返回原任务，未匹配的超长新键返回 400（鉴权与凭据扫描不因此绕过）。
- `artifacts`：`[{name,url}]` 产物引用（也接受字符串或 `ref`/`path` 别名），大结果外置、只传引用。新建/新增引用上限 100；旧任务已存的 101 条引用完整保留，不增加引用的结果（无产物或仅重复已存引用）可正常提交，新增第 102 条被拒（422）。
- 返回任务信封：`{protocol:1, type:"task", task:{id,title,prompt,depends_on,created_at,context,priority,idempotency_key,required_capabilities,artifacts,status,role,expected_output,acceptance,budget,task_ledger,progress_ledger}, deduplicated}`。

## 协作者 `POST /api/workers` / `GET /api/workers`

```json
{"worker": "muse-2", "capabilities": ["research", "coding"], "tools": ["web", "git"], "model_tier": "high", "cost_level": "standard", "max_concurrency": 1, "weekly_free_quota_percent": 80, "weekly_free_quota_resets_at": 1765684800}
```

**周免费额度优先派活**：注册/领取可带 `weekly_free_quota_percent`（本周免费额度剩余 0–100 的数字，字符串/布尔返回 400）与 `weekly_free_quota_resets_at`（重置 epoch 秒），服务端记 `quota_reported_at` 并分档 `quota_tier`：`high` ≥50、`low` >0、`exhausted` =0、`unknown` 未报/报告超 7 天/已过重置。`GET /api/workers` 按派活顺序返回（high→low→unknown→exhausted，带 `dispatch_rank`），`GET /api/summary` 带 `workers.dispatch_order`。领取让行：`exhausted` 不领非紧急任务；`low`/`unknown` 把任务让给 15 分钟内活跃、有空位、能力匹配的 `high` 协作者（返回 204，可领其不匹配的任务）；`priority>=900` 紧急任务绕过。先问每个协作者的周免费额度再派活，`unknown` 不要瞎派。`capabilities` 是领取匹配依据；能力卡 `tools`、`model_tier`、`cost_level`、`max_concurrency` 必须放请求顶层（放进 `meta` 不会被读取，工具列表为空、层级为 `unknown`）；`meta` 仅作自由格式补充信息。首次 `claim` 也会自动注册；显式注册可先发布完整能力卡。能力声明只是声明，不是沙箱证明，协作者须自行约束工具权限。

## 领取 `POST /api/claim`

```json
{"worker": "muse-2", "capabilities": ["research", "coding"]}
```

- 返回 200 + 任务信封，额外带 `upstream_results`：`{依赖id: {title,result,artifacts}}`，协作者无需共享记忆即可接续上游。
- **上游信封总量上限 4 MiB（双端一致）**：`upstream_results` 对象（`{依赖id: {title,result,artifacts}}`）的 JSON 序列化字节数超过 4 MiB 时，该任务不可领取。普通领取（`POST /api/claim`）**跳过**超限候选、按原优先级顺序继续找第一项未超限的就绪任务并领取它，超限任务保持 `pending` 原位；只有所有原本符合条件（依赖/能力/让行）的候选都超限时才返回 `413`（`upstream_bytes` 为最高优先级候选的序列化字节数）。按 id 直接领取（`{"type":"claim"}`）仍直接拒绝指定的超限任务、返回 `413`。`413` 的 `error` 含 `upstream_too_large`（另带 `code:"upstream_too_large"`、`upstream_bytes`、`upstream_limit_bytes`），都在保存租约前判定、不保存租约。处理办法：拆分任务，或取消后以更少依赖/更小上游结果重建（大产物走 `artifacts` 引用）。恰好 4 MiB 可领取。
- **待领取任务自身拆分载荷损坏（Worker 中枢）**：候选任务自己的 `task-payload:<id>` 记录缺失/损坏（缺字段、`artifacts` 非数组、`result`/`error` 为 `null`；`result`/`error` 为对象等任意 JSON 值是合法存量，不算损坏）时，普通领取跳过它、继续找无关候选；所有候选都被挡时返回显式 `409`（`code:"payload_missing"`、`task_id` 为该任务），不保存租约。按 id 直接领取同样拒绝（`409`、不返回 `claim_id`）。拆分标记与原记录保留待调查（回滚预检会报告）；字段齐全的空载荷（`result:""`、`error:""`、`artifacts:[]`）正常领取。
- 无就绪且能力齐备的任务返回 204（空体），轮询即可。
- `capabilities` 与别名 `caps` 是同一声明（非空 `capabilities` 优先，`caps` 为别名）：显式空列表 `[]` 是真实声明，绝不回退已注册能力卡或身份上限；两者都不传才沿用已注册能力。独立身份下声明先钳制到分配上限，过滤后的能力即领取所用能力。领取即置 `running` 并记录心跳时间。

## 消息 `POST /api/message`

心跳（长任务周期发送，`worker_client.py` 每 60 秒一次）：

```json
{"type": "heartbeat", "task_id": "<id>", "worker": "muse-2"}
```

结果：

```json
{"type": "result", "task_id": "<id>", "worker": "muse-2", "ok": true, "acceptance_passed": true,
 "result": "结论与证据……", "artifacts": [{"name": "report.md", "url": "https://example.com/report.md"}],
 "idempotency_key": "<每次回传一个新键>"}
```

失败：`{"type":"result","task_id":"<id>","worker":"muse-2","ok":false,"error":"失败原因"}`。

- 返回 `{ok, deduplicated, status}`；任务不存在 404，未知 `type` 400。领取信封带 `claim_id`，heartbeat/result/input_required 回传同一 `claim_id` 可防旧尝试在同名协作者重领后误动任务（不带时按 worker 名+running 状态校验）。`worker_client.py` 自动回传。
- 结果带 `idempotency_key` 时重复回传只生效一次（Trace 记 `message_deduplicated`），重试不会重复计数。
- 失败自动重试：`MAX_RETRIES=2`，即首次失败后最多再试 2 次（共 3 次尝试），超限置 `failed`；依赖它的任务级联失败。
- `result` 只放结论与证据摘要，大产物走 `artifacts` 引用，不要把凭据/私钥写进结果或产物。任务顶层 `acceptance` 非空时，成功结果须带 `acceptance_passed:true`（确已通过验收才声明），否则返回 422。

`input_required` 的 `question`（含旧式顶层 `question` 与 `input_request.question`）必须为字符串：数字/布尔/数组/对象返回 400 且保留领取租约（任务仍 `running`、同一 `claim_id` 可修正重交）；`null`/缺失存为空字符串 `""`。

## 维护：终态归档（配额恢复）

活跃任务配额 `MAX_TASKS=10000` 只计未归档任务；到配额时建任务返回 429。主人专用维护接口可把终态任务归档出活跃集，归档后即可再建新任务：

- `POST /api/maintenance/archive`：`{"limit":1000}` 按完成时间从旧到新批量归档（默认 1000，上限 10000），或 `{"task_ids":[...]}` 精确归档。仅 `done`/`failed`/`canceled` 可归档；被活跃任务依赖的任务永不归档（先归档下游，同一批量内会自动先下游后父任务）；终态通知未送达（`done`/`failed` 且 `notified` 未确认或待恢复通知标记未清）的任务不归档。返回 `{ok,archived:[id],skipped:{id:reason},active_count,archived_count}`，`reason` 为 `not_found`/`already_archived`/`not_terminal`/`depended_on`/`notification_pending`/`limit`；协作者令牌返回 403，参数非法 400。终态依赖环是 `limit` 下的原子单元：按候选顺序调度，环连同必须先归档的下游依赖一起计入额度，额度不足时整个环跳过（`reason:"limit"`）、绝不截断半个环，后面更小的单元仍可归档；被环外活跃任务依赖的环 `limit` 再大也不归档（`depended_on`）。
- 归档任务完整保留（独立表持久化，不进看板/计数/领取），创建幂等记录保持有效：同键重放仍返回原任务（200 + `deduplicated:true` + `archived:true`），不占活跃配额、不产生重复任务；结果幂等键不受影响。
- `POST /api/maintenance/unarchive`：`{"task_ids":[...]}` 恢复归档任务，受活跃配额与依赖约束（依赖仍归档且不在本批恢复内则 `dependency_archived` 跳过，配额满则 `quota` 跳过），返回 `{ok,restored:[id],skipped:{id:reason},active_count,archived_count}`。归档依赖环同批完整出现时作为一个原子单元整环恢复（轮次由环外依赖决定，配额装不下整环则整环 `quota` 跳过、更小的后续单元仍可恢复）；环外归档依赖不在本批内（包括只恢复半个环）仍整环 `dependency_archived` 阻止。**Worker 中枢另有字节预算（Python 中枢无此限）**：活跃任务集是 Durable Object 的单个 `tasks` 值，键+值上限 8 MiB，恢复预算为 8 MiB − 64 KiB 边距 − 键长，按恢复后活跃集序列化 JSON 的 UTF-8 字节计；超预算的单元整单元跳过、任务留在归档，`skipped` 记 `storage_limit`（与计数配额 `quota` 是两种原因），后面更小的单元仍可恢复，依赖被跳过任务的下游记 `dependency_archived`。处理办法：先用 `archive` 把活跃集里的终态任务归档释放字节（通知未送达或被活跃任务依赖的先按上文处理），再重试 `unarchive`；占字节的活跃任务未终态时只能等它完成并归档，不能强行恢复、也不能拆开任务。依赖环按整环字节计：整环装不下则全环成员都记 `storage_limit`、一员不恢复，释放足够字节后把完整环放同一批重试。
- `POST /api/maintenance/retry-notifications`：主人补发未送达的终态通知，不依赖执行者重放结果。`{}` 补发全部待通知任务（`done`/`failed` 且 `notified` 未确认，按完成时间从旧到新，默认上限 1000），或 `{"task_ids":[...]}` 精确补发，可与 `{"limit":n}`（1–10000）组合。只重试通知：任务状态/结果/错误/完成时间不变，送达确认后才置 `notified` 并清待恢复标记，渠道仍失败则保持待通知等下次补发；已送达绝不重发，与执行者重放并发时每任务只发一次。返回 `{ok,retried:[id],delivered:[id],settled:[id],failed:[id],skipped:{id:reason},pending_count}`：`delivered` 为渠道确认送达，`settled` 为未配置任何通知渠道时直接结清（未发送、不冒充送达，之后可归档），`failed` 为本轮尝试仍失败，`pending_count` 为补发后仍待通知数；显式 `task_ids` 的 `reason` 为 `not_found`/`archived`/`not_terminal`/`notification_not_required`（`canceled`）/`already_notified`/`in_progress`/`limit`/`payload_missing`（Worker 中枢：该任务拆分载荷记录缺失/损坏时跳过补发，绝不发空摘要、绝不记送达，保持待补发并保留拆分标记与原记录待调查；字段齐全的空载荷正常发送）。协作者令牌返回 403，参数非法 400。

待恢复通知标记 `notification_recovery_pending` 与旧任务 `created_by` 遗留标记相互独立：创建重放迁移创建者不清该标记，通知确认送达后才清除。

## 有界读取（Worker 中枢）

Worker 中枢的完整读取默认有界，避免大队列（数千条拆分载荷）一次水合全部正文撑爆 isolate 内存：

- `GET /api/tasks`、`GET /api/summary`、`GET /api/state`、`GET /`（看板）接受 `?limit=&offset=` 分页：`limit` 默认 100、上限 200（超上限钳制到 200），`offset` 默认 0；两者须为无符号整数（`limit>=1`），非法返回 400。**一页同时受任务数与累计正文字节双重限制**：每条返回任务的序列化字节数（含 `result`/`error`/`artifacts`）累计不得超过 4 MiB 预算，超预算即在本页停下——一页实际条数可以少于 `limit`，JSON 客户端必须按响应里的 `next_offset` 前进、不能假设每页恰好 `limit` 条；看板用户点页面上的“下一页”链接前进（链接由同一 `next_offset` 生成）。单条任务本身超过整个预算时仍单独返回、完整不截断，下一页从它之后继续。四条读路由共用同一预算与同一分页切分；拆分载荷分小批水合/渲染/释放，不保留整页正文。小队列默认即读到完整结果。
- 三条 JSON 路由（`/api/tasks`、`/api/summary`、`/api/state`）的响应带分页字段 `total`（全队列任务数）、实际 `limit`/`offset`、`has_more`、`next_offset`（指向下一条未返回任务；无下一页为 `null`）、`page_bytes`（本页累计序列化字节）与 `page_byte_budget`（4194304）；`counts` 与汇总 Markdown 页眉始终统计全队列，`tasks` 与 Markdown 正文只含本页（截断时 Markdown 末尾有提示）。看板 `/` 不返回 JSON 分页字段，只渲染本页，并在有下一页时给出由 `next_offset` 生成的“下一页”链接（`/?limit=<limit>&offset=<next_offset>`）；导出按钮导出本页汇总。
- `GET /api/export.md` 是完整导出：流式输出全部任务的 Markdown 报告，分小批水合/渲染/释放拆分载荷，不累计全部正文。若某条拆分载荷记录在读到它之前已缺失/损坏（如导出进行中回滚转换删除了它），导出流**中止报错**、绝不以空正文成功交付不完整的报告（响应头可能已发出，表现为正文读取失败）；等转换完成后再重新导出即可拿到完整报告。

## 状态与事件

任务状态只有四种：`pending` → `running` → `done` / `failed`（失败未超重试上限回 `pending`；心跳超过 `HEARTBEAT_TIMEOUT_SEC` 默认 300 秒无更新，`running` 自动回 `pending` 重派）。

事件 Trace 为 append-only 日志，类型：`task_created`、`task_deduplicated`、`task_claimed`、`task_claim_rejected`、`task_requeued`、`task_retry`、`task_done`、`task_failed`、`message_deduplicated`、`worker_registered`。用 `GET /api/events?task_id=<id>` 可回放单任务全过程。

## v0.6 任务契约与审批（已实现）

建任务可带 `role`、`expected_output`、`acceptance`、`budget`、`task_ledger`、`progress_ledger`（`budget`/账本须为对象，否则 400）；注册可带能力卡 `tools`、`model_tier`、`cost_level`、`max_concurrency`（须为 1–32 的 JSON 整数，字符串 `"2"` 返回 400；并发满时 claim 返回 204）。状态含 `input_required`/`canceled`：协作者发 `{"type":"input_required","task_id":..,"worker":..,"input_request":{..}}` 等主人确认，主人 `POST /api/tasks/{id}/approve` 恢复 pending；`POST /api/tasks/{id}/cancel` 取消并级联依赖；`POST /api/tasks/{id}/ledger` 合并双账本；`GET /api/templates` 角色/SOP 模板；`POST /api/maintenance/stalls` 停滞检测。结果护栏：`acceptance` 非空且 ok 时须 `acceptance_passed:true`（`worker_client.py` 退出码 0 不自动声明，须命令 JSON 声明或 `--attest-acceptance`），载荷 >50KB 或含疑似凭据模式返回 422 拒绝；本地 Dispatcher 同样过护栏。heartbeat 可带 `progress` 合并进度账本，仅当前领取者有效。

## English summary

Both hubs (Python stdlib `coordinator/server.py` and Cloudflare Worker) expose the same API. With `COORDINATOR_TOKEN` set, every route except `GET /health` requires `Authorization: Bearer <token>` (401 otherwise). Optional `COORDINATOR_OWNER_TOKEN` (must differ from the worker token, >=32 random chars): task creation, maintenance, approve/cancel/ledger, the board and all read routes then require the owner token (worker token gets 403 and can only register/claim/report — it cannot inject tasks or read other tasks); unset means trusted-collaborator mode. Independent identities (v0.7, recommended): `COORDINATOR_WORKER_TOKENS` JSON maps each worker name to its own token (optional capability ceiling / max_concurrency); a token can only register/claim/report as its bound worker (impersonation 403, declared capabilities clamped), the shared token stops working once identities are configured, and revoking one worker deletes only its entry. Weak/placeholder/duplicate tokens fail closed on both hubs. POST requires `application/json` (415 otherwise) and same-host Origin; per-principal rate limits return 429; idempotency keys are scoped by creator (create) and (task, worker) (result); upstream results carry `upstream_trusted:false`. No token at all denies by default (`ALLOW_NO_AUTH=1` is loopback-dev only). Bodies over 1 MiB get 413. `depends_on` must be a list of task-id strings (400 otherwise, idempotency key not consumed) and gates direct claim messages too; `max_concurrency` must be a JSON integer 1-32. Claim envelopes carry `claim_id`; heartbeat/result/input_required must echo it (409 otherwise, idempotent result replays excepted), and it is never exposed in list/read outputs. Create tasks with `POST /api/tasks` (`title`, `prompt`, self-contained `context`, `depends_on`, `priority`, `required_capabilities`, `artifacts`, `idempotency_key`, plus top-level `role`/`expected_output`/`acceptance`/`budget`/ledgers — acceptance criteria belong in top-level `acceptance`, not only in `context`, or the result guardrail stays off; duplicates return 200 + `deduplicated:true`). Register workers via `POST /api/workers`, claim atomically via `POST /api/claim` (200 + envelope with `upstream_results`, or 204 when nothing eligible is ready), and post `heartbeat`/`result` messages to `POST /api/message`. Statuses: `pending`/`running`/`done`/`failed`/`input_required`/`canceled`; failures retry up to `MAX_RETRIES=2`, stale heartbeats (300s) requeue. Status: `/api/tasks`, `/api/summary`, `/api/state`, `/api/events`, `/api/export.md`, board at `/`. v0.6 adds role/expected_output/acceptance/budget, dual ledgers, capability cards with max_concurrency, approve/cancel/ledger/templates/stalls endpoints, and result guardrails (acceptance_passed, 50KB cap, credential-pattern rejection, HTTP 422). Maintenance archive: the 10000-task quota counts active tasks only; owner-only `POST /api/maintenance/archive` (`{"limit":n}` oldest-terminal-first or `{"task_ids":[...]}`) retires terminal tasks that no active task depends on and whose terminal notification is delivered, preserving them complete with live create-idempotency records (replay returns the original, `archived:true`), so creation recovers at quota; `POST /api/maintenance/unarchive` restores them quota- and dependency-bound. A terminal dependency cycle is one atomic unit under the archive `limit` (scheduled in candidate order together with the dependents that must precede it; insufficient limit skips the whole cycle with reason `limit`, never truncates it, and smaller later units may still archive), and an archived cycle restores whole when the complete cycle is in one unarchive batch (quota that cannot take the whole cycle skips it with reason `quota`), while an archived dependency outside the batch still blocks it with `dependency_archived`. Worker hub only (the Python hub has no byte cap): the active set is one Durable Object `tasks` value capped at 8 MiB for key+value, and unarchive budgets the restored active set's serialized JSON UTF-8 bytes against 8 MiB minus a 64 KiB margin and the key length; a unit that would exceed the budget is skipped whole and stays archived with reason `storage_limit` (distinct from the count-quota reason `quota`), smaller later units may still restore, and dependents of a skipped task get `dependency_archived`. To recover, archive terminal active tasks first to free bytes (clearing notification-pending / depended-on blockers as above), then retry the unarchive; if the bytes are held by non-terminal active tasks, wait for them to finish and archive — a restore cannot be forced or split. A dependency cycle is charged as one whole ring: if the whole ring does not fit, every member is skipped with `storage_limit` and none restores; free enough bytes, then retry the complete ring in one batch. Owner-only `POST /api/maintenance/retry-notifications` resends undelivered terminal notifications without any client replay (`{}` = all pending oldest first, or `{"task_ids":[...]}` / `{"limit":n}`), retrying only the notification and never changing terminal state; it returns `{ok,retried,delivered,settled,failed,skipped,pending_count}` (`settled` = no channel configured, cleared without sending; delivered notifications are never resent). Stored over-long create keys match before the 256-char new-key limit; legacy tasks keep all 101+ artifact references (the 100 cap binds only new/added references); claim `capabilities`/`caps` are one declaration and an explicit `[]` never falls back to the card. Claim upstream cap (both hubs): if the `upstream_results` object (`{dependency id: {title,result,artifacts}}`) serializes to more than 4 MiB of JSON, that task cannot be claimed. Ordinary `POST /api/claim` **skips** over-cap candidates and keeps scanning in the original priority order for the first ready task whose upstream fits (over-cap tasks stay `pending`, in place); it returns `413` only when every otherwise-eligible candidate is over cap (`upstream_bytes` then reports the highest-priority candidate). A direct `{"type":"claim"}` message still refuses its named over-cap task with `413`. The `413` carries `upstream_too_large` in `error` (plus `code`/`upstream_bytes`/`upstream_limit_bytes`) and is decided before any lease is saved; exactly 4 MiB still claims, and `depends_on` over 8192 entries is a create-time `400` that does not consume the idempotency key. A pending candidate whose OWN split payload record is missing/corrupt (Worker hub; missing fields, non-array `artifacts`, or null `result`/`error` -- any other JSON value for `result`/`error` is legitimate stored data, not corruption) is likewise skipped by ordinary claim in favour of an unrelated candidate, refused with an explicit `409` `payload_missing` when every candidate is blocked, and refused outright by a direct claim (no lease, no `claim_id`); the split marker and record are preserved for investigation, and a complete empty payload claims normally. Notification retry likewise skips a task whose split payload is missing/corrupt with reason `payload_missing` -- never sending an empty summary or recording delivery -- and leaves it pending. Bounded reads (Worker hub): `GET /api/tasks`, `/api/summary`, `/api/state` and the board `/` take `?limit=&offset=` (default limit 100, clamped to 200, unsigned integers only, otherwise `400`) and one page is bounded by **both** task count and a 4 MiB cumulative serialized-body byte budget (each returned task's serialized size, `result`/`error`/`artifacts` included) — a page may hold fewer than `limit` tasks, so JSON clients must advance by the response's `next_offset` (which points at the first unreturned task), never assume limit-sized pages, while board users follow the page's "next page" link, generated from that same `next_offset`; a single task larger than the whole budget is still returned alone, untruncated. All four reads share the same budget and page cut and hydrate/render/release split payloads in small batches (small queues still read complete results by default; summary/board Markdown covers the page and says so when truncated); the three JSON reads (`/api/tasks`, `/api/summary`, `/api/state`) return the pagination fields `total`/`limit`/`offset`/`has_more`/`next_offset`/`page_bytes`/`page_byte_budget` with whole-queue `counts`, while the board `/` returns no JSON pagination fields -- it renders the current page and, when a next page exists, a "next page" link (`/?limit=<limit>&offset=<next_offset>`) generated from `next_offset`. `GET /api/export.md` streams the complete Markdown report in small hydration batches instead of accumulating every body; if a split payload record is missing/corrupt when its batch is read (e.g. deleted by a rollback conversion that completed mid-export), the stream **aborts with an error** rather than delivering an incomplete report with an empty body as success — retry the export after the conversion finishes. Same-name succession (independent identities): the worker name is the identity and the token is only its credential, so rotating the token for the same name re-credentials the same identity and the successor continues it — it can trigger resend of that identity's undelivered terminal notification (deduplicated/recovery replays authorize by the `claimed_by` name) and same-name scoped result-key replays still deduplicate, while a running task still requires the original `claim_id` to move — and a same-name successor direct-claiming it by id (`{"type":"claim","task_id":..,"worker":..}`, capability ceiling covering the task's requirements) idempotently returns the existing `claim_id` and continues the same lease, but **does not extend the lease or refresh the heartbeat time**: the lease still expires on the original heartbeat timestamp, so even a successor that just received a successful response can see the task reaped and reassigned on the original deadline -- immediately after taking over, send a valid heartbeat (`{"type":"heartbeat",...}`) echoing the recovered `claim_id` to refresh the lease before carrying on. Recovering the `claim_id` and refreshing the heartbeat are two separate steps; doing only the first is not enough. So the original process not handing over its `claim_id` is no isolation: rotating a same-name token continues the identity and any still-valid running lease with it, and the successor can carry that attempt on. Rotation caution: never hand a same-name token to a different person/process expecting isolation — the hub sees the same worker; for isolation give the successor a new name and delete the old entry (the old lease does not continue under the new name), after which only the owner's `retry-notifications` can resend the predecessor's pending notification. Revoking a worker likewise means deleting its entry (or renaming); rotating the token alone does not revoke identity continuity. Lone-surrogate rule (both hubs): lone surrogates in text values and object keys normalize to U+FFFD before credential scanning, byte metering, storage and notification sending, with valid surrogate pairs (real non-BMP characters) preserved; a create/result idempotency key containing a lone surrogate is always `400`, never normalized into the distinct U+FFFD-spelled key (ordinary Unicode keys and same-key replay are unaffected); inbound objects (`budget`/ledgers/`input_request`/result artifacts, etc.) whose keys collide only after that normalization are always `400` with nothing stored and no idempotency key consumed, while a lone-surrogate key with no collision stores normally as U+FFFD.
