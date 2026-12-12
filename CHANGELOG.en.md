# Changelog
## v0.4.0
- Design docs; priority claiming, collaborator registry, heartbeat requeue, Bark/Telegram/webhook notifications in Python and Worker hubs. Tests 16/16 + 3/3.
## v0.3.0
- Hub deployment: Cloudflare Worker queue API (Durable Object, Bearer auth, board) and VPS deployment (systemd/SQLite/nginx/install script), collaborator client worker_client.py. Python tests 12/12, Worker tests 2/2, live hub verified end to end.
## v0.2.0
- Collaboration: dispatch protocol (task/claim/heartbeat/result), subagent/command/HTTP adapters, SQLite persistence with resume, web board + collaboration API. Tests 10/10.
## v0.1.0
- Skeleton: task queue, parallel dispatch, retry, dependency gating, Markdown summary. Tests 5/5.
