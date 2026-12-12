# Design: Multi-Muse Collaborative Creation System

Current version v0.4.0 · [中文](DESIGN.md)

## Goal
Organize multiple Muses (sub-agents, other accounts, scripts, remote agents) into an automated team: the lead Muse splits work, a hub queues it, collaborators claim and execute, results are summarized and notified automatically. No shared memory needed; every task carries its own context.

## Architecture
Lead Muse creates tasks -> hub (Cloudflare Worker Durable Object, free 100k req/day; or VPS systemd+SQLite+nginx) -> collaborators claim -> heartbeat/result back -> board + Markdown summary + Bark/Telegram/webhook notification. Same API on both hubs.

## Core rules
- Task lifecycle pending->running->done/failed, dependency gating via depends_on.
- Priority: higher integer claimed first, FIFO within a level.
- Claim is atomic and auto-registers the collaborator.
- Collaborator registry: POST/GET /api/workers, online = active within 120s, done/failed counters.
- Heartbeat requeue: running task with no heartbeat for HEARTBEAT_TIMEOUT_SEC (default 300s) returns to pending.
- Retry up to MAX_RETRIES, then failed; dependency failure cascades.
- Notifications on done/failed via Bark / Telegram / generic webhook; failures never break tasks.
- Bearer token auth; persistence via DO storage or SQLite with crash resume.

## Protocol
POST /api/tasks {title,prompt,context,depends_on,priority}; POST /api/workers {worker,capabilities}; POST /api/claim {worker}; POST /api/message heartbeat/result envelopes.

## Workflow
Lead splits goal into prioritized dependent tasks with context and acceptance criteria; collaborators run worker_client.py or the sub-agent adapter; hub handles dependencies, retries and dead-worker requeue; completion notifies and summarizes.

## Roadmap
Done: queue, protocol, adapters, persistence, board, hub deployment, priority, heartbeat requeue, registry, notifications. Next: capability routing, result attachments, hub federation.
