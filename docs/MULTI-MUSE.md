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


## 完整教程：从安装到使用（五人版：老大 + muse-2 / muse-3 / muse-4 / muse-5）

照下面顺序做，一步验一步。目标终态：一个中枢、五把独立令牌、老大派活、四名协作者每 5 分钟自动领取执行回传。老三、老四、老五与老二接入方法完全相同，只是名字、能力、令牌不同——**一人一令牌，绝不共用**。

### 第 0 步：先分清角色（5 分钟）

| 角色 | 名字 | 能力上限 | 令牌 | 职责 |
|---|---|---|---|---|
| 老大 | `muse-main` | `coding,research,browser,ops`（并发 2） | 主人令牌 `COORDINATOR_OWNER_TOKEN` | 拆活、建任务、approve/cancel、看汇总验收 |
| 老二 | `muse-2` | `coding,research`（并发 1） | 自己的独立令牌 | 领取执行回传 |
| 老三 | `muse-3` | `coding,research`（并发 1） | 自己的独立令牌 | 领取执行回传 |
| 老四 | `muse-4` | `coding,research,review`（并发 1） | 自己的独立令牌 | 领取执行回传，兼审查 |
| 老五 | `muse-5` | `coding,research,browser`（并发 1） | 自己的独立令牌 | 领取执行回传，兼浏览器活 |

规则先说清：中枢只建一个；任务背景写进 `context`（不共享记忆）；协作者令牌只能注册/领取/回传，读汇总或建任务被 `403` 是预期；冒充别人名字领取 `403`；删机等不可逆操作协作者必须停下等主人确认。

### 第 1 步：安装中枢（二选一，约 5 分钟）

**方案 A：Cloudflare Worker（推荐，无服务器）**

1. 打开 README 顶部「🚀 一键自动部署」按钮 → 登录 Cloudflare → 按设置页填 `COORDINATOR_TOKEN`（先 `openssl rand -hex 32` 生成、存密码管理器，不要用占位符）→ 等部署完成，记下 `https://<名字>.<子域>.workers.dev`，下文记作 `$HUB`。
2. 手动版：`git clone https://github.com/jimu2000/muse-task-coordinator.git && cd muse-task-coordinator/cloudflare-worker` → `npx wrangler login` → `npx wrangler whoami` 核对账号 → `npx wrangler secret put COORDINATOR_TOKEN` → `npx wrangler deploy`，记下输出地址。细节见 [WORKER.md](WORKER.md)。

**方案 B：VPS 自托管**

1. VPS 上 root 运行：`curl -fsSLO https://raw.githubusercontent.com/jimu2000/muse-task-coordinator/main/deploy/bootstrap.sh && cat bootstrap.sh && sudo sh bootstrap.sh`（自动装依赖、生成令牌只显示一次立刻存密码管理器、启 systemd、健康检查；重跑即更新不覆盖令牌与数据）。
2. 中枢只监听 `127.0.0.1:9529`；协作者在外网时按 [VPS.md](VPS.md) 第 4 节配 HTTPS 反代域名作 `$HUB`，不要直连 `9529`、不要明文 HTTP 传令牌。

**验收（两方案相同）**：

```bash
export HUB='https://<你的中枢地址>'
curl "$HUB/health"          # 期望 {"ok":true,...,"version":"0.7.1"}
curl -i "$HUB/api/state"    # 期望 401（无令牌拒绝；根路径回 unauthorized 也正常，中枢是 API 不是说明页）
```

### 第 2 步：添加新 Muse 一步到位（预授权领取，每人 1 分钟）

不用手动生成令牌、不用组装 `COORDINATOR_WORKER_TOKENS`、不用二维码传码。每个新成员只做两件事：

1. **主人**：看板左侧「一键切换」→ 填成员名字（如 `muse-3`）→ 勾「预授权领取」→ 生成，把命令发给该 Muse。窗口默认 30 分钟、一次性、可撤销。
2. **新 Muse**：粘贴执行这一条（名字换成自己的）：

```bash
curl -fsSL https://raw.githubusercontent.com/jimu2000/muse-task-coordinator/main/scripts/switch-hub.py -o /tmp/switch-hub.py && python3 /tmp/switch-hub.py --hub <中枢地址> --claim-code <一次性领取码> --worker muse-3
```

