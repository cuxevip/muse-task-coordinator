# Cloudflare Worker 使用与安装教程

## 🚀 一键自动部署（点这个按钮）

<div align="center">

<a href="https://deploy.workers.cloudflare.com/?url=https://github.com/jimu2000/muse-task-coordinator/tree/main/cloudflare-worker"><img src="https://deploy.workers.cloudflare.com/button" alt="Deploy to Cloudflare（一键自动部署）" width="360"></a>

**点按钮 → 登录 Cloudflare → 填 `COORDINATOR_TOKEN` → 自动部署完成，记下 `*.workers.dev` 地址即可。**

</div>

> 不想自己点？把 [发给 Muse 的一键部署提示词](DEPLOY-PROMPT.md) 整段复制发给 Muse，它会替你部署并验证。按钮原理、GitHub Actions / Workers Builds 自动部署与手动部署见下方第 0 节起。
> 安全默认：未设置任何令牌时 API 一律 401（`/health` 除外），首次部署也不会开放；只有本地开发显式设置 `ALLOW_NO_AUTH=1` 才放行，生产不要设置。

[English](WORKER.en.md) · [部署总览](DEPLOYMENT.md) · [API](API.md) · [VPS 教程](VPS.md) · [多 Muse 聚合教程](MULTI-MUSE.md)

Cloudflare Worker 版是协作中枢：Durable Object 单写队列保存任务、协作者、事件与幂等键；多个 Muse、子代理或脚本从不同网络领取任务并回传结果。无需自己维护服务器，适合优先上线的场景。Worker 与 VPS 版使用同一套 API。

> 下文全部使用占位符。真实令牌只能放在 Cloudflare Secret 中，不要写进仓库、任务内容或聊天记录。

## 0. 自动部署（推荐）

不想自己操作？把 [发给 Muse 的一键部署提示词](DEPLOY-PROMPT.md) 整段复制发给 Muse，它会替你部署并验证。

### 一键按钮

