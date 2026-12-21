"""VPS hub entrypoint: persistent SQLite queue + web board + collaboration API.

Env: HOST (default 127.0.0.1), PORT (9529), DB_PATH (coordinator.db),
     COORDINATOR_TOKEN (collaborator bearer token, >=32 chars),
     COORDINATOR_OWNER_TOKEN (optional, >=32 chars, must differ; when set
     collaborators can only register/claim/report),
     COORDINATOR_WORKER_TOKENS (optional JSON {name: token|{token,
     capabilities, max_concurrency}}: independent per-worker identities;
     when set -- including an explicitly empty {} -- the shared
     COORDINATOR_TOKEN no longer grants access; when unset/empty the
     legacy shared-token mode stays alive),
     ALLOW_NO_AUTH=1 (local dev only; refused on non-loopback hosts).

Fail-closed: placeholder/short/identical tokens and no-auth on a
non-loopback host refuse to start instead of silently exposing the hub.
Put an HTTPS reverse proxy in front for external access; the hub itself
speaks plain HTTP on loopback.
"""
import os, sys
from .queue import TaskQueue
from .store import SQLiteStore
from .web import serve
from .identity import parse_worker_tokens, check_token_strength
from .notify import Notifier

PLACEHOLDERS = {"change-me", "changeme", "replace-me", "your-token",
                "your_token", "example-token", "placeholder"}
LOOPBACK = {"127.0.0.1", "localhost", "::1"}

def _check_token(name, value):
    try:
        check_token_strength(name, value)
    except ValueError as e:
        sys.exit(str(e))

def main():
    os.umask(0o077)  # DB/backups created private by default
    host = os.environ.get("HOST", "127.0.0.1")
    token = os.environ.get("COORDINATOR_TOKEN", "")
    owner = os.environ.get("COORDINATOR_OWNER_TOKEN", "")
    # "Configured" vs "never configured" must stay distinct all the
    # way into serve(): unset/empty COORDINATOR_WORKER_TOKENS passes
    # None, leaving the legacy shared token alive; a configured
    # value -- including "{}" (revoke every worker) -- passes the
    # parsed map, which disables shared access. Parsing an unset
    # variable to {} here would silently kill the shared token on
    # every legacy deployment.
    raw_worker_tokens = os.environ.get("COORDINATOR_WORKER_TOKENS")
    identities_configured = raw_worker_tokens is not None \
        and raw_worker_tokens != ""
    try:
        worker_tokens = parse_worker_tokens(raw_worker_tokens) \
            if identities_configured else None
    except ValueError as e:
        sys.exit(str(e))
    allow_no_auth = os.environ.get("ALLOW_NO_AUTH", "") == "1"
    _check_token("COORDINATOR_TOKEN", token)
    _check_token("COORDINATOR_OWNER_TOKEN", owner)
    all_tokens = [t for t in (token, owner) if t] + \
        [spec["token"] for spec in (worker_tokens or {}).values()]
    if len(set(all_tokens)) != len(all_tokens):
        sys.exit("owner/shared/worker tokens must all differ; "
                 "one secret must mean one identity")
    if allow_no_auth and host not in LOOPBACK:
        sys.exit("ALLOW_NO_AUTH=1 refused on non-loopback HOST; "
                 "set COORDINATOR_TOKEN instead")
    # Startup no-token judgment mirrors what serve() will actually
    # accept: the shared token counts only while identities are
    # unconfigured, an explicitly empty identity map with only a
    # shared token (or only ALLOW_NO_AUTH) denies everything, and
    # anon counts only in the no-token loopback-dev shape.
    usable = bool(owner or worker_tokens
                  or (token and not identities_configured)
                  or (allow_no_auth and not identities_configured
                      and not token and not owner))
    if not usable:
        print("warning: no token configured; API will deny all requests "
              "(set COORDINATOR_TOKEN, or ALLOW_NO_AUTH=1 for local dev)",
              file=sys.stderr)
    store = SQLiteStore(os.environ.get("DB_PATH", "coordinator.db"))
    queue = store.load()  # crash resume: running -> pending
    serve(queue, host=host,
          port=int(os.environ.get("PORT", "9529")), store=store,
          token=token, owner_token=owner, allow_no_auth=allow_no_auth,
          worker_tokens=worker_tokens,
          notifier=Notifier(bark_key=os.environ.get("BARK_KEY", ""),
              telegram_token=os.environ.get("TELEGRAM_BOT_TOKEN", ""),
              telegram_chat=os.environ.get("TELEGRAM_CHAT_ID", ""),
              webhook_url=os.environ.get("NOTIFY_WEBHOOK_URL", ""),
              ntfy_server=os.environ.get("NTFY_SERVER", ""),
              ntfy_token=os.environ.get("NTFY_TOKEN", ""),
              ntfy_topic_prefix=os.environ.get(
                  "NTFY_TOPIC_PREFIX", "muse-wake-"),
              ntfy_hmac_key=os.environ.get(
                  "NTFY_WAKE_HMAC_KEY", ""),
              mbark_server=os.environ.get("MBARK_SERVER", ""),
              mbark_topic_secret=os.environ.get(
                  "MBARK_TOPIC_SECRET", ""),
              mbark_topic_prefix=os.environ.get(
                  "MBARK_TOPIC_PREFIX", "muse-wake-"),
              mbark_hmac_key=os.environ.get(
                  "MBARK_WAKE_HMAC_KEY", "")))

if __name__ == "__main__":
    main()
