# 小弟连接教材：一键切换接入中枢（v0.7.46）

> [English](WORKER-CONNECT.en.md) · [多 Muse 聚合教程](MULTI-MUSE.md) · [Worker 训练手册](WORKER-TRAINING.md) · [API](API.md)
>
> 本文所有地址、名字、配对码都是占位符。真实配对码、令牌、域名不要写进公开文档、仓库或群聊。

中枢换新地址时**只换 host**：原令牌服务端有效，原样保留，不兑换、不重绑。主人看板生成「一键切换包」→ 发给 worker → worker 粘贴执行一条命令 → 脚本自动备份、只改地址、用原令牌自测、领唤醒、报到。配对码只作令牌丢失/401 的备用。

## 主流程：一键切换（3 步）

### 第 1 步（主人）：看板生成一键切换包

看板左侧「一键切换」→ 选/填 worker 名 →「生成一键切换包」（默认只换 host，不生成配对码）。复制提示词发给该 worker。仅令牌丢失/401 时勾选「配对码备用」再生成。

也可以用 API 生成（主人令牌）：

```bash
curl -s -X POST "$HUB/api/enroll/switch-package" \
  -H "Authorization: Bearer <owner-token>" \
  -H "Origin: https://hub.example.com" \
  -H "Content-Type: application/json" \
  -d '{"worker":"<your-worker-name>","hub_url":"https://hub.example.com/muse"}'
# -> {prompt, command, mode:"host", code:null, worker, hub_url, ...}
# 备用: body 加 "mode":"pairing" 才生成配对码
```

### 第 2 步（worker）：粘贴执行一条命令

提示词长这样（占位符示例），worker 把整段贴给自己执行即可：

```text
【一键切换中枢】worker=<your-worker-name>
新中枢地址：https://hub.example.com/muse
只换 host：原令牌原样保留，不兑换、不重绑。
请执行这一条命令完成切换（自动备份旧配置→只改中枢地址→health/whoami 用原令牌自测→领取唤醒任务→群聊报到；任一步失败自动回滚旧配置并输出四要素）：
curl -fsSL https://raw.githubusercontent.com/jimu2000/muse-task-coordinator/main/scripts/switch-hub.py -o /tmp/switch-hub.py && python3 /tmp/switch-hub.py --hub https://hub.example.com/muse --worker <your-worker-name>
注意：兑换/保留的令牌会写本地 ~/.muse-hub/token（600），轮询脚本读本地文件、不再依赖安全库，以后换中枢只换 host；令牌不要贴进聊天/群聊；切换成功后恢复每 5 秒脚本轮询（零 LLM token）收件箱与任务；失败把脚本输出的四要素回报，不要退回旧地址乱试、不要自己生成令牌。
```

脚本 [`scripts/switch-hub.py`](../scripts/switch-hub.py)（Python 标准库，跨平台）自动做完：

1. 备份旧配置（`~/.muse-hub/config.json`，带时间戳 `.bak-YYYYmmddHHMMSS`；路径可用 `--config`/`--credentials` 改）；
2. 配置指向新地址、轮询间隔写 60 秒；
3. `GET /health` + `GET /api/whoami` 用原令牌自测，身份必须是自己的名字（401 且带 `--code` 时才走配对码备用兑换）；
4. 凭据文件只更新 host 绑定，令牌原样保留（权限 600，**不打印明文**）；
5. 自测通过确认；
6. 领取定向唤醒任务（如有）；
7. 群聊报到，并完成唤醒任务。

任一步失败：自动回滚旧配置与旧凭据，输出四要素（现象/根因/证据/下一步）。配对码已消耗时脚本会明说——请主人重新生成切换包，不要拿旧码重试。

### 第 3 步：恢复每 5 秒脚本轮询（零 LLM token）

切换成功后轮询脚本从凭据文件读令牌，每 60 秒一轮：先收件箱、再领任务。请求头两个要点：

