"""VPS hub entrypoint: persistent SQLite queue + web board + collaboration API.

Env: HOST (default 127.0.0.1), PORT (9529), DB_PATH (coordinator.db),
     COORDINATOR_TOKEN (optional Bearer token; set it when exposed).
"""
import os
from .queue import TaskQueue
from .store import SQLiteStore
from .web import serve

def main():
    store = SQLiteStore(os.environ.get("DB_PATH", "coordinator.db"))
    queue = store.load()  # crash resume: running -> pending
    serve(queue, host=os.environ.get("HOST", "127.0.0.1"),
          port=int(os.environ.get("PORT", "9529")), store=store,
          token=os.environ.get("COORDINATOR_TOKEN", ""))

if __name__ == "__main__":
    main()
