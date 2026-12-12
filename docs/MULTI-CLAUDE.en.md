# Bringing Several Muse Agents Together on One Task Queue

[中文](MULTI-MUSE.md) · [Worker guide](WORKER.en.md) · [VPS guide](VPS.en.md) · [Deploy prompts for Muse](DEPLOY-PROMPT.en.md) · [API](API.md) · [Examples](EXAMPLES.md)

Whichever hub you deploy — Cloudflare Worker, VPS systemd, or VPS Docker — gathering several Muse agents works the same way: **deploy exactly one hub, point every Muse at the same hub URL, give each one its own identity token (`COORDINATOR_WORKER_TOKENS`, bound to its name, v0.7) and a unique name**; the legacy shared token stops working once identities are configured and remains only for trusted-collaborator mode. The hub is a task queue and result collection point, not a group chat, and it does not share memory between Muse agents: put the background in each task's `context`, and upstream results reach downstream tasks via `upstream_results` in the claim envelope.

```text
Owner / lead Muse (splits work, creates tasks, verifies, summarizes)
                    │  POST /api/tasks
                    ▼
        ┌────────────────────────┐
        │ Collaboration hub       │
        │ (deploy exactly one:    │
        │  Worker or VPS)         │
        └────────────────────────┘
          ▲          ▲          ▲
   muse-research  muse-coder  muse-reviewer
   (claim / heartbeat / result, unique name + caps each)
```

## 1. Pick one hub option

| Option | Hub URL (shared by every Muse) | Fits |
|---|---|---|
| Cloudflare Worker | `https://muse-task-coordinator.<your-subdomain>.workers.dev` or your custom domain | No server to maintain; Muse agents on different networks/accounts |
| VPS + systemd | HTTPS reverse-proxy domain, e.g. `https://coordinator.example.com`; same host / private network may use `http://127.0.0.1:9529` or a private address | Self-hosted data |
| VPS + Docker | Same as systemd: HTTPS domain externally, localhost/private address locally | Self-hosted data, container operations |

Deployment steps: [WORKER.en.md](WORKER.en.md), [VPS.en.md](VPS.en.md). Notes:

- **Do not deploy one hub per Muse** — their queues would be invisible to each other. Every Muse must point at the same `$HUB`.
- A VPS hub binds `127.0.0.1:9529` by default. Muse agents on other networks must come in through the HTTPS reverse-proxy domain; never expose `9529` publicly and never send the token over plain HTTP.
- All participants share one worker token, `COORDINATOR_TOKEN` (register/claim/report only). The owner token `COORDINATOR_OWNER_TOKEN` (strongly recommended; the VPS installer generates it) stays with the owner/lead Muse for creating tasks, board/summary reads, and approve/cancel/ledger; do not hand it to ordinary workers. The two tokens must differ.

## 2. Give each Muse a name and capabilities

Each Muse (or sub-agent/script) gets a unique `--worker` name; duplicate names overwrite each other's capability card and fight over one identity. Capabilities are declared with `--caps`; a task's `required_capabilities` must be fully covered by the claimer, otherwise it cannot claim (returns `204`).

| Example name | Example `--caps` | Role |
|---|---|---|
| `muse-research` | `research,web` | Research, source gathering |
| `muse-coder` | `coding,testing` | Implementation, tests |
| `muse-reviewer` | `review,security` | Review, acceptance |

## 3. How each Muse joins

### Option A: Muse can run commands (recommended)

On each Muse's machine/environment, clone the repo and run the worker client in its own terminal (or background process). Take the token from your password manager into an environment variable or a mode-600 file only — never paste it into chat or commit it:

```bash
git clone https://github.com/jimu2000/muse-task-coordinator.git
cd muse-task-coordinator
export HUB='https://coordinator.example.com'   # Worker option: your *.workers.dev URL
read -rsp 'Coordinator token: ' COORDINATOR_TOKEN; echo; export COORDINATOR_TOKEN    # paste from password manager, no echo

# Muse 1: research
python3 worker_client.py --hub "$HUB" \
  --worker muse-research --caps research,web --tools web \
  --max-concurrency 1 --command '<agent command>'

# Muse 2: coding (on its own machine/terminal, different name and caps)
python3 worker_client.py --hub "$HUB" \
  --worker muse-coder --caps coding,testing --tools git,python \
  --max-concurrency 1 --command '<agent command>'

# Muse 3: review
python3 worker_client.py --hub "$HUB" \
  --worker muse-reviewer --caps review,security --tools git \
  --max-concurrency 1 --command '<agent command>'
```

The client registers the capability card, claims tasks, heartbeats every 60 seconds, and posts results. `--command` is your local command that hands the task envelope JSON (stdin) to that Muse/agent and writes the result to stdout; its exact form depends on how you run your agent. Only run trusted commands. Test each with `--once` first, then drop it for resident polling. When a task sets `acceptance`, the agent must output JSON with the body in the `result` field after actually verifying acceptance, e.g. `{"result": "report text", "acceptance_passed": true}` (other fields are discarded, leaving an empty result); plain text is rejected as not accepted (422) and retried. Use `--attest-acceptance` only when the command itself performs the acceptance check. Several Muse agents on one machine just use different `--worker` names per process; Muse agents under different accounts or on different machines join the same queue as long as they can reach the same `$HUB` and hold the token.

### Option B: Muse can only send messages, no resident process

Send that Muse the block below so it joins over the API (fill in the real hub URL; have it read the token from a secure channel/environment variable you provide — never send the token in plain chat):

