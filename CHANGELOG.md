# 更新日志
## v0.4.0
- 完整方案文档 DESIGN.md/DESIGN.en.md；任务优先级、协作者注册与在线状态、heartbeat 过期重派、 Bark/Telegram/Webhook 完成通知；Python 与 Worker 中枢同步实现，worker_client 心跳。Python 测试 16/16，Worker 测试 3/3。
## v0.3.0
- 协作中枢部署：Cloudflare Worker 版队列 API（Durable Object、Bearer 鉴权、看板）与 VPS 部署（systemd/SQLite/nginx/一键安装），协作者客户端 worker_client.py。Python 测试 12/12，Worker 测试 2/2，生产中枢真机全链路验证。
## v0.2.0
- 共同协作：分发协议（task/claim/heartbeat/result）、子代理/命令/HTTP 适配器、SQLite 持久化断点续跑、Web 看板与协作 API。测试 10/10。
## v0.1.0
- 骨架：任务队列、并行分发、重试、依赖门控、Markdown 汇总，测试 5/5。
