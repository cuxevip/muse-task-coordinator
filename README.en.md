# Muse Task Coordinator

Current version v0.1.0 · [中文](README.md)

Automated multi-Muse task dispatch: task queue + parallel sub-agents + result summary.

## Features
- Task queue: pending/running/done/failed state machine with dependency gating
- Parallel dispatch: bounded thread pool, auto-retry, cascading dependency failure
- Result summary: Markdown report
- Pluggable worker: sub-agent / model API / any callable

## Quick start
```bash
python3 app.py
python3 -m unittest discover -s tests
```