```text
Join the Muse Task Coordinator queue:
- Hub URL HUB=<hub URL>; read the token from the COORDINATOR_TOKEN environment variable and never repeat it.
- Your worker name is worker=<unique name, e.g. muse-research>, capabilities=<e.g. research,web>.
- First POST $HUB/api/workers to register your capability card, then POST $HUB/api/claim to claim work (204 means nothing eligible yet; retry later).
- After claiming, do only the task in the envelope: background is in context, upstream results in upstream_results; you share no memory with other Muse agents.
- During long work, POST $HUB/api/message with a heartbeat every 60 seconds; if you need the owner's decision, send input_required and stop (this releases your claim); after the owner approves, the task returns to pending, so claim it again and use the new envelope's claim_id — submitting under the old claim returns 409, and another capable worker may claim it first.
- When done, POST $HUB/api/message with a result (ok, result, artifacts references; if the task has acceptance, include acceptance_passed:true only if truly verified).
- Never put passwords, private keys, or tokens in results; pass large outputs as artifacts references.
```

If a Muse's environment can neither run commands nor make HTTP requests, it cannot connect to the hub directly: a Muse/script that can run commands must claim and report on its behalf, or the task must be relayed manually. The hub does not magically link separate chat windows.

## 4. How the lead Muse dispatches and collects

The lead Muse (or the owner) splits the work, creates tasks, watches progress, and verifies. Creating tasks and reading state use the **owner token** (the worker token gets 403):

```bash
read -rsp 'Owner token: ' OWNER_TOKEN; echo
```

Write self-contained background, capability requirements, dependencies, and acceptance criteria into each task:

```bash
# Task 1: research (claimed by muse-research)
curl -sS -X POST "$HUB/api/tasks" -H "Authorization: Bearer $OWNER_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"title":"Research options","prompt":"Find and compare the viable options","context":"Full background and constraints; workers share no memory","role":"research","expected_output":"Markdown comparison report","acceptance":"Conclusions backed by evidence; unknowns listed separately","priority":10,"required_capabilities":["research"],"idempotency_key":"proj-research-1"}'
# Note the returned task id; task 2 depends on it (claimed by muse-coder, envelope carries upstream_results)
curl -sS -X POST "$HUB/api/tasks" -H "Authorization: Bearer $OWNER_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"title":"Implement","prompt":"Implement per the research conclusion and run tests","context":"Repo and constraints...","role":"coding","expected_output":"Code + test results","acceptance":"All tests pass; report commands and results","depends_on":["<task-1-id>"],"required_capabilities":["coding"],"idempotency_key":"proj-code-1"}'
# Task 3: review (depends on task 2, claimed by muse-reviewer)
curl -sS -X POST "$HUB/api/tasks" -H "Authorization: Bearer $OWNER_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"title":"Review","prompt":"Review the implementation and list problems","context":"Review scope and standards...","role":"review","expected_output":"Issue list (say so explicitly if none)","acceptance":"Verify each claim; no speculation","depends_on":["<task-2-id>"],"required_capabilities":["review"],"idempotency_key":"proj-review-1"}'
```

Watch progress and collect results:

```bash
curl -sS "$HUB/api/workers" -H "Authorization: Bearer $OWNER_TOKEN"   # who is online, caps, completions
curl -sS "$HUB/api/state"   -H "Authorization: Bearer $OWNER_TOKEN"   # one-shot queue state
curl -sS "$HUB/api/summary" -H "Authorization: Bearer $OWNER_TOKEN"   # counts + Markdown summary
curl -sS "$HUB/api/export.md" -H "Authorization: Bearer $OWNER_TOKEN" -o muse-summary-report.md
```

Or open the board at `$HUB/`. A task in `input_required` returns to `pending` after the owner calls `POST /api/tasks/{id}/approve`; stop a chain with `POST /api/tasks/{id}/cancel` (both need the owner token when one is set). Full fields: [API.md](API.md). One-shot DAG dispatch demo: `orchestrator_demo.py` ([EXAMPLES.md](EXAMPLES.md) section 5).

## 5. Gathering verification checklist

1. `curl "$HUB/health"` responds; `/api/tasks` with the token returns JSON, without it returns `401`.
2. After each Muse starts its client (or registers), `/api/workers` shows every unique name with `online:true`.
3. The lead Muse creates one test task (`required_capabilities` aimed at one Muse); confirm only that Muse claims it, heartbeats appear while running, it ends `done`, and `/api/summary` shows the result.
4. Create a downstream task with `depends_on`; confirm it cannot be claimed before the upstream finishes, and its claim envelope carries `upstream_results` afterwards.

## 6. Troubleshooting

| Symptom | Check |
|---|---|
| A Muse cannot claim (`204`) | Do its `--caps` cover the task's `required_capabilities`? Are all dependencies `done`? Is `--max-concurrency` full? |
| A Muse is missing from `/api/workers` | Is its `$HUB` the same as everyone else's (not a second hub)? Correct token (`401`)? Client process still running? |
| Two Muse agents keep replacing each other | Duplicate `--worker` name; restart with unique names |
| Tasks keep being requeued | No heartbeats during execution (default requeue after 300s); `worker_client.py` heartbeats automatically, raw API callers must send their own |
| VPS hub unreachable from outside | Localhost-only binding is expected; remote Muse agents use the HTTPS reverse-proxy domain, never `9529` directly |
| Result rejected (`422`) | Tasks with `acceptance` need `acceptance_passed:true`; results over 50KB or containing credential-like patterns are rejected — pass large outputs as `artifacts` references |
