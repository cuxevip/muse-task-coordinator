# VPS Installation and Usage Guide

[中文](VPS.md) · [Deployment overview](DEPLOYMENT.md) · [API](API.md) · [Worker guide](WORKER.en.md) · [Multi-Muse guide](MULTI-CLAUDE.en.md)

The VPS edition exposes the same API as the Cloudflare Worker edition and suits self-hosted data, private-network deployment, or full control over backups. The hub is a Python standard-library program with zero third-party dependencies; SQLite stores the queue. Choose one production setup:

- **systemd**: install directly on a Debian/Ubuntu VPS and run as a system user.
- **Docker Compose**: run in a container with SQLite on a named volume.

Both bind to `127.0.0.1:9529` on the host by default. Put an HTTPS reverse proxy in front for external access; never expose a tokenless or plain-HTTP hub to the internet. All values below are placeholders — never commit real tokens, domains, or IPs.

## 1. Prerequisites

- A Debian/Ubuntu VPS with `sudo` access.
- Python 3.12+ for the systemd setup (matching the README badge and the Docker image; the credential scan's possessive quantifiers alone need 3.11+); `deploy/install.sh` checks the interpreter the systemd `ExecStart` actually uses before replacing any program files, and aborts leaving the old service untouched if it is too old. Docker needs Docker Engine with the Compose plugin.
- A domain pointing at the VPS and an HTTPS certificate if the hub must be reachable externally.

```bash
git clone https://github.com/jimu2000/muse-task-coordinator.git
cd muse-task-coordinator
python3 -m unittest discover -s tests
```

## 2. Option A: systemd installation

### One-click automatic deployment (recommended)

Prefer not to run commands yourself? Copy a [one-click deploy prompt for Muse](DEPLOY-PROMPT.en.md) and send it to Muse; it will deploy and verify for you.

One command as root on the VPS: installs git/python3, clones the source, generates a random token (shown once; save it in your password manager), installs and starts the systemd service, and health-checks it. Rerunning the same command updates in place; the existing token and database are kept:

```bash
curl -fsSLO https://raw.githubusercontent.com/jimu2000/muse-task-coordinator/main/deploy/bootstrap.sh && cat bootstrap.sh && sudo sh bootstrap.sh
```


You can also preset your own token via the COORDINATOR_TOKEN environment variable when running the command (never commit it). Sources are `deploy/bootstrap.sh` + `deploy/install.sh`; download and review first if you dislike piping to a shell. Then verify as below and put an HTTPS reverse proxy in front.

### Manual install


Run the installer from the repository root:

```bash
sudo sh deploy/install.sh
```

The script:

- creates the `coordinator` system user with a nologin shell;
- copies `coordinator/`, `worker_client.py`, and `app.py` to `/opt/muse-task-coordinator/`;
- on first install, copies the example config to `/etc/muse-coordinator.env` with mode `600` and generates a random token (shown once) if it is empty or still a placeholder; an existing real token is kept;
- installs, enables, and starts the `muse-coordinator` systemd service, then health-checks `/health`.

Generate a long random token, save it in your password manager, and edit the config:

```bash
openssl rand -hex 32   # example only; never paste the output into chat or Git
sudoedit /etc/muse-coordinator.env
sudo chmod 600 /etc/muse-coordinator.env
```

Example config (replace the placeholder with your token):

```ini
HOST=127.0.0.1
PORT=9529
DB_PATH=/opt/muse-task-coordinator/data/coordinator.db
COORDINATOR_TOKEN=<your-random-token>
```

Optional notification variables go in the same file: `BARK_KEY`, `TELEGRAM_BOT_TOKEN` + `TELEGRAM_CHAT_ID`, and `NOTIFY_WEBHOOK_URL`. Treat them as secrets and never commit them. The notification webhook never follows redirects (a 3xx is not delivery and the body is never re-sent to a redirect target): `NOTIFY_WEBHOOK_URL` must be the final address that directly accepts the POST and answers 2xx; when switching receivers, point it at the new final address first, then resend with `retry-notifications` -- never rely on the old address redirecting.

Start and verify:

```bash
sudo systemctl restart muse-coordinator
sudo systemctl status muse-coordinator --no-pager
curl http://127.0.0.1:9529/health

read -rsp 'Coordinator token: ' COORDINATOR_TOKEN; echo; export COORDINATOR_TOKEN
curl -H "Authorization: Bearer $COORDINATOR_TOKEN" http://127.0.0.1:9529/api/tasks
```

Day-to-day commands:

```bash
sudo systemctl restart muse-coordinator
sudo journalctl -u muse-coordinator -f
sudo systemctl stop muse-coordinator
```

The service runs as `coordinator` with hardening such as `NoNewPrivileges`, `ProtectSystem=strict`, and `PrivateTmp`; only `/opt/muse-task-coordinator` is writable. After a restart, tasks that were `running` return to `pending` for re-claiming.

## 3. Option B: Docker Compose installation

```bash
cd deploy
cp muse-coordinator.env.example .env
chmod 600 .env
# Then edit .env and replace COORDINATOR_TOKEN with a long random token; never commit .env
docker compose up -d --build
docker compose ps
curl http://127.0.0.1:9529/health
```

Notes:

- Run `chmod 600 .env` before writing the token so it never sits in a loosely permissioned file.
- The image is based on `python:3.12-slim`, entrypoint `python3 -m coordinator.server`, runs as non-root, and has zero third-party dependencies.
- Inside the container it listens on `0.0.0.0:9529`, but Compose publishes only host `127.0.0.1:9529`. SQLite lives at `/data/coordinator.db` on the `coordinator-data` named volume.
- Notification variables use the same names as the systemd setup and go in `.env`.

Day-to-day commands (from `deploy/`):

```bash
docker compose logs -f coordinator
docker compose restart coordinator
docker compose down        # stops containers; the named volume is kept
```

Do not use `docker compose down -v` unless you intend to delete the SQLite volume.

## 4. External access: HTTPS reverse proxy

The hub listens on localhost only. For workers on other networks, terminate HTTPS in nginx or another reverse proxy. The example in `deploy/nginx.conf.example` is:

```nginx
server {
    listen 443 ssl;
    server_name coordinator.example.com;
    ssl_certificate     /etc/letsencrypt/live/coordinator.example.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/coordinator.example.com/privkey.pem;
    location = /muse { return 301 /muse/; }
    location /muse/ {
        proxy_pass http://127.0.0.1:9529/;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header X-Forwarded-Prefix /muse;
        proxy_set_header Accept-Encoding "";
        proxy_redirect / /muse/;
        sub_filter_once off;
        sub_filter '"/api/' '"/muse/api/';
        sub_filter '"/task/' '"/muse/task/';
        sub_filter '"/logout"' '"/muse/logout"';
        sub_filter '"/login"' '"/muse/login"';
        sub_filter 'action=/logout' 'action=/muse/logout';
        sub_filter 'action=/login' 'action=/muse/login';
        sub_filter 'action=/setup' 'action=/muse/setup';
    }
}
```

Replace the domain and certificate paths with your own, test the nginx config, then reload. The firewall should expose only SSH and HTTPS — do not open `9529` publicly. The board is as sensitive as the API; never put the token in a URL, and add separate access control for long-lived browser access.

**Automatic reverse proxy / adaptation (recommended)**: the one-click install (bootstrap) runs `deploy/nginx-auto.sh` automatically afterwards. No nginx: it installs nginx and generates the `/muse/` proxy. Nginx already present: it never reinstalls or overwrites existing sites -- if the target domain already has a server block, the proxy snippet include is inserted/updated into that block, otherwise a standalone site file is created; edits are backed up with a timestamp and rolled back automatically when `nginx -t` fails. Install with a domain:

```bash
MUSE_DOMAIN=hub.example.com sudo -E sh bootstrap.sh
# or afterwards: MUSE_DOMAIN=hub.example.com sudo -E sh deploy/nginx-auto.sh
```

Options: `MUSE_DOMAIN` public domain (unset: snippet only, with instructions), `MUSE_PATH` subpath (default `/muse`), `MUSE_EMAIL` certbot email, `MUSE_NGINX=off` to skip, `MUSE_CERTBOT=off` to skip automatic certificates. With a domain and no certificate it tries certbot automatically; failure does not abort the install and prints manual steps. Reruns are idempotent.

## 5. Create tasks and connect workers

```bash
export HUB='https://coordinator.example.com/muse'
read -rsp 'Coordinator token: ' COORDINATOR_TOKEN; echo; export COORDINATOR_TOKEN

curl -H "Authorization: Bearer $COORDINATOR_TOKEN" -H 'Content-Type: application/json' \
  -X POST "$HUB/api/tasks" \
  -d '{"title":"Research","prompt":"Collect sources and summarize","context":"Background and acceptance criteria","priority":10}'
```

Workers run the client from any machine with `worker_client.py` and Python 3:

```bash
python3 worker_client.py \
  --hub "$HUB" \
  \
  --worker muse-2 \
  --caps research,coding \
  --tools git,web \
  --max-concurrency 1 \
  --command '<agent command>'
```

- The client registers its capability card, claims tasks, heartbeats every 60 seconds, and posts results. Test with `--once` first.
- The command receives the task envelope JSON on stdin; stdout becomes the result. A non-zero exit posts a failure and triggers retries.
- Stdout of the form `{"result":"...","artifacts":[{"name":"Report","url":"https://example.com/report"}]}` attaches artifact references. Exit code 0 does not attest acceptance: a task with `acceptance` needs `"acceptance_passed":true` in the command's JSON output, or `--attest-acceptance` when the operator asserts the command itself verifies the criteria.
- Only run trusted commands; a capability declaration is not a sandbox or proof of permission.
- See [API.md](API.md) for all fields, states, and errors.

### Bringing several Muse agents onto this VPS hub

Gathering works identically for the systemd and Docker installs: every Muse connects to the same hub with the same `COORDINATOR_TOKEN`, each under a unique name — do not install one hub per Muse. Only the URL differs: only a Muse on the same host may use `http://127.0.0.1:9529`; a Muse on any other machine (including the private network) must use the HTTPS reverse-proxy domain from section 4 (e.g. `https://coordinator.example.com/muse`) — never `9529` directly and never the token over plain HTTP.

```bash
export HUB='https://coordinator.example.com/muse'   # remote Muse: HTTPS domain; same host: http://127.0.0.1:9529
# Muse 1 (research): --worker muse-research --caps research,web
# Muse 2 (coding):   --worker muse-coder    --caps coding,testing
# Muse 3 (review):   --worker muse-reviewer --caps review,security
python3 worker_client.py --hub "$HUB" \
  --worker muse-coder --caps coding,testing --max-concurrency 1 \
  --command '<agent command>'
```

The lead Muse splits work via `POST /api/tasks` (full `context`, `required_capabilities`, `depends_on`, `acceptance`); each Muse claims by capability, heartbeats, and reports back; the lead collects via `/api/workers`, `/api/state`, and `/api/summary`. For a Muse that can only send messages (no resident process), the API join prompt, gathering checklist, and troubleshooting are in [MULTI-CLAUDE.en.md](MULTI-CLAUDE.en.md).

Orchestrator demo:

```bash
MUSE_HUB_URL="$HUB" COORDINATOR_TOKEN="$TOKEN" python3 orchestrator_demo.py --wait
```

## 6. Backup and restore

Use the online backup script; never copy the live `.db` file while the service is running:

```bash
# systemd setup (defaults to /opt/muse-task-coordinator/data/coordinator.db)
sudo sh deploy/backup_sqlite.sh

# Docker setup: back up inside the container, then copy the
# snapshot out. One && chain handling ONLY this run's snapshot:
# capture the filename the backup script prints (a failed backup
# stops the chain -- an older in-volume snapshot can never pose
# as this run's), copy just that file, require the in-volume
# source and host copy sha256 to match, and only then delete
# that one in-volume file -- a snapshot a concurrent backup
# publishes after the copy is never in the deletion set, and
# any failure keeps the in-volume snapshot.
backup_out=$(docker compose -f deploy/docker-compose.yml exec -T \
  -e DB_PATH=/data/coordinator.db -e BACKUP_DIR=/data/backups \
  coordinator sh -s < deploy/backup_sqlite.sh) && \
snapshot=${backup_out##*/} && \
case "$snapshot" in coordinator-*.db) ;; *) \
  echo "unexpected backup name: $snapshot" >&2; false;; esac && \
case "$snapshot" in *[!A-Za-z0-9._-]*) false;; *) true;; esac && \
mkdir -p muse-coordinator-backups && \
chmod 700 muse-coordinator-backups && \
docker compose -f deploy/docker-compose.yml cp \
  "coordinator:/data/backups/$snapshot" \
  "./muse-coordinator-backups/$snapshot" && \
src_hash=$(docker compose -f deploy/docker-compose.yml exec -T \
  coordinator sh -c 'test ! -L /data/backups && test ! -L "$1" \
  && sha256sum "$1"' sh "/data/backups/$snapshot") && \
dst_hash=$(sha256sum "./muse-coordinator-backups/$snapshot") && \
test "${src_hash%% *}" = "${dst_hash%% *}" && \
docker compose -f deploy/docker-compose.yml exec -T coordinator \
  sh -c 'test ! -L /data/backups && rm -f "$1"' \
  sh "/data/backups/$snapshot"
```

The script uses Python's stdlib online backup API for a consistent snapshot, keeps 14 days by default (`BACKUP_KEEP_DAYS` adjusts this), and tightens backup permissions. Schedule it daily with cron or a systemd timer and copy backups off-host; a backup that only exists on the same machine is not a backup. Backups contain all task content: `chmod 700 muse-coordinator-backups` right after copying out, encrypt with `age`/`gpg` before off-host sync, and do not leave plaintext backups in the service-writable volume.

Restore only while stopped, then restore ownership and mode `600` and remove stale `-wal`/`-shm`/`-journal` sidecars. Full systemd and Docker restore commands are in [DEPLOYMENT.md](DEPLOYMENT.md). Back up before upgrades and rehearse a restore at least once.

## 7. Updates, rollback, and token rotation

Back up first, then pull and test:

```bash
git pull
python3 -m unittest discover -s tests
```

- systemd: re-run `sudo sh deploy/install.sh` to refresh program files (an existing `/etc/muse-coordinator.env` is preserved), then `sudo systemctl restart muse-coordinator` and check `/health`. The installer resets ownership of the program directory to `coordinator`; the database stays in place.
- Docker: run `docker compose up -d --build` from `deploy/` to rebuild and restart; volume data is preserved. Then check `/health` and the logs.
- Token rotation: replace `COORDINATOR_TOKEN` in the env file with a new random value, then update every worker; allow a short cutover window. For systemd, `sudo systemctl restart muse-coordinator` applies it. For Docker you must recreate the container from `deploy/` with `docker compose up -d --force-recreate coordinator` — `docker compose restart` does not refresh the container environment, so the old token would keep working. Verify afterwards: the old token gets `401` on `/api/tasks`, the new one gets `200`.

### Rollback/downgrade preconditions: archived creation keys and shared-token rotation

The Python/SQLite hub follows the same rule as the Worker hub: code predating archive deduplicates creation against the active set alone and cannot see archived tasks or their creation idempotency keys; after a downgrade, replaying the creation key of a still-archived task makes the old code create a duplicate. And once independent identities are enabled, the old shared token is invalid even while it remains in the env file — but code predating independent identities accepts it again, so downgrading with the env preserved silently restores a revoked collaborator's access. Before rolling back to such a version, satisfy this checklist and re-verify every item before starting the old code or resuming writes:

1. Make sure an owner token works first: if independent identities (`COORDINATOR_WORKER_TOKENS`) are configured but `COORDINATOR_OWNER_TOKEN` is not, set an owner token different from the shared and every worker token (>=32 random chars), restart the service, and confirm it passes `POST /api/maintenance/rollback-payloads` authorization -- otherwise the shared token is already dead (`401`) and worker tokens get `403` on maintenance routes, so the step-2 inventory cannot run. Pause creators, workers, and all writes, and wait for every already-issued request to finish; take an online backup per section 6 and record the current version and backup location.
2. Inventory read-only with the owner token (`POST /api/maintenance/rollback-payloads`, `{}`; it reaps no lease and sends nothing -- never enumerate through the lease-reaping `GET /api/tasks`): the report compares **every** carrier in the active and archived sets grouped by bare creation key, listing task ids only -- never echo or distribute the raw keys. Two classes: `archived_create_key_*` lists ONLY carrier-less, conflict-free archived keys (missing; a replay duplicates the task), and `create_key_conflict_*` lists same-key different-task conflicts -- one bare key carried by different tasks, archived/active, archived/archived, and **active/active** all count (inventory active/active conflicts even when nothing is archived: old code indexes by bare key alone, so a replay may return the other task); conflict carriers are listed only as conflicts, never double-listed as archived keys, and a standing conflict keeps `safe_to_rollback=false`. The report also lists `pending_notification_task_ids` (active `done`/`failed` tasks whose terminal notification is still undelivered, oldest first): record this list before downgrading, then resend via `POST /api/maintenance/retry-notifications` in non-overlapping `task_ids` batches sized to the per-invocation external-subrequest limit (Workers Free: at most 50 per batch, smaller for headroom; batch and verify the same way on the Python hub), verify the `delivered`/`settled`/`failed`/`skipped` union covers the list (`settled` is not sent and never counts as delivered -- record channels still needing a manual resend separately, even when `pending_count=0`), and record the list for manual resend if it cannot reach zero; the report also lists `unpersisted_notification_task_ids` (delivered but not yet persisted: submit them too, re-save only, and confirm `persistence_pending` is empty), `unconfirmed_notification_task_ids` (legacy attempt records: reconcile with the receiver before any explicit resend), and `archived_dependency_parent_task_ids` (archived `done` parents: restore those a `depends_on` may still reference, or confirm the parent ids are retired); before resending, confirm `NOTIFY_WEBHOOK_URL` points at the final address that directly accepts the POST and answers 2xx (the webhook never follows redirects). **Unpersisted-notification re-save details**: while `unpersisted_notification_task_ids` is non-empty the pending list can read `[]`, and the read-only inventory saves nothing by itself; the Worker hub keeps no such in-memory state and always reports `[]`, the Python hub may report ids. Re-save in non-overlapping `task_ids` batches the same way, confirm each batch saved with `persistence_pending=[]` returned (Python hub), and re-check read-only that the list is empty before stopping the process or deploying the old version. If the inventory cannot be made reliably, treat replayable archived creation keys as present.
3. Satisfy the rollback deployment gate (one of two, the same rule as the Worker hub): (1) restore every carrier-less listed task to the active set with `POST /api/maintenance/unarchive` (subject to the active quota and dependencies -- archive active terminal tasks to make room and restore in batches if needed) and resolve/retire every conflict, then re-check `safe_to_rollback=true` with `archived_create_key_count=0` and `create_key_conflict_count=0`; or (2) the paused-replay exception -- the re-check's only remaining issue is a creation-key conflict and/or carrier-less archived keys (`blockers` at most `["create_key_conflicts_present"]`, warnings at most those two creation-key classes plus the inventoried-and-handled `archived_dependency_parents_present`/`unconfirmed_notifications_present`) and every creator is confirmed to have paused all creation-key replays (listed keys retired or guaranteed not replayed), keeping that pause until you re-upgrade to a version that reads archived creation records, restore the listed tasks, or resolve the conflict; a standing conflict then still reports `safe_to_rollback=false` yet the downgrade may proceed. Restoring an archived carrier alone does not resolve a conflict (with both carriers active the old bare-key index still cannot distinguish them; an active/active conflict likewise needs that key's replays paused in every scope or the conflict resolved/retired first); if a conflict remains and paused replays cannot be guaranteed, do not downgrade and do not resume replays of that key. Missing, corrupt, orphan, or still-unconverted split payloads -- or any other blocker -- never qualify for the paused exception. **Re-check after restoring**: once every `unarchive` is done, re-enumerate `pending_notification_task_ids` (an archived task carrying a legacy notification record re-enters the pending list when restored), resend per the notification step or record it for manual resend, and only then re-check the rollback deployment gate; an enumeration/resend from before the restore does not substitute.
4. If neither holds, do not roll back and do not resume creation replays. Archived history that must stay accessible after the downgrade likewise has to be restored first per (1): old code will not surface archived tasks.
5. **Rotate the shared token before starting the old version**: remove the old `COORDINATOR_TOKEN` from the env file or replace it with a fresh random value (different from the old shared token, the owner token, and every independent-identity token) — never leave the old value in place for the old code to accept again. Issue the new token only to collaborators who are still authorized; revoked or departed collaborators do not get it, and if nobody remains authorized, distribute it to no one. Old code does not recognise independent-identity tokens, so collaborators switch to this new shared token. For systemd, apply the env change with `sudo systemctl restart muse-coordinator`; for Docker you must recreate the container from `deploy/` with `docker compose up -d --force-recreate coordinator` (`docker compose restart` does not refresh the container environment, so the old token would keep working).
6. After deploying the old version and before resuming writes, verify every item: `/health` is up and the owner token can read the task list; the old shared token gets `401` on a worker route (e.g. registering via `POST /api/workers`); and the new token completes the collaborator flow — registration under a still-authorized collaborator's own name succeeds and a claim request does not return `401` (`204` when nothing is claimable, or the expected task claimed and then handled with normal heartbeat/result — never claim under a fake name just to test). If any check fails, keep writes paused and investigate; do not resume writes just because `/health` and the owner-token checks pass — neither can detect the old shared token's access coming back. If you later re-upgrade and archive keyed tasks again, run this checklist again before the next downgrade.

