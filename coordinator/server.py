"""VPS hub entrypoint: persistent SQLite queue + web board + collaboration API.

Env: HOST (default 127.0.0.1), PORT (9529), DB_PATH (coordinator.db),
     COORDINATOR_TOKEN (collaborator bearer token, >=32 chars),
     COORDINATOR_OWNER_TOKEN (optional, >=32 chars, must differ; when set
     collaborators can only register/claim/report),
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
from .notify import Notifier

PLACEHOLDERS = {"change-me", "changeme", "replace-me", "your-token",
                "your_token", "example-token", "placeholder"}
LOOPBACK = {"127.0.0.1", "localhost", "::1"}

def _check_token(name, value):
    if not value:
        return
    if value in PLACEHOLDERS or value.startswith(("change-me-", "replace-me-")):
        sys.exit(f"{name} is still the example placeholder; set a long "
                 "random token (openssl rand -hex 32)")
    if len(value) < 32:
        sys.exit(f"{name} is too short ({len(value)} chars); use at least "
                 "32 random characters (openssl rand -hex 32)")

def main():
    os.umask(0o077)  # DB/backups created private by default
    host = os.environ.get("HOST", "127.0.0.1")
    token = os.environ.get("COORDINATOR_TOKEN", "")
    owner = os.environ.get("COORDINATOR_OWNER_TOKEN", "")
    allow_no_auth = os.environ.get("ALLOW_NO_AUTH", "") == "1"
    _check_token("COORDINATOR_TOKEN", token)
    _check_token("COORDINATOR_OWNER_TOKEN", owner)
    if token and owner and token == owner:
        sys.exit("COORDINATOR_OWNER_TOKEN must differ from COORDINATOR_TOKEN; "
                 "identical tokens give collaborators full owner access")
    if allow_no_auth and host not in LOOPBACK:
        sys.exit("ALLOW_NO_AUTH=1 refused on non-loopback HOST; "
                 "set COORDINATOR_TOKEN instead")
    if not token and not owner and not allow_no_auth:
        print("warning: no token configured; API will deny all requests "
              "(set COORDINATOR_TOKEN, or ALLOW_NO_AUTH=1 for local dev)",
              file=sys.stderr)
    store = SQLiteStore(os.environ.get("DB_PATH", "coordinator.db"))
    queue = store.load()  # crash resume: running -> pending
    serve(queue, host=host,
          port=int(os.environ.get("PORT", "9529")), store=store,
          token=token, owner_token=owner, allow_no_auth=allow_no_auth,
          notifier=Notifier(bark_key=os.environ.get("BARK_KEY", ""),
              telegram_token=os.environ.get("TELEGRAM_BOT_TOKEN", ""),
              telegram_chat=os.environ.get("TELEGRAM_CHAT_ID", ""),
              webhook_url=os.environ.get("NOTIFY_WEBHOOK_URL", "")))

if __name__ == "__main__":
    main()