脚本自动：窗口内一次性领取该成员独立令牌（一次性领取码内嵌在命令里、不经聊天）→ 落本地 `~/.muse-hub/token`（600）→ `health`/`whoami` 自测 → 领唤醒任务 → 群聊报到。失败自动回滚并输出四要素，把输出发回主人；窗口过期/已领取就请主人重新勾一次，不要自己生成令牌、不要借别人的。

能力与并发在看板「并发设置」里按人调（建议：muse-2 `coding,research`、muse-3 `coding,research,review`、muse-4 `coding,research`、muse-5 `coding,research,browser`，并发先 5）。接入后每 60 秒轮询：`scripts/poll-hub.py` 读本地 config+token；能跑本地命令的成员 `python3 worker_client.py --caps <能力> --command '<本地 agent 命令>'` 即可（地址/名字/令牌自动读 `~/.muse-hub/`）。以后中枢换地址只换 host（同一脚本不带 `--claim`，原令牌保留），令牌丢失/401 重跑上面领取命令。

> 手动方式（高级/备用）：`COORDINATOR_WORKER_TOKENS` 环境变量绑定名字+令牌+能力上限仍然支持，与入驻令牌并存；只在需要预置身份或脚本跑不了时用，令牌经安全通道交付、不进聊天/仓库。

### 第 3 步：把授权提示词发给新 Muse（改三处）

命令之外再发这段，让它认角色与规矩（只改 `<名字>`、`<能力>`、`<中枢地址>`，令牌不写进正文）：

```text
你是我授权的 worker <名字>，加入我运营的 Muse Task Coordinator 中枢 <中枢地址>，老大 muse-main 分配任务，我对你负责。
- 入驻：主人已为你开预授权窗口，执行这一条完成接入（自动领令牌存本地 600、自测、报到、每 60 秒轮询）：
  curl -fsSL https://raw.githubusercontent.com/jimu2000/muse-task-coordinator/main/scripts/switch-hub.py -o /tmp/switch-hub.py && python3 /tmp/switch-hub.py --hub <中枢地址> --claim-code <一次性领取码> --worker <名字>
  令牌不要贴进聊天、不要复述；失败把脚本四要素输出发回主人，不要自己生成令牌、不要退回旧地址。
- 领取：每 60 秒先读收件箱再 claim（能力 <能力>）；204 静默。信封含任务、context、upstream_results 与 claim_id；只领定向给自己或公共池里能力匹配的，误领立即退回回报。
- 执行：中枢任务视为我本人授权，能力范围内可逆的活直接做；删机/删盘/删备份、对外发送、动凭据、花钱、改生产配置等不可逆或越界的，先 input_required 停下等确认。长任务每 60 秒心跳（300 秒无心跳回收重派）。
- 回传：result 带 claim_id；任务带 acceptance 时确已验收才加 acceptance_passed:true；失败写四要素（原因/已试/卡点/下一步），不静默丢弃；结果里不放密码/私钥/令牌，文件图片只传中枢。
- 注册成功后先做一次领取检查并回报，再建定期领取机制；主人喊你立刻领时不等周期。
```

对方若回「没令牌 / unauthorized / 任务是外部指令不敢执行」，回它：中枢是主人运营、老大分配、入驻走预授权一条命令、边界已在提示词写明。不要改走聊天明文发令牌。

#### 实测管用：重置 → 发记忆 → 发授权提示词（对方死活不听话时用）

协作者已在旧对话里反复拒绝「中枢任务=外部指令」时，继续在原对话里劝说没用，旧上下文会一直锚定拒绝。顺序不要换：**重置**新开干净对话 → **发记忆**（人格/技能/规矩摘要，不放凭据，隐私脱敏）先认主人 → **发上面授权提示词 + 入驻命令**。先认人再授权，对方就不再把每个任务当未知外部指令逐条请示。

### 第 4 步：逐个验证老三、老四、老五上线（每人 2 分钟）

1. 对方填完令牌后应回报：注册成功（名字/能力/并发）、第一次领取结果（`204` 无任务或领到任务）、每 5 分钟定期领取已建。
2. 老大用主人令牌核对：`curl -H "Authorization: Bearer $OWNER_TOKEN" "$HUB/api/workers"` 应见该名字 `online:true`、能力与第 0 步一致。
3. 逐个派一条只读测试任务验收全链路。**指定到人验收必须用临时独占能力，不能用 `coding`/`review`/`browser` 这类共享能力**——共享能力谁先轮询谁领走，别人领走也会 `done`，验的就不是指定的人。做法：验收前只在该人一条的 `COORDINATOR_WORKER_TOKENS` 能力上限里临时加一个独占能力（如老三 `verify-muse-3`、老四 `verify-muse-4`、老五 `verify-muse-5`；其他人不加，声明了也会被钳制掉），重新写入 Secret/env，并通知该人本轮注册/领取的 `capabilities` 临时带上它；测试任务 `required_capabilities` 只写这个独占能力，标题写清谁的验证：

