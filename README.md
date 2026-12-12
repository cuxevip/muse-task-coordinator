# Muse 任务协调器 Muse Task Coordinator

当前版本 v0.2.0 · [English](README.en.md)

多 Muse 任务自动化分发与共同协作：任务队列 + 并行子代理 + 协作协议 + Web 看板。

## 功能
- 任务队列：状态机 pending/running/done/failed，依赖门控，任务自带 context（协作者无共享记忆）
- 并行分发：线程池限流，失败自动重试，依赖失败级联标记
- 协作协议 `coordinator/protocol.py`：JSON 信封 task/claim/heartbeat/result，任意 Muse/子代理/脚本可接入
- Worker 适配器 `coordinator/adapters.py`：Subagent（spawn+poll）/ Command（子进程）/ Http（远程协作者）/ Echo
- SQLite 持久化 `coordinator/store.py`：断点续跑，崩溃后 running 自动回 pending
- Web 看板 `coordinator/web.py`：队列看板 + 协作 API（claim/message），标准库零依赖
- 结果汇总：Markdown 汇总报告

## 共同协作
```bash
python3 -c "from coordinator import TaskQueue; from coordinator.web import serve; q=TaskQueue(); q.add('调研','查资料',context='背景'); serve(q)"  # :9529
# 协作者领取并回传：
curl -X POST localhost:9529/api/claim -d '{"worker":"muse-2"}'
curl -X POST localhost:9529/api/message -d '{"type":"result","task_id":"<id>","worker":"muse-2","ok":true,"result":"..."}'
```

## 快速开始
```bash
python3 app.py
python3 -m unittest discover -s tests
```

## 路线图
- [x] Muse 子代理 worker 适配器
- [x] 任务持久化（SQLite）与断点续跑
- [x] Web 面板：队列看板、协作 API
- [ ] Bark/Telegram 完成通知
- [ ] 任务优先级与超时回收（heartbeat 过期重派）