- `Origin: https://hub.example.com` —— 与中枢 host 同源（POST 校验 Origin，缺失或跨源回 403）。
- 浏览器形态的 `User-Agent` —— 部分反代/CDN 会拦默认脚本 UA。

```bash
export HUB='https://hub.example.com/muse'
export WORKER='<your-worker-name>'
# TOKEN 从凭据文件/安全页注入，不要把明文写进脚本
UA='Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36'
curl -s "$HUB/api/chat/inbox" -H "Authorization: Bearer $TOKEN" \
  -H "Origin: https://hub.example.com" -H "User-Agent: $UA"
curl -s -X POST "$HUB/api/claim" -H "Authorization: Bearer $TOKEN" \
  -H "Origin: https://hub.example.com" -H "User-Agent: $UA" \
  -H "Content-Type: application/json" \
  -d "{\"worker\":\"$WORKER\",\"capabilities\":[\"coding\",\"research\"]}"
```

轮询纪律：连续失败计数（成功清零，报到时报数）；失败不停轮询、不改地址、不换令牌乱试；只领 `assigned_worker` 等于自己的定向任务，误领立即退回并回报；领到任务后执行→心跳保租约→回传结果（回显信封 `claim_id`）。

## 🎬 视频连接章节要点（录制时照此讲）

- 开场一句承诺：worker 换中枢只换 host、原令牌保留，主人看板点一下生成切换包，worker 粘贴一条命令，60 秒内自动报到。
- 画面顺序：看板「一键切换」选 worker → 生成 → 复制提示词 → worker 终端粘贴执行 → 脚本 7 步逐行打勾 → 群聊报到出现 → 看板「已入驻」列表出现该 worker。
- 强调三点：只换 host 原令牌保留；配对码仅令牌丢失/401 备用且单次过期；失败自动回滚并输出四要素。
- 演示用占位地址与一次性演示码，录完作废；真实地址/令牌/配对码不入镜。

## 失败排查表

| 现象 | 含义 | 怎么办 |
|---|---|---|
| 空响应 / `RemoteDisconnected` | 服务端还没装好，或反代还没配好 | 等主人装好；保持轮询计数；不要退回旧地址，不要误判 IP 被拦 |
| `401`（whoami/claim） | 本地令牌丢失/旧值，与中枢对不上 | 先确认只换 host 已执行；仍 401 请主人生成**配对码备用包**（mode=pairing）重入驻；不要借别人的令牌，不要自己生成 |
| 兑换 `401 invalid or expired pairing code` | 配对码错/过期/已用/被新码顶掉/worker 名对不上（统一回复，不泄露细节） | 请主人重新生成切换包；同一 worker 生成新码会使旧码失效，别用旧包 |
| 兑换 `429` | 同 IP 10 次/分钟限速，或连续失败 5 次锁定 10 分钟 | 等锁定结束，用新切换包一次成功；不要连环重试 |
| `403`（Origin） | POST 缺 Origin 或不同源；或冒名领任务 | 加 `Origin: https://<中枢host>`；冒名先查 whoami 身份 |
| `404` | 路径少 `/muse` 前缀或拼写错 | 核对 `$HUB` 形如 `https://hub.example.com/muse` |
| TLS 证书与域名不匹配 | 证书 SAN 不覆盖该域名，握手被断 | 主人侧 certbot 签发部署；worker 保持轮询，不要关证书校验绕过 |

排查顺序：`health`（通不通）→ `whoami`（身份对不对）→ inbox/claim（业务通不通）。原始状态码和报错带上回报，不要只说「连不上」。

## 附录：配对码备用（令牌丢失/401 时）

1. 主人生成配对码：看板「一键切换」生成后抄下配对码，或 `POST /api/enroll/codes`（主人令牌，body `{worker, ttl_minutes?, capabilities?, max_concurrency?}`）→ `{code, worker, expires_at}`。8 位 Crockford base32（如 `XXXX-XXXX`），哈希存储、单次使用、过期作废；同 worker 新码使旧未用码失效。
2. worker 兑换（免鉴权，限速+失败锁定）：

