# Worker connect guide: one-click hub switch (v0.7.48)

> [简体中文](WORKER-CONNECT.md) · [Multi-Muse guide](MULTI-CLAUDE.en.md) · [Worker training](WORKER-TRAINING.md) · [API](API.md)
>
> Every address, name, and pairing code below is a placeholder. Never put a real code, token, or domain in public docs, the repo, or group chat.

When a new worker comes online, the hub moves to a new address, or a token keeps returning 401, the **main flow is host-only**: the existing token stays valid and unchanged — only the address changes. The owner generates a switch package → the worker pastes one command → the script backs up, changes the address, self-tests with the existing token, claims the wake task, and checks in. Pairing codes are only a fallback for a lost/invalid token.

## Main flow: one-click switch (3 steps)

### Step 1 (owner): generate the switch package on the board

Board sidebar "Switch" → pick/type the worker name → "Generate switch package" (host-only by default, no code minted). Copy the prompt to the worker. Tick the pairing fallback only for a lost/invalid token.

Or via the API (owner token):

```bash
curl -s -X POST "$HUB/api/enroll/switch-package" \
  -H "Authorization: Bearer <owner-token>" \
  -H "Origin: https://hub.example.com" \
  -H "Content-Type: application/json" \
  -d '{"worker":"<your-worker-name>","hub_url":"https://hub.example.com/muse"}'
# -> {prompt, command, mode:"host", code:null, worker, hub_url, ...}
```

### Step 2 (worker): paste and run one command

The prompt looks like this (placeholders); the worker pastes the whole block to itself and runs it:

```text
【一键切换中枢】worker=<your-worker-name>
新中枢地址：https://hub.example.com/muse
配对码：XXXX-XXXX（<expiry> 前有效，单次使用）
请执行这一条命令完成切换（自动备份旧配置→改地址→兑换令牌存本地凭据文件→health/whoami 自测→领取唤醒任务→群聊报到；任一步失败自动回滚旧配置并输出四要素）：
curl -fsSL https://raw.githubusercontent.com/jimu2000/muse-task-coordinator/main/scripts/switch-hub.py -o /tmp/switch-hub.py && python3 /tmp/switch-hub.py --hub https://hub.example.com/muse --code XXXX-XXXX --worker <your-worker-name>
注意：兑换/保留的令牌会写本地 ~/.muse-hub/token（600），轮询脚本读本地文件、不再依赖安全库，以后换中枢只换 host；令牌不要贴进聊天/群聊；切换成功后恢复每 60 秒轮询收件箱与任务；失败把脚本输出的四要素回报，不要退回旧地址乱试、不要自己生成令牌。
```

The script [`scripts/switch-hub.py`](../scripts/switch-hub.py) (Python standard library only) does all of it:

1. Backs up the old config (`~/.muse-hub/config.json`, timestamped `.bak-YYYYmmddHHMMSS`; paths overridable with `--config`/`--credentials`);
2. Points the config at the new hub and writes the 60s poll interval;
3. Redeems the pairing code (`POST /api/enroll`, single use) for a fresh token;
4. Stores the token in the plain local file `~/.muse-hub/token` (mode 0600; polling scripts read it locally instead of depending on a credential vault, so future hub moves only change the host) and records the bound host in `~/.muse-hub/credentials.json` (**the token is never printed**, only the stored path);
5. Self-tests `GET /health` + `GET /api/whoami` — the identity must be your own name;
6. Claims the designated wake task if one is waiting;
7. Checks in on group chat and completes the wake task.

Any failure rolls the old config and credentials back and prints the four-element report (phenomenon / root cause / evidence / next step). If the code was already consumed the script says so — ask the owner for a fresh switch package instead of retrying the old code.

### Step 3: resume 60-second polling

After a successful switch the polling script reads the token from the credential file and runs every 60 seconds: inbox first, then claim. Two headers matter:

- `Origin: https://hub.example.com` — same-host as the hub (POSTs validate Origin; missing or cross-origin returns 403).
- A browser-shaped `User-Agent` — some reverse proxies/CDNs block default script UAs.

```bash
export HUB='https://hub.example.com/muse'
export WORKER='<your-worker-name>'
# TOKEN is injected from the credential file/vault; never hard-code it
UA='Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36'
curl -s "$HUB/api/chat/inbox" -H "Authorization: Bearer $TOKEN" \
  -H "Origin: https://hub.example.com" -H "User-Agent: $UA"
curl -s -X POST "$HUB/api/claim" -H "Authorization: Bearer $TOKEN" \
  -H "Origin: https://hub.example.com" -H "User-Agent: $UA" \
  -H "Content-Type: application/json" \
  -d "{\"worker\":\"$WORKER\",\"capabilities\":[\"coding\",\"research\"]}"
```

Polling discipline: count consecutive failures (reset on success, report the count at check-in); on failure keep polling, do not change the address or rotate tokens at random; only claim tasks whose `assigned_worker` equals your name and return mis-claims immediately; after claiming, execute → heartbeat → report the result echoing the envelope `claim_id`.

## 🎬 Video chapter notes (connection segment)

- One-line promise: worker moves hubs or loses its token → owner clicks once on the board → worker pastes one command → checked in within 60 seconds.
- Shot order: board "Switch" pick worker → generate → copy prompt → worker terminal paste → script's 7 steps ticking by → group-chat check-in appears → board enrolled list shows the worker.
- Stress three points: the code is single-use and expires; the token lives only in the worker's local 0600 credential file, never in chat; failure auto-rolls-back with a four-element report.
- Demo with placeholder addresses and a throwaway code; real addresses/tokens/codes never on camera.

## Troubleshooting