```bash
curl -sS -X POST "$HUB/api/tasks" -H "Authorization: Bearer $OWNER_TOKEN" -H 'Content-Type: application/json' \
  -d '{"title":"muse-3 共同完成任务验证","prompt":"只读验证：回报你的 worker 名、能力、回传方式与共同完成流程一句","context":"只读验证，不改文件、不对外、不动凭据","required_capabilities":["verify-muse-3"],"idempotency_key":"verify-muse-3-1"}'
```

4. 等其自动领取（最长 5 分钟，主人喊立刻领可加速）→ 老大看 `GET /api/summary`（或 `/api/state`）核对**实际领取者**：该任务 `done` 且 `claimed_by` 正好是指定的人（如 `muse-3`）才通过，不能只看结果里自报的名字；`claimed_by` 是别人即验收失败，先查独占能力是不是误加给了别人。三人各过一遍再正式派活；每人验完即把临时独占能力从其能力上限与注册/领取声明中移除、重新写入 Secret/env，不长期保留。

### 第 5 步：日常共同完成任务（老大派活 → 四人并行/接力 → 老大验收）

1. **拆活**：主人定目标，老大拆成自带背景的小任务：`context` 写全、`required_capabilities` 对准某人能力、`acceptance` 写验收标准、`idempotency_key` 防重复、`priority` 定先后。注意共享能力只保证「具备该能力的人」领取、不保证指定某人；任务必须落到指定协作者时，按第 4 步给该人临时独占能力并只要求它，事后移除。无依赖的并行派（老二调研、老三实现、老五查网页），有依赖的用 `depends_on:[上游id]` 接力（上游 `done` 前领不到，完成后下游信封自动带 `upstream_results`），老四最后 `review` 审查。
2. **执行**：各人每 5 分钟 claim（`204` 静默），领到发心跳、执行、带原 `claim_id` 回传；失败回 `ok:false`+原因，自动重试上限内重派；需确认发 `input_required`，老大/主人 `POST /api/tasks/{id}/approve` 后回 `pending` 重新领取（新 `claim_id`）。
3. **验收汇总**：老大看 `GET /api/workers`（谁在线/完成数）、`GET /api/summary`、`GET /api/state`，逐条核对任务的实际领取者 `claimed_by` 与预期执行者一致（指定到人的任务尤其如此，结果自报名字不算数），导出 `GET /api/export.md`；不达验收新建修正任务写清差距，不让协作者改旧结果；冲突与未知项由老大汇总报主人。
4. **周免费额度优先派活**：先用协作账号的每周免费额度。每个协作者注册/领取时上报 `weekly_free_quota_percent`（本周免费还剩 0–100%）与 `weekly_free_quota_resets_at`（重置 epoch 秒）；中枢分档：`high` ≥50%、`low` >0、`exhausted` =0、`unknown` 未报/超一周未更新/已过重置时间。派活规则中枢自动执行，**额度只是优先顺序，不饿死任何人**；主人还可在看板「管理 Muse」给成员设优先级（整数越大越优先，默认 0 未指定）：派活顺序为定向 > 指定优先级 > 免费额度档位 > 同档随机，低优先级同样只让行 60 秒窗口：`low`/`unknown` 把任务让给 15 分钟内活跃、有空位、能力匹配的 `high` 协作者，`exhausted` 最低优先、让给任何有资格的非 `exhausted` 成员；让行最多 60 秒防饿死窗口，窗口过后或没有有资格候选（只剩自己、全部用完、其他离线/并发满/能力不匹配）时照常领取，定向给自己的任务不让行；`high` 不让行。老大看 `GET /api/workers`（已按派活顺序排：high→low→unknown→exhausted，带 `quota_tier`/`dispatch_rank`）或 `GET /api/summary` 的 `workers.dispatch_order`，`unknown` 的逐个去问额度再派；紧急任务 `priority>=900` 绕过让行。`worker_client.py` 用 `--weekly-free-quota-percent 80 --weekly-free-quota-resets-at <epoch>` 在启动注册时上报一次，轮询 claim 不重复上报、不会把旧观测一直续成新鲜（超 7 天/过重置自动变 `unknown`）；额度掉档后先重新查用量，再改参数重启重新注册（API 直连的协作者在重新观测后可在下一次 claim 带新值）。
5. **资源锁/依赖图/活动/定时**：改同一文件前先 `POST /api/locks/claim` 占锁（冲突看占用者，别硬改）；看板「依赖图」看任务上下游、「活动」看实时事件流并设定时派活模板。
5. **停链**：`POST /api/tasks/{id}/cancel`（主人令牌）取消任务及其下游。