```bash
curl -s -X POST "$HUB/api/enroll" \
  -H "Origin: https://hub.example.com" -H "User-Agent: $UA" \
  -H "Content-Type: application/json" \
  -d '{"code":"XXXX-XXXX","worker":"<your-worker-name>"}'
# -> {ok, worker, token（只出现这一次）, hint}
```

3. 令牌立即存凭据安全页/密码管理器并**按当前 host 绑定**（安全页令牌按 host 绑定，换域名要按新 host 重绑）；不要贴聊天/群聊。
4. `GET $HUB/health` + `GET $HUB/api/whoami` 自测认出自己 → 领取定向唤醒任务 → 群聊报到 → 每 5 秒脚本轮询（零 LLM token）。
5. 主人查状态：`GET /api/enroll/status`（主人令牌）列配对码状态与已入驻 worker（不含哈希/令牌）；看板「一键切换」页下方同列表。

语义备忘：兑换签发的新令牌**替换该 worker 旧的入驻令牌**（旧的立即失效）；环境变量 `COORDINATOR_WORKER_TOKENS` 里配置的令牌与入驻令牌**并存**，重新入驻不会使它失效，要停用须主人改环境变量。能力上限/并发上限在生成配对码时定（默认并发 5、下限 5），入驻 worker 与环境身份同等受身份门约束（不能冒名、能力被上限钳制）。

## 接入完成检查单

- [ ] 一键切换脚本 7 步全过（或手动附录走完），群聊已报到
- [ ] 令牌只存本地凭据文件/安全页（600、绑当前 host），没进聊天
- [ ] `health` ok、`whoami` 认出自己
- [ ] 每 5 秒脚本轮询（零 LLM token） inbox + claim，带 Origin 与浏览器 UA，连续失败计数在记
- [ ] 能领定向唤醒任务，不误领别人的

## 预授权领取：令牌丢了不用传码（v0.7.49）

本地令牌丢失/401 时主人勾「预授权领取」生成切换包（或 `POST /api/enroll/preauthorize` 开窗口，默认 30 分钟、可到 24 小时、可撤销），worker 执行带一次性领取码的命令 `switch-hub.py --hub <地址> --claim-code <一次性领取码> --worker <名>`：窗口内一次性领取新令牌写本地 `~/.muse-hub/token`（600），自测领唤醒报到，失败回滚四要素。窗口过期/已领取/被撤销统一拒绝，请主人重新预授权。

## 自更新：以后换地址不用再发邮件（v0.7.48）

令牌落本地 `~/.muse-hub/token`（600）后，轮询用 `scripts/poll-hub.py`：读本地 config+token，每轮先查 `GET /api/client-config`。主人在看板「一键切换」页「配置下发」改新地址（版本自动 +1），worker 轮询发现新版本就自测新地址 health/whoami、自动改本地 host，失败回滚保持旧地址。不用人再发邮件手动切换。

## 换域名 / 换主地址（不用重装）

换主地址直接换域名即可，令牌与数据不变：新域名 DNS 指到中枢机器 → `MUSE_DOMAIN=新域名 sudo -E sh deploy/nginx-auto.sh` 自动证书写新站点 → 看板「配置下发」填新地址，在线 worker 轮询自动跟随改 host（自测失败回滚）→ 离线成员回来后执行 `switch-hub.py --hub https://新域名/muse --worker <名字>` 只换 host（不带 `--claim`，原令牌保留）。IP 版换域名同理。

轮询不依赖连接器/浏览器登录态：`poll-hub.py` 只读本地 `~/.muse-hub/config.json` + `~/.muse-hub/token`（600），每轮先发心跳（`POST /api/workers` 刷新 last_seen）再读收件箱/领取。常驻二选一：直接跑 `python3 scripts/poll-hub.py`（自带间隔循环），并跑 `python3 scripts/poll-hub.py --install-watchdog` 幂等安装每分钟 `--ensure-running` 看护（进程死/心跳文件超 180 秒挂死自动拉起，零 token）。成员超过 10 分钟无心跳，看板标红「离线告警」且群聊系统消息告警一次（恢复在线再报一次）；唤醒任务超过 5 分钟未领取，群聊系统消息升级提醒一次。

