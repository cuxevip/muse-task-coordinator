# Tutorial: Deploy → Token → Members → Dispatch & Chat → Tasks → Domain/IP & Certificates → Add Muse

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

## 3. Adding a new Muse (one step: preauthorized claim)

No manual tokens, no secret edits, no code handoff. **Owner (30s)**: board sidebar "Add Muse" → name (e.g. `muse-6`) → keep "Preauthorized claim" checked → generate, and send the new Muse this one command (swap in its name):

```bash
curl -fsSL https://raw.githubusercontent.com/jimu2000/muse-task-coordinator/main/scripts/switch-hub.py -o /tmp/switch-hub.py && python3 /tmp/switch-hub.py --hub https://your-hub.example.com/muse --claim-code <one-time-claim-code> --worker muse-6
```

**New Muse (paste and run)**: the script claims its own token inside the preauthorized window (one-time claim code embedded, never in chat) → token lands in local `~/.muse-hub/token` (600) → `health` + `whoami` self-test → claims its wake task → checks in to group chat. Any failure rolls back with a four-element report. It then polls every 60s (`scripts/poll-hub.py` reads local config+token). Members auto-name `muse01, muse02, ...`; rename and per-member concurrency (5–32) live on the board. Windows default to 30 minutes (up to 24h, revocable, one-time); expired/claimed/revoked all refuse — just generate again. Lost token / 401 uses the same command; manual `COORDINATOR_WORKER_TOKENS` binding is an advanced fallback only.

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


## 6. Quick-add at install + adding later

VPS bootstrap asks domain vs IP first (section 8), then how many new Muses to quick-add (default 3, 0 = none, max 20; `MUSE_QUICK_ADD_COUNT` / `MUSE_QUICK_ADD="muse-1 muse-2"` presets). It preauthorizes each name and prints one claim command per member — send each to its Muse. The Worker route has no installer printout: use board "Add Muse" (batch: start number + count) after deploying. Later adds/revokes/rotations all live under "Add Muse" / "Manage Muse".

## 7. Changing domain / main address (no reinstall)

1. Point the new domain's DNS at the VPS; 2. `MUSE_DOMAIN=new.example.com sudo -E sh deploy/nginx-auto.sh` re-issues the certificate and writes the 443 site; 3. board "Config push" sends the new address, online workers follow automatically (rollback on self-test failure); 4. offline members get one host-only command (`switch-hub.py --hub https://new.example.com/muse --worker <name>`, no `--claim`, token kept). IP installs switch the same way and gain a real certificate.

## 8. Domain or IP? Certificates in detail

| Way | URL | Certificate | Best for |
|---|---|---|---|
| **Domain (recommended)** | `https://hub.example.com/muse` | Let's Encrypt, no browser warning, auto-renew | Long-term, sharing with members |
| IP | `https://203.0.113.10/muse` | Tries Let's Encrypt IP cert, falls back to self-signed (browser warning expected) | No domain, trial install |
| Cloudflare Worker | `https://xxx.workers.dev` | Cloudflare issues and renews automatically | Zero servers |

**Domain steps**: 1) DNS A record `hub` → VPS public IP (on Cloudflare use **grey-cloud DNS only** first; orange-cloud proxy blocks cert validation troubleshooting); 2) open ports 80 and 443 in the cloud firewall/security group (80 is for validation + redirect); 3) pick "bind domain" in bootstrap, or `MUSE_DOMAIN=hub.example.com sudo -E sh deploy/nginx-auto.sh`; 4) issuance is automatic — DNS-01 when Cloudflare credentials exist, otherwise certbot webroot HTTP-01 — and certbot renews + reloads nginx on schedule; 5) verify: browser shows no warning and `curl -I https://hub.example.com/muse/api/health` returns 200.

**Cert failure checklist**: DNS not propagated (`dig +short hub.example.com` must equal the VPS IP); port 80 busy/blocked; orange cloud still on (switch to grey and re-issue); typo in the domain. **IP route**: bootstrap auto-detects the public IP; click through the self-signed warning; member commands carry the IP URL; buying a domain later follows section 7 with tokens and data unchanged.

## 9. Adding a new Muse step by step (simulation allowed)

A simulated demo uses a demo name (e.g. `demo-muse`) and placeholder URL, labeled "simulation", with steps identical to real onboarding:

1. Board "Add Muse" → name (lowercase/digits/hyphens; owner/all/system reserved) → keep "Preauthorized claim" → window (default 30 min, max 24h) → generate. Batch: start number + count.
2. Copy the whole generated command unchanged (one-time claim code inside; never split or edit it).
3. Send it to the new Muse; it pastes and runs it. Success prints its name and online state. Failure prints four elements — expired/claimed/revoked means regenerate on the board, never hand over a token manually.
4. Verify online three ways: members page shows online + fresh heartbeat; a check-in appears in group chat; a small test task gets claimed and answered. Offline over 10 minutes flags red.
5. Manage later: rename, concurrency (5–32), priority, revoke (also voids pending claim windows and releases locks), re-preauthorize. Quota-exhausted members yield instead of starving; directed tasks still run.

## 10. Feature tour (board, item by item)

- **Tasks/results**: stat-card filters, search, batch cancel/approve/retry/reassign, detail event chain, four-element failures.
- **Group chat**: all/multi/single wakes only the picked members; attach or paste images/files, thumbnails, inline video playback, incremental refresh; repeated owner messages merge into one wake, speaking dissolves it.
- **Dependency graph**: `depends_on` gates claiming until upstream finishes; with no edges it draws unfinished tasks as isolated nodes.
- **Activity stream**: events append every 5s; **scheduled dispatch** templates on the Activity page create tasks on cadence.
- **Resource locks**: conflicts report holder and expiry; leases auto-release.
- **Settings**: top gear changes owner token/password, language/theme, concurrency/member links; version and GitHub icon stay in the top bar; mobile zoom locked, layout responsive.
- **Config push / one-click switch**: host-only address changes keep tokens, online members follow, failures roll back.

## FAQ

- **Board asks for a token I never set?** One was filled at deploy time; reset per section 2 if forgotten.
- **Member claims nothing?** Check the token-bound name matches `--worker`; self-check with `GET /api/whoami`.
- **No chat replies?** Owner messages create wake tasks — check their status on the Tasks page; they re-dispatch after 180s (max 3).
