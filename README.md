# Muse 任务协调器 Muse Task Coordinator

当前版本 v0.4.0 · [完整方案](DESIGN.md) · [English](README.en.md)

多 Muse 任务自动化分发与共同协作：任务队列 + 并行子代理 + 协作协议 + Web 看板。

## 功能
- 任务队列：状态机 pending/running/done/failed，依赖门控，任务自带 context（协作者无共享记忆）
- 并行分发：线程池限流，失败自动重试，依赖失败级联标记
- 协作协议 `coordinator/protocol.py`：JSON 信封 task/claim/heartbeat/result，任意 Muse/子代理/脚本可接入
- Worker 适配器 `coordinator/adapters.py`：Subagent（spawn+poll）/ Command（子进程）/ Http（远程协作者）/ Echo
- SQLite 持久化 `coordinator/store.py`：断点续跑，崩溃后 running 自动回 pending
- Web 看板 `coordinator/web.py`：队列看板 + 协作 API（claim/message），标准库零依赖
- 结果汇总：Markdown 汇总报告
- 协作中枢部署：Cloudflare Worker（Durable Object 单写队列）或 VPS（systemd+SQLite+nginx），同一 API、Bearer 令牌鉴权，`worker_client.py` 协作者客户端

## 共同协作
```bash
python3 -c "from coordinator import TaskQueue; from coordinator.web import serve; q=TaskQueue(); q.add('调研','查资料',context='背景'); serve(q)"  # :9529
# 协作者领取并回传：
curl -X POST localhost:9529/api/claim -d '{"worker":"muse-2"}'
curl -X POST localhost:9529/api/message -d '{"type":"result","task_id":"<id>","worker":"muse-2","ok":true,"result":"..."}'
```

## 部署中枢
- Cloudflare Worker：`cloudflare-worker/`（wrangler deploy + secret 令牌，见其 README）
- VPS：`sudo sh deploy/install.sh`（systemd 托管，见 deploy/README.md）
- 协作者：`python3 worker_client.py --hub <中枢地址> --token <令牌> --worker muse-2 --command '<agent 命令>'`

## 快速开始
```bash
python3 app.py
python3 -m unittest discover -s tests
```

## v0.4.0 共同创作
- 优先级：建任务带 `priority`，大的先领
- 协作者注册：`POST/GET /api/workers`，看板显示在线与完成数
- heartbeat 重派：300 秒无心跳自动回队列；worker_client 执行中每 60 秒发心跳
- 通知：`BARK_KEY` / `TELEGRAM_BOT_TOKEN`+`TELEGRAM_CHAT_ID` / `NOTIFY_WEBHOOK_URL`
- 完整方案见 [DESIGN.md](DESIGN.md)

## 路线图
- [x] Muse 子代理 worker 适配器
- [x] 任务持久化（SQLite）与断点续跑
- [x] Web 面板：队列看板、协作 API
- [x] Cloudflare Worker / VPS 协作中枢部署
- [x] Bark/Telegram/Webhook 完成通知
- [x] 任务优先级、heartbeat 过期重派、协作者注册与在线状态
- [ ] 能力匹配领取、结果附件、多中枢联邦
