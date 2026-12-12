# Muse 任务协调器 Muse Task Coordinator

当前版本 v0.1.0 · [English](README.en.md)

多 Muse 任务自动化分发：任务队列 + 子代理并行 + 结果汇总。

## 功能
- 任务队列：状态机 pending/running/done/failed，依赖门控
- 并行分发：线程池限流，失败自动重试，依赖失败级联标记
- 结果汇总：Markdown 汇总报告
- Worker 可插拔：子代理 / 模型 API / 任意 callable

## 快速开始
```bash
python3 app.py
python3 -m unittest discover -s tests
```

## 路线图
- [ ] Muse 子代理 worker 适配器
- [ ] 任务持久化（SQLite）与断点续跑
- [ ] Web 面板：队列看板、实时进度
- [ ] Bark/Telegram 完成通知
