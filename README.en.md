# Muse Task Coordinator

Current version v0.6.1 · [Design](DESIGN.en.md) · [中文](README.md) · [API](docs/API.md) · [Architecture](docs/ARCHITECTURE.md) · [Deployment](docs/DEPLOYMENT.md) · [Worker guide](docs/WORKER.en.md) · [VPS guide](docs/VPS.en.md) · [Deploy prompts for Muse](docs/DEPLOY-PROMPT.en.md) · [Examples](docs/EXAMPLES.md)

Automated multi-Muse task dispatch and collaboration: queue + parallel sub-agents + protocol + web board.

## Features
- Task queue: pending/running/done/failed, dependency gating, self-contained context per task
- Parallel dispatch: bounded thread pool, auto-retry, cascading dependency failure
- Collaboration protocol `coordinator/protocol.py`: JSON envelopes task/claim/heartbeat/result
- Worker adapters: Subagent (spawn+poll) / Command (subprocess) / Http (remote collaborator) / Echo
- SQLite persistence with crash resume (running -> pending)
- Web board + collaboration API (claim/message), stdlib only
- Markdown result summary, one-click board export (`/api/export.md` download)
- Event trace: append-only log (created/claimed/retry/done/requeued/deduplicated), `GET /api/events?task_id=&type=&since=`
- Idempotency: `idempotency_key` on task creation and result messages; duplicates apply once (re-create returns 200 + deduplicated)
- Artifact references: results carry `artifacts:[{name,url}]`; large outputs stay external, summary and board link them
- Capability routing: tasks declare `required_capabilities`, workers claim with `--caps research,coding`; claim envelope carries `upstream_results`
- Status APIs: `GET /health` (unauthenticated liveness), `/api/summary` (counts+tasks+Markdown), `/api/state` (one-shot board state)
- Hub deployment: Cloudflare Worker (Durable Object queue) or VPS (systemd+SQLite+nginx), same API, Bearer auth, `worker_client.py` collaborator client

## Collaborate
```bash
curl -X POST localhost:9529/api/claim -d '{"worker":"muse-2"}'
curl -X POST localhost:9529/api/message -d '{"type":"result","task_id":"<id>","worker":"muse-2","ok":true,"result":"..."}'
```

## Deploy a hub
- Cloudflare Worker one-click: [![Deploy to Cloudflare](https://deploy.workers.cloudflare.com/button)](https://deploy.workers.cloudflare.com/?url=https://github.com/jimu2000/muse-task-coordinator/tree/main/cloudflare-worker) (fill in `COORDINATOR_TOKEN` on the setup page; the Durable Object is provisioned automatically. GitHub Actions auto-deploy is also supported, see [docs/WORKER.en.md](docs/WORKER.en.md))
- VPS one-click: `curl -fsSL https://raw.githubusercontent.com/jimu2000/muse-task-coordinator/main/deploy/bootstrap.sh | sudo sh` (installs deps, generates a token, starts the service, health-checks; rerun to update, see [docs/VPS.en.md](docs/VPS.en.md))
- Cloudflare Worker manual: `cloudflare-worker/` (wrangler deploy + secret token; full guide in [docs/WORKER.en.md](docs/WORKER.en.md))
- VPS: `sudo sh deploy/install.sh` (systemd; full guide in [docs/VPS.en.md](docs/VPS.en.md)); or Docker: `cd deploy && cp muse-coordinator.env.example .env && chmod 600 .env` (chmod before writing the token; then edit `.env` and run `docker compose up -d --build`; stdlib-only image, SQLite named volume)
- Backup: `sh deploy/backup_sqlite.sh` (SQLite online backup, 14-day retention); full deployment/backup/security guide in [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md)
- Collaborator: `python3 worker_client.py --hub <hub> --token <token> --worker muse-2 --caps research,coding --command '<agent command>'`
- Orchestrator demo: `MUSE_HUB_URL=<hub> COORDINATOR_TOKEN=<token> python3 orchestrator_demo.py [--wait]` (idempotent DAG, safe to rerun)

## Quick start
```bash
python3 app.py
python3 -m unittest discover -s tests
```

## v0.6.0 FULL-package merge: approval/guardrails/ledgers + docs & deployment
- Merged FULL-package strengths (Python + Worker in sync): `input_required`/`canceled` with approve/cancel/ledger/templates/stalls endpoints, role/expected_output/acceptance/budget task contract, result guardrails (acceptance/50KB/credential patterns), dual ledgers, capability cards (tools/model_tier/cost_level/max_concurrency), stall detection. Python 39/39, Worker 12/12.
- Merged FULL-package documentation/deployment strengths, rewritten for this project's API: `docs/API.md` (CN/EN), `docs/ARCHITECTURE.md`, `docs/DEPLOYMENT.md` (CN/EN), `docs/EXAMPLES.md`, `docs/SOP_TEMPLATES.json` (role/SOP/ledger templates; role/expected_output/acceptance/budget/ledgers are top-level task fields)
- Docker deployment: `deploy/Dockerfile` + `deploy/docker-compose.yml` (python:3.12-slim, `coordinator/server.py` entrypoint, zero third-party deps, SQLite named volume, localhost:9529) and `deploy/backup_sqlite.sh` (stdlib online backup)

## v0.5.0 observability & dedup
Merged from the Node build: event trace, idempotency_key dedup, artifact references, `/health`, `/api/summary`, `/api/events`. Merged from multi-muse-coordinator: board Markdown export, `/api/state`, `orchestrator_demo.py`, capability-based claiming. Python and Worker hubs in sync; tests 26/26 + 5/5.

## v0.4.0 collaboration
Priority claiming, collaborator registry with online status, heartbeat requeue (300s), Bark/Telegram/webhook completion notifications. See [DESIGN.en.md](DESIGN.en.md).