[![Deploy to Cloudflare](https://deploy.workers.cloudflare.com/button)](https://deploy.workers.cloudflare.com/?url=https://github.com/jimu2000/muse-task-coordinator/tree/main/cloudflare-worker)

点按钮后 Cloudflare 会把仓库 fork 到你的 GitHub、读 `cloudflare-worker/wrangler.toml` 自动开通 Durable Object，并在设置页提示填写 `COORDINATOR_TOKEN`（来自 `cloudflare-worker/.dev.vars.example`；先用 `openssl rand -hex 32` 生成并存入密码管理器，不要用示例占位符）。部署完成后记下 `*.workers.dev` 地址，按第 5 节验证。之后 fork 仓库更新会经 Workers Builds 自动重新部署。

### GitHub Actions 自动部署

先按下方完整内容在仓库创建 `.github/workflows/deploy-worker.yml`（所有用户都要先建，仓库默认不带该文件）；建好后推送 `main` 且 `cloudflare-worker/**` 有变更、或手动 `workflow_dispatch` 时，先跑 Worker 测试再 `wrangler deploy`。在仓库 Settings → Secrets and variables → Actions 添加：

- `CLOUDFLARE_API_TOKEN`：Cloudflare API Token，权限 Workers Scripts: Edit（只给目标账号）。
- `CLOUDFLARE_ACCOUNT_ID`：目标 Cloudflare 账号 ID。
- `COORDINATOR_TOKEN`（可选）：设置后每次部署同步为 Worker Secret；不设置则保留控制台已有 Secret。

没配 Cloudflare 两个 Secret 时任务自动跳过部署（不报红）。创建方式：有 `workflow` 权限的令牌可直接提交该文件；没有就在 GitHub 网页端新建，内容用下方完整工作流。


<details>
<summary>完整工作流文件（网页端创建 `.github/workflows/deploy-worker.yml` 时粘贴）</summary>

令牌无 `workflow` 权限时无法用脚本推送该文件，用下面完整内容在 GitHub 网页端新建即可，之后自动部署照常触发。

```yaml
name: Deploy Worker
# Auto-deploy the Cloudflare Worker hub.
# Required repository secrets (Settings > Secrets and variables > Actions):
#   CLOUDFLARE_API_TOKEN   (Workers Scripts: Edit)
#   CLOUDFLARE_ACCOUNT_ID
# Optional:
#   COORDINATOR_TOKEN      (synced as Worker secret when set)
# Without the Cloudflare secrets the job skips cleanly (no red CI).
on:
  workflow_dispatch:
  push:
    branches: [main]
    paths: ["cloudflare-worker/**", ".github/workflows/deploy-worker.yml"]
permissions:
  contents: read
concurrency:
  group: deploy-worker
  cancel-in-progress: false
jobs:
  deploy:
    runs-on: ubuntu-latest
    defaults:
      run:
        working-directory: cloudflare-worker
    steps:
      - uses: actions/checkout@v4
        with:
          persist-credentials: false
      - uses: actions/setup-node@v4
        with:
          node-version: 22
      - name: Test
        run: npm test
      - name: Deploy (skips when Cloudflare secrets are not configured)
        env:
          CLOUDFLARE_API_TOKEN: ${{ secrets.CLOUDFLARE_API_TOKEN }}
          CLOUDFLARE_ACCOUNT_ID: ${{ secrets.CLOUDFLARE_ACCOUNT_ID }}
          COORDINATOR_TOKEN: ${{ secrets.COORDINATOR_TOKEN }}
          COORDINATOR_OWNER_TOKEN: ${{ secrets.COORDINATOR_OWNER_TOKEN }}
        run: |
          if [ -z "$CLOUDFLARE_API_TOKEN" ] || [ -z "$CLOUDFLARE_ACCOUNT_ID" ]; then
            echo "::notice::CLOUDFLARE_API_TOKEN / CLOUDFLARE_ACCOUNT_ID not set; skipping deploy. See docs/WORKER.md."
            exit 0
          fi
          # Secrets ride the deploy itself (no window where new code
          # runs with a stale/missing token); file is 600 + removed.
          secrets_file=""
          if [ -n "$COORDINATOR_TOKEN" ] || [ -n "$COORDINATOR_OWNER_TOKEN" ]; then
            secrets_file="$(mktemp)"
            chmod 600 "$secrets_file"
            [ -z "$COORDINATOR_TOKEN" ] || printf 'COORDINATOR_TOKEN=%s
' "$COORDINATOR_TOKEN" >> "$secrets_file"
            [ -z "$COORDINATOR_OWNER_TOKEN" ] || printf 'COORDINATOR_OWNER_TOKEN=%s
' "$COORDINATOR_OWNER_TOKEN" >> "$secrets_file"
          fi
          if [ -n "$secrets_file" ]; then
            npx --yes wrangler@4 deploy --secrets-file "$secrets_file"
            rm -f "$secrets_file"
          else
            echo "::notice::COORDINATOR_TOKEN secret not set; deploying code only, existing Worker secrets kept."
            npx --yes wrangler@4 deploy
          fi
```

</details>

### Workers Builds（Cloudflare 控制台连 Git）

也可在 Cloudflare 控制台 Workers → 你的 Worker → Settings → Builds 连接 GitHub 仓库：根目录填 `cloudflare-worker`，部署命令 `npx wrangler deploy`。之后每次推送自动部署，无需 GitHub Actions。

手动部署见下面第 1–4 节。

## 1. 准备

- 一个 Cloudflare 账号，并已开通 Workers。
- 本机安装 Git、Node.js（建议当前 LTS）与 npm。
- 克隆项目：

```bash
git clone https://github.com/jimu2000/muse-task-coordinator.git
cd muse-task-coordinator/cloudflare-worker
```

本目录没有第三方运行时依赖；`npx wrangler` 会按需取得 Wrangler。若团队要求固定版本，可自行安装并锁定 Wrangler 版本。

## 2. 登录 Cloudflare

```bash
npx wrangler login
npx wrangler whoami
```

浏览器完成授权后，确认 `whoami` 显示的是目标账号。若账号下有多个子域或团队，先确认部署目标，避免把中枢发到错误账号。

## 3. 检查配置

配置文件是 `cloudflare-worker/wrangler.toml`。默认关键项：

```toml
name = "muse-task-coordinator"
main = "src/worker.js"
compatibility_date = "2026-01-01"

[vars]
MAX_RETRIES = "2"

[[durable_objects.bindings]]
name = "COORDINATOR"
class_name = "CoordinatorHub"

[[migrations]]
tag = "v1"
new_sqlite_classes = ["CoordinatorHub"]
```

- `name` 决定默认的 `*.workers.dev` 地址；改名会部署成另一个 Worker。
- `COORDINATOR` 绑定与 `CoordinatorHub` 类名不要随意改，否则会指向新的 Durable Object 命名空间。
- 可在 `[vars]` 覆盖：`MAX_RETRIES`（默认 `2`）、`HEARTBEAT_TIMEOUT_SEC`（默认 `300`）、`STALL_TIMEOUT_SEC`（默认 `900`）。
- 自定义域名可取消注释示例 `routes`，把 `coordinator.example.com` 换成自己已接入 Cloudflare 的域名；也可在 Cloudflare 控制台的 Worker 设置中绑定。**证书不用管**：`*.workers.dev` 与自定义域名都由 Cloudflare 自动签发/续期 HTTPS 证书，无需 certbot；绑自定义域名后等 DNS/证书生效即可（通常几分钟）。添加新 Muse：部署完打开看板「添加新 Muse」生成快速添加命令（单个或批量起始编号+数量），发给新 Muse 粘贴执行即入驻；后期换自定义域名不用重装，绑新域名后看板「配置下发」新地址 worker 自动跟随。

## 4. 设置令牌并部署

先生成随机长令牌并保存在自己的密码管理器中，再写入 Secret：

```bash
# 示例：生成 32 字节随机值；不要把输出贴到聊天或提交到 Git
openssl rand -hex 32

npx wrangler secret put COORDINATOR_TOKEN
npx wrangler deploy
```

`secret put` 会提示输入令牌，输入过程不回显。部署成功后记下输出的地址，形如：

```text
https://muse-task-coordinator.<your-subdomain>.workers.dev
```

可选通知 Webhook 也用 Secret 设置，不要写进 `wrangler.toml`：

```bash
npx wrangler secret put NOTIFY_WEBHOOK_URL
```

任务完成或最终失败时，中枢会向该地址发送通知。Webhook 接收端应自行校验来源，不要把带密钥的完整 URL 公开。**中枢不跟随重定向**：3xx 不算送达、通知体不会转发到重定向目标；该地址必须是直接接受 POST 并返回 2xx 的最终地址，切换接收端时先把 `NOTIFY_WEBHOOK_URL` 改指向新最终地址、再补发待通知，不要靠旧地址重定向到新地址。

## 5. 验证部署

```bash
export HUB='https://muse-task-coordinator.<your-subdomain>.workers.dev'
# 从密码管理器读取，不要把真实令牌写进脚本或仓库
read -rsp 'Coordinator token: ' COORDINATOR_TOKEN; echo; export COORDINATOR_TOKEN

curl "$HUB/health"
curl -H "Authorization: Bearer $COORDINATOR_TOKEN" "$HUB/api/tasks"
curl -H "Authorization: Bearer $COORDINATOR_TOKEN" "$HUB/api/state"
```

预期：

- `/health` 无需鉴权，返回存活状态。
- 带正确令牌的 `/api/tasks`、`/api/state` 返回 JSON。
- 不带令牌访问 API 应被拒绝；不要为了方便而删除令牌。

浏览器看板在 `$HUB/`。看板与 API 同等重要，不要把无令牌实例公开；需要长期浏览器访问时，应在前面加自己的访问控制或反向代理，并避免把令牌放进 URL。

## 6. 创建、领取与回传任务

创建任务时把背景写进 `context`，因为协作者之间不共享记忆：

```bash
curl -H "Authorization: Bearer $COORDINATOR_TOKEN" -H 'Content-Type: application/json' \
  -X POST "$HUB/api/tasks" \
  -d '{"title":"调研","prompt":"查资料并汇总","context":"任务背景与验收标准","priority":10}'
```

领取任务：

```bash
curl -H "Authorization: Bearer $COORDINATOR_TOKEN" -H 'Content-Type: application/json' \
  -X POST "$HUB/api/claim" \
  -d '{"worker":"muse-2","capabilities":["research"]}'
```

无可领取任务或协作者并发已满时可能返回 `204`。领取成功后保存返回的任务 `id`，回传结果：

```bash
curl -H "Authorization: Bearer $COORDINATOR_TOKEN" -H 'Content-Type: application/json' \
  -X POST "$HUB/api/message" \
  -d '{"type":"result","task_id":"<id>","worker":"muse-2","ok":true,"result":"完成说明","acceptance_passed":true,"claim_id":"<claim_id from claim envelope>"}'
```

长任务应定期发心跳；默认 300 秒无心跳的运行任务会被回收重派。完整字段、状态与错误码见 [API.md](API.md)。

## 7. 接入协作者客户端

回到仓库根目录，用 `worker_client.py` 自动注册能力卡、领取、心跳与回传：

```bash
cd ..
python3 worker_client.py \
  --hub "$HUB" \
  \
  --worker muse-2 \
  --caps research,coding \
  --tools git,web \
  --max-concurrency 1 \
  --command '<agent 命令>'
```

- 命令从标准输入读取任务信封 JSON，标准输出作为结果。
- 标准输出为 `{"result":"...","artifacts":[{"name":"报告","url":"https://example.com/report"}]}` 时可附产物引用。
- 非零退出会回传失败并按重试策略处理。
- 先加 `--once` 做单轮验证，再去掉它常驻轮询。
- `--command` 只应运行可信命令；任务内容不是沙箱，协作者能力声明也不是权限证明。

### 把几个 Muse 聚到这个 Worker 中枢

Worker 方案里中枢地址就是部署得到的 `*.workers.dev`（或自定义域名），几个 Muse 无论在哪个账号、哪台机器，都连这同一个地址、共用同一把 `COORDINATOR_TOKEN`，各自取唯一名字即可聚到同一队列，不要每个 Muse 各部署一个 Worker：

```bash
export HUB='https://muse-task-coordinator.<your-subdomain>.workers.dev'
# Muse 1（调研机）：--worker muse-research --caps research,web
# Muse 2（编码机）：--worker muse-coder    --caps coding,testing
# Muse 3（审查机）：--worker muse-reviewer --caps review,security
python3 worker_client.py --hub "$HUB" \
  --worker muse-coder --caps coding,testing --max-concurrency 1 \
  --command '<agent 命令>'
```

主 Muse 用 `POST /api/tasks` 拆任务下发（写全 `context`、`required_capabilities`、`depends_on`、`acceptance`），各 Muse 按能力领取、心跳、回传，主 Muse 看 `/api/workers`、`/api/state`、`/api/summary` 汇总验收。验收指定协作者（或任务必须落到指定的人）时不要用共享能力——谁具备谁能领走；只在该人能力上限里临时加独占能力（如 `verify-<名字>`）、其注册/领取声明临时带上它，任务 `required_capabilities` 只写该独占能力，汇总时核对实际领取者 `claimed_by` 正是指定的人（不只看结果自报名字），验完移除临时独占能力。只能发消息、不能常驻进程的 Muse 用 API 加入的提示词、聚合验证清单与排障见 [MULTI-MUSE.md](MULTI-MUSE.md)。

编排演示：

```bash
MUSE_HUB_URL="$HUB" COORDINATOR_TOKEN="$TOKEN" python3 orchestrator_demo.py --wait
```

## 8. 更新、回滚与轮换令牌

更新前先看变更日志，再部署并验证：

```bash
cd cloudflare-worker
npm test
npx wrangler deploy
curl "$HUB/health"
```

- 本地测试：`npm test` 使用 Node 内置测试运行器，不需要先部署。
- 需要回滚时先确认目标版本与数据兼容性：回滚代码不会自动回滚 Durable Object 数据，涉及数据结构变更时先确认兼容性。
- **升级切换前先核对未获响应的结果提交**：切换代码（部署新版、改令牌形态或回滚）前暂停新的结果提交并等已发出的请求全部结束，把每个客户端未收到响应的提交（任务 ID、执行者、幂等键）与中枢的任务状态/事件逐项对照，确认它到底已接受还是未接受；未确认的不要在切换后盲目重执行或换新键重交。升级后用旧键重放得到 `409` **不等于工作未执行**——结果可能已被旧版接受，只是旧裸键归属无法验证、新版作用域记录不认这次重放；先查任务状态与事件，终态已记录就按已执行处理，确未终态再按当前租约决定是否重交。主人用 `retry-notifications` 补发只恢复终态 webhook 通知（无渠道时结清标记），不改变任务状态/结果、不使旧键变得可去重，也**不替客户端确认**提交成功——客户端的确认仍靠上面的状态/事件核对。
- **回滚到独立身份（v0.7）之前的代码：不要在 Cloudflare 控制台的 Worker 版本记录中选择历史版本**。Secret 绑定随版本一同恢复，选历史版本会把已删除/已轮换的旧共享 `COORDINATOR_TOKEN` 一并复活；旧代码又不认识 `COORDINATOR_WORKER_TOKENS`，复活的共享令牌会绕过独立身份。正确顺序：①**先确保主人令牌可用**——已配置独立身份但未设 `COORDINATOR_OWNER_TOKEN` 时，先设置它（`npx wrangler secret put COORDINATOR_OWNER_TOKEN`，>=32 字符随机、与所有协作者令牌不同）并用它验证维护接口可调用：独立身份下共享令牌已返回 `401`、协作者令牌无权调用维护接口（`403`），没有主人令牌就无法做下面的拆分记录检查/转换；未配置独立身份且未设主人令牌时，也先设主人令牌（或至少在检查/转换完成前保留共享令牌有效），绝不要先删掉唯一的共享令牌再检查；②暂停协作者、一切写入，以及看板/监控轮询等会回收过期租约的读取（已授权的 `GET /api/tasks`/看板读取会在返回前回收租约并保存，可能清除缺失拆分记录的标记、让随后的检查漏报），并等待已发出的请求全部结束，然后先用主人令牌做只读拆分载荷检查（`POST /api/maintenance/rollback-payloads`，`{}`，见下面拆分载荷条目）：`missing_payload_ids`/`corrupt_payload_ids` 非空立即停止，先排查并保留原记录，不要先补发通知、转换或部署旧版；无缺失/损坏后再处理通知——重试前先确认 `NOTIFY_WEBHOOK_URL` 已配置且指向直接接受 POST 并返回 2xx 的最终地址（webhook 不跟随重定向，3xx 不算送达、通知体不转发重定向目标；地址切换须在补发前完成，不要靠重定向）（曾发送失败后若该配置被移除，重试会把任务列入 `settled`、清除恢复记录却不发送通知）；重试后还要检查返回的 `settled` 列表中是否有需人工补发的任务并记录，不能只看 `pending_count=0`。用主人令牌调用通知补发维护接口（`POST /api/maintenance/retry-notifications`；补发一律先用主人令牌只读检查（`POST /api/maintenance/rollback-payloads`，`{}`）枚举 `pending_notification_task_ids` 全部待补发任务 ID（该检查不回收租约、不发送，不要用会回收租约的 `GET /api/tasks` 枚举），再按套餐的单次调用外部子请求限额分批提交互不重叠的 `task_ids`：每个待补发任务单独调用一次 Webhook、计一次子请求，Durable Object 内的调用同样计入限额，Workers Free 为每次调用 50 次、故 Free 每批至多 50 个 ID（留余量可更小），付费套餐按其限额定批大小；不要用单次 `{"limit":10000}` 或超过限额的默认批次（`{}` 默认上限 1000）试图一次完整尝试——触及子请求限额后，返回的 `failed` 之后的任务不一定真联系过 Webhook；默认批次不再推进时（最早一批持续失败、每轮仍从同一批开始）更不得只按 `failed` 列表安排人工补发，未被尝试的任务只计入 `pending_count`、不出现在 `failed` 中；逐批核对 `delivered`/`settled`/`failed`/`skipped`，确认各批清单并集覆盖全部待补发任务且互不重叠后再继续），确认返回 `pending_count=0` 后再按下面拆分载荷条目转换（如需），并在部署旧版前复检确认满足下文「回滚部署门槛」——旧版不会重试 webhook，新版已记录但未送达的通知回滚后无人补发；若 `pending_count` 无法清零，记录仍待补发的任务 ID 与人工补发方案再继续；③再让旧共享凭据失效——删除该 Worker Secret（`npx wrangler secret delete COORDINATOR_TOKEN`）或轮换成一个未分发的新随机值，**同时在推送回滚代码或手动触发部署工作流之前，删除 GitHub Actions 仓库 Secret `COORDINATOR_TOKEN`（Settings → Secrets and variables → Actions），或将其替换为另一个未分发的新随机值**：工作流每次部署都会把 Actions Secret 同步为 Worker Secret，不删/不换，后续部署会把已撤销的旧共享令牌重新写回；④确认 Actions Secret 已删除/替换，且旧共享令牌请求返回 `401`；⑤检出旧提交后，先恢复当前部署配置再部署：检出会把 `wrangler.toml` 一并恢复成旧提交的样子，若当前 Worker 名称（或路由/自定义域名、Durable Object 绑定与 migrations、`[vars]` 等）是在该旧提交之后定制的，必须先改回当前值；部署前逐项确认 Worker 名称与绑定指向原 Hub（名称不同就是另一个 Worker/Durable Object 命名空间，后续 `wrangler secret put` 也会写到错误的对象上、新令牌在原 Hub 上验证失败，写入须继续保持暂停），确认无误后重新 `npx wrangler deploy` 部署（不要用控制台版本回滚）；⑥**部署完成不等于可以恢复写入**——活跃的 Durable Object 默认仍可能运行新版代码，最长延迟 300 秒才切换，此时恢复结果提交，新版仍可能生成 `task-payload:` 拆分记录，旧代码接管后上游结果为空：使用立即切换策略，或保持协作者、一切写入与看板/监控轮询等回收租约的读取全部暂停，直到确认 Durable Object 已切换到旧版代码（无法确认时等满 300 秒）；确认切换后再验证一次旧共享令牌仍返回 `401`；⑦旧代码不认识独立身份令牌，协作者的注册/领取/结果提交只认共享令牌：切换确认后，先再次确认当前 `wrangler.toml` 的 Worker 名称与绑定仍指向原 Hub，再设置一把**新的**共享令牌（`npx wrangler secret put COORDINATOR_TOKEN`，新随机值、与旧共享令牌及主人令牌都不同）并只分发给仍获授权的协作者（已撤销/离队协作者不发；无人仍授权时不分发给任何人），验证新令牌可注册/领取/提交、旧共享令牌仍返回 `401` 后再恢复写入；旧共享令牌保持失效，绝不重新分发。若之后恢复用 GitHub Actions 部署，先把 Actions Secret 更新为这把新令牌再触发工作流，否则工作流会用旧值/占位值覆盖。
- **新版作用域幂等键在旧代码下的终态重放限制**：新版结果键按（任务、执行者、原始键）作用域存储，旧代码只认未作用域的裸键，无法识别新版记录；回滚后重放新版已提交的终态结果可能返回 `409`、不去重，不要依赖重放来恢复状态，先查任务当前状态与事件记录再决定是否人工处理。
- **回滚部署门槛与暂停重放例外（统一口径）**：部署旧版、恢复写入前最后复检（`POST /api/maintenance/rollback-payloads`，`{}`）须满足其一：①`safe_to_rollback=true` 且 `archived_create_key_count=0` 且 `create_key_conflict_count=0`；或②暂停重放例外——复检唯一剩余问题是创建键冲突和/或无承载归档键（`blockers` 至多 `["create_key_conflicts_present"]`、警告至多含 `archived_create_keys_present`/`create_key_conflicts_present` 与已按盘点处理/确认的 `archived_dependency_parents_present`/`unconfirmed_notifications_present`），且已确认所有创建方暂停一切创建键重放（清单键已退役或保证不重放）并保持暂停直至重新升级/恢复/解除冲突，此时冲突存在 `safe_to_rollback` 仍为 `false` 亦可部署。缺失/损坏/孤儿/仍未转换的拆分载荷及其他任何 blocker 不得用暂停例外。下文各步所说「满足回滚部署门槛」均指此条，不再单独要求 `safe_to_rollback=true`。**恢复后复检**：所有 `unarchive` 完成后须重新枚举 `pending_notification_task_ids`（带旧格式通知标记的归档任务恢复后会重新进入待通知清单），按通知步骤补发或记录人工补发清单，然后再复检回滚部署门槛；恢复前的枚举/补发结果不得代替。
- **归档创建键是回滚前置条件（恢复或暂停重放，二选一）**：不支持归档/创建墓碑的旧代码做创建去重时只查活跃集，完全看不到归档任务及其创建幂等键；回滚后只要有人重放某个仍归档任务的创建键，旧代码就会再建一个重复任务。只读检查与转换的报告（`POST /api/maintenance/rollback-payloads`，`{}` 或 `{"convert":true}`）会列出这类仍可能被重放的归档创建键：`archived_create_key_count` 为数量、`archived_create_key_task_ids` 为对应归档任务 ID 清单（不回显原始键）、`rollback_warnings` 含 `archived_create_keys_present`；`safe_to_rollback=true` 只说明拆分载荷已清理且无同键冲突（见下），**不**覆盖无承载归档键这一项，转换内联载荷也不会清掉该警告。上列归档清单只含无活跃承载且无冲突的归档键（missing）；报告另列**同键异任务冲突**：同一裸创建键被不同任务承载（归档-活跃、归档-归档、活跃-活跃均算，如归档任务 A 与另一作用域的活跃任务 B 同键）时，冲突载体只列冲突、绝不双列进归档清单，`create_key_conflict_count`/`create_key_conflict_task_ids`/`create_key_conflicts`（归档与活跃承载任务 ID 分列，不回显原始键）列出冲突，`rollback_warnings` 与 `blockers` 含 `create_key_conflicts_present`，且 `safe_to_rollback=false`——旧代码裸键索引分不清承载者，A 的重放会返回 B，B 不是等价记录；转换也不会清掉冲突。部署旧版、恢复写入之前必须满足上文「回滚部署门槛」：或用 `POST /api/maintenance/unarchive` 把无承载清单中的任务全部恢复回活跃集（受任务配额、字节预算与依赖约束，装不下就先归档活跃终态任务腾位、分批恢复）并解除/退役冲突，复检确认 `archived_create_key_count=0` 且 `create_key_conflict_count=0`；或走暂停重放例外——唯一剩余问题是创建键冲突和/或无承载归档键，且所有创建方在回滚期间及回滚后都不会重放清单中的键（或这些键已明确退役、永不再用），保持暂停直至重新升级到能读归档墓碑的版本、把清单任务恢复或解除冲突为止。两者都做不到就不要回滚、不要恢复创建重放。冲突键仅用 `unarchive` 恢复归档载体不能解除（双活跃时报告仍列冲突、旧裸键索引仍分不清，活跃-活跃冲突同理须暂停该键一切作用域重放或先解除/退役冲突）；冲突仍在且无法保证暂停重放的，不要回滚、不要恢复该键重放。检查须在写入暂停期间做，部署旧版前最后复检一次仍满足门槛（数量仍为 0，或暂停确认仍有效且无其他 blocker）；恢复写入后若再归档带创建键的任务，旧代码下同键重放仍会重复。
- **通知补发/重复风险**：回滚前先暂停协作者、一切写入，以及看板/监控轮询等会回收过期租约的读取（已授权的 `GET /api/tasks`/看板读取会在返回前回收租约并保存，可能清除缺失拆分记录的标记、让随后的检查漏报），并等待已发出的请求全部结束，然后做只读拆分载荷检查（`POST /api/maintenance/rollback-payloads`，`{}`）：`missing_payload_ids`/`corrupt_payload_ids` 非空立即停止排查并保留原记录，不要先补发；无缺失/损坏后再处理通知——重试前先确认 `NOTIFY_WEBHOOK_URL` 已配置且指向直接接受 POST 并返回 2xx 的最终地址（webhook 不跟随重定向，3xx 不算送达、通知体不转发重定向目标；地址切换须在补发前完成，不要靠重定向）（曾发送失败后若该配置被移除，重试会把任务列入 `settled`、清除恢复记录却不发送通知）；重试后还要检查返回的 `settled` 列表中是否有需人工补发的任务并记录，不能只看 `pending_count=0`。用主人令牌调用 `POST /api/maintenance/retry-notifications` 并确认 `pending_count=0`（补发一律先用主人令牌只读检查（`POST /api/maintenance/rollback-payloads`，`{}`）枚举 `pending_notification_task_ids` 全部待补发任务 ID（该检查不回收租约、不发送，不要用会回收租约的 `GET /api/tasks` 枚举），再按套餐的单次调用外部子请求限额分批提交互不重叠的 `task_ids`：每个待补发任务单独调用一次 Webhook、计一次子请求，Durable Object 内的调用同样计入限额，Workers Free 为每次调用 50 次、故 Free 每批至多 50 个 ID（留余量可更小），付费套餐按其限额定批大小；不要用单次 `{"limit":10000}` 或超过限额的默认批次（`{}` 默认上限 1000）试图一次完整尝试——触及子请求限额后，返回的 `failed` 之后的任务不一定真联系过 Webhook；默认批次不再推进时（最早一批持续失败、每轮仍从同一批开始）更不得只按 `failed` 列表安排人工补发，未被尝试的任务只计入 `pending_count`、不出现在 `failed` 中；逐批核对 `delivered`/`settled`/`failed`/`skipped`，确认各批清单并集覆盖全部待补发任务且互不重叠后再继续；无法清零则记录覆盖全部待补发任务的清单与人工补发方案）；补发后、部署旧版前再做一次只读拆分载荷检查（需转换的先转换），确认满足上文「回滚部署门槛」。旧版不会重试 webhook，未清零的待通知回滚后无人自动补发。回滚不回滚数据，新旧版本的已通知标记可能互不识别；终态任务在回滚后重放或恢复时可能补发通知，也可能重复发送（至少一次语义）。回滚窗口内先暂停或让下游按任务 ID 去重，并预期可能收到重复通知，不要把重复通知当作新任务执行。**未持久化通知补存**：报告另列 `unpersisted_notification_task_ids`——已在内存中送达/结算、但保存尚未确认的任务（此时 `pending_notification_task_ids` 可为 `[]`，只读盘点不会自动保存；Worker 中枢无此内存状态、恒为 `[]`，Python 中枢可非空）。非空时同样分批提交互不重叠的 `task_ids` 给 `retry-notifications`，该路径只补存、不重发；逐批确认保存成功且返回 `persistence_pending=[]`（Python 中枢），停进程/部署旧版前再只读复检确认该清单已清空。
- **未确认通知必须单独对账（不能只看 pending 清单）**：旧版 `notified:` 记录可能只是发送尝试、无送达证明（新版送达记录带 `confirmed:true`）。回滚检查报告的 `unconfirmed_notification_task_ids` 单列这类任务（活跃与已归档的都列）：它们不在 `pending_notification_task_ids` 中、也不计入 `pending_count`，所以待补发清单清空/`pending_count=0` 不等于通知都已送达。回滚前必须读取该清单、逐项与接收方对账，确认未送达的用显式 `task_ids` 调用 `retry-notifications` 补发（批量补发绝不重发未确认记录；已归档的未确认任务同样可按 ID 显式补发，无需先恢复）；显式补发失败后任务转入待补发清单（`pending_notification_task_ids`/`pending_count`），按待补发流程继续。未确认/待恢复任务今后也不能被归档（归档返回 `notification_pending`），先对账补发结清再归档。接收方证实已送达的，用主人接口 `POST /api/maintenance/confirm-notifications`（`{"task_ids":[...]}`）登记确认送达而不重发，登记后即可归档、释放活跃容量；确认未送达的才显式补发。**归档通知计数口径**：已归档任务显式补发失败后进入 `pending_notification_task_ids` 清单，但不计入只扫活跃任务的 `pending_count`，批量补发也不处理归档任务——归档任务仍须按 `task_ids` 显式补发，不能用 `pending_count=0` 确认其已处理。无 webhook 时结清的任务记录为 `settled_no_channel:true`（不是 `confirmed:true` 送达证明），仍进待通知清单与 `settled_no_channel_notification_task_ids`；之后配置 webhook，活跃者计入 `pending_count`、归档者按 ID 补发。
- **能力要求上限升级迁移（Worker）**：新版新建任务的 `required_capabilities` 上限为 64 个不同标签、每标签 ≤128 码点（与 Python 既有上限一致）；旧版曾接受超限要求。可信执行者身份配置（`COORDINATOR_WORKER_TOKENS` 的能力上限）仍接受更宽的既有标签、受其约束的执行者也可声明，但这不保住用同一组超限要求新建任务的流程——升级前创建方须把任务要求与相应执行者能力一并调整到上限内（合并/改名标签并同步执行者声明），不能简单截短要求假定调度范围不变（截短会放宽可领取者）。已存任务的要求不被改写。
- **回滚到不支持拆分载荷的旧版前，必须先做拆分记录检查/转换**：新版在活跃集接近单值上限时把结果/产物拆到 `task-payload:<id>` 记录；旧版只读 `tasks`，拆分过的父任务仍显示 `done`，但子任务领取时上游 `result`/`artifacts` 会是空的——上面的令牌作废与 `401` 检查发现不了这个问题。顺序：①**先确保主人令牌可用，再使旧共享令牌失效**——已配置独立身份但未设 `COORDINATOR_OWNER_TOKEN` 时先设置并验证它（>=32 字符随机、与所有协作者令牌不同）：此时共享令牌返回 `401`、协作者令牌调用维护接口返回 `403`，没有主人令牌检查/转换都无法执行；未配置独立身份且未设主人令牌时也先设主人令牌（或保留共享令牌有效直到检查/转换完成），不要先删除唯一的共享令牌；②暂停协作者、一切写入，以及看板/监控轮询等会回收过期租约的读取（已授权的 `GET /api/tasks`/看板读取会在返回前回收租约并保存，可能清除缺失拆分记录的标记、让随后的检查漏报），并等待已发出的请求全部结束，然后（转换后新提交的结果可能再次拆分；上述暂停——含看板/监控轮询等回收租约的读取——须保持到旧版部署完成并确认 Durable Object 已切换代码，见⑤）；先用主人令牌（从密码管理器读入 `OWNER_TOKEN`；仅当未设主人令牌且未配置独立身份时才可用仍有效的共享令牌）做只读检查（下面 curl，`{}`）：`missing_payload_ids`/`corrupt_payload_ids` 非空立即停止，先排查并保留原记录，不要补发通知、转换或部署旧版；③无缺失/损坏后再处理通知：重试前先确认 `NOTIFY_WEBHOOK_URL` 已配置且指向直接接受 POST 并返回 2xx 的最终地址（webhook 不跟随重定向，3xx 不算送达、通知体不转发重定向目标；地址切换须在补发前完成，不要靠重定向）（曾发送失败后若该配置被移除，重试会把任务列入 `settled`、清除恢复记录却不发送通知）；重试后还要检查返回的 `settled` 列表中是否有需人工补发的任务并记录，不能只看 `pending_count=0`。用主人令牌调用 `POST /api/maintenance/retry-notifications`（补发一律先用主人令牌只读检查（`POST /api/maintenance/rollback-payloads`，`{}`）枚举 `pending_notification_task_ids` 全部待补发任务 ID（该检查不回收租约、不发送，不要用会回收租约的 `GET /api/tasks` 枚举），再按套餐的单次调用外部子请求限额分批提交互不重叠的 `task_ids`：每个待补发任务单独调用一次 Webhook、计一次子请求，Durable Object 内的调用同样计入限额，Workers Free 为每次调用 50 次、故 Free 每批至多 50 个 ID（留余量可更小），付费套餐按其限额定批大小；不要用单次 `{"limit":10000}` 或超过限额的默认批次（`{}` 默认上限 1000）试图一次完整尝试——触及子请求限额后，返回的 `failed` 之后的任务不一定真联系过 Webhook；默认批次不再推进时（最早一批持续失败、每轮仍从同一批开始）更不得只按 `failed` 列表安排人工补发，未被尝试的任务只计入 `pending_count`、不出现在 `failed` 中；逐批核对 `delivered`/`settled`/`failed`/`skipped`，确认各批清单并集覆盖全部待补发任务且互不重叠后再继续）补发未送达的终态通知，确认 `pending_count=0`——旧版不会重试 webhook，影响仅限新版已记录但尚未送达的通知；无法清零时记录待补发任务 ID 并交由人工补发，不要带着未记录的待通知回滚；④补发后复检：满足上文「回滚部署门槛」才可部署旧版（转换前 `safe_to_rollback=false` 只因未转换拆分载荷时先按本步转换；暂停重放例外不得用于未转换/缺失/损坏/孤儿载荷）；转换前先单独检查 `orphan_payload_ids`：非空时即使 `convertible=true`（只有孤立记录时正是 `safe_to_rollback=false`、`convertible=true`）也不得直接转换前进——转换只会保留孤立记录，之后复查、重试转换也清不掉它，流程会卡在原地；先调查孤立记录（为何无任务引用、是否仍需保留，原记录保留不动、不要静默删除），处理并复检确认 `orphan_payload_ids` 为空后，才可在 `safe_to_rollback=false` 且 `convertible=true` 时执行转换（活跃与归档的拆分载荷内联回旧格式、删除 `task-payload:` 记录、转换后自动复检），再检查一次确认满足上文「回滚部署门槛」；部署旧版前最后复检一次仍满足该门槛；⑤若本次回滚还需失效旧共享令牌（如回滚到独立身份之前的代码），此时再删除/轮换 Worker Secret `COORDINATOR_TOKEN`，并在推送回滚代码或手动触发部署工作流之前删除 GitHub Actions 仓库同名 Secret（或替换为未分发的新随机值），确认 Actions Secret 已删除/替换、旧共享令牌返回 `401`，并恢复、确认当前 Worker 名称与部署配置（检出旧提交会恢复旧 `wrangler.toml`，见上条⑤；名称与绑定须指向原 Hub）后再部署旧版——工作流会把 Actions Secret 同步回 Worker Secret，漏删会在下一次部署复活已撤销令牌；部署后不要仅凭部署完成就恢复写入：活跃的 Durable Object 默认仍可能运行新版代码、最长 300 秒才切换，期间恢复提交会再次生成旧版读不了的 `task-payload:` 记录，须使用立即切换策略，或保持写入与看板/监控轮询等回收租约的读取暂停直到确认对象已切换到旧版代码（无法确认时等满 300 秒）；切换确认后若回滚到独立身份之前的代码，再设置一把新的共享 `COORDINATOR_TOKEN`、只分发给仍获授权的协作者（已撤销/离队协作者不发；旧代码只认共享令牌做注册/领取/提交），旧共享令牌保持失效、确认仍返回 `401` 后才恢复写入；⑥若 `convertible=true` 但 `orphan_payload_ids` 非空，先按④调查孤立记录、不要直接转换前进；若 `convertible=false` 或转换返回 `409`（看 `blockers`：`inlined_active_exceeds_budget` 内联后活跃集超旧格式预算、`archived_body_exceeds_limit` 归档正文内联超 8 MiB 单值上限、`missing_payload_record`/`corrupt_payload_record`/`orphan_payload_record` 载荷记录缺失/损坏/孤儿），**禁止直接回滚**，留在能读两种格式的当前版本；先按依赖顺序（被依赖者后归档）归档终态任务缩小活跃集，或排查缺失/损坏/孤儿记录，再重新检查。孤儿与损坏记录都不会被转换静默删除或补空，保留原样待调查。

  ```bash
  # 检查（只读）
  curl -H "Authorization: Bearer $OWNER_TOKEN" -H 'Content-Type: application/json' \
    -X POST "$HUB/api/maintenance/rollback-payloads" -d '{}'
  # 转换（仅当检查 convertible=true 且 orphan_payload_ids 为空；有孤立记录先调查，不要直接转换。转换后复检满足「回滚部署门槛」才部署旧版）
  curl -H "Authorization: Bearer $OWNER_TOKEN" -H 'Content-Type: application/json' \
    -X POST "$HUB/api/maintenance/rollback-payloads" -d '{"convert":true}'
  ```

  另注意：不支持归档的更旧版本会完全忽略 `archived:` 记录。若回滚后仍需访问归档历史、或创建方仍可能以归档 `done` 任务为 `depends_on` 父任务创建子任务（报告 `archived_dependency_parent_task_ids` 列出无活跃副本者；旧代码只校验依赖 ID 格式、接受创建却永远领不到），先用 `POST /api/maintenance/unarchive` 恢复需要的任务（受任务配额与字节预算限制），或确认这些父任务 ID 已退役，再做上面的检查/转换；转换把归档正文内联只是保住数据供日后重新升级，旧版不会展示归档任务。即使不需要访问归档历史，仍归档任务的创建键也必须按上文「归档创建键是回滚前置条件」与「回滚部署门槛」处理（恢复清单任务并解除冲突复检至 `archived_create_key_count=0` 且 `create_key_conflict_count=0`，或唯一剩余问题为创建键时确认所有创建方暂停重放——冲突键仅恢复归档任务不算解除），否则回滚后重放会重复建任务或返回同键的另一项任务。
- 轮换令牌：再次运行 `npx wrangler secret put COORDINATOR_TOKEN` 写入新令牌，然后逐个更新协作者；旧令牌在新 Secret 生效后失效，切换时预留短暂停机窗口。轮换后用旧令牌请求 `/api/tasks` 验证返回 `401`。强烈建议再设主人令牌 `npx wrangler secret put COORDINATOR_OWNER_TOKEN`（与协作者令牌不同、>=32 字符随机）：设置后建任务、看板/汇总读取、approve/cancel/ledger 必须用主人令牌，协作者令牌只能注册/领取/回传，不能注入任务或读他人上下文。**独立身份（v0.7，推荐）**：`npx wrangler secret put COORDINATOR_WORKER_TOKENS` 写入 JSON `{"muse-2":{"token":"<>=32随机>","capabilities":["research"]}}`，每把令牌绑定 worker 名与能力上限，冒名 403；配置后共享 `COORDINATOR_TOKEN` 立即失效，每个 Muse 改用自己的令牌（`COORDINATOR_TOKEN=<自己的令牌> worker_client.py --worker muse-2 ...`），撤销只删一条。
- 查看日志可用 `npx wrangler tail`；日志中不要打印令牌、任务中的凭据或完整敏感结果。

## 9. 常见问题

| 现象 | 检查 |
|---|---|
| `wrangler login` 后账号不对 | 运行 `npx wrangler whoami`，退出后用目标账号重新登录 |
| 部署后 API 返回未授权 | 确认已设置 `COORDINATOR_TOKEN` Secret，请求头为 `Authorization: Bearer <token>` |
| 领取返回 `204` | 没有满足依赖与能力的待领取任务，或该协作者并发已满 |
| 任务反复重派 | 协作者未发心跳、执行超时，或结果被护栏拒绝；查看 `/api/events` 与任务状态 |
| 改了 Worker 名称后任务不见了 | 新名称是新 Worker/Durable Object 命名空间；切回原名称或做数据迁移 |
| 自定义域名打不开 | 确认域名已接入同一 Cloudflare 账号、路由已绑定且 DNS/证书生效 |

## 10. 安全清单

- 令牌至少 32 字节随机值，只放 Secret 与密码管理器。
- 不把真实域名、账号信息、令牌或 Webhook 密钥提交进仓库。
- 任务 `context`、结果与产物中不放密码、私钥或长期凭据；大结果只传产物引用。
- 定期检查 Cloudflare 账号成员、API Token 与 Worker 版本记录。
- 需要自托管数据或内网部署时，改用 [VPS 教程](VPS.md)。
