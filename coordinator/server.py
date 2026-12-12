"""VPS hub entrypoint: persistent SQLite queue + web board + collaboration API.

Env: HOST (default 127.0.0.1), PORT (9529), DB_PATH (coordinator.db),
     COORDINATOR_TOKEN (optional Bearer token; set it when exposed).
"""
import os
from .queue import TaskQueue
from .store import SQLiteStore
from .web import serve
from .notify import Notifier

def main():
    store = SQLiteStore(os.environ.get("DB_PATH", "coordinator.db"))
    queue = store.load()  # crash resume: running -> pending
    serve(queue, host=os.environ.get("HOST", "127.0.0.1"),
          port=int(os.environ.get("PORT", "9529")), store=store,
          token=os.environ.get("COORDINATOR_TOKEN", ""),
          owner_token=os.environ.get("COORDINATOR_OWNER_TOKEN",""),
          allow_no_auth=os.environ.get("ALLOW_NO_AUTH","")=="1",
          notifier=Notifier(bark_key=os.environ.get("BARK_KEY",""),
              telegram_token=os.environ.get("TELEGRAM_BOT_TOKEN",""),
              telegram_chat=os.environ.get("TELEGRAM_CHAT_ID",""),
              webhook_url=os.environ.get("NOTIFY_WEBHOOK_URL","")))

if __name__ == "__main__":
    main()
