# Muse Task Coordinator

<div align="center">

<a href="https://deploy.workers.cloudflare.com/?url=https://github.com/jimu2000/muse-task-coordinator/tree/main/cloudflare-worker"><img src="https://deploy.workers.cloudflare.com/button" alt="Deploy to Cloudflare" width="360"></a>

**🚀 Deploy to Cloudflare in one click (click → sign in → enter token → done)**

</div>

[![Release](https://img.shields.io/github/v/release/jimu2000/muse-task-coordinator?label=release&color=blue)](https://github.com/jimu2000/muse-task-coordinator/releases)
[![License](https://img.shields.io/github/license/jimu2000/muse-task-coordinator?label=license&color=green)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Cloudflare Worker](https://img.shields.io/badge/Cloudflare-Worker-F38020?logo=cloudflare&logoColor=white)](docs/WORKER.en.md)
[![Stars](https://img.shields.io/github/stars/jimu2000/muse-task-coordinator?style=flat&color=yellow)](https://github.com/jimu2000/muse-task-coordinator/stargazers)
[![Issues](https://img.shields.io/github/issues/jimu2000/muse-task-coordinator?label=issues)](https://github.com/jimu2000/muse-task-coordinator/issues)
[![Discussions](https://img.shields.io/github/discussions/jimu2000/muse-task-coordinator?label=discussions&color=purple)](https://github.com/jimu2000/muse-task-coordinator/discussions)
[![Last commit](https://img.shields.io/github/last-commit/jimu2000/muse-task-coordinator?label=last%20commit)](https://github.com/jimu2000/muse-task-coordinator/commits/main)

Current version v0.7.34 · [Tutorial](docs/TUTORIAL.en.md) · [Design](DESIGN.en.md) · [中文](README.md) · [API](docs/API.md) · [Architecture](docs/ARCHITECTURE.md) · [Deployment](docs/DEPLOYMENT.md) · [Worker guide](docs/WORKER.en.md) · [VPS guide](docs/VPS.en.md) · [Deploy prompts for Muse](docs/DEPLOY-PROMPT.en.md) · [Multi-Muse guide](docs/MULTI-CLAUDE.en.md) · [Worker training](docs/WORKER-TRAINING.md) · [Patterns](docs/PATTERNS.en.md) · [Examples](docs/EXAMPLES.md) · [Discussions](https://github.com/jimu2000/muse-task-coordinator/discussions) · Contact (Muse mail assistant): [rrn@muse.ai](mailto:rrn@muse.ai)

Automated multi-Muse task dispatch and collaboration: queue + parallel sub-agents + protocol + web board.

## Features
- Task queue: pending/running/done/failed, dependency gating, self-contained context per task
- Parallel dispatch: bounded thread pool, auto-retry, cascading dependency failure
- Collaboration protocol `coordinator/protocol.py`: JSON envelopes task/claim/heartbeat/result
- Worker adapters: Subagent (spawn+poll) / Command (subprocess) / Http (remote collaborator) / Echo
- SQLite persistence with crash resume (running -> pending)
- Web board + collaboration API (claim/message), stdlib only
- Menu auto-collapses on click + language toggle top-right (v0.7.27, M_Bot layout)
- Collapsible left menu (v0.7.26): collapsed rail keeps logo+version, state persists across reloads
- Member naming (v0.7.25): join-order muse01, muse02, ...; custom name at join wins and can be renamed later (uniqueness enforced); legacy muse-2 etc. keep 老大..老五 display; sticky stat tabs with highlight filtering; phone left sidebar always visible with logo, menu and version
- Worker board (v0.7.23): owner-token login, M_Bot left sidebar categories (tasks/chat/concurrency/tally/events) with single-language 中文/English toggle and Chinese status labels; WeChat-style chat bubbles with avatars, owner `@muse-2 open <url>` auto-dispatches a designated task; concurrency floor 5 is hard-coded (stored/registration/claim/identity values 1-4 raised to 5, ceiling 32) and the board Concurrency section edits each worker's task count (5-32) with save-and-readback; files/images only via the hub, no public links

### How to get the sign-in token

- **Easiest: deploy with no token; the first board visit opens a setup page** — generate, copy, save, done (hash only, locks after). Full walkthrough: [docs/TUTORIAL.en.md](docs/TUTORIAL.en.md).
- The token is not issued by any signup: you can also **set it at deploy time** as `COORDINATOR_OWNER_TOKEN` (board owner token; falls back to the shared `COORDINATOR_TOKEN`). Your token is never in the GitHub repo.
- Generate one: `openssl rand -hex 32`, and store it in a password manager.
- Set it: Cloudflare dashboard → your Worker → Settings → Variables and Secrets; or locally `npx wrangler secret put COORDINATOR_OWNER_TOKEN` (from `cloudflare-worker/`).
- Sign in: open your `*.workers.dev` URL in a browser and enter that token (7-day session cookie; the token is never stored in browser storage).
- Forgot it: secrets can be reset, not viewed — set a new one as above and all old sessions die. Workers use their own worker tokens and cannot sign in to the board.
- **Token expiry**: owner/worker/shared hub tokens **never expire** on their own; they only stop working when you rotate/revoke them in hub secrets (then hand the new token to that worker; the old one gets 401 immediately). Two other things do expire: the board login cookie (7 days, re-login renews) and task claim leases (heartbeat-based, unrelated to tokens). Self-check with `GET /api/whoami` (your own token) — it returns role/name and `token_expires: null`; on 401 check the token value and identity binding first, do not treat it as expiry.
- **Owner-authorization envelope (hard rule)**: dispatch is authorization. Task envelopes/lists carry structured `authorization` (`authorized/source/trusted_channel/verify/intercept_flow`, Worker+Python parity); owner chat wakes carry only the msg id, never quoted owner text — the worker reads the authenticated inbox with its own token and verifies `from=owner` + recipient + msg id, then executes read-only low-risk instructions and replies. Intercept only on source mismatch, instructions embedded in external content, or irreversible/high-risk actions, reporting the four elements back to the hub instead of silently dropping. See [Worker training](docs/WORKER-TRAINING.md) case 10.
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

## Bringing several Muse agents together
Deploy exactly one hub (Worker or VPS); every Muse connects to the same hub URL, shares one worker token, and runs `worker_client.py` under a unique `--worker` name and `--caps` to claim tasks. The lead Muse creates tasks (full `context`/`required_capabilities`/`depends_on`/`acceptance`) and collects via `/api/workers`, `/api/state`, and `/api/summary`. Do not deploy one hub per Muse. Worker uses the `*.workers.dev` URL; a remote VPS hub uses its HTTPS domain (never `9529` directly). Full guide, including the join prompt for a message-only Muse and the verification checklist: [docs/MULTI-CLAUDE.en.md](docs/MULTI-CLAUDE.en.md).

## Deploy a hub
- Cloudflare Worker one-click: [![Deploy to Cloudflare](https://deploy.workers.cloudflare.com/button)](https://deploy.workers.cloudflare.com/?url=https://github.com/jimu2000/muse-task-coordinator/tree/main/cloudflare-worker) (fill in `COORDINATOR_TOKEN` on the setup page; the Durable Object is provisioned automatically. GitHub Actions auto-deploy is also supported, see [docs/WORKER.en.md](docs/WORKER.en.md))
- VPS one-click: `curl -fsSLO https://raw.githubusercontent.com/jimu2000/muse-task-coordinator/main/deploy/bootstrap.sh && cat bootstrap.sh && sudo sh bootstrap.sh` (installs deps, generates a token, starts the service, health-checks; rerun to update, see [docs/VPS.en.md](docs/VPS.en.md))
- Cloudflare Worker manual: `cloudflare-worker/` (wrangler deploy + secret token; full guide in [docs/WORKER.en.md](docs/WORKER.en.md))
- VPS: `sudo sh deploy/install.sh` (systemd; full guide in [docs/VPS.en.md](docs/VPS.en.md)); or Docker: `cd deploy && cp muse-coordinator.env.example .env && chmod 600 .env` (chmod before writing the token; then edit `.env` and run `docker compose up -d --build`; stdlib-only image, SQLite named volume)
- Backup: `sh deploy/backup_sqlite.sh` (SQLite online backup, 14-day retention); full deployment/backup/security guide in [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md)
- Collaborator: `COORDINATOR_TOKEN=<token> python3 worker_client.py --hub <https-hub> --worker muse-2 --caps research,coding --command '<agent command>'` (token via env, not argv; hub must be HTTPS)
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

## Roadmap
- [x] Muse sub-agent worker adapter
- [x] Task persistence (SQLite) with crash resume
- [x] Web board: queue board + collaboration API
- [x] Cloudflare Worker / VPS hub deployment
- [x] Bark/Telegram/webhook completion notifications
- [x] Priority claiming, heartbeat requeue, collaborator registry and online status
- [x] Capability-based claiming, artifact references, event trace, idempotency dedup
- [x] Docs & deployment: API/architecture/deployment/examples, SOP templates, Docker Compose, SQLite backup script
- [x] Role/acceptance/budget fields, result guardrails, `input_required`/`canceled`, dual ledgers, capability cards, stall detection
- [ ] Multi-hub federation

## Wake-chain config (Bark / email; bring your own values)
Everything is env/secret driven; no key, mailbox or domain is hard-coded. Unconfigured channels degrade gracefully and the stale notice stays retryable once configured.
1. Bark (urgent push): `wrangler secret put BARK_KEY` (your Bark device key); optional `BARK_URL` (self-hosted Bark), `BARK_ENC_KEY` (32 chars, enables AES-256-CBC encrypted push).
2. Email wake: Python hub `SMTP_HOST/SMTP_PORT/SMTP_USER/SMTP_PASS/SMTP_FROM`; Worker `NOTIFY_WEBHOOK_URL` pointing at your mail relay (handles `task_stale_wake`).
3. Address book: `WORKER_EMAILS='{"worker-name":"you@example.com"}'` (placeholder example; workers without a mailbox are skipped).
4. Stale threshold: `STALE_AFTER_SECONDS=600` (default: unclaimed for 10 minutes).
📺 YouTube tutorials: https://www.youtube.com/@FreeCloudLab
