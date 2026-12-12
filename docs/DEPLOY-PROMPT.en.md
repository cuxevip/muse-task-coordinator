# One-click deploy prompts to send to Muse

[中文](DEPLOY-PROMPT.md) · [Worker guide](WORKER.en.md) · [VPS guide](VPS.en.md) · [Multi-Muse guide](MULTI-CLAUDE.en.md)

Copy any block below and send it to your Muse (or any AI assistant that can run commands); it will deploy the hub using this repo's automatic deployment and verify it. The prompts state the safety boundaries: the token goes only into a Secret or a mode-600 config file, never into chat or Git; after deploying it must verify `/health` and an authenticated `/api/tasks`, then report the hub URL and the worker onboarding command.

## Option 1: Cloudflare Worker (recommended, no server)

**How several Muse agents gather under this option**: deploy exactly one Worker hub; every Muse (any account/machine) connects to the same `*.workers.dev` URL with the same `COORDINATOR_TOKEN`, each running `worker_client.py` under a unique `--worker` name and `--caps`; the lead Muse creates tasks and collects via `/api/workers` and `/api/summary`. Do not deploy one Worker per Muse. Full steps, the join prompt for a message-only Muse, and the verification checklist: [MULTI-CLAUDE.en.md](MULTI-CLAUDE.en.md).

```text
Deploy the Muse Task Coordinator hub to Cloudflare Worker for me. Repo: https://github.com/jimu2000/muse-task-coordinator , guide: docs/WORKER.en.md section 0.
Requirements:
1. Prefer the one-click button: if you can use a browser, open the Deploy to Cloudflare button in the README and follow the setup page. Otherwise clone the repo and deploy with wrangler from cloudflare-worker/.
2. Token: generate COORDINATOR_TOKEN with openssl rand -hex 32 and remind me to save it in my password manager through a secure channel first, then store it only as a Cloudflare Secret (wrangler secret put or the one-click setup page). Never paste the token into chat or commit it, and do not repeat it in your report.
3. Verify after deploy: /health responds, /api/tasks with the token returns JSON, without the token returns 401.
4. Report: hub URL, Worker name, verification results, and the worker onboarding command COORDINATOR_TOKEN=<token> worker_client.py --hub <url> --worker muse-2 --caps research,coding --command '<agent command>' (placeholder for the token).
5. Also set up automatic updates one way or the other: GitHub Actions (docs/WORKER.en.md section 0; CLOUDFLARE_API_TOKEN / CLOUDFLARE_ACCOUNT_ID secrets) or Workers Builds git integration. If you cannot finish it, list exactly what is missing.
6. Explain how to gather several Muse agents on this hub: all of them connect to the same workers.dev URL and share one token (distributed via password manager/secure channel, never pasted in chat), each running worker_client.py under a unique --worker name (e.g. muse-research/muse-coder/muse-reviewer) and --caps; give me the onboarding command template per worker (token as placeholder), one test-task verification, and point to docs/MULTI-CLAUDE.en.md.
If a step needs my Cloudflare login or a confirmation click, stop and tell me where to click; do not bypass login or send credentials to third parties.
```

## Option 2: VPS (self-hosted)

**How several Muse agents gather under this option**: install exactly one hub on one VPS (systemd or Docker); every Muse connects to that same hub with the same `COORDINATOR_TOKEN`, each running `worker_client.py` under a unique `--worker` name and `--caps`. Only a Muse on the same host may use the localhost address; Muse agents on other machines (including the private network) must use the HTTPS reverse-proxy domain, never `9529` directly. The lead Muse creates tasks and collects via `/api/workers` and `/api/summary`. Do not install one hub per Muse. Full steps: [MULTI-CLAUDE.en.md](MULTI-CLAUDE.en.md).

```text
Deploy the Muse Task Coordinator hub to my VPS. Repo: https://github.com/jimu2000/muse-task-coordinator , guide: docs/VPS.en.md section 2.
Requirements:
1. Run the one-click script as root on the VPS: curl -fsSLO https://raw.githubusercontent.com/jimu2000/muse-task-coordinator/main/deploy/bootstrap.sh && less bootstrap.sh && sudo sh bootstrap.sh
   It installs deps, clones the source, generates a token, starts the systemd service, and health-checks it; rerunning updates in place and keeps the existing token and database.
2. The generated COORDINATOR_TOKEN is shown once: remind me to save it in my password manager immediately, never forward it to other chats or commit it; keep /etc/muse-coordinator.env at mode 600.
3. Verify: systemctl status muse-coordinator is healthy, curl http://127.0.0.1:9529/health responds, /api/tasks with the token returns JSON, without it returns 401.
4. External access: the hub binds 127.0.0.1:9529 only; never open 9529 to the internet. For remote workers, add an HTTPS reverse proxy per docs/VPS.en.md section 4 (I will provide the domain); firewall allows SSH and HTTPS only.
5. Report: service status, health-check results, the backup command (sudo sh /opt/muse-task-coordinator-src/deploy/backup_sqlite.sh, default source directory), how to update (rerun the one-click script), and the worker onboarding command (token as placeholder).
6. Explain how to gather several Muse agents on this hub: all of them connect to the same hub URL (HTTPS domain from other machines including the private network, localhost only on the same host) and share one token (distributed via password manager/secure channel, never pasted in chat), each running worker_client.py under a unique --worker name (e.g. muse-research/muse-coder/muse-reviewer) and --caps; give me the onboarding command template per worker (token as placeholder), one test-task verification, and point to docs/MULTI-CLAUDE.en.md.
Stop and ask me before any irreversible action such as deleting machines, disks, or changing production config.
```

## Option 3: Let Muse choose

**How several Muse agents gather under this option**: Muse first picks and deploys one hub (Worker or VPS); gathering is then identical either way — every Muse connects to the same hub URL, shares one token, and claims work under a unique name and caps while the lead Muse splits and summarizes. The only difference is the URL: `*.workers.dev` for Worker, an HTTPS domain for a remote VPS. Full steps: [MULTI-CLAUDE.en.md](MULTI-CLAUDE.en.md).

```text
I want to deploy the Muse Task Coordinator multi-Muse hub. Repo: https://github.com/jimu2000/muse-task-coordinator .
First decide which fits me: Cloudflare Worker one-click (docs/WORKER.en.md section 0) if I have a Cloudflare account and do not want to maintain a server; the VPS one-click script (docs/VPS.en.md section 2) if I already have a VPS or want self-hosted data.
Then deploy per that guide and verify /health plus authenticated /api/tasks. The token goes only into a Secret or a mode-600 config file, never into chat or Git. Report the hub URL, verification results, and the worker onboarding command (token as placeholder). Also explain how to gather several Muse agents on this hub: all connect to the same hub URL, share one token, and run worker_client.py under unique --worker names and --caps while the lead Muse splits work and summarizes; include one test-task verification and point to docs/MULTI-CLAUDE.en.md. Stop and ask me for any login or confirmation step.
```

## Notes

- All three prompts can be copied as-is; point them at your fork if you have one, and swap the Worker button / VPS script URL accordingly.
- If Muse needs your Cloudflare login, VPS SSH access, or a domain, it should ask how you want to provide access; never send passwords, private keys, or tokens in plain chat.
- Day-to-day use after deployment (creating, claiming, and returning tasks; the worker client) is in [WORKER.en.md](WORKER.en.md) sections 5-7 or [VPS.en.md](VPS.en.md) section 5; the full multi-Muse gathering guide is [MULTI-CLAUDE.en.md](MULTI-CLAUDE.en.md).
