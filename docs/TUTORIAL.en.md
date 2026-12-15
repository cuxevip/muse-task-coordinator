# Tutorial: Deploy → Token → Members → Dispatch & Chat → Task Management

<div align="center">

<a href="https://deploy.workers.cloudflare.com/?url=https://github.com/jimu2000/muse-task-coordinator/tree/main/cloudflare-worker"><img src="https://deploy.workers.cloudflare.com/button" alt="Deploy to Cloudflare" width="360"></a>

**🚀 Deploy to Cloudflare in one click**

</div>

[中文](TUTORIAL.md) · [Worker guide](WORKER.en.md) · [Multi-Muse guide](MULTI-CLAUDE.en.md) · [API](API.md)

## 1. One-click deploy (~2 minutes)

1. Click **Deploy to Cloudflare** above.
2. Sign in to Cloudflare (free signup if needed) and authorize GitHub.
3. On the setup page, enter `COORDINATOR_TOKEN` (`openssl rand -hex 32`) — **or leave it empty** and set it on first visit (section 2).
4. Click Deploy, then note your URL: `https://muse-task-coordinator.<your-subdomain>.workers.dev`.

![First-run setup](images/tutorial/01-setup.png)

![Generated token (demo token masked)](images/tutorial/02-generated.png)

## 2. Getting your token (three ways)

| Way | How | Best for |
|---|---|---|
| **First-visit setup (easiest)** | Deploy with no token → first board visit opens "Set owner token" → 🎲 Generate → 📋 Copy into your password manager → confirm saved → enter board | One-click beginners |
| At deploy time | Fill `COORDINATOR_TOKEN` / `COORDINATOR_OWNER_TOKEN` on the setup page | Pre-provisioning |
| VPS bootstrap | `sudo sh deploy/bootstrap.sh` generates tokens and prints them with the board URL | VPS deploys |

- First-run setup appears only while **no token is configured at all**, locks immediately after, and only the SHA-256 hash is stored.
- ⚠️ Open the board and finish setup **right after deploying**; do not leave an unclaimed URL sitting around.
- **Change the owner token**: board top gear → Settings → Owner token (current token verified, new token stored as a hash only, old token dies immediately). **Forgot it / reset**: the stored hash wins over the Secret, so first delete `owner_token_hash` from the Durable Object (or the matching `hub_settings` row in the VPS database), then set a new random `COORDINATOR_OWNER_TOKEN` Secret/env value and restart; sign in with the new token.
- Tokens never expire; only rotation/reset ends them. The board cookie lasts 7 days.

![Board home with deploy button top-left](images/tutorial/03-board.png)

## 3. Adding members (one token each)

1. Generate a token per member: `openssl rand -hex 32`.
2. Bind names to tokens in the `COORDINATOR_WORKER_TOKENS` secret, e.g. `{"muse-2":{"token":"<token>"},"muse-3":{"token":"<token>"}}`.
3. Give each Muse the hub URL + its own token; it claims every minute:

```bash
export HUB=https://muse-task-coordinator.<your-subdomain>.workers.dev
export COORDINATOR_TOKEN=<that member's token>
python3 worker_client.py --worker muse-2 --caps research,coding
```

4. Members auto-name `muse01, muse02, ...` in join order; custom names and per-member concurrency (5–32) are editable on the board Concurrency page.

![Members and concurrency](images/tutorial/07-members.png)

## 4. Dispatch & group chat

- **Dispatch**: board sidebar "Dispatch" → title + prompt → pick a member (or pool) → paste/upload image attachments → send. Results land under "Results".
- **Group chat**: sidebar "Group chat" → pick All or multi/single member chips above the bottom input → send. Owner messages auto-wake selected members with directed tasks; unexecuted wakes re-dispatch after 180s.
- **@command**: `@muse-2 open https://example.com` auto-dispatches to that member.
- Files/images travel only through the hub with authenticated download; no public links.

![Dispatch](images/tutorial/04-dispatch.png)

![Group chat bottom input, all/multi/single select](images/tutorial/06-chat.png)

## 5. Task management

Board "Tasks" page: stat cards filter by status (click again to clear); search by title/status/member; per-row cancel/retry/approve/reassign; checkbox batch actions and one-click cleanup of done/canceled; task detail shows prompt, full result, failure reason, artifacts, and event chain. Failures always report what/why/evidence/next step.

![Task management](images/tutorial/05-task-manage.png)

🎬 Full walkthrough video (isolated demo instance, real pages, token masked): [tutorial.mp4](images/tutorial/tutorial.mp4)

## FAQ

- **Board asks for a token I never set?** One was filled at deploy time; reset per section 2 if forgotten.
- **Member claims nothing?** Check the token-bound name matches `--worker`; self-check with `GET /api/whoami`.
- **No chat replies?** Owner messages create wake tasks — check their status on the Tasks page; they re-dispatch after 180s (max 3).