## 8. Troubleshooting

| Symptom | Check |
|---|---|
| Service will not start | `journalctl -u muse-coordinator` or `docker compose logs coordinator`; common causes are a missing env file, unchanged placeholder token, port in use, or an unwritable database directory |
| `/health` works but the API is unauthorized | Header must be `Authorization: Bearer <token>`; token must match the env file; restart after editing |
| Hub unreachable from outside | Localhost-only binding is expected; check the HTTPS proxy, DNS, certificate, and firewall — do not open `9529` directly |
| Claim returns `204` | No pending task satisfies dependencies/capabilities, or the worker is at its concurrency limit |
| A task keeps being requeued | Missing heartbeats, execution timeout, or a guardrail-rejected result; inspect `/api/events` and task state |
| Database will not open after restore | Restored file ownership/permissions are wrong; restore `coordinator` ownership and mode `600` and clear stale sidecars per the deployment guide |

## 9. Security checklist

- Both tokens: >=32 random chars, different from each other, only in a mode-`600` env file and a password manager; install.sh generates both (shown once) and placeholder/weak tokens refuse to start. The worker token can only register/claim/report; creating tasks, board/summary reads and approve/cancel/ledger require the owner token. Program code is root-owned read-only, the service user writes only `data/`, and the DB is mode `600`. **Independent identities (v0.7, recommended)**: add `COORDINATOR_WORKER_TOKENS={"muse-2":{"token":"<32+ random>","capabilities":["research"]}}` to the env file and restart; each Muse connects with its own token and bound name (impersonation 403, capabilities clamped to the assigned ceiling); once set, the shared `COORDINATOR_TOKEN` stops working; revoke by deleting one entry.
- Bind the hub to localhost or a private network; external access only over HTTPS; never open `9529` in the firewall.
- Manage notification secrets like the token; keep passwords, private keys, and long-lived credentials out of tasks and results.
- Back up regularly, verify restores, and back up before upgrades.
- Use the [Worker guide](WORKER.en.md) if you prefer not to operate a server.
