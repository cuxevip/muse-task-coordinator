# Muse Task Coordinator

Current version v0.4.0 · [Design](DESIGN.en.md) · [中文](README.md)

Automated multi-Muse task dispatch and collaboration: queue + parallel sub-agents + protocol + web board.

## Features
- Task queue: pending/running/done/failed, dependency gating, self-contained context per task
- Parallel dispatch: bounded thread pool, auto-retry, cascading dependency failure
- Collaboration protocol `coordinator/protocol.py`: JSON envelopes task/claim/heartbeat/result
- Worker adapters: Subagent (spawn+poll) / Command (subprocess) / Http (remote collaborator) / Echo
- SQLite persistence with crash resume (running -> pending)
- Web board + collaboration API (claim/message), stdlib only
- Markdown result summary
- Hub deployment: Cloudflare Worker (Durable Object queue) or VPS (systemd+SQLite+nginx), same API, Bearer auth, `worker_client.py` collaborator client

## Collaborate
```bash
curl -X POST localhost:9529/api/claim -d '{"worker":"muse-2"}'
curl -X POST localhost:9529/api/message -d '{"type":"result","task_id":"<id>","worker":"muse-2","ok":true,"result":"..."}'
```

## Deploy a hub
- Cloudflare Worker: `cloudflare-worker/` (wrangler deploy + secret token)
- VPS: `sudo sh deploy/install.sh` (systemd, see deploy/README.md)
- Collaborator: `python3 worker_client.py --hub <hub> --token <token> --worker muse-2 --command '<agent command>'`

## Quick start
```bash
python3 app.py
python3 -m unittest discover -s tests
```

## v0.4.0 collaboration
Priority claiming, collaborator registry with online status, heartbeat requeue (300s), Bark/Telegram/webhook completion notifications. See [DESIGN.en.md](DESIGN.en.md).
