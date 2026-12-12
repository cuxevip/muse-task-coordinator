# 把几个 Muse 聚在一起做任务

[English](MULTI-CLAUDE.en.md) · [Worker 教程](WORKER.md) · [VPS 教程](VPS.md) · [发给 Muse 的一键部署提示词](DEPLOY-PROMPT.md) · [API](API.md) · [示例](EXAMPLES.md)

无论中枢部署在 Cloudflare Worker、VPS systemd 还是 VPS Docker，聚合几个 Muse 的方法都一样：**只建一个中枢，所有 Muse 连同一个中枢地址、各自一把独立身份令牌（`COORDINATOR_WORKER_TOKENS` 绑定名字，v0.7）、各自取唯一名字**；旧共享令牌在配置独立身份后失效，仅保留给可信协作者模式。中枢是任务队列与结果汇总点，不是群聊，也不共享各 Muse 的记忆；任务背景必须写进每个任务的 `context`，上游结果由领取信封的 `upstream_results` 带给下游。

```text
主人 / 主 Muse（拆任务、建任务、验收汇总）
                    │  POST /api/tasks
                    ▼
        ┌────────────────────────┐
        │ 协作中枢（只建一个）     │
        │ Worker 或 VPS 二选一     │
        └────────────────────────┘
          ▲          ▲          ▲
   muse-research  muse-coder  muse-reviewer
   （领取/心跳/回传，各自唯一名字与能力）
```

## 1. 先选一个中枢方案

| 方案 | 中枢地址（所有 Muse 共用） | 适合 |
|---|---|---|
| Cloudflare Worker | `https://muse-task-coordinator.<your-subdomain>.workers.dev` 或绑定的自定义域名 | 不想维护服务器，几个 Muse 在不同网络/账号下接入 |
| VPS + systemd | HTTPS 反代域名，如 `https://coordinator.example.com`；同机/内网可用 `http://127.0.0.1:9529` 或内网地址 | 数据自托管 |
| VPS + Docker | 同 systemd：对外用 HTTPS 反代域名，同机/内网用本机/内网地址 | 数据自托管、容器运维 |

部署步骤分别见 [WORKER.md](WORKER.md)、[VPS.md](VPS.md)。注意：

- **不要每个 Muse 各部署一个中枢**，那样任务互不可见；几个 Muse 必须指向同一个 `$HUB`。
- VPS 中枢默认只监听 `127.0.0.1:9529`。外网的 Muse 必须经 HTTPS 反代域名接入，不要把 `9529` 直接开放公网，也不要用明文 HTTP 传令牌。
- 协作者令牌 `COORDINATOR_TOKEN` 所有参与者共用一把，只能注册/领取/回传；主人令牌 `COORDINATOR_OWNER_TOKEN`（强烈建议设置，VPS 安装自动生成）只给主人/主 Muse，用于建任务、看板/汇总读取、approve/cancel/ledger，不要发给普通协作者。两把令牌必须不同。

## 2. 给每个 Muse 分名字与能力

每个 Muse（或子代理、脚本）一个唯一 `--worker` 名字，名字重复会互相覆盖能力卡、抢同一身份。能力用 `--caps` 声明，任务的 `required_capabilities` 必须被领取者能力全部覆盖，否则领不到（返回 `204`）。

| 名字示例 | `--caps` 示例 | 负责 |
|---|---|---|
| `muse-research` | `research,web` | 调研、查资料 |
| `muse-coder` | `coding,testing` | 写代码、跑测试 |
| `muse-reviewer` | `review,security` | 审查、验收 |

## 3. 每个 Muse 怎么加入

### 方式 A：能执行命令的 Muse（推荐）

在每个 Muse 所在的机器/环境里克隆仓库，各开一个终端（或后台进程）运行协作者客户端。令牌从密码管理器取出、只放当前环境变量或 600 权限文件，不要贴进聊天、不要提交仓库：

