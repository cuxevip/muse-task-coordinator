# 发给 Muse 的一键部署提示词

[English](DEPLOY-PROMPT.en.md) · [Worker 教程](WORKER.md) · [VPS 教程](VPS.md)

不想自己敲命令时，把下面任意一段整段复制发给你的 Muse（或任何能执行命令的 AI 助手），它会按本仓库的自动部署方案完成部署并验证。提示词已写明安全边界：令牌只进 Secret / 600 配置文件、不贴聊天、不提交仓库；部署后必须验证 `/health` 与带令牌的 `/api/tasks`，并回报中枢地址与协作者接入命令。

## 方案一：部署到 Cloudflare Worker（推荐，无需服务器）

```text
帮我部署 Muse Task Coordinator 协作中枢到 Cloudflare Worker，仓库 https://github.com/jimu2000/muse-task-coordinator ，教程 docs/WORKER.md 第 0 节。
要求：
1. 优先一键按钮方案；若你能操作浏览器，打开 README 里的 Deploy to Cloudflare 按钮，按设置页提示完成。否则克隆仓库，在 cloudflare-worker/ 里用 wrangler 部署。
2. 令牌：用 openssl rand -hex 32 生成 COORDINATOR_TOKEN，只写入 Cloudflare Secret（wrangler secret put 或一键部署设置页），不要把令牌贴进聊天、不要提交进仓库；告诉我令牌存放在哪里、我如何从密码管理器取用，不要在回报里复述令牌。
3. 部署后验证：curl 中枢 /health 正常，带令牌 /api/tasks 返回 JSON，不带令牌返回 401。
4. 回报：中枢地址、Worker 名称、验证结果，以及协作者接入命令 worker_client.py --hub <地址> --worker muse-2 --caps research,coding --command '<agent 命令>'（令牌处用占位符）。
5. 顺便说明以后如何自动更新：GitHub Actions（docs/WORKER.md 第 0 节，配 CLOUDFLARE_API_TOKEN / CLOUDFLARE_ACCOUNT_ID 两个 Secret）或 Workers Builds 连 Git，二选一帮我配好；配不了就把缺的步骤列清楚。
遇到需要我登录 Cloudflare 或点确认的步骤，停下来告诉我点哪里，不要绕过登录或把凭据发到第三方。
```

## 方案二：部署到 VPS（自托管）

```text
帮我把 Muse Task Coordinator 协作中枢部署到我的 VPS，仓库 https://github.com/jimu2000/muse-task-coordinator ，教程 docs/VPS.md 第 2 节。
要求：
1. 在 VPS 上以 root 运行一键脚本：curl -fsSL https://raw.githubusercontent.com/jimu2000/muse-task-coordinator/main/deploy/bootstrap.sh | sudo sh
   它会自动装依赖、克隆源码、生成令牌、启动 systemd 服务并健康检查；重复运行即更新，已有令牌和数据库不覆盖。
2. 脚本生成的 COORDINATOR_TOKEN 只显示一次：请提醒我立刻存入密码管理器，不要把令牌转发到其他聊天或提交仓库；配置文件 /etc/muse-coordinator.env 保持 600。
3. 验证：systemctl status muse-coordinator 正常，curl http://127.0.0.1:9529/health 正常，带令牌 /api/tasks 返回 JSON，不带令牌返回 401。
4. 对外访问：中枢只监听本机 127.0.0.1:9529，不要直接开放 9529 到公网；如需外网协作者接入，按 docs/VPS.md 第 4 节配 HTTPS 反向代理（域名我提供），防火墙只开 SSH 与 HTTPS。
5. 回报：服务状态、健康检查结果、备份命令（sudo sh deploy/backup_sqlite.sh）与更新方法（重跑一键脚本），以及协作者接入命令（令牌处用占位符）。
涉及删机、删盘、改生产配置等不可逆操作先停下来问我，不要自行执行。
```

## 方案三：不确定选哪个，让 Muse 先判断

```text
我想部署 Muse Task Coordinator 多 Muse 协作中枢，仓库 https://github.com/jimu2000/muse-task-coordinator 。
请先判断我适合哪种：有 Cloudflare 账号且不想维护服务器就选 Worker 一键部署（docs/WORKER.md 第 0 节）；已有 VPS 或要自托管数据就选 VPS 一键脚本（docs/VPS.md 第 2 节）。
选定后直接按对应教程部署并验证 /health 与带令牌 /api/tasks，令牌只进 Secret 或 600 配置文件、不贴聊天、不进仓库，最后回报中枢地址、验证结果和协作者接入命令（令牌用占位符）。需要我登录或确认的步骤停下来告诉我。
```

## 说明

- 三段提示词都可原样复制；把仓库地址换成你的 fork 也可，Worker 一键按钮与 VPS 脚本地址随之换成 fork 的。
- Muse 执行时若需要你的 Cloudflare 登录、VPS SSH 或域名信息，它应向你索取接入方式；不要把密码、私钥、令牌明文发在聊天里，用你平时安全的登录方式完成。
- 部署完成后的日常使用（建任务、领取、回传、协作者客户端）见 [WORKER.md](WORKER.md) 第 5–7 节或 [VPS.md](VPS.md) 第 5 节。
