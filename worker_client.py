#!/usr/bin/env python3
"""Collaborator client: claim tasks from a hub (VPS or Cloudflare Worker),
run a command with the task envelope on stdin, post the result back.

  python3 worker_client.py --hub https://hub.example.com --token T \
      --worker muse-2 --caps research,coding --command 'my-agent-runner' [--once]
--caps declares capabilities; only tasks whose required_capabilities are
all held are claimed. The capability card (--tools, --model-tier,
--cost-level, --max-concurrency 1-32) is registered with the hub, which
stops handing out tasks while max_concurrency tasks are running.
A successful command attests acceptance_passed=true, so tasks carrying
acceptance criteria can complete.
Command stdout becomes the result; stdout JSON {"result":..,"artifacts":
[{"name":..,"url":..}]} attaches artifact references. Non-zero exit posts
a failure (retry). Each result carries a fresh idempotency_key.
"""
import argparse, json, subprocess, sys, threading, time, urllib.request, urllib.error, uuid

def call(hub, token, path, obj):
    req = urllib.request.Request(hub.rstrip("/") + path,
        data=json.dumps(obj).encode(),
        headers={"Content-Type": "application/json", "User-Agent": "muse-task-coordinator/0.5",
                 **({"Authorization": f"Bearer {token}"} if token else {})})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            body = r.read()
            return r.status, json.loads(body) if body else None
    except urllib.error.HTTPError as e:
        return e.code, None

def _concurrency(value):
    n = int(value)
    if not 1 <= n <= 32:
        raise argparse.ArgumentTypeError("max-concurrency must be between 1 and 32")
    return n

def register_worker(hub, token, worker, capabilities=None, tools=None,
                    model_tier="unknown", cost_level="unknown", max_concurrency=1):
    """Register the worker capability card; returns (status, body)."""
    return call(hub, token, "/api/workers",
                {"worker": worker, "capabilities": list(capabilities or []),
                 "tools": list(tools or []), "model_tier": model_tier,
                 "cost_level": cost_level, "max_concurrency": max_concurrency})

def run_once(hub, token, worker, command, capabilities=None):
    code, env = call(hub, token, "/api/claim",
                     {"worker": worker, "capabilities": list(capabilities or [])})
    if code == 204 or not env:
        return False
    tid = env["task"]["id"]
    stop = threading.Event()
    def beat():
        while not stop.wait(60):
            call(hub, token, "/api/message", {"type":"heartbeat","task_id":tid,"worker":worker})
    threading.Thread(target=beat, daemon=True).start()
    try:
        p = subprocess.run(command, shell=True, input=json.dumps(env),
                           capture_output=True, text=True, timeout=3600)
        ok, result, error = p.returncode == 0, p.stdout.strip(), p.stderr.strip()[-500:]
        artifacts = []
        if ok:
            try:
                parsed = json.loads(result)
                if isinstance(parsed, dict) and ("result" in parsed or "artifacts" in parsed):
                    result = str(parsed.get("result") or "")
                    artifacts = parsed.get("artifacts") or []
            except Exception:
                pass
    except Exception as e:  # timeout / spawn failure -> retry via hub
        ok, result, error, artifacts = False, "", str(e), []
    stop.set()
    call(hub, token, "/api/message", {"type": "result", "task_id": tid,
         "worker": worker, "ok": ok, "result": result, "error": error,
         "artifacts": artifacts, "acceptance_passed": ok,
         "idempotency_key": uuid.uuid4().hex})
    return True

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--hub", required=True); ap.add_argument("--token", default="")
    ap.add_argument("--worker", default="muse-worker")
    ap.add_argument("--caps", default="",
                    help="capability labels, comma separated, e.g. research,coding")
    ap.add_argument("--tools", default="",
                    help="tool labels, comma separated, e.g. git,web,browser")
    ap.add_argument("--model-tier", default="unknown",
                    help="capability card: model tier label, e.g. high/standard")
    ap.add_argument("--cost-level", default="unknown",
                    help="capability card: cost level label, e.g. free/low")
    ap.add_argument("--max-concurrency", type=_concurrency, default=1,
                    help="capability card: max simultaneous tasks, 1-32")
    ap.add_argument("--command", required=True)
    ap.add_argument("--once", action="store_true"); ap.add_argument("--interval", type=float, default=5)
    a = ap.parse_args()
    caps = [c.strip() for c in a.caps.split(",") if c.strip()]
    tools = [t.strip() for t in a.tools.split(",") if t.strip()]
    register_worker(a.hub, a.token, a.worker, caps, tools=tools,
                    model_tier=a.model_tier, cost_level=a.cost_level,
                    max_concurrency=a.max_concurrency)
    while True:
        worked = run_once(a.hub, a.token, a.worker, a.command, caps)
        if a.once:
            return 0
        if not worked:
            time.sleep(a.interval)

if __name__ == "__main__":
    sys.exit(main())