```bash
git clone https://github.com/jimu2000/muse-task-coordinator.git
cd muse-task-coordinator
export HUB='https://coordinator.example.com'   # Worker 方案换成 *.workers.dev 地址
read -rsp 'Coordinator token: ' COORDINATOR_TOKEN; echo; export COORDINATOR_TOKEN    # 从密码管理器粘贴，不回显

# Muse 1：调研
python3 worker_client.py --hub "$HUB" \
  --worker muse-research --caps research,web --tools web \
  --max-concurrency 1 --command '<agent 命令>'

# Muse 2：编码（在它自己的机器/终端运行，名字与能力不同）
python3 worker_client.py --hub "$HUB" \
  --worker muse-coder --caps coding,testing --tools git,python \
  --max-concurrency 1 --command '<agent 命令>'

# Muse 3：审查
python3 worker_client.py --hub "$HUB" \
  --worker muse-reviewer --caps review,security --tools git \
  --max-concurrency 1 --command '<agent 命令>'
```

客户端会自动注册能力卡、领取任务、每 60 秒发心跳、回传结果。`--command` 是本机把任务信封 JSON（stdin）交给该 Muse/agent 执行并把结果写到 stdout 的命令，具体形式取决于你的 agent 运行方式；只运行可信命令。先加 `--once` 各验一轮，再去掉常驻轮询。任务带 `acceptance` 时，agent 必须在确认验收后输出 JSON 且正文放 `result` 字段，如 `{"result": "报告正文", "acceptance_passed": true}`（只写其他字段会被丢弃成空结果）；只输出普通文本会被判验收未过（422）重试。只有命令本身确实执行验收时才加 `--attest-acceptance`。同一台机器开多个 Muse 时，每个进程用不同 `--worker` 名即可；不同账号/不同机器的 Muse 只要能访问同一个 `$HUB` 并持有令牌，就能聚到同一队列。

### 方式 B：只能发消息、不能常驻进程的 Muse

把下面这段发给那个 Muse，让它用 API 加入（中枢地址填真实值，令牌让它从你提供的安全渠道/环境变量读取，不要在聊天里明文发令牌）：

```text
加入 Muse Task Coordinator 协作队列：
- 中枢地址 HUB=<中枢地址>，令牌从环境变量 COORDINATOR_TOKEN 读取，不要复述令牌。
- 你的协作者名字 worker=<唯一名字，如 muse-research>，能力 capabilities=<如 research,web>。
- 先 POST $HUB/api/workers 注册能力卡，再 POST $HUB/api/claim 领取任务（204 表示暂无可领，稍后重试）。
- 领取后只做信封里的任务：背景在 context，上游结果在 upstream_results，你不共享其他 Muse 的记忆。
- 长任务每 60 秒 POST $HUB/api/message 发 heartbeat；需要主人确认时发 input_required 并停下（当前领取随即释放）；主人 approve 后任务回到 pending，必须重新 claim 并使用新信封的 claim_id，不能用旧领取直接交结果（会 409），任务也可能被其他符合能力的协作者领走。
- 完成时 POST $HUB/api/message 回传 result（ok、result、artifacts 引用；任务带 acceptance 时确已验收才带 acceptance_passed:true）。
- 结果里不要放密码、私钥或令牌；大文件只传 artifacts 引用。
```

若某个 Muse 的环境既不能执行命令也不能发 HTTP 请求，它无法直接连中枢，需要由能执行命令的 Muse/脚本代它领取与回传，或把任务内容人工转交——中枢不会自动把几个聊天窗口连起来。

## 4. 主 Muse 怎么派活与汇总

主 Muse（或主人）负责拆分、建任务、盯进度、验收。建任务与读状态用**主人令牌**（协作者令牌会被 403）：

```bash
read -rsp 'Owner token: ' OWNER_TOKEN; echo
```

建任务时写清自带背景、能力要求、依赖与验收标准：