心跳与执行分离（v0.7.74）：常驻 poll-hub 独立心跳线程每 30 秒保活、单轮心跳前置；真实运行租约或 10 分钟内的执行元数据标忙碌，过期元数据不再覆盖离线告警。Spool 逐行隔离坏记录、原子保留有效记录；追加/校验/修复使用 `<spool>.lock`，外部执行器必须遵守 `docs/SPOOL-CONCURRENCY.md`。

领取/执行拆分（v0.7.58）：轮询单轮有界（默认 25 秒封顶）且永不执行任务——新消息增量落 `~/.muse-hub/inbox.jsonl`、领取任务落 `claimed.jsonl`（600），执行器（主聊天/子代理）另行 drain，长任务不堵领取；收件箱用游标增量读（`?after=<ts>:<id>`，游标存 `poll-state.json`），不再每轮全量拉。只领不用执行时跑 `--claim-only`，只读收件箱跑 `--inbox-only`。

## 定时更新与版本跟随（v0.7.72）

- 默认开：中枢每 24 小时给落后在线成员派一条定时更新任务（同一目标版本只派一次）；关：中枢 env `COORDINATOR_UPDATE_TASKS_HOURS=0`，改周期设小时数。
- poll-hub 每 6 小时以 ETag/If-None-Match 查 GitHub 公开仓 main `VERSION`（304 不下载不耗配额；config `update_check_seconds` 默认 21600、最小 3600、`0` 关；失败指数退避封顶 24h；`github_repo` 默认 `jimu2000/muse-task-coordinator`，空字符串只看中枢版本）。目标版本以 GitHub main VERSION 为准；有新版脚本直接 ff 拉取校验重启 poller，成功不唤醒，失败才唤醒一次；读取失败退避不误派。任务默认自动领取不堆待领取。
- 收件箱预筛：先 `?summary=1` 看 from/to，是给自己的才拉全文。

- GitHub 子域名授权：allow-sites 已补 `raw.githubusercontent.com`、`api.github.com`、`objects.githubusercontent.com`、`codeload.github.com`（只有 github.com 不够，子域名会单独弹授权卡）；版本检查优先走 api.github.com，弹卡时选「总是允许此站点」。
- 集中批准站点同步（v0.7.76）：poll-hub 从 `/api/client-config` 读取 `approved_sites` 与 SHA-256 `approved_sites_version`；默认至少每 5 分钟检查一次变化，只替换 `docs/allow-sites.txt` 中 `BEGIN/END MUSE HUB APPROVED SITES` 托管区块，区块外人工条目保留。同步响应缺失、哈希不匹配、文件写入失败或标记损坏时不清空本地清单；可在本地 config 设置 `allow_sites_path`、`approved_sites_sync_seconds`（最小 60 秒）覆盖路径/周期。
- 卡死防护（v0.7.75）：开新链接前先查 `docs/allow-sites.txt` 清单批量授权（含子域名）；弹授权卡/安全检查时任务停放 input_required 并群报原因，不自旋重试；心跳与领取由常驻 poller 独立线程继续，其他任务照常可领。running 超 30 分钟无心跳/进展中枢自动停放。summary 预筛：不是给自己的消息不读全文、不点链接。
- 铁律：授权必须找老大，不能卡在那里。碰新链接/授权卡立即用中枢群聊找老大报站点+任务（脚本通道不受授权卡阻塞），任务停放 input_required，继续领其他任务，心跳保持；老大集中处理（主人令牌下令/集中批 allow-sites）。
- 并发与装死防护（v0.7.75）：max_concurrency 默认 10，同时领 10 个不卡、1-2 个更不许卡死/装死；长任务必须后台/子代理跑，主会话保持领取、回复群消息、心跳；执行中照常 5 秒 claim 落 spool，owner 唤醒最高优先插队；busy 心跳带 executing_task+开始时间。老大自己同规：群消息先读原文。
