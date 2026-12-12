# Muse Task Coordinator

Current version v0.2.0 · [中文](README.md)

Automated multi-Muse task dispatch and collaboration: queue + parallel sub-agents + protocol + web board.

## Features
- Task queue: pending/running/done/failed, dependency gating, self-contained context per task
- Parallel dispatch: bounded thread pool, auto-retry, cascading dependency failure
- Collaboration protocol `coordinator/protocol.py`: JSON envelopes task/claim/heartbeat/result
- Worker adapters: Subagent (spawn+poll) / Command (subprocess) / Http (remote collaborator) / Echo
- SQLite persistence with crash resume (running -> pending)
- Web board + collaboration API (claim/message), stdlib only
- Markdown result summary

## Collaborate
```bash
curl -X POST localhost:9529/api/claim -d '{"worker":"muse-2"}'
curl -X POST localhost:9529/api/message -d '{"type":"result","task_id":"<id>","worker":"muse-2","ok":true,"result":"..."}'
```

## Quick start
```bash
python3 app.py
python3 -m unittest discover -s tests
```