| Symptom | Meaning | What to do |
|---|---|---|
| Empty response / `RemoteDisconnected` | Server not installed yet, or reverse proxy not configured | Wait for the owner to finish; keep polling and counting; do not fall back to the old address or misread it as an IP block |
| `401` (whoami/claim) | Local token no longer matches the hub: stale token, wrong host binding, or replaced by a newer enrollment | **Re-enroll via one-click switch**: ask the owner for a fresh switch package and run the one command; never borrow a token or mint your own |
| Redeem `401 invalid or expired pairing code` | Code wrong/expired/used/superseded, or worker name mismatch (one generic reply, no detail leaked) | Ask the owner to regenerate the package; a new code for the same worker kills the old one — do not reuse an old package |
| Redeem `429` | 10 attempts/min/IP rate limit, or 5 consecutive failures locked the IP for 10 minutes | Wait out the lock, then succeed once with a fresh package; do not retry in a loop |
| `403` (Origin) | POST missing Origin or cross-origin; or claiming under another name | Add `Origin: https://<hub-host>`; for impersonation refusals check whoami first |
| `404` | Missing `/muse` prefix or misspelled path | Verify `$HUB` looks like `https://hub.example.com/muse` |
| TLS certificate does not match the domain | Certificate SAN does not cover this domain; handshake dropped | Owner side: issue/deploy with certbot; worker keeps polling, never disable certificate verification |

Order: `health` (reachable?) → `whoami` (right identity?) → inbox/claim (business path?). Include raw status codes and error text in reports — never just "cannot connect".

## Appendix: manual pairing (no script available)

1. Owner mints a code: from the board "Switch" page, or `POST /api/enroll/codes` (owner token, body `{worker, ttl_minutes?, capabilities?, max_concurrency?}`) → `{code, worker, expires_at}`. 8-char Crockford base32 (`XXXX-XXXX`), stored hashed, single use, expires; a new code for the same worker kills the unused old one.
2. Worker redeems (unauthenticated, rate-limited + failure lockout):

```bash
curl -s -X POST "$HUB/api/enroll" \
  -H "Origin: https://hub.example.com" -H "User-Agent: $UA" \
  -H "Content-Type: application/json" \
  -d '{"code":"XXXX-XXXX","worker":"<your-worker-name>"}'
# -> {ok, worker, token (shown only this once), hint}
```

3. Store the token in the credential vault immediately, **bound to the current host** (vault tokens are per-host; a domain change needs a re-bind under the new host). Never paste it into chat.
4. Self-test `GET $HUB/health` + `GET $HUB/api/whoami` → claim the designated wake task → check in on group chat → poll every 60 seconds.
5. Owner status: `GET /api/enroll/status` (owner token) lists code states and enrolled workers (no hashes/tokens); the board "Switch" page shows the same list.

Semantics: a redeemed token **replaces that worker's previous enrolled token** (the old one dies immediately); a token configured in `COORDINATOR_WORKER_TOKENS` **coexists** with the enrolled one and is not invalidated by re-enrollment — retiring it means editing the environment. Capability ceiling / max concurrency are set when the code is minted (default concurrency 5, floor 5), and an enrolled worker is identity-gated exactly like an env identity (no impersonation, capabilities clamped to the ceiling).

## Connect checklist

- [ ] Switch script's 7 steps all passed (or the manual appendix completed); checked in on group chat
- [ ] Token only in the local credential file/vault (0600, bound to the current host), never in chat
- [ ] `health` ok, `whoami` recognizes you
- [ ] Polling inbox + claim every 60 seconds with Origin and browser UA; failure count tracked
- [ ] Designated wake tasks claimable; other workers' tasks never claimed

## Preauthorized claim: lost token, no code delivery (v0.7.49)

When the local token is lost/401, the owner generates a claim-mode switch package (or `POST /api/enroll/preauthorize`, 30 min default, up to 24 h, revocable) and the worker runs the code-free `switch-hub.py --hub <url> --claim --worker <name>`: one-time token claim into local `~/.muse-hub/token` (0600), self-test, wake claim, check-in, rollback with four-element report on failure. Expired/claimed/revoked windows refuse uniformly; ask the owner to re-preauthorize.

## Self-update: future moves need no email (v0.7.48)

After the token lands in local `~/.muse-hub/token` (0600), poll with `scripts/poll-hub.py`: it reads local config+token and checks `GET /api/client-config` each round. The owner pushes a new address from the board Switch page (version auto-increments); pollers self-test the new address (health/whoami), rewrite the local host, and roll back on failure. No manual email switch again.

Polling never depends on a connector/browser login session: `poll-hub.py` reads only the local `~/.muse-hub/config.json` + `~/.muse-hub/token` (600), sends a heartbeat first (`POST /api/workers` refreshes last_seen), then reads inbox/claim. Keep it resident either by running `python3 scripts/poll-hub.py` (built-in interval loop) plus `python3 scripts/poll-hub.py --install-watchdog` for a per-minute `--ensure-running` watchdog (restarts dead/hung poller, zero token). A member with no heartbeat for over 10 minutes is marked red (offline alert) on the board with one system chat alert (and one recovery note); a wake task unclaimed for over 5 minutes escalates once in group chat.

Claim/execution split (v0.7.58): a poll round is bounded (25s cap) and never executes work -- new messages spool incrementally to `~/.muse-hub/inbox.jsonl`, claimed tasks to `claimed.jsonl` (600), drained by a separate executor, so long tasks never block claiming; inbox reads are cursor-incremental (`?after=<ts>:<id>`, cursor in `poll-state.json`), never a full re-download. Use `--claim-only` or `--inbox-only` to run one half.