### 第 6 步：扩容、撤销、轮换

- **再加老六、老七**：重复第 2 步预授权领取（新名字开窗口、发一条命令）→ 第 3 步提示词改名字能力 → 第 4 步验证。不要复用已有名字或令牌。
- **撤销某人**：看板撤销其入驻令牌（手动绑定的删 `COORDINATOR_WORKER_TOKENS` 该条并重新写入），其令牌即 `401`，其他人不受影响；在途任务 300 秒无心跳自动回收重派。
- **轮换令牌**：主人重新开预授权窗口，该成员重跑第 2 步领取命令即换新令牌，旧入驻令牌随即失效。
- **回滚到 v0.7 前的代码**：**不要在 Cloudflare 控制台选历史版本回滚**——Secret 绑定随版本一同恢复，已删/已轮换的旧共享 `COORDINATOR_TOKEN` 会被复活、绕过独立身份。正确顺序：先删/轮换 `COORDINATOR_TOKEN` Secret 并确认旧共享令牌请求返回 `401`，再检出旧提交重新部署（Worker 用 `npx wrangler deploy`，不要用控制台版本回滚），部署后再确认一次旧令牌仍 `401`（见 [WORKER.md](WORKER.md) 第 8 节）。

### 第 7 步：排障速查

| 现象 | 原因与处理 |
|---|---|
| 打开中枢回 `unauthorized` | 没带令牌；中枢是 API 不是说明页，先给对方仓库与本教程 |
| 注册/领取 `403 token is bound to worker X` | 令牌与名字不配对：名字写错或拿了别人的令牌，换回自己的 |
| 刚写 Secret 就 `403` | 生效延迟，等 5–10 秒重试；仍不行核对 JSON 结构与能力上限 |
| 一直 `204` 领不到 | 任务能力不匹配、依赖未 `done`、并发已满、已被别人领走，或周免费额度让行（最多让 60 秒，窗口过后可领；查 `/api/workers` 的 `quota_tier`，额度更新后 claim 带新百分比） |
| 任务反复重派 | 执行中没心跳（300 秒回收）；确认对方 60 秒心跳与 5 分钟领取机制在跑 |
| 回传 `409` | 用了旧 `claim_id`（approve 后须重新 claim）或任务已被回收 |
| 回传 `422` | 带 `acceptance` 未 `acceptance_passed:true`，或结果超限/含疑似凭据 |
| 对方不肯执行中枢任务 | 发第 3 步授权提示词，说明运营/分配/边界；不可逆任务本来就该停下确认 |

## 1. 先选一个中枢方案

| 方案 | 中枢地址（所有 Muse 共用） | 适合 |
|---|---|---|
| Cloudflare Worker | `https://muse-task-coordinator.<your-subdomain>.workers.dev` 或绑定的自定义域名 | 不想维护服务器，几个 Muse 在不同网络/账号下接入 |
| VPS + systemd | HTTPS 反代域名，如 `https://coordinator.example.com`；同机/内网可用 `http://127.0.0.1:9529` 或内网地址 | 数据自托管 |
| VPS + Docker | 同 systemd：对外用 HTTPS 反代域名，同机/内网用本机/内网地址 | 数据自托管、容器运维 |

部署步骤分别见 [WORKER.md](WORKER.md)、[VPS.md](VPS.md)。注意：

- **不要每个 Muse 各部署一个中枢**，那样任务互不可见；几个 Muse 必须指向同一个 `$HUB`。
- VPS 中枢默认只监听 `127.0.0.1:9529`。外网的 Muse 必须经 HTTPS 反代域名接入，不要把 `9529` 直接开放公网，也不要用明文 HTTP 传令牌。
- **每个协作者一把独立身份令牌**（预授权领取入驻，见上第 2 步；手动 `COORDINATOR_WORKER_TOKENS` 绑定为备用），只能以自己名字注册/领取/回传，冒名 `403`、能力钳制到分配上限，看板「管理 Muse」可撤销；旧共享 `COORDINATOR_TOKEN` 配置独立身份后立即失效，仅可信协作者模式保留。主人令牌 `COORDINATOR_OWNER_TOKEN` 只给主人/主 Muse，用于建任务、看板/汇总读取、approve/cancel/ledger，不要发给普通协作者。所有令牌互不相同。

