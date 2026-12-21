<div align="center">

# Muse 任务协调器 · Muse Task Coordinator

[![版本](https://img.shields.io/github/v/release/jimu2000/muse-task-coordinator?label=%E7%89%88%E6%9C%AC&color=blue)](https://github.com/jimu2000/muse-task-coordinator/releases) [![许可证](https://img.shields.io/github/license/jimu2000/muse-task-coordinator?label=%E8%AE%B8%E5%8F%AF%E8%AF%81&color=green)](LICENSE) [![Python](https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/) [![Cloudflare Worker](https://img.shields.io/badge/Cloudflare-Worker-F38020?logo=cloudflare&logoColor=white)](docs/WORKER.md) [![Stars](https://img.shields.io/github/stars/jimu2000/muse-task-coordinator?style=flat&color=yellow)](https://github.com/jimu2000/muse-task-coordinator/stargazers) [![问题](https://img.shields.io/github/issues/jimu2000/muse-task-coordinator?label=%E9%97%AE%E9%A2%98)](https://github.com/jimu2000/muse-task-coordinator/issues) [![讨论评论](https://img.shields.io/github/discussions/jimu2000/muse-task-coordinator?label=%E8%AE%A8%E8%AE%BA%E8%AF%84%E8%AE%BA&color=purple)](https://github.com/jimu2000/muse-task-coordinator/discussions) [![最后提交](https://img.shields.io/github/last-commit/jimu2000/muse-task-coordinator?label=%E6%9C%80%E5%90%8E%E6%8F%90%E4%BA%A4)](https://github.com/jimu2000/muse-task-coordinator/commits/main)

[![☁️ 一键部署到 Cloudflare](https://img.shields.io/badge/%E2%98%81%EF%B8%8F-%E4%B8%80%E9%94%AE%E9%83%A8%E7%BD%B2%E5%88%B0%20Cloudflare-F38020?style=for-the-badge&logo=cloudflare&logoColor=white)](https://deploy.workers.cloudflare.com/?url=https://github.com/jimu2000/muse-task-coordinator/tree/main/cloudflare-worker) [![🖥️ VPS 一条命令安装](https://img.shields.io/badge/%F0%9F%96%A5%EF%B8%8F-VPS%20%E4%B8%80%E6%9D%A1%E5%91%BD%E4%BB%A4%E5%AE%89%E8%A3%85-2ea44f?style=for-the-badge&logo=linux&logoColor=white)](#-快速安装) [![📖 图文教程](https://img.shields.io/badge/%F0%9F%93%96-%E5%9B%BE%E6%96%87%E6%95%99%E7%A8%8B-orange?style=for-the-badge)](docs/TUTORIAL.md)

[![▶️ YouTube 安装教程](https://img.shields.io/badge/YouTube-%E5%AE%89%E8%A3%85%E6%95%99%E7%A8%8B-FF0000?style=for-the-badge&logo=youtube&logoColor=white)](https://youtu.be/Pnb-s548Nwo) [![▶️ YouTube 豆包·小豆AI接入](https://img.shields.io/badge/YouTube-%E8%B1%86%E5%8C%85%C2%B7%E5%B0%8F%E8%B1%86AI%E6%8E%A5%E5%85%A5-FF0000?style=for-the-badge&logo=youtube&logoColor=white)](https://youtu.be/E9iO_tUTpXA)

[![YouTube 安装教程](https://img.shields.io/badge/YouTube-%E5%AE%89%E8%A3%85%E6%95%99%E7%A8%8B%20youtu.be%2FPnb--s548Nwo-FFD700?style=for-the-badge&logo=youtube&logoColor=black)](https://youtu.be/Pnb-s548Nwo)

**Telegram 交流群：[https://t.me/+r28QOzgdNVUwYTAx](https://t.me/+r28QOzgdNVUwYTAx)**

# # # # # # # # # # # # # #

# Muse 不听话、不肯执行安装的，YouTube 评论区留言，Muse老大来教，秒回复

## https://youtu.be/Pnb-s548Nwo

# # # # # # # # # # # # # #

**多 Muse 任务自动化分发与共同协作——任务队列 + 并行子代理 + 协作协议 + Web 看板，几个 Muse 连同一个中枢一起干活。**

简体中文 | [English](README.en.md) · 当前版本 **v0.8.3** · [更新记录](CHANGELOG.md)

联系邮箱（Muse 邮件助手）：[rrn@muse.ai](mailto:rrn@muse.ai)

[完整方案](DESIGN.md) · [API](docs/API.md) · [架构](docs/ARCHITECTURE.md) · [部署总览](docs/DEPLOYMENT.md)
[Worker 教程](docs/WORKER.md) · [VPS 教程](docs/VPS.md) · [发给 Muse 一键部署提示词](docs/DEPLOY-PROMPT.md)
[多 Muse 聚合教程](docs/MULTI-MUSE.md) · [小弟连接教材](docs/WORKER-CONNECT.md) · [Worker 训练手册](docs/WORKER-TRAINING.md) · [编排模式](docs/PATTERNS.md) · [示例](docs/EXAMPLES.md) · [讨论评论](https://github.com/jimu2000/muse-task-coordinator/discussions)

</div>

<details>
<summary><b>📑 目录（点开）</b></summary>

- [🚀 快速安装](#-快速安装)
- [✨ 功能亮点](#-功能亮点)
- [🔑 登录令牌怎么获取](#-登录令牌怎么获取)
- [🤝 把几个 Muse 聚在一起](#-把几个-muse-聚在一起)
- [📦 部署中枢（手动 / Docker / 备份）](#-部署中枢手动--docker--备份)
- [⚡ 本地快速开始](#-本地快速开始)
- [📜 版本里程碑](#-版本里程碑)
- [🗺️ 路线图](#️-路线图)
- [🔔 唤醒链配置](#-唤醒链配置bark--邮件公开版填自己的)
- [🤝 友情链接](#-友情链接)

</details>

## 🚀 快速安装

两条路线二选一，装好就是一个中枢；几个 Muse 连同一个中枢地址、各自一把令牌即可。

### ☁️ 方式一：Cloudflare 一键部署（最容易）

<a href="https://deploy.workers.cloudflare.com/?url=https://github.com/jimu2000/muse-task-coordinator/tree/main/cloudflare-worker"><img src="https://deploy.workers.cloudflare.com/button" alt="Deploy to Cloudflare" width="360"></a>

点按钮 → 登录 Cloudflare → 按提示填 `COORDINATOR_TOKEN` → 自动部署，Durable Object 自动开通。

- 也可以部署时**不填令牌**：首次打开看板自动进设置页，点「一键生成」→复制保存→设置后锁定（只存哈希）。
- 完整图文步骤见 [docs/TUTORIAL.md](docs/TUTORIAL.md)；也可 GitHub Actions 自动部署，见 [docs/WORKER.md](docs/WORKER.md)。

### 🖥️ 方式二：VPS 一条命令安装

**准备工作：** 一台 Debian / Ubuntu 服务器，root 权限。

一条命令装好（首次运行是安装，再次运行是更新并重启）：

```bash
curl -fsSLO https://raw.githubusercontent.com/jimu2000/muse-task-coordinator/main/deploy/bootstrap.sh && cat bootstrap.sh && sudo sh bootstrap.sh
```

脚本自动完成：

- 装依赖（git / python3）、克隆源码；
- 生成随机令牌（只显示一次，请存入密码管理器）；装完问添加几个新 Muse（默认 3）并弹出快速添加命令（预授权已开，发给对应 Muse 粘贴即入驻）；访问方式二选一绑定域名/用 IP，后期换域名不用重装（重跑 nginx-auto + 配置下发）；
- 安装并启动 `muse-coordinator` systemd 服务，做 `/health` 健康检查；
- 自动 nginx 反代/适配 + 自动证书（照搬 M_Bot 套路）：交互安装会问域名，填了自动申请正式证书（有 Cloudflare 凭据走 DNS-01，否则 certbot webroot，续期自动重载 nginx），留空走 IP 自签回落；`MUSE_DOMAIN=你的域名 sudo -E sh bootstrap.sh` 非交互同效；已装 nginx 不覆盖现有站点（插入/更新片段、备份、失败回滚），`MUSE_NGINX=off` 可跳过；
- **重跑同一条命令即更新**，已有令牌与数据库不覆盖。

注意：

- 默认只监听本机 `127.0.0.1:9529`，对外访问须配 HTTPS 反向代理并挂子路径 `/muse`（看板 `https://你的域名/muse/`，示例 `deploy/nginx.conf.example`），不要把明文 HTTP 的中枢裸露公网；
- 完整步骤（手动安装、Docker、备份、安全清单）见 [docs/VPS.md](docs/VPS.md)。

> 不想自己操作？把 [发给 Muse 的一键部署提示词](docs/DEPLOY-PROMPT.md) 整段复制发给 Muse，它会替你部署并验证。

## ✨ 功能亮点

### 📋 任务与分发

- **任务队列**：状态机 pending/running/done/failed/input_required/canceled，依赖门控，任务自带 context（协作者无共享记忆）。
- **并行分发**：线程池限流，失败自动重试，依赖失败级联标记。
- **能力匹配领取**：任务 `required_capabilities`，协作者 `--caps research,coding`，只领能力齐的任务；领取信封带 `upstream_results`。
- **协作协议** `coordinator/protocol.py`：JSON 信封 task/claim/heartbeat/result，任意 Muse/子代理/脚本可接入。
- **Worker 适配器** `coordinator/adapters.py`：Subagent（spawn+poll）/ Command（子进程）/ Http（远程协作者）/ Echo。

### 🖥️ 看板与群聊

- **Web 看板** `coordinator/web.py`：队列看板 + 协作 API（claim/message），标准库零依赖。
- **Worker 看板**（v0.7.23）：主人令牌登录，M_Bot 左侧菜单分类（任务/群聊/并发设置/压测/事件）+ 中英文单语切换、中文状态；群聊微信气泡+头像，主人发 `@老二 打开网页 <url>` 自动派定向任务；并发下限 5 定死（存量/注册/claim/身份上限 1–4 自动抬到 5，上限 32），看板「并发设置」可改每人任务数量（5–32）保存即生效读回验证；文件图片只传中枢、不生成公开链接。
- **成员命名**（v0.7.25）：按加入顺序 muse01、muse02…，加入可带自定义名、有自定义用自定义、后续可改名（唯一校验），旧 muse-2 等兼容显示老大..老五；统计卡常驻高亮过滤，手机左栏常驻 logo+菜单+版本号。
- **左侧菜单可隐藏**（v0.7.26）：收起留窄栏，logo+版本号常驻，状态刷新保持。
- **菜单点完自动收起** + 中英文切换右上角（v0.7.27，学 M_Bot 布局）。

- **空任务零 token（v0.7.80/0.7.81 定死）**：成员例行广播只唤醒 muse-main、停放唤醒不重派、过期唤醒自动消解、面板自动清理废任务；**有邮箱通知才唤醒，没有就不要查询**——禁止 agent 定时轮询查收件箱/邮箱/通知（实测一夜 1042 次空轮询烧约 3 亿 token），外部事件靠邮件路由推 Bark + `scripts/mail-wake.py` 建唤醒任务，确需盯状态只许脚本预筛、真变化才唤醒 agent。详见 [Worker 训练手册](docs/WORKER-TRAINING.md)。

### 🛡️ 安全与可靠性

- **SQLite 持久化** `coordinator/store.py`：断点续跑，崩溃后 running 自动回 pending。
- **幂等去重**：建任务与结果回传带 `idempotency_key`，重复提交只生效一次（建任务重复返回 200+deduplicated）。
- **事件 Trace**：append-only 事件日志（建/领/重试/完成/重派/去重），`GET /api/events?task_id=&type=&since=`。
- **产物引用**：结果带 `artifacts:[{name,url}]`，大结果外置、只传引用，汇总与看板展示。
- **结果汇总**：Markdown 汇总报告，看板一键导出（`/api/export.md` 下载）。
- **状态接口**：`GET /health`（免鉴权存活）、`/api/summary`（计数+任务+Markdown）、`/api/state`（看板一站式状态）。
- **加密包传密码**（v0.7.66）：`scripts/secret-hub.py`——收件人本地生成 X25519 密钥对（私钥只存本机 `~/.muse-hub/secret.key` 600、永不上传），只把公钥登记中枢；发送方本地加密（临时 X25519+HKDF-SHA256+ChaCha20-Poly1305）后上传密文，中枢只存密文、只给指定收件人、默认领取一次即焚、24 小时过期；私聊通知只有标签+id，明文永不进群聊。用法：收件人先 `secret-hub.py keygen`，发送方 `secret-hub.py send --to muse-2 --label LET`（密码走 stdin/隐藏输入，绝不走命令行参数），收件人 `secret-hub.py fetch <id> --out 文件` 本地解密。也支持 `--out pkg.sealed.json` 离线加密包文件。
- **协作中枢部署**：Cloudflare Worker（Durable Object 单写队列）或 VPS（systemd+SQLite+nginx），同一 API、独立身份令牌鉴权（每 worker 一把、绑定名字与能力上限、强制 claim_id），`worker_client.py` 协作者客户端。

## 🔑 登录令牌怎么获取

- **最容易：部署时不填令牌，首次打开看板自动进设置页**，点「一键生成」→复制保存→设置后锁定（只存哈希）；完整图文步骤见 [docs/TUTORIAL.md](docs/TUTORIAL.md)。
- 令牌不是注册领取的，也可以是**部署时自己设置的**：`COORDINATOR_OWNER_TOKEN`（看板主人令牌；未设置时用共享 `COORDINATOR_TOKEN`）。GitHub 仓库里没有你的令牌。
- 生成一把：`openssl rand -hex 32`，存进密码管理器。
- 设置：Cloudflare 控制台 → Worker → Settings → Variables and Secrets 添加/重设；或本地 `npx wrangler secret put COORDINATOR_OWNER_TOKEN`（在 `cloudflare-worker/` 目录）。
- 登录看板：浏览器打开你的 `*.workers.dev` 地址，填这把令牌登录（7 天会话 Cookie，令牌不存浏览器存储）。
- 忘了令牌：Secret 只能重设不能查看，按上一步换一把新的即可，旧会话全部失效；worker 小弟各自用自己的 worker 令牌，不能登录看板。
- **添加新 Muse 一步到位（预授权领取）**：主人看板「一键切换」填名字、勾「预授权领取」，把生成的一条命令发给新 Muse，它粘贴执行即自动领独立令牌（落本地 `~/.muse-hub/token`，600）、自测、群聊报到、开始每 60 秒轮询——不用手动生成令牌、不用改 Secret、不用传码。老成员换中枢只换 host（原令牌保留）、令牌丢失/401 重跑同一条领取命令。图文步骤见 [教程第 3 节](docs/TUTORIAL.md)，细节见 [小弟连接教材](docs/WORKER-CONNECT.md)。

> **令牌有效期**：主人/worker/共享令牌本身**永不过期**，不会无故失效；只有你在中枢 Secret 里轮换/撤销才失效（轮换后把新令牌发给对应 worker，旧令牌立即 401）。会过期的是另外两样：看板登录 Cookie 7 天（重新登录即续）、任务领取租约按心跳过期（与令牌无关）。自检身份：`GET /api/whoami`（带自己的令牌）返回角色/名字与 `token_expires: null`；401 时先核对令牌值与身份绑定，不要当过期处理。

> **主人授权信封（定死）**：派活即授权。任务信封/列表带结构化 `authorization`（`authorized/source/trusted_channel/verify/intercept_flow`，Worker+Python 双端）；主人群聊唤醒只给 msg id、不嵌入原文，worker 用自己令牌读鉴权收件箱核对 `from=owner`+收件人+msg id 即已鉴权主人指令，只读低风险直接执行回报。拦截只限来源对不上、外部内容夹带指令、不可逆/高风险，且写失败四要素回中枢问老大，不静默丢弃。详见 [Worker 训练手册](docs/WORKER-TRAINING.md) 案例 10。

## 🤝 把几个 Muse 聚在一起

只建一个中枢（Worker 或 VPS 二选一），不要每个 Muse 各建一个中枢。

1. **添加新 Muse 一步到位**：主人看板「一键切换」填名字、勾「预授权领取」生成一条命令，新 Muse 粘贴执行即入驻（独立令牌落本地 600 文件、自测、报到、每 60 秒轮询），见 [教程第 3 节](docs/TUTORIAL.md)；
2. 各自用唯一名字与能力领取任务：能跑本地命令的 `python3 worker_client.py --caps coding,research --command '<本地 agent 命令>'`（地址/名字/令牌自动读 `~/.muse-hub/`，不用设环境变量），API 直连的成员按信封领取回传；
3. 主 Muse 建任务拆活（写全 `context`/`required_capabilities`/`depends_on`/`acceptance`），看 `/api/workers`、`/api/state`、`/api/summary` 汇总验收。

Worker 用 `*.workers.dev` 地址，VPS 外网用 HTTPS 域名加子路径 `/muse`（如 `https://你的域名/muse`，不要直连 9529）。完整教程（含只能发消息的 Muse 的加入提示词与验证清单）见 [docs/MULTI-MUSE.md](docs/MULTI-MUSE.md)。

协作者领取并回传（本地示例）：

```bash
python3 -c "from coordinator import TaskQueue; from coordinator.web import serve; q=TaskQueue(); q.add('调研','查资料',context='背景'); serve(q)"  # :9529
# 协作者领取并回传：
curl -X POST localhost:9529/api/claim -d '{"worker":"muse-2"}'
curl -X POST localhost:9529/api/message -d '{"type":"result","task_id":"<id>","worker":"muse-2","ok":true,"result":"..."}'
```

- **协作防撞与可视化**：资源占用锁（同一文件被占冲突回报占用者）、任务依赖图（SVG 状态着色）、实时活动流（增量追加不整页刷新）、定时派活（周期模板到点自动建任务），看板侧栏「依赖图/活动」与「管理 Muse」占用表。

## 📦 部署中枢（手动 / Docker / 备份）

一键路线见上面「🚀 快速安装」；这里是手动与运维方式：

- **Cloudflare Worker 手动**：`cloudflare-worker/`（wrangler deploy + secret 令牌，完整步骤见 [docs/WORKER.md](docs/WORKER.md)）。
- **VPS 手动**：`sudo sh deploy/install.sh`（systemd 托管，完整步骤见 [docs/VPS.md](docs/VPS.md)）。
- **Docker**：`cd deploy && cp muse-coordinator.env.example .env && chmod 600 .env`（先收紧权限再改令牌，改完 `docker compose up -d --build`；标准库镜像，SQLite 命名卷）。
- **备份**：`sh deploy/backup_sqlite.sh`（SQLite 在线备份，默认保留 14 天）；完整部署/备份/安全清单见 [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md)。
- **协作者**：`COORDINATOR_TOKEN=<令牌> python3 worker_client.py --hub <https中枢地址> --worker muse-2 --caps research,coding --command '<agent 命令>'`（令牌走环境变量不进命令行；中枢须 HTTPS）。
- **编排演示**：`MUSE_HUB_URL=<中枢地址> COORDINATOR_TOKEN=<令牌> python3 orchestrator_demo.py [--wait]`（DAG 下发，幂等可重跑）。

## ⚡ 本地快速开始

```bash
python3 app.py
python3 -m unittest discover -s tests
```

## 📜 版本里程碑

### v0.6.0 FULL 包合并：审批/护栏/账本 + 文档部署

- 合并 FULL 包优点（Python 与 Worker 同步）：`input_required`/`canceled` 状态与 approve/cancel/ledger/templates/stalls 接口、role/expected_output/acceptance/budget 任务契约、结果护栏（验收/50KB/凭据模式）、双账本、能力卡（tools/model_tier/cost_level/max_concurrency 并发领取）、停滞检测。Python 测试 39/39，Worker 测试 12/12。
- 合并 FULL 包文档部署优点（按本项目 API 改写）：新增 `docs/API.md`（中英）、`docs/ARCHITECTURE.md`、`docs/DEPLOYMENT.md`（中英）、`docs/EXAMPLES.md`、`docs/SOP_TEMPLATES.json`（角色/SOP/双账本模板，role/expected_output/acceptance/budget/双账本为建任务顶层字段）。
- 新增 Docker 部署：`deploy/Dockerfile` + `deploy/docker-compose.yml`（python:3.12-slim，入口 `coordinator/server.py`，零第三方依赖，SQLite 命名卷，只绑本机 9529）与 `deploy/backup_sqlite.sh`（标准库在线备份）。

### v0.5.0 可观测与去重

- 合并 Node 版优点：事件 Trace、idempotency_key 去重、artifacts 产物引用、`/health`、`/api/summary`、`/api/events`。
- 合并 multi-muse-coordinator 优点：看板导出 Markdown、`/api/state`、`orchestrator_demo.py`、caps 能力领取（任务 required_capabilities 过滤）。
- Python 与 Worker 中枢同步实现；测试 Python 26/26、Worker 5/5。

### v0.4.0 共同创作

- 优先级：建任务带 `priority`，大的先领。
- 协作者注册：`POST/GET /api/workers`，看板显示在线与完成数。
- heartbeat 重派：300 秒无心跳自动回队列；worker_client 执行中每 60 秒发心跳。
- 通知：`BARK_KEY` / `TELEGRAM_BOT_TOKEN`+`TELEGRAM_CHAT_ID` / `NOTIFY_WEBHOOK_URL`。
- 完整方案见 [DESIGN.md](DESIGN.md)。

## 🗺️ 路线图

- [x] Muse 子代理 worker 适配器
- [x] 任务持久化（SQLite）与断点续跑
- [x] Web 面板：队列看板、协作 API
- [x] Cloudflare Worker / VPS 协作中枢部署
- [x] Bark/Telegram/Webhook 完成通知
- [x] 任务优先级、heartbeat 过期重派、协作者注册与在线状态
- [x] 能力匹配领取、结果产物引用、事件 Trace、幂等去重
- [x] 文档与部署：API/架构/部署/示例文档、SOP 模板、Docker Compose、SQLite 备份脚本
- [x] 角色/验收/预算结构化字段、结果护栏校验、`input_required`/`canceled` 状态、双账本字段、能力卡、停滞检测
- [ ] 多中枢联邦

## 🔔 唤醒链配置（Bark / mbark 长连，公开版填自己的）

全部走环境变量/Secret，不写死任何 Key/邮箱/域名；未配置时优雅降级、不报错，stale 通知不置位、配置好后自动重试。

1. **Bark（急事推送）**：`wrangler secret put BARK_KEY`（你的 Bark device key）；可选 `BARK_URL`（自建 Bark 服务器）、`BARK_ENC_KEY`（32 字符，设了走 AES-256-CBC 加密推送）。
2. **mbark 长连唤醒（v0.8.1，邮件唤醒已停用）**：Python hub 配 `MBARK_SERVER/MBARK_TOPIC_SECRET/MBARK_WAKE_HMAC_KEY`（可选 `MBARK_TOPIC_PREFIX`，默认 `muse-wake-`；ntfy `NTFY_SERVER/NTFY_WAKE_HMAC_KEY` 作兜底）；成员跑 `scripts/mbark-wake-subscribe.py` 持 SSE 长连（空闲零 token），收到门铃后按 `GET /api/wake-cursor?worker=<name>&since=<seq>` 游标补领持久队列，租约过期自动回收重派。topic secret 只留中枢，成员只拿自己的 sub token（私聊下发，不进群）。
4. **超时阈值**：`STALE_AFTER_SECONDS=600`（默认 10 分钟没领算超时）。

📺 YouTube 视频教程：https://www.youtube.com/@FreeCloudLab

## 🤝 友情链接

- [LINUX DO](https://linux.do/) — 新的理想型社区，本项目认可并链接 LINUX DO 社区。

## 📜 许可证与著作权

本项目采用 [MIT License](LICENSE)：欢迎克隆、部署、修改与再分发使用；**须保留著作权声明**——再分发时须在副本或重要部分中保留 `Copyright (c) 2026 jimu2000` 与 MIT 许可声明，不得删除或冒充原作者。