```bash
# 任务 1：调研（muse-research 领）
curl -sS -X POST "$HUB/api/tasks" -H "Authorization: Bearer $OWNER_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"title":"调研方案","prompt":"查清可选方案并比较","context":"背景与约束写全，协作者无共享记忆","role":"research","expected_output":"Markdown 对比报告","acceptance":"结论有证据，未知项单列","priority":10,"required_capabilities":["research"],"idempotency_key":"proj-research-1"}'
# 记下返回的任务 id；任务 2 依赖它（muse-coder 领，领取时自动带 upstream_results）
curl -sS -X POST "$HUB/api/tasks" -H "Authorization: Bearer $OWNER_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"title":"实现","prompt":"按调研结论实现并跑测试","context":"仓库与约束……","role":"coding","expected_output":"代码 + 测试结果","acceptance":"测试全过并报告命令与结果","depends_on":["<任务1的id>"],"required_capabilities":["coding"],"idempotency_key":"proj-code-1"}'
# 任务 3：审查（依赖任务 2，muse-reviewer 领）
curl -sS -X POST "$HUB/api/tasks" -H "Authorization: Bearer $OWNER_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"title":"审查","prompt":"审查实现并指出问题","context":"审查范围与标准……","role":"review","expected_output":"问题清单（无问题也要明说）","acceptance":"逐条核实，不臆测","depends_on":["<任务2的id>"],"required_capabilities":["review"],"idempotency_key":"proj-review-1"}'
```

盯进度与收结果：

```bash
curl -sS "$HUB/api/workers" -H "Authorization: Bearer $OWNER_TOKEN"   # 谁在线、能力、完成数
curl -sS "$HUB/api/state"   -H "Authorization: Bearer $OWNER_TOKEN"   # 队列一站式状态
curl -sS "$HUB/api/summary" -H "Authorization: Bearer $OWNER_TOKEN"   # 计数 + Markdown 汇总
curl -sS "$HUB/api/export.md" -H "Authorization: Bearer $OWNER_TOKEN" -o muse-summary-report.md
```

也可以打开看板 `$HUB/` 看队列。任务在 `input_required` 时主人 `POST /api/tasks/{id}/approve` 后回到 pending 待重新领取；要停掉某条链用 `POST /api/tasks/{id}/cancel`（设了主人令牌时这两者须用主人令牌）。完整字段见 [API.md](API.md)，DAG 一键下发演示见 `orchestrator_demo.py`（[EXAMPLES.md](EXAMPLES.md) 第 5 节）。

## 5. 聚合验证清单

1. `curl "$HUB/health"` 正常；带令牌 `/api/tasks` 返回 JSON，不带令牌返回 `401`。
2. 每个 Muse 启动客户端（或注册）后，`/api/workers` 能看到各自唯一名字且 `online:true`。
3. 主 Muse 建一条测试任务（`required_capabilities` 对准某个 Muse），确认只有它领取、执行中能看到心跳、完成后状态 `done` 且 `/api/summary` 有结果。
4. 再建一条带 `depends_on` 的下游任务，确认上游未完成时领不到、完成后下游领取信封带 `upstream_results`。

## 6. 常见问题

| 现象 | 检查 |
|---|---|
| 某个 Muse 领不到任务（`204`） | 任务 `required_capabilities` 是否被它的 `--caps` 覆盖；依赖是否全部 `done`；`--max-concurrency` 是否已满 |
| `/api/workers` 看不到某个 Muse | 它连的 `$HUB` 是否与大家一致（别连到另一个中枢）；令牌是否正确（`401`）；客户端进程是否还在跑 |
| 两个 Muse 互相顶掉 | `--worker` 名字重复，改成唯一名字重启 |
| 任务反复重派 | 执行中没发心跳（默认 300 秒无心跳回收）；用 `worker_client.py` 会自动心跳，裸 API 需自己发 |
| VPS 外网连不上 | 中枢只绑本机是预期行为；外网 Muse 走 HTTPS 反代域名，不要直连 `9529` |
| 结果被拒（`422`） | 任务带 `acceptance` 时须 `acceptance_passed:true`；结果超 50KB 或含疑似凭据会被护栏拒绝，大结果传 `artifacts` 引用 |