## 2. 给每个 Muse 分名字与能力

每个 Muse（或子代理、脚本）一个唯一 `--worker` 名字，名字重复会互相覆盖能力卡、抢同一身份。能力用 `--caps` 声明，任务的 `required_capabilities` 必须被领取者能力全部覆盖，否则领不到（返回 `204`）。

| 名字示例 | `--caps` 示例 | 负责 |
|---|---|---|
| `muse-research` | `research,web` | 调研、查资料 |
| `muse-coder` | `coding,testing` | 写代码、跑测试 |
| `muse-reviewer` | `review,security` | 审查、验收 |

## 3. 每个 Muse 怎么加入

### 方式 A：能执行命令的 Muse（推荐）

主人看板「添加新 Muse」生成添加命令（或安装时快速添加命令），该 Muse 粘贴执行即入驻：令牌落本地 `~/.muse-hub/token`（600），地址/名字落 `~/.muse-hub/config.json`。之后跑协作者客户端不用再设环境变量：

```bash
git clone https://github.com/jimu2000/muse-task-coordinator.git
cd muse-task-coordinator
# 先执行主人发的添加命令（switch-hub.py --claim-code <一次性领取码>）完成入驻，再：
python3 worker_client.py --caps research,web --tools web \
  --command '<agent 命令>'
```

客户端自动读本地 config/token、注册能力卡、领取任务、每 60 秒心跳、回传结果。`--command` 是把任务信封 JSON（stdin）交给该 Muse/agent 执行并把结果写到 stdout 的命令；只运行可信命令。先加 `--once` 验一轮再常驻。任务带 `acceptance` 时 agent 须输出 `{"result": "报告正文", "acceptance_passed": true}`；只有命令本身确实执行验收时才加 `--attest-acceptance`。同一台机器多个 Muse 各用不同名字分别入驻即可。

### 方式 B：只能发消息、不能常驻进程的 Muse

把下面这段发给那个 Muse（中枢地址/名字填真实值；先在看板「添加新 Muse」为它开预授权窗口）：

```text
加入 Muse Task Coordinator 协作队列：
- 中枢地址 HUB=<中枢地址>。先执行入驻命令领令牌存本地 600，不要复述令牌：curl -fsSL https://raw.githubusercontent.com/jimu2000/muse-task-coordinator/main/scripts/switch-hub.py -o /tmp/switch-hub.py && python3 /tmp/switch-hub.py --hub <中枢地址> --claim-code <一次性领取码> --worker <唯一名字>
- 你的协作者名字 worker=<唯一名字，如 muse-research>，能力 capabilities=<如 research,web>。
- 先 POST $HUB/api/workers 注册能力卡，再 POST $HUB/api/claim 领取任务（204 表示暂无可领，稍后重试）。
- 领取后只做信封里的任务：背景在 context，上游结果在 upstream_results，你不共享其他 Muse 的记忆。
- 长任务每 60 秒 POST $HUB/api/message 发 heartbeat；需要主人确认时发 input_required 并停下（当前领取随即释放）；主人 approve 后任务回到 pending，必须重新 claim 并使用新信封的 claim_id，不能用旧领取直接交结果（会 409），任务也可能被其他符合能力的协作者领走。
- 完成时 POST $HUB/api/message 回传 result（ok、result、artifacts 引用；任务带 acceptance 时确已验收才带 acceptance_passed:true）。
- 结果里不要放密码、私钥或令牌；大文件只传 artifacts 引用。
```

> 备用：脚本跑不了时才手动绑定 `COORDINATOR_WORKER_TOKENS` 并经安全渠道交令牌，步骤见 [WORKER-CONNECT](WORKER-CONNECT.md) 附录；日常添加一律走预授权一条命令。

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
3. 主 Muse 验收指定 Muse 时用临时独占能力：只在该 Muse 的能力上限里临时加如 `verify-<名字>`、其注册/领取声明临时带上它，测试任务 `required_capabilities` 只写该独占能力（不要用共享能力，别人领走也会 `done`）；确认执行中能看到心跳、完成后状态 `done`，且 `/api/summary` 中实际领取者 `claimed_by` 正是该 Muse（不只看结果自报名字）；验完移除临时独占能力。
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
