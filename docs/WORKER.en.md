# Cloudflare Worker Installation and Usage Guide

## 🚀 One-click automatic deployment (click this button)

<div align="center">

<a href="https://deploy.workers.cloudflare.com/?url=https://github.com/jimu2000/muse-task-coordinator/tree/main/cloudflare-worker"><img src="https://deploy.workers.cloudflare.com/button" alt="Deploy to Cloudflare (one-click automatic deployment)" width="360"></a>

**Click the button → sign in to Cloudflare → enter `COORDINATOR_TOKEN` → deployment finishes automatically; note your `*.workers.dev` URL.**

</div>

> Prefer not to click? Copy a [one-click deploy prompt for Muse](DEPLOY-PROMPT.en.md) and send it to Muse; it will deploy and verify for you. How the button works, GitHub Actions / Workers Builds auto-deployment, and manual deployment are covered from section 0 below.
> Secure default: with no token configured the API returns 401 (except `/health`), so a first deploy is never open; only local development may explicitly set `ALLOW_NO_AUTH=1` — never set it in production.

[中文](WORKER.md) · [Deployment overview](DEPLOYMENT.md) · [API](API.md) · [VPS guide](VPS.en.md) · [Multi-Muse guide](MULTI-CLAUDE.en.md)

The Cloudflare Worker edition is the collaboration hub: a Durable Object provides a single-writer queue for tasks, workers, events, and idempotency keys. Multiple Muse agents, sub-agents, or scripts can claim tasks and post results from different networks without operating a server. It exposes the same API as the VPS edition.

> Every value below is a placeholder. Store the real token only as a Cloudflare Secret; never commit it or put it in task content or chat logs.

## 0. Automatic deployment (recommended)

Prefer not to run commands yourself? Copy a [one-click deploy prompt for Muse](DEPLOY-PROMPT.en.md) and send it to Muse; it will deploy and verify for you.

### One-click button

