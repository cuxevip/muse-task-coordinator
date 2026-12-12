# Changelog
## v0.6.0
- Added bilingual installation and usage guides: `docs/WORKER.md` / `docs/WORKER.en.md` (Cloudflare sign-in, configuration, secrets, deployment, verification, worker onboarding, updates/rollback, troubleshooting) and `docs/VPS.md` / `docs/VPS.en.md` (systemd/Docker installation, HTTPS reverse proxy, worker onboarding, backup/restore, updates, troubleshooting); linked from both READMEs.
- Merged FULL-package strengths in code (Python + Worker in sync): `input_required`/`canceled` with approve/cancel/ledger/templates/stalls endpoints, role/expected_output/acceptance/budget contract, result guardrails, dual ledgers, capability-card concurrency, stall detection. Python 39/39, Worker 12/12.
- Docs & deployment (FULL-package strengths merged, rewritten for this project's API): `docs/API.md` (CN/EN, full route/envelope/status/event reference with unimplemented fields marked), `docs/ARCHITECTURE.md` (hub boundaries, single-writer semantics, orchestration patterns), `docs/DEPLOYMENT.md` (CN/EN, Worker/systemd/Docker, backup/restore, security checklist), `docs/EXAMPLES.md`, `docs/SOP_TEMPLATES.json` (role/SOP/ledger convention templates).
- Docker deployment: `deploy/Dockerfile` (python:3.12-slim, non-root, /health healthcheck) + `deploy/docker-compose.yml` (`coordinator/server.py` entrypoint, `DB_PATH=/data/coordinator.db` named volume, 127.0.0.1:9529 only), stdlib-only, no FastAPI.
- `deploy/backup_sqlite.sh`: consistent snapshot via the Python stdlib online backup API, 14-day retention by default.
## v0.5.0
- Merged Node-build strengths: event trace (append-only, `/api/events` by task/type/seq), `idempotency_key` dedup for task creation and result messages, `artifacts` references in results/summary/board, unauthenticated `/health`, JSON `/api/summary`; events and dedup keys persisted in SQLite/DO across restarts.
- Merged multi-muse-coordinator strengths: board Markdown export (`/api/export.md`), one-shot `/api/state`, `orchestrator_demo.py` (idempotent DAG), capability claiming (task `required_capabilities`, worker_client `--caps`, upstream_results in claim envelope).
- Python and Worker hubs in sync. Tests 26/26 + 5/5.
## v0.4.0
- Design docs; priority claiming, collaborator registry, heartbeat requeue, Bark/Telegram/webhook notifications in Python and Worker hubs. Tests 16/16 + 3/3.
## v0.3.0
- Hub deployment: Cloudflare Worker queue API (Durable Object, Bearer auth, board) and VPS deployment (systemd/SQLite/nginx/install script), collaborator client worker_client.py. Python tests 12/12, Worker tests 2/2, live hub verified end to end.
## v0.2.0
- Collaboration: dispatch protocol (task/claim/heartbeat/result), subagent/command/HTTP adapters, SQLite persistence with resume, web board + collaboration API. Tests 10/10.
## v0.1.0
- Skeleton: task queue, parallel dispatch, retry, dependency gating, Markdown summary. Tests 5/5.
