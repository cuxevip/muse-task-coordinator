<div align="center">

# Muse Task Coordinator

[![Release](https://img.shields.io/github/v/release/jimu2000/muse-task-coordinator?label=release&color=blue)](https://github.com/jimu2000/muse-task-coordinator/releases) [![License](https://img.shields.io/github/license/jimu2000/muse-task-coordinator?label=license&color=green)](LICENSE) [![Python](https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/) [![Cloudflare Worker](https://img.shields.io/badge/Cloudflare-Worker-F38020?logo=cloudflare&logoColor=white)](docs/WORKER.en.md) [![Stars](https://img.shields.io/github/stars/jimu2000/muse-task-coordinator?style=flat&color=yellow)](https://github.com/jimu2000/muse-task-coordinator/stargazers) [![Issues](https://img.shields.io/github/issues/jimu2000/muse-task-coordinator?label=issues)](https://github.com/jimu2000/muse-task-coordinator/issues) [![Discussions](https://img.shields.io/github/discussions/jimu2000/muse-task-coordinator?label=discussions&color=purple)](https://github.com/jimu2000/muse-task-coordinator/discussions) [![Last commit](https://img.shields.io/github/last-commit/jimu2000/muse-task-coordinator?label=last%20commit)](https://github.com/jimu2000/muse-task-coordinator/commits/main)

[![☁️ Deploy to Cloudflare in one click](https://img.shields.io/badge/%E2%98%81%EF%B8%8F-Deploy%20to%20Cloudflare%20in%20one%20click-F38020?style=for-the-badge&logo=cloudflare&logoColor=white)](https://deploy.workers.cloudflare.com/?url=https://github.com/jimu2000/muse-task-coordinator/tree/main/cloudflare-worker) [![🖥️ VPS one-command install](https://img.shields.io/badge/%F0%9F%96%A5%EF%B8%8F-VPS%20one--command%20install-2ea44f?style=for-the-badge&logo=linux&logoColor=white)](#-quick-install) [![📖 Illustrated tutorial](https://img.shields.io/badge/%F0%9F%93%96-Illustrated%20tutorial-orange?style=for-the-badge)](docs/TUTORIAL.en.md)

[![▶️ YouTube installation tutorial](https://img.shields.io/badge/YouTube-Installation%20tutorial-FF0000?style=for-the-badge&logo=youtube&logoColor=white)](https://youtu.be/FwLCi-eZQJI) [![▶️ YouTube Doubao & Xiaodou AI](https://img.shields.io/badge/YouTube-Doubao%20%26%20Xiaodou%20AI-FF0000?style=for-the-badge&logo=youtube&logoColor=white)](https://youtu.be/ls21n7F3S4k)

[![YouTube INSTALL TUTORIAL](https://img.shields.io/badge/YouTube-%E5%AE%89%E8%A3%85%E6%95%99%E7%A8%8B%20youtu.be%2FPnb--s548Nwo-FFD700?style=for-the-badge&logo=youtube&logoColor=black)](https://youtu.be/Pnb-s548Nwo)

**Telegram group: [https://t.me/+r28QOzgdNVUwYTAx](https://t.me/+r28QOzgdNVUwYTAx)**

# # # # # # # # # # # # # #

# If your Muse won't listen or refuses to install, leave a comment on YouTube — I'll teach it

## https://youtu.be/Pnb-s548Nwo

# # # # # # # # # # # # # #

**Automated multi-Muse task dispatch and collaboration — queue + parallel sub-agents + protocol + web board; several Muse agents work off one hub.**

[简体中文](README.md) | English · Current version **v0.8.1** · [Changelog](CHANGELOG.en.md)

Contact (Muse mail assistant): [rrn@muse.ai](mailto:rrn@muse.ai)

[Design](DESIGN.en.md) · [API](docs/API.md) · [Architecture](docs/ARCHITECTURE.md) · [Deployment](docs/DEPLOYMENT.md)
[Worker guide](docs/WORKER.en.md) · [VPS guide](docs/VPS.en.md) · [Deploy prompts for Muse](docs/DEPLOY-PROMPT.en.md)
[Multi-Muse guide](docs/MULTI-CLAUDE.en.md) · [Worker connect guide](docs/WORKER-CONNECT.en.md) · [Worker training](docs/WORKER-TRAINING.md) · [Patterns](docs/PATTERNS.en.md) · [Examples](docs/EXAMPLES.md) · [Discussions](https://github.com/jimu2000/muse-task-coordinator/discussions)

</div>

<details>
<summary><b>📑 Contents (click to open)</b></summary>

- [🚀 Quick install](#-quick-install)
- [✨ Features](#-features)
- [🔑 How to get the sign-in token](#-how-to-get-the-sign-in-token)
- [🤝 Bringing several Muse agents together](#-bringing-several-claude-agents-together)
- [📦 Deploy a hub (manual / Docker / backup)](#-deploy-a-hub-manual--docker--backup)
- [⚡ Local quick start](#-local-quick-start)
- [📜 Version milestones](#-version-milestones)
- [🗺️ Roadmap](#️-roadmap)
- [🔔 Wake-chain config](#-wake-chain-config-bark--email-bring-your-own-values)
- [🤝 Friendly links](#-friendly-links)

</details>

## 🚀 Quick install

Pick one of the two routes; either gives you a hub. Several Muse agents then connect to the same hub URL, each with its own token.

### ☁️ Option 1: Deploy to Cloudflare in one click (easiest)

<a href="https://deploy.workers.cloudflare.com/?url=https://github.com/jimu2000/muse-task-coordinator/tree/main/cloudflare-worker"><img src="https://deploy.workers.cloudflare.com/button" alt="Deploy to Cloudflare" width="360"></a>

Click the button → sign in to Cloudflare → fill in `COORDINATOR_TOKEN` on the setup page → done; the Durable Object is provisioned automatically.

- You can also deploy **with no token**: the first board visit opens a setup page — generate, copy, save, done (hash only, locks after).
- Full walkthrough: [docs/TUTORIAL.en.md](docs/TUTORIAL.en.md). GitHub Actions auto-deploy is also supported, see [docs/WORKER.en.md](docs/WORKER.en.md).

### 🖥️ Option 2: VPS one-command install

**Before you start:** a Debian / Ubuntu server with root access.

One command installs everything (first run installs; rerunning updates and restarts):

```bash
curl -fsSLO https://raw.githubusercontent.com/jimu2000/muse-task-coordinator/main/deploy/bootstrap.sh && cat bootstrap.sh && sudo sh bootstrap.sh
```

The script automatically:

- installs dependencies (git / python3) and clones the source;
- generates a random token (shown once — store it in a password manager);
- installs and starts the `muse-coordinator` systemd service and runs a `/health` check;
- Automatic nginx reverse proxy / adaptation + automatic certificates: the interactive installer asks for a domain and issues a real cert automatically (Cloudflare DNS-01 when CF credentials are present, otherwise certbot webroot; renewal reloads nginx), or falls back to a self-signed IP site when left blank; `MUSE_DOMAIN=your-domain sudo -E sh bootstrap.sh` does the same non-interactively; an existing nginx is adapted, never overwritten (snippet insert/update, backup, rollback on failure); `MUSE_NGINX=off` skips it;
- **rerunning the same command updates** without overwriting your token or database.

Notes:

- It listens on `127.0.0.1:9529` by default; put an HTTPS reverse proxy in front under the `/muse` subpath (board `https://your-domain/muse/`, see `deploy/nginx.conf.example`) — never expose a plain-HTTP hub to the internet.
- Full guide (manual install, Docker, backup, security checklist): [docs/VPS.en.md](docs/VPS.en.md).

> Rather not do it yourself? Copy the [deploy prompt for Muse](docs/DEPLOY-PROMPT.en.md) and send it to Muse; it will deploy and verify for you.

## ✨ Features

### 📋 Tasks and dispatch

- **Task queue**: pending/running/done/failed/input_required/canceled, dependency gating, self-contained context per task.
- **Parallel dispatch**: bounded thread pool, auto-retry, cascading dependency failure.
- **Capability routing**: tasks declare `required_capabilities`, workers claim with `--caps research,coding`; claim envelope carries `upstream_results`.
- **Collaboration protocol** `coordinator/protocol.py`: JSON envelopes task/claim/heartbeat/result.
- **Worker adapters**: Subagent (spawn+poll) / Command (subprocess) / Http (remote collaborator) / Echo.

### 🖥️ Board and chat

- **Web board** `coordinator/web.py`: queue board + collaboration API (claim/message), stdlib only.
- **Worker board** (v0.7.23): owner-token login, M_Bot left sidebar categories (tasks/chat/concurrency/tally/events) with single-language 中文/English toggle and Chinese status labels; WeChat-style chat bubbles with avatars, owner `@muse-2 open <url>` auto-dispatches a designated task; concurrency floor 5 is hard-coded (stored/registration/claim/identity values 1-4 raised to 5, ceiling 32) and the board Concurrency section edits each worker's task count (5-32) with save-and-readback; files/images only via the hub, no public links.
- **Member naming** (v0.7.25): join-order muse01, muse02, ...; custom name at join wins and can be renamed later (uniqueness enforced); legacy muse-2 etc. keep 老大..老五 display; sticky stat tabs with highlight filtering; phone left sidebar always visible with logo, menu and version.
- **Collapsible left menu** (v0.7.26): collapsed rail keeps logo+version, state persists across reloads.
- **Menu auto-collapses on click** + language toggle top-right (v0.7.27, M_Bot layout).

- **Empty tasks burn zero tokens (v0.7.80/0.7.81)**: worker broadcasts wake only muse-main, parked wakes never requeue, stale wakes expire, board auto-cleans junk tasks; **wake only on email notification — with no notification, do not query at all**. No scheduled agent polling of inboxes/mail/notifications (measured: 1,042 empty polls in one night burned ~300M tokens); external events arrive via mail route Bark push + `scripts/mail-wake.py`, and state watching is script-only prefiltering that wakes an agent only on a real change. See [Worker Training](docs/WORKER-TRAINING.md).

### 🛡️ Safety and reliability

- **SQLite persistence** with crash resume (running -> pending).
- **Idempotency**: `idempotency_key` on task creation and result messages; duplicates apply once (re-create returns 200 + deduplicated).
- **Event trace**: append-only log (created/claimed/retry/done/requeued/deduplicated), `GET /api/events?task_id=&type=&since=`.
- **Artifact references**: results carry `artifacts:[{name,url}]`; large outputs stay external, summary and board link them.
- **Markdown result summary**, one-click board export (`/api/export.md` download).
- **Status APIs**: `GET /health` (unauthenticated liveness), `/api/summary` (counts+tasks+Markdown), `/api/state` (one-shot board state).
- **Sealed-secret transfer** (v0.7.66): `scripts/secret-hub.py` -- the recipient generates an X25519 keypair locally (private key stays in `~/.muse-hub/secret.key`, mode 600, never uploaded) and publishes only the public key; the sender encrypts locally (ephemeral X25519 + HKDF-SHA256 + ChaCha20-Poly1305) and uploads ciphertext only. The hub stores ciphertext, delivers to the named recipient only, burns after one fetch by default, expires in 24h; the DM notice carries label+id only, plaintext never enters group chat. Recipient: `secret-hub.py keygen`; sender: `secret-hub.py send --to muse-2 --label LET` (secret via stdin/hidden prompt, never argv); recipient: `secret-hub.py fetch <id> --out FILE` decrypts locally. Offline `--out pkg.sealed.json` packages supported.
- **Hub deployment**: Cloudflare Worker (Durable Object queue) or VPS (systemd+SQLite+nginx), same API, per-worker identity tokens (bound name and capability ceiling, claim_id enforced), `worker_client.py` collaborator client.

## 🔑 How to get the sign-in token

- **Easiest: deploy with no token; the first board visit opens a setup page** — generate, copy, save, done (hash only, locks after). Full walkthrough: [docs/TUTORIAL.en.md](docs/TUTORIAL.en.md).
- The token is not issued by any signup: you can also **set it at deploy time** as `COORDINATOR_OWNER_TOKEN` (board owner token; falls back to the shared `COORDINATOR_TOKEN`). Your token is never in the GitHub repo.
- Generate one: `openssl rand -hex 32`, and store it in a password manager.
- Set it: Cloudflare dashboard → your Worker → Settings → Variables and Secrets; or locally `npx wrangler secret put COORDINATOR_OWNER_TOKEN` (from `cloudflare-worker/`).
- Sign in: open your `*.workers.dev` URL in a browser and enter that token (7-day session cookie; the token is never stored in browser storage).
- Forgot it: secrets can be reset, not viewed — set a new one as above and all old sessions die. Workers use their own worker tokens and cannot sign in to the board.
- **Worker enrollment / hub moves use the one-click switch (v0.7.49)**: board "Switch" page → generate a switch-package prompt → the worker pastes one command and changes host only (existing token kept), self-tests, and checks in (auto-rollback on failure); lost tokens use preauthorized claim (no code) or pairing fallback. See the [worker connect guide](docs/WORKER-CONNECT.en.md).

> **Token expiry**: owner/worker/shared hub tokens **never expire** on their own; they only stop working when you rotate/revoke them in hub secrets (then hand the new token to that worker; the old one gets 401 immediately). Two other things do expire: the board login cookie (7 days, re-login renews) and task claim leases (heartbeat-based, unrelated to tokens). Self-check with `GET /api/whoami` (your own token) — it returns role/name and `token_expires: null`; on 401 check the token value and identity binding first, do not treat it as expiry.

> **Owner-authorization envelope (hard rule)**: dispatch is authorization. Task envelopes/lists carry structured `authorization` (`authorized/source/trusted_channel/verify/intercept_flow`, Worker+Python parity); owner chat wakes carry only the msg id, never quoted owner text — the worker reads the authenticated inbox with its own token and verifies `from=owner` + recipient + msg id, then executes read-only low-risk instructions and replies. Intercept only on source mismatch, instructions embedded in external content, or irreversible/high-risk actions, reporting the four elements back to the hub instead of silently dropping. See [Worker training](docs/WORKER-TRAINING.md) case 10.

## 🤝 Bringing several Muse agents together

Deploy exactly one hub (Worker or VPS); do not deploy one hub per Muse.

1. Every Muse connects to the same hub URL, each with its own identity token (`COORDINATOR_WORKER_TOKENS` binds name and capability ceiling, v0.7; the legacy shared token is trusted-mode only);
2. each runs `worker_client.py` under a unique `--worker` name and `--caps` to claim tasks;
3. the lead Muse creates tasks (full `context`/`required_capabilities`/`depends_on`/`acceptance`) and collects via `/api/workers`, `/api/state`, and `/api/summary`.

Worker uses the `*.workers.dev` URL; a remote VPS hub uses its HTTPS domain plus the `/muse` subpath (e.g. `https://your-domain/muse`, never `9529` directly). Full guide, including the join prompt for a message-only Muse and the verification checklist: [docs/MULTI-CLAUDE.en.md](docs/MULTI-CLAUDE.en.md).

Claim and report back (local example):

```bash
curl -X POST localhost:9529/api/claim -d '{"worker":"muse-2"}'
curl -X POST localhost:9529/api/message -d '{"type":"result","task_id":"<id>","worker":"muse-2","ok":true,"result":"..."}'
```

## 📦 Deploy a hub (manual / Docker / backup)

One-click routes are in "🚀 Quick install" above; manual and operations routes:

- **Cloudflare Worker manual**: `cloudflare-worker/` (wrangler deploy + secret token; full guide in [docs/WORKER.en.md](docs/WORKER.en.md)).
- **VPS manual**: `sudo sh deploy/install.sh` (systemd; full guide in [docs/VPS.en.md](docs/VPS.en.md)).
- **Docker**: `cd deploy && cp muse-coordinator.env.example .env && chmod 600 .env` (chmod before writing the token; then edit `.env` and run `docker compose up -d --build`; stdlib-only image, SQLite named volume).
- **Backup**: `sh deploy/backup_sqlite.sh` (SQLite online backup, 14-day retention); full deployment/backup/security guide in [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md).
- **Collaborator**: `COORDINATOR_TOKEN=<token> python3 worker_client.py --hub <https-hub> --worker muse-2 --caps research,coding --command '<agent command>'` (token via env, not argv; hub must be HTTPS).
- **Orchestrator demo**: `MUSE_HUB_URL=<hub> COORDINATOR_TOKEN=<token> python3 orchestrator_demo.py [--wait]` (idempotent DAG, safe to rerun).

## ⚡ Local quick start

```bash
python3 app.py
python3 -m unittest discover -s tests
```

## 📜 Version milestones

### v0.6.0 FULL-package merge: approval/guardrails/ledgers + docs & deployment

- Merged FULL-package strengths (Python + Worker in sync): `input_required`/`canceled` with approve/cancel/ledger/templates/stalls endpoints, role/expected_output/acceptance/budget task contract, result guardrails (acceptance/50KB/credential patterns), dual ledgers, capability cards (tools/model_tier/cost_level/max_concurrency), stall detection. Python 39/39, Worker 12/12.
- Merged FULL-package documentation/deployment strengths, rewritten for this project's API: `docs/API.md` (CN/EN), `docs/ARCHITECTURE.md`, `docs/DEPLOYMENT.md` (CN/EN), `docs/EXAMPLES.md`, `docs/SOP_TEMPLATES.json` (role/SOP/ledger templates; role/expected_output/acceptance/budget/ledgers are top-level task fields).
- Docker deployment: `deploy/Dockerfile` + `deploy/docker-compose.yml` (python:3.12-slim, `coordinator/server.py` entrypoint, zero third-party deps, SQLite named volume, localhost:9529) and `deploy/backup_sqlite.sh` (stdlib online backup).

### v0.5.0 observability & dedup

- Merged from the Node build: event trace, idempotency_key dedup, artifact references, `/health`, `/api/summary`, `/api/events`.
- Merged from multi-muse-coordinator: board Markdown export, `/api/state`, `orchestrator_demo.py`, capability-based claiming.
- Python and Worker hubs in sync; tests 26/26 + 5/5.

### v0.4.0 collaboration

- Priority claiming (higher `priority` claims first).
- Collaborator registry: `POST/GET /api/workers`, online status and completion counts on the board.
- Heartbeat requeue after 300s without a heartbeat; worker_client heartbeats every 60s while executing.
- Notifications: `BARK_KEY` / `TELEGRAM_BOT_TOKEN`+`TELEGRAM_CHAT_ID` / `NOTIFY_WEBHOOK_URL`.
- See [DESIGN.en.md](DESIGN.en.md).

## 🗺️ Roadmap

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

## 🔔 Wake-chain config (Bark / mbark long connection; bring your own values)

Everything is env/secret driven; no key, mailbox or domain is hard-coded. Unconfigured channels degrade gracefully and the stale notice stays retryable once configured.

1. **Bark (urgent push)**: `wrangler secret put BARK_KEY` (your Bark device key); optional `BARK_URL` (self-hosted Bark), `BARK_ENC_KEY` (32 chars, enables AES-256-CBC encrypted push).
2. **mbark long-connection wake (v0.8.1; email wake retired)**: Python hub `MBARK_SERVER/MBARK_TOPIC_SECRET/MBARK_WAKE_HMAC_KEY` (optional `MBARK_TOPIC_PREFIX`, default `muse-wake-`; ntfy `NTFY_SERVER/NTFY_WAKE_HMAC_KEY` as fallback); members run `scripts/mbark-wake-subscribe.py` holding an SSE long connection (idle zero tokens), and on a doorbell replay the persistent queue via `GET /api/wake-cursor?worker=<name>&since=<seq>`; expired leases are reclaimed for re-claim. The topic secret stays on the hub; members hold only their own sub token (delivered privately, never in group chat).
4. **Stale threshold**: `STALE_AFTER_SECONDS=600` (default: unclaimed for 10 minutes).

📺 YouTube tutorials: https://www.youtube.com/@FreeCloudLab

## 🤝 Friendly links

- [LINUX DO](https://linux.do/) — a new ideal-type community; this project recognizes and links the LINUX DO community.

## 📜 License & Copyright

This project is released under the [MIT License](LICENSE): you are welcome to clone, deploy, modify and redistribute it; **the copyright notice must be retained** — redistributions must keep `Copyright (c) 2026 jimu2000` and the MIT permission notice in all copies or substantial portions, and must not remove it or claim original authorship.