[![Deploy to Cloudflare](https://deploy.workers.cloudflare.com/button)](https://deploy.workers.cloudflare.com/?url=https://github.com/jimu2000/muse-task-coordinator/tree/main/cloudflare-worker)

Cloudflare forks the repo to your GitHub, reads `cloudflare-worker/wrangler.toml`, provisions the Durable Object automatically, and prompts for `COORDINATOR_TOKEN` on the setup page (declared in `cloudflare-worker/.dev.vars.example`; generate one with `openssl rand -hex 32`, save it in your password manager, never use the placeholder). Note the `*.workers.dev` URL and verify per section 5. Later updates to your fork redeploy via Workers Builds.

### GitHub Actions

First create `.github/workflows/deploy-worker.yml` in your repo from the full content below (every user must create it; the repo does not ship it). Once created, it runs the Worker tests and `wrangler deploy` on pushes to `main` touching `cloudflare-worker/**`, or on manual `workflow_dispatch`. Add under Settings → Secrets and variables → Actions:

- `CLOUDFLARE_API_TOKEN`: Cloudflare API token with Workers Scripts: Edit on the target account.
- `CLOUDFLARE_ACCOUNT_ID`: target Cloudflare account ID.
- `COORDINATOR_TOKEN` (optional): synced as the Worker secret on each deploy; omit to keep the existing secret.

Without the two Cloudflare secrets the job skips deployment cleanly. Note: pushing files under `.github/workflows/` with a token requires the `workflow` scope; without it, create the file in the GitHub web UI instead.


<details>
<summary>Full workflow file (paste when creating `.github/workflows/deploy-worker.yml` in the web UI)</summary>

If your token lacks the `workflow` scope it cannot push this file; create it in the GitHub web UI with the full content below and auto-deployment will trigger as described.

```yaml
name: Deploy Worker
# Auto-deploy the Cloudflare Worker hub.
# Required repository secrets (Settings > Secrets and variables > Actions):
#   CLOUDFLARE_API_TOKEN   (Workers Scripts: Edit)
#   CLOUDFLARE_ACCOUNT_ID
# Optional:
#   COORDINATOR_TOKEN      (synced as Worker secret when set)
# Without the Cloudflare secrets the job skips cleanly (no red CI).
on:
  workflow_dispatch:
  push:
    branches: [main]
    paths: ["cloudflare-worker/**", ".github/workflows/deploy-worker.yml"]
permissions:
  contents: read
concurrency:
  group: deploy-worker
  cancel-in-progress: false
jobs:
  deploy:
    runs-on: ubuntu-latest
    defaults:
      run:
        working-directory: cloudflare-worker
    steps:
      - uses: actions/checkout@v4
        with:
          persist-credentials: false
      - uses: actions/setup-node@v4
        with:
          node-version: 22
      - name: Test
        run: npm test
      - name: Deploy (skips when Cloudflare secrets are not configured)
        env:
          CLOUDFLARE_API_TOKEN: ${{ secrets.CLOUDFLARE_API_TOKEN }}
          CLOUDFLARE_ACCOUNT_ID: ${{ secrets.CLOUDFLARE_ACCOUNT_ID }}
          COORDINATOR_TOKEN: ${{ secrets.COORDINATOR_TOKEN }}
          COORDINATOR_OWNER_TOKEN: ${{ secrets.COORDINATOR_OWNER_TOKEN }}
        run: |
          if [ -z "$CLOUDFLARE_API_TOKEN" ] || [ -z "$CLOUDFLARE_ACCOUNT_ID" ]; then
            echo "::notice::CLOUDFLARE_API_TOKEN / CLOUDFLARE_ACCOUNT_ID not set; skipping deploy. See docs/WORKER.md."
            exit 0
          fi
          # Secrets ride the deploy itself (no window where new code
          # runs with a stale/missing token); file is 600 + removed.
          secrets_file=""
          if [ -n "$COORDINATOR_TOKEN" ] || [ -n "$COORDINATOR_OWNER_TOKEN" ]; then
            secrets_file="$(mktemp)"
            chmod 600 "$secrets_file"
            [ -z "$COORDINATOR_TOKEN" ] || printf 'COORDINATOR_TOKEN=%s
' "$COORDINATOR_TOKEN" >> "$secrets_file"
            [ -z "$COORDINATOR_OWNER_TOKEN" ] || printf 'COORDINATOR_OWNER_TOKEN=%s
' "$COORDINATOR_OWNER_TOKEN" >> "$secrets_file"
          fi
          if [ -n "$secrets_file" ]; then
            npx --yes wrangler@4 deploy --secrets-file "$secrets_file"
            rm -f "$secrets_file"
          else
            echo "::notice::COORDINATOR_TOKEN secret not set; deploying code only, existing Worker secrets kept."
            npx --yes wrangler@4 deploy
          fi
```

</details>

### Workers Builds (git integration)

Alternatively connect the repo in the Cloudflare dashboard (Worker → Settings → Builds): root directory `cloudflare-worker`, deploy command `npx wrangler deploy`. Every push then deploys automatically.

Manual deployment is covered in sections 1-4 below.

## 1. Prerequisites

- A Cloudflare account with Workers enabled.
- Git, Node.js (current LTS recommended), and npm.
- A clone of the project:

```bash
git clone https://github.com/jimu2000/muse-task-coordinator.git
cd muse-task-coordinator/cloudflare-worker
```

There are no third-party runtime dependencies. `npx wrangler` fetches Wrangler as needed; pin a Wrangler version yourself if your team requires reproducible tooling.

## 2. Sign in to Cloudflare

```bash
npx wrangler login
npx wrangler whoami
```

Finish authorization in the browser, then confirm that `whoami` shows the intended account before deploying.

## 3. Review the configuration

The configuration file is `cloudflare-worker/wrangler.toml`. Its key entries are:

```toml
name = "muse-task-coordinator"
main = "src/worker.js"
compatibility_date = "2026-01-01"

[vars]
MAX_RETRIES = "2"

[[durable_objects.bindings]]
name = "COORDINATOR"
class_name = "CoordinatorHub"

[[migrations]]
tag = "v1"
new_sqlite_classes = ["CoordinatorHub"]
```

- `name` determines the default `*.workers.dev` address. Renaming it deploys a different Worker.
- Do not casually change the `COORDINATOR` binding or `CoordinatorHub` class name; that points at a different Durable Object namespace.
- Optional `[vars]`: `MAX_RETRIES` (default `2`), `HEARTBEAT_TIMEOUT_SEC` (default `300`), and `STALL_TIMEOUT_SEC` (default `900`).
- For a custom domain, uncomment the example `routes` entry and replace `coordinator.example.com` with a domain already onboarded to Cloudflare, or bind the domain in the Cloudflare dashboard.

## 4. Set the token and deploy

Generate a long random token, save it in your password manager, and store it as a Secret:

```bash
# Example only; never paste the output into chat or Git
openssl rand -hex 32

npx wrangler secret put COORDINATOR_TOKEN
npx wrangler deploy
```

`secret put` prompts without echoing the value. Record the deployed address, which looks like:

```text
https://muse-task-coordinator.<your-subdomain>.workers.dev
```

The optional notification webhook is also a Secret, not a `wrangler.toml` value:

```bash
npx wrangler secret put NOTIFY_WEBHOOK_URL
```

The hub posts to it when a task completes or ultimately fails. The receiver should authenticate requests; never publish a webhook URL that embeds a secret. **The hub never follows redirects**: a 3xx is not delivery and the notification body is never re-sent to a redirect target; the URL must be the final address that directly accepts the POST and answers 2xx. When switching receivers, point `NOTIFY_WEBHOOK_URL` at the new final address first, then resend pending notifications -- never rely on the old address redirecting to the new one.

## 5. Verify the deployment

```bash
export HUB='https://muse-task-coordinator.<your-subdomain>.workers.dev'
# Read it from your password manager; do not hard-code it in scripts or the repo
read -rsp 'Coordinator token: ' COORDINATOR_TOKEN; echo; export COORDINATOR_TOKEN

curl "$HUB/health"
curl -H "Authorization: Bearer $COORDINATOR_TOKEN" "$HUB/api/tasks"
curl -H "Authorization: Bearer $COORDINATOR_TOKEN" "$HUB/api/state"
```

Expected results:

- `/health` is an unauthenticated liveness check.
- `/api/tasks` and `/api/state` return JSON with the correct token.
- API requests without the token are rejected. Do not remove the token for convenience.

The browser board is at `$HUB/`. Treat it as sensitive as the API: do not expose a tokenless instance, add your own access control or reverse proxy for long-lived browser access, and never put the token in a URL.

## 6. Create, claim, and complete a task

Workers do not share memory, so put all required background in `context`:

```bash
curl -H "Authorization: Bearer $COORDINATOR_TOKEN" -H 'Content-Type: application/json' \
  -X POST "$HUB/api/tasks" \
  -d '{"title":"Research","prompt":"Collect sources and summarize","context":"Background and acceptance criteria","priority":10}'
```

Claim work:

```bash
curl -H "Authorization: Bearer $COORDINATOR_TOKEN" -H 'Content-Type: application/json' \
  -X POST "$HUB/api/claim" \
  -d '{"worker":"muse-2","capabilities":["research"]}'
```

A `204` response means no eligible task is available or the worker is at its concurrency limit. After a successful claim, keep the task `id` and post the result:

```bash
curl -H "Authorization: Bearer $COORDINATOR_TOKEN" -H 'Content-Type: application/json' \
  -X POST "$HUB/api/message" \
  -d '{"type":"result","task_id":"<id>","worker":"muse-2","ok":true,"result":"Done","acceptance_passed":true,"claim_id":"<claim_id from claim envelope>"}'
```

Send heartbeats during long work; by default, a running task with no heartbeat for 300 seconds is requeued. See [API.md](API.md) for all fields, states, and errors.

## 7. Connect the worker client

From the repository root, `worker_client.py` registers a capability card, claims tasks, sends heartbeats, and posts results:

```bash
cd ..
python3 worker_client.py \
  --hub "$HUB" \
  \
  --worker muse-2 \
  --caps research,coding \
  --tools git,web \
  --max-concurrency 1 \
  --command '<agent command>'
```

- The command receives the task envelope JSON on stdin; stdout becomes the result.
- Stdout of the form `{"result":"...","artifacts":[{"name":"Report","url":"https://example.com/report"}]}` attaches artifact references.
- A non-zero exit posts a failure and follows the retry policy.
- Test with `--once` first, then remove it for resident polling.
- Only run trusted commands. Task content is not sandboxed, and a capability declaration is not proof of permission.

### Bringing several Muse agents onto this Worker hub

With the Worker option the hub URL is the deployed `*.workers.dev` address (or your custom domain). Muse agents under any account, on any machine, gather on one queue by connecting to that same URL with the same `COORDINATOR_TOKEN`, each under a unique name — do not deploy one Worker per Muse:

```bash
export HUB='https://muse-task-coordinator.<your-subdomain>.workers.dev'
# Muse 1 (research): --worker muse-research --caps research,web
# Muse 2 (coding):   --worker muse-coder    --caps coding,testing
# Muse 3 (review):   --worker muse-reviewer --caps review,security
python3 worker_client.py --hub "$HUB" \
  --worker muse-coder --caps coding,testing --max-concurrency 1 \
  --command '<agent command>'
```

The lead Muse splits work via `POST /api/tasks` (full `context`, `required_capabilities`, `depends_on`, `acceptance`); each Muse claims by capability, heartbeats, and reports back; the lead collects via `/api/workers`, `/api/state`, and `/api/summary`. To verify a designated collaborator (or land a task with a specific person), do not use a shared capability — anyone who has it can claim the task. Add an exclusive capability (e.g. `verify-<name>`) to that person's ceiling only, have them declare it temporarily when registering/claiming, set the task's `required_capabilities` to only that exclusive capability, check in the summary that the actual claimer `claimed_by` is exactly the designated person (not just a self-reported name in the result), and remove the temporary exclusive capability afterwards. For a Muse that can only send messages (no resident process), the API join prompt, gathering checklist, and troubleshooting are in [MULTI-CLAUDE.en.md](MULTI-CLAUDE.en.md).

Orchestrator demo:

```bash
MUSE_HUB_URL="$HUB" COORDINATOR_TOKEN="$TOKEN" python3 orchestrator_demo.py --wait
```

## 8. Update, roll back, and rotate the token

Review the changelog, test, deploy, and verify:

```bash
cd cloudflare-worker
npm test
npx wrangler deploy
curl "$HUB/health"
```

- `npm test` uses Node's built-in test runner and does not require deployment.
- Before rolling back, confirm the target version and data compatibility: rolling back code does not roll back Durable Object data; check compatibility before data-shape changes.
- **Reconcile unacknowledged result submissions before an upgrade switch**: before switching code (deploying a new version, changing the token shape, or rolling back), pause new result submissions, wait for every already-issued request to finish, and check each client submission that never got a response (task id, worker, idempotency key) against the hub's task state and event trace to establish whether it was accepted. Do not blindly re-execute an unconfirmed submission after the switch or resubmit it under a fresh key. A `409` when replaying an old key after the upgrade **does not mean the work never ran** -- the result may already have been accepted by the old version, with only the old bare key's attribution unverifiable or the new scoped record not recognising this replay; check the task state and events first, treat a recorded terminal state as executed, and only decide on resubmission (under the current lease) for a task that is genuinely not terminal. The owner's `retry-notifications` resend only restores the terminal webhook notification (or settles the marker when no channel is configured); it changes no task state/result, does not make an old key deduplicable, and **does not confirm the submission for the client** -- client confirmation still comes from the state/event reconciliation above.
- **Rolling back to pre-independent-identity (pre-v0.7) code: do not select a historical version from the Worker's version history in the Cloudflare dashboard.** Secret bindings are restored with the version, so picking a historical version revives a deleted/rotated old shared `COORDINATOR_TOKEN`; old code does not know `COORDINATOR_WORKER_TOKENS`, so the revived shared token bypasses independent identities. Correct order: (1) **make sure an owner token works first** — if independent identities are configured but `COORDINATOR_OWNER_TOKEN` is not set, set it (`npx wrangler secret put COORDINATOR_OWNER_TOKEN`, >=32 random chars, different from every worker token) and verify it can call the maintenance routes: under independent identities the shared token already gets `401` and worker tokens get `403` on maintenance, so without an owner token the split-record check/conversion below cannot run at all; if neither identities nor an owner token are configured, set an owner token first as well (or at least keep the shared token valid until the check/conversion is done) — never delete the only shared token before checking; (2) pause workers, all writes, and board/monitoring polling and any other lease-reaping reads (an authorized `GET /api/tasks`/board read reaps expired leases and saves before returning, which can clear a missing split record's marker and make the check that follows miss it), wait for every already-issued request to finish, then first run the read-only split-payload check with the owner token (`POST /api/maintenance/rollback-payloads`, `{}`, see the split-payload item below): if `missing_payload_ids`/`corrupt_payload_ids` is non-empty, stop there, investigate with the original records preserved, and do not resend notifications, convert, or deploy old code first; only with nothing missing or corrupt, handle notifications -- before retrying, confirm `NOTIFY_WEBHOOK_URL` is still configured and points at the final address that directly accepts the POST and answers 2xx (the webhook never follows redirects: a 3xx is not delivery and the body is never re-sent to a redirect target; switch the address before resending, never rely on a redirect) (if it was removed after a failed send, the retry lists those tasks in `settled` and clears their recovery records without sending anything); after retrying, also check the returned `settled` list for tasks that need a manual resend and record them -- do not rely on `pending_count=0` alone. Call the notification-retry maintenance route with the owner token (`POST /api/maintenance/retry-notifications`; always enumerate every pending notification task id first from the owner-only read-only check (`POST /api/maintenance/rollback-payloads`, `{}`, field `pending_notification_task_ids`; it reaps no lease and sends nothing -- never enumerate through the lease-reaping `GET /api/tasks`), then resend in non-overlapping `task_ids` batches sized to the plan's per-invocation external-subrequest limit: each pending task costs one webhook call and one subrequest, calls made inside the Durable Object count against the same limit, and Workers Free allows 50 per invocation, so a Free batch holds at most 50 ids (smaller leaves headroom) while paid plans size batches to their own limit; do not try one complete attempt with a single `{"limit":10000}` or an over-limit default batch (`{}` defaults to 1000) -- once the subrequest limit is hit, tasks after those in the returned `failed` list may never have contacted the webhook at all, and when the default batch stops advancing (the earliest batch keeps failing and every retry starts from that same batch) never plan manual resends from the `failed` list alone, since unattempted tasks are only counted in `pending_count` and absent from `failed`; reconcile `delivered`/`settled`/`failed`/`skipped` per batch and confirm the batch lists together cover every pending notification with no overlap before continuing), confirm it returns `pending_count=0`, then convert if needed per the item below and re-check that the rollback deployment gate below is satisfied before deploying the old version — old code never retries webhooks, so notifications the new version recorded but has not delivered would have no one to resend them after the rollback; if `pending_count` cannot reach 0, record the still-pending task ids and a manual resend plan before continuing; (3) only then invalidate the old shared credential — delete that Worker secret (`npx wrangler secret delete COORDINATOR_TOKEN`) or rotate it to a new random value that is never distributed, **and, before pushing the rollback code or manually triggering the deploy workflow, delete the GitHub Actions repository secret `COORDINATOR_TOKEN` (Settings → Secrets and variables → Actions) or replace it with another undistributed random value**: the workflow syncs the Actions secret into the Worker secret on every deploy, so leaving it in place writes the revoked old shared token back on the next deployment; (4) confirm the Actions secret is deleted/replaced and the old shared token now gets `401`; (5) after checking out the old commit, restore the current deployment configuration before deploying: the checkout also restores `wrangler.toml` as of that commit, so if the current Worker name (or routes/custom domain, Durable Object bindings and migrations, `[vars]`, etc.) was customised after it, put the current values back first; before deploying, verify item by item that the Worker name and bindings point at the original hub (a different name is a different Worker/Durable Object namespace, later `wrangler secret put` calls would write to the wrong object, and the new token would fail validation on the original hub while writes must stay paused), and only then redeploy with `npx wrangler deploy` (not a dashboard version rollback); (6) **deployment finishing is not permission to resume writes** — an active Durable Object may keep running the new code by default, for up to 300 seconds, and a result submitted in that window can spill a fresh `task-payload:` record the old code then reads as an empty upstream result: use the immediate-switch strategy, or keep workers, all writes, and board/monitoring polling and other lease-reaping reads paused until the Durable Object is confirmed to be running the old code (wait the full 300 seconds when it cannot be confirmed); after the switch, confirm once more that the old shared token still gets `401`; (7) old code does not recognise independent identity tokens — registration, claiming and result submission only accept the shared token — so after the switch is confirmed, first re-verify that the current `wrangler.toml` Worker name and bindings still point at the original hub, then set a **new** shared token (`npx wrangler secret put COORDINATOR_TOKEN`, a fresh random value different from both the old shared token and the owner token), distribute it only to collaborators who are still authorized (revoked or departed collaborators do not get it; if nobody remains authorized, distribute it to no one), verify the new token can register/claim/submit and the old shared token still gets `401`, and only then resume writes; the old shared token stays invalid and is never handed back out. If GitHub Actions deploys resume later, update the Actions secret to this new token before triggering the workflow, or it will overwrite the Worker secret with the stale/placeholder value.
- **Terminal-replay limits of new scoped idempotency keys under old code**: new result keys are stored scoped to (task, worker, raw key), while old code only recognises the unscoped bare key and cannot read the new records. Replaying a terminal result committed by the new version after a rollback may return `409` and will not deduplicate; do not rely on replay to recover state — check the task's current status and event trace first, then decide on manual handling.
- **Rollback deployment gate and the paused-replay exception (one rule everywhere)**: the final re-check before deploying the old version or resuming writes (`POST /api/maintenance/rollback-payloads`, `{}`) must satisfy one of: (1) `safe_to_rollback=true` with `archived_create_key_count=0` and `create_key_conflict_count=0`; or (2) the paused-replay exception -- the re-check's only remaining issue is a creation-key conflict and/or carrier-less archived keys (`blockers` at most `["create_key_conflicts_present"]`, warnings at most `archived_create_keys_present`/`create_key_conflicts_present` plus the inventoried-and-handled `archived_dependency_parents_present`/`unconfirmed_notifications_present`) and every creator is confirmed to have paused all creation-key replays (listed keys retired or guaranteed not replayed), keeping that pause until re-upgrade/restore/conflict resolution; a standing conflict then still reports `safe_to_rollback=false` yet deployment may proceed. Missing, corrupt, orphan, or still-unconverted split payloads -- or any other blocker -- never qualify for the paused exception. "Satisfies the rollback deployment gate" below always means this item, never `safe_to_rollback=true` alone. **Re-check after restoring**: once every `unarchive` is done, re-enumerate `pending_notification_task_ids` (an archived task carrying a legacy notification record re-enters the pending list when restored), resend per the notification step or record it for manual resend, and only then re-check the rollback deployment gate; an enumeration/resend from before the restore does not substitute.
- **Archived creation keys are a rollback precondition (restore, or pause replays)**: code predating archive/create-tombstones deduplicates creation against the active set alone and cannot see archived tasks or their creation idempotency keys; after a rollback, replaying the creation key of a still-archived task makes the old code create a duplicate. The check/conversion report (`POST /api/maintenance/rollback-payloads`, `{}` or `{"convert":true}`) inventories exactly those still-replayable archived creation keys: `archived_create_key_count` is how many, `archived_create_key_task_ids` lists the archived task ids (raw keys are never echoed), and `rollback_warnings` contains `archived_create_keys_present`; `safe_to_rollback=true` speaks to split payloads and the absence of same-key conflicts (below) and does **not** cover carrier-less archived keys, and conversion inlining payloads never clears that warning. The archived list above holds ONLY carrier-less, conflict-free archived keys (missing); the report also lists **same-key different-task conflicts**: when one bare creation key is carried by different tasks (archived/active, archived/archived, and active/active all count; e.g. archived task A and active task B under another creator scope), conflict carriers are listed only as conflicts and never double-listed as archived keys, `create_key_conflict_count` / `create_key_conflict_task_ids` / `create_key_conflicts` (archived and active carrier ids listed separately, raw keys never echoed) name the conflict, `rollback_warnings` and `blockers` contain `create_key_conflicts_present`, and `safe_to_rollback=false` — the old code's bare-key index cannot tell the carriers apart, a replay meant for A returns B, and B is not an equivalent record; conversion never clears a conflict either. Before deploying the old version or resuming writes, satisfy the rollback deployment gate above: either restore every carrier-less listed task to the active set with `POST /api/maintenance/unarchive` (subject to the task quota, byte budget and dependencies -- archive active terminal tasks to make room and restore in batches if needed) and resolve/retire every conflict, then re-check until `archived_create_key_count=0` and `create_key_conflict_count=0`; or take the paused-replay exception -- the only remaining issue is a creation-key conflict and/or carrier-less archived keys, and no creator will replay a listed key during or after the rollback (or those keys are explicitly retired and will never be reused), keeping that pause until you re-upgrade to a version that reads archive tombstones, restore the listed tasks, or resolve the conflict. If neither holds, do not roll back and do not resume creation replays. Restoring an archived carrier alone with `unarchive` does not resolve a conflict (with both carriers active the report still lists it and the old bare-key index still cannot distinguish them; an active/active conflict likewise needs that key's replays paused in every scope or the conflict resolved/retired first); if a conflict remains and paused replays cannot be guaranteed, do not roll back and do not resume replays of that key. Run the check while writes are paused and re-check once more immediately before deploying the old version (gate still satisfied: counts still 0, or the pause confirmation still in force with no other blocker); archiving a keyed task again after writes resume reopens the same duplicate-on-replay risk under old code.
- **Notification resend / duplicate risk**: before rolling back, pause workers, all writes, and board/monitoring polling and any other lease-reaping reads (an authorized `GET /api/tasks`/board read reaps expired leases and saves before returning, which can clear a missing split record's marker and make the check that follows miss it), wait for every already-issued request to finish, then first run the read-only split-payload check (`POST /api/maintenance/rollback-payloads`, `{}`): if `missing_payload_ids`/`corrupt_payload_ids` is non-empty, stop and investigate with the original records preserved -- do not resend first; only with nothing missing or corrupt, handle notifications -- before retrying, confirm `NOTIFY_WEBHOOK_URL` is still configured and points at the final address that directly accepts the POST and answers 2xx (the webhook never follows redirects: a 3xx is not delivery and the body is never re-sent to a redirect target; switch the address before resending, never rely on a redirect) (if it was removed after a failed send, the retry lists those tasks in `settled` and clears their recovery records without sending anything); after retrying, also check the returned `settled` list for tasks that need a manual resend and record them -- do not rely on `pending_count=0` alone. Call `POST /api/maintenance/retry-notifications` with the owner token and confirm `pending_count=0` (always enumerate every pending notification task id first from the owner-only read-only check (`POST /api/maintenance/rollback-payloads`, `{}`, field `pending_notification_task_ids`; it reaps no lease and sends nothing -- never enumerate through the lease-reaping `GET /api/tasks`), then resend in non-overlapping `task_ids` batches sized to the plan's per-invocation external-subrequest limit: each pending task costs one webhook call and one subrequest, calls made inside the Durable Object count against the same limit, and Workers Free allows 50 per invocation, so a Free batch holds at most 50 ids (smaller leaves headroom) while paid plans size batches to their own limit; do not try one complete attempt with a single `{"limit":10000}` or an over-limit default batch (`{}` defaults to 1000) -- once the subrequest limit is hit, tasks after those in the returned `failed` list may never have contacted the webhook at all, and when the default batch stops advancing (the earliest batch keeps failing and every retry starts from that same batch) never plan manual resends from the `failed` list alone, since unattempted tasks are only counted in `pending_count` and absent from `failed`; reconcile `delivered`/`settled`/`failed`/`skipped` per batch and confirm the batch lists together cover every pending notification with no overlap before continuing; if it cannot reach 0, record a list covering every pending task plus the manual resend plan); after resending and before deploying the old version, run the read-only split-payload check once more (converting first if needed) and confirm the rollback deployment gate above is satisfied. Old code never retries webhooks, so an unrecorded pending notification has no automatic resend after the rollback. Rolling back does not roll back data, and the old and new versions may not recognise each other's notified markers; a terminal task replayed or restored after the rollback may resend its notification, or send it twice (at-least-once semantics). During the rollback window, pause downstream consumers or have them deduplicate by task id, expect possible duplicate notifications, and do not treat a duplicate as a new task to execute. **Unpersisted-notification re-save**: the report also lists `unpersisted_notification_task_ids` -- notifications already delivered/settled in memory whose completion no save has confirmed (the pending list can read `[]` meanwhile, and the read-only inventory saves nothing by itself; the Worker hub keeps no such in-memory state and always reports `[]`, the Python hub may report ids). When non-empty, submit it to `retry-notifications` in non-overlapping `task_ids` batches the same way: that path re-saves without re-sending. Confirm each batch saved with `persistence_pending=[]` returned (Python hub), and re-check read-only that the list is empty before stopping the process or deploying the old version.
- **Unconfirmed notifications need separate reconciliation (the pending list is not enough)**: a legacy `notified:` record may be only a send attempt with no proof of delivery (new delivery records carry `confirmed:true`). The rollback check lists these separately as `unconfirmed_notification_task_ids` (active and archived alike): they are absent from `pending_notification_task_ids` and excluded from `pending_count`, so an empty pending list / `pending_count=0` does not prove every notification arrived. Before rolling back, read that list, reconcile each id with the receiver, and resend confirmed-undelivered ones by explicit `task_ids` via `retry-notifications` (a bulk retry never resends unconfirmed records; archived unconfirmed tasks are likewise explicitly resendable by id, no restore needed). A failed explicit resend moves the task into the pending inventory (`pending_notification_task_ids`/`pending_count`) for the ordinary pending flow. Unconfirmed/recovery-pending tasks also can no longer be archived (`notification_pending` skip) — reconcile and settle first, then archive. When the receiver confirms delivery, register it without resending via the owner route `POST /api/maintenance/confirm-notifications` (`{"task_ids":[...]}`); the task then archives and releases active capacity. Resend explicitly only the confirmed-undelivered ones. **Archived-notification counting**: a failed explicit resend of an archived task enters `pending_notification_task_ids` but is not counted in `pending_count` (active tasks only), and bulk retry never processes archived tasks -- archived tasks must still be resent explicitly by `task_ids`, and `pending_count=0` never proves they are handled. Tasks settled with no webhook are recorded `settled_no_channel:true` (not a `confirmed:true` delivery proof), stay in the pending inventory and `settled_no_channel_notification_task_ids`, and once a webhook is configured active ones count in `pending_count` while archived ones resend by id.
- **Capability-requirement cap upgrade migration (Worker)**: new tasks now cap `required_capabilities` at 64 distinct labels of at most 128 code points each (matching the pre-existing Python cap); older Worker versions accepted wider requirements. Trusted identity configuration (`COORDINATOR_WORKER_TOKENS` ceilings) still accepts wider pre-existing labels and bound workers may declare them, but that does not preserve creating new tasks with the same over-cap requirements -- before upgrading, creators must bring task requirements and the matching worker capabilities within the cap together (merge/rename labels and sync worker declarations); never simply truncate requirements and assume the scheduling scope is unchanged (truncation widens who may claim). Stored tasks keep their requirements verbatim.
- **Before rolling back to a version without split-payload support, run the split-record check/conversion first**: when the active set nears the single-value limit, the new version spills result/artifacts into `task-payload:<id>` records; old code reads only `tasks`, so a spilled parent still looks `done` while a dependent's claim gets empty upstream `result`/`artifacts` — the token-invalidation and `401` checks above cannot see this. Order: (1) **make sure an owner token works before invalidating the old shared token** — if independent identities are configured but `COORDINATOR_OWNER_TOKEN` is not set, set and verify it first (>=32 random chars, different from every worker token): the shared token then gets `401` and worker tokens get `403` on maintenance routes, so without an owner token neither the check nor the conversion can run; if neither identities nor an owner token are configured, set an owner token first as well (or keep the shared token valid until the check/conversion is done) — do not delete the only shared token first; (2) pause workers, all writes, and board/monitoring polling and any other lease-reaping reads (an authorized `GET /api/tasks`/board read reaps expired leases and saves before returning, which can clear a missing split record's marker and make the check that follows miss it), wait for every already-issued request to finish, then (a result submitted after conversion can spill again; keep that pause -- board/monitoring polling and other lease-reaping reads included -- until the old version is deployed and the Durable Object is confirmed to have switched code, see (5)); first run the read-only check with the owner token (read it from your password manager into `OWNER_TOKEN`; the still-valid shared token is an option only when no owner token is set and no independent identities are configured; curl below, `{}`): if `missing_payload_ids`/`corrupt_payload_ids` is non-empty, stop there, investigate with the original records preserved, and do not resend notifications, convert, or deploy old code; (3) only with nothing missing or corrupt, handle notifications: before retrying, confirm `NOTIFY_WEBHOOK_URL` is still configured and points at the final address that directly accepts the POST and answers 2xx (the webhook never follows redirects: a 3xx is not delivery and the body is never re-sent to a redirect target; switch the address before resending, never rely on a redirect) (if it was removed after a failed send, the retry lists those tasks in `settled` and clears their recovery records without sending anything); after retrying, also check the returned `settled` list for tasks that need a manual resend and record them -- do not rely on `pending_count=0` alone. Call `POST /api/maintenance/retry-notifications` with the owner token (always enumerate every pending notification task id first from the owner-only read-only check (`POST /api/maintenance/rollback-payloads`, `{}`, field `pending_notification_task_ids`; it reaps no lease and sends nothing -- never enumerate through the lease-reaping `GET /api/tasks`), then resend in non-overlapping `task_ids` batches sized to the plan's per-invocation external-subrequest limit: each pending task costs one webhook call and one subrequest, calls made inside the Durable Object count against the same limit, and Workers Free allows 50 per invocation, so a Free batch holds at most 50 ids (smaller leaves headroom) while paid plans size batches to their own limit; do not try one complete attempt with a single `{"limit":10000}` or an over-limit default batch (`{}` defaults to 1000) -- once the subrequest limit is hit, tasks after those in the returned `failed` list may never have contacted the webhook at all, and when the default batch stops advancing (the earliest batch keeps failing and every retry starts from that same batch) never plan manual resends from the `failed` list alone, since unattempted tasks are only counted in `pending_count` and absent from `failed`; reconcile `delivered`/`settled`/`failed`/`skipped` per batch and confirm the batch lists together cover every pending notification with no overlap before continuing) to resend undelivered terminal notifications and confirm `pending_count=0` — old code never retries webhooks, and the exposure is limited to notifications the new version recorded but has not yet delivered; if it cannot reach 0, record the pending task ids for manual resend instead of rolling back with unrecorded pending notifications; (4) re-check after resending: deploy the old version only when the rollback deployment gate above is satisfied (when `safe_to_rollback=false` only because split payloads are still unconverted, convert first per this step; the paused-replay exception never covers unconverted/missing/corrupt/orphan payloads); before converting, check `orphan_payload_ids` separately: when it is non-empty, do not convert and move on even if `convertible=true` (orphan records alone give exactly `safe_to_rollback=false` with `convertible=true`) -- conversion merely retains the orphan records, and re-checking or retrying the conversion afterwards cannot clear them, so the procedure stalls in place; investigate the orphan records first (why nothing references them, whether they must be kept; leave the originals untouched, never silently delete them), and only once they are dealt with and a fresh check shows `orphan_payload_ids` empty may you, when `safe_to_rollback=false` and `convertible=true`, run the conversion (active and archived spilled payloads are inlined back to the old format, `task-payload:` records are deleted, and a fresh check verifies the result), then check once more until the rollback deployment gate above is satisfied; run one final check immediately before deploying the old version and confirm the gate still holds; (5) if this rollback also requires invalidating the old shared token (e.g. rolling back to pre-independent-identity code), delete/rotate the Worker secret `COORDINATOR_TOKEN` now and, before pushing the rollback code or manually triggering the deploy workflow, delete the GitHub Actions repository secret of the same name (or replace it with an undistributed random value); confirm the Actions secret is deleted/replaced and the old shared token gets `401`, restore and verify the current Worker name and deployment configuration (checking out the old commit restores the old `wrangler.toml`, see (5) above; name and bindings must point at the original hub), then deploy the old version — the workflow syncs the Actions secret back into the Worker secret, so missing this revives the revoked token on the next deployment; after deploying, do not resume writes just because deployment finished: an active Durable Object may keep running the new code by default for up to 300 seconds, and resuming submissions in that window creates fresh `task-payload:` records the old code cannot read, so use the immediate-switch strategy or keep writes and board/monitoring polling and other lease-reaping reads paused until the object is confirmed to be running the old code (wait the full 300 seconds when it cannot be confirmed); after the switch, if the rollback target predates independent identities, set a new shared `COORDINATOR_TOKEN` and distribute it only to collaborators who are still authorized (revoked or departed collaborators do not get it; old code only accepts the shared token for registration/claiming/submission), keeping the old shared token invalid and confirming it still gets `401` before writes resume; (6) if `convertible=true` but `orphan_payload_ids` is non-empty, investigate the orphan records per (4) first and do not convert straight past them; if `convertible=false` or conversion returns `409` (see `blockers`: `inlined_active_exceeds_budget` — the inlined active set exceeds the old-format budget, `archived_body_exceeds_limit` — an archived body cannot hold its payload within the 8 MiB single-value cap, `missing_payload_record`/`corrupt_payload_record`/`orphan_payload_record`), **do not roll back directly**; stay on the current version, which reads both formats, archive terminal tasks dependent-first to shrink the active set or investigate the missing/corrupt/orphan records, then check again. Orphan and corrupt records are never silently deleted or backfilled by conversion; they stay as found for investigation.

  ```bash
  # Check (read-only)
  curl -H "Authorization: Bearer $OWNER_TOKEN" -H 'Content-Type: application/json' \
    -X POST "$HUB/api/maintenance/rollback-payloads" -d '{}'
  # Convert (only when the check says convertible=true AND
  # orphan_payload_ids is empty; investigate orphans first, do not
  # convert straight past them. Deploy the old version only after
  # a re-check satisfies the rollback deployment gate)
  curl -H "Authorization: Bearer $OWNER_TOKEN" -H 'Content-Type: application/json' \
    -X POST "$HUB/api/maintenance/rollback-payloads" -d '{"convert":true}'
  ```

  Note also: versions predating archive ignore `archived:` records entirely. If archived history must stay accessible after the rollback, or creators may still create children with an archived `done` task as their `depends_on` parent (the report's `archived_dependency_parent_task_ids` lists those with no active copy; old code checks only the dependency id format, accepts the create, and can never claim the child), restore the needed tasks first with `POST /api/maintenance/unarchive` (subject to the task quota and byte budget) or confirm those parent ids are retired, then run the check/conversion above; inlining archived bodies during conversion only preserves the data for a later re-upgrade — the old version will not surface archived tasks. Even when archived history is not needed, creation keys of still-archived tasks must be handled per the archived-creation-keys precondition and the rollback deployment gate above (restore the listed tasks, resolve conflicts, and re-check to `archived_create_key_count=0` and `create_key_conflict_count=0`, or -- when creation keys are the only remaining issue -- confirm every creator has paused replays; restoring the archived task alone does not resolve a conflict key), or a post-rollback replay duplicates the task or returns the other task carrying the same key.
- To rotate the token, run `npx wrangler secret put COORDINATOR_TOKEN` with a new value, then update every worker. The old token stops working once the new Secret takes effect, so allow a short cutover window; verify the old token then gets `401` on `/api/tasks`. Strongly recommended: also set `COORDINATOR_OWNER_TOKEN` via `npx wrangler secret put COORDINATOR_OWNER_TOKEN` (different from the worker token, >=32 random chars): creating tasks, board/summary reads and approve/cancel/ledger then require the owner token, and a worker token can only register/claim/report — it cannot inject tasks or read other tasks' context. **Independent identities (v0.7, recommended)**: `npx wrangler secret put COORDINATOR_WORKER_TOKENS` with JSON `{"muse-2":{"token":"<32+ random>","capabilities":["research"]}}` binds each token to a worker name and capability ceiling (impersonation 403); once set, the shared `COORDINATOR_TOKEN` stops working and each Muse uses its own token (`COORDINATOR_TOKEN=<own token> worker_client.py --worker muse-2 ...`); revoke by deleting one entry.
- Use `npx wrangler tail` for logs. Never log tokens, credentials from tasks, or full sensitive results.

## 9. Troubleshooting

| Symptom | Check |
|---|---|
| Wrong account after `wrangler login` | Run `npx wrangler whoami`; sign out and sign in with the target account |
| API returns unauthorized after deployment | Confirm the `COORDINATOR_TOKEN` Secret exists and the header is `Authorization: Bearer <token>` |
| Claim returns `204` | No pending task satisfies dependencies/capabilities, or the worker is at its concurrency limit |
| A task keeps being requeued | Missing heartbeats, execution timeout, or a guardrail-rejected result; inspect `/api/events` and task state |
| Tasks disappeared after renaming the Worker | A new name is a new Worker/Durable Object namespace; switch back or migrate data |
| Custom domain does not resolve | Confirm the domain is in the same Cloudflare account and the route, DNS, and certificate are active |

## 10. Security checklist

- Use a random token of at least 32 bytes; keep it only in Secrets and a password manager.
- Never commit real account details, tokens, or webhook secrets.
- Keep passwords, private keys, and long-lived credentials out of task context, results, and artifacts; pass large outputs by artifact reference.
- Periodically review Cloudflare account members, API tokens, and Worker version history.
- Use the [VPS guide](VPS.en.md) when data must stay self-hosted or on a private network.
