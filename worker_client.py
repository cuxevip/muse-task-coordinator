#!/usr/bin/env python3
"""Collaborator client: claim tasks from a hub (VPS or Cloudflare Worker),
run a command with the task envelope on stdin, post the result back.

  python3 worker_client.py --hub https://hub.example.com --token T \
      --worker muse-2 --command 'my-agent-runner' [--once]
Command stdout becomes the result; non-zero exit posts a failure (retry).
"""
import argparse, json, subprocess, sys, threading, time, urllib.request, urllib.error

def call(hub, token, path, obj):
    req = urllib.request.Request(hub.rstrip("/") + path,
        data=json.dumps(obj).encode(),
        headers={"Content-Type": "application/json", "User-Agent": "muse-task-coordinator/0.4",
                 **({"Authorization": f"Bearer {token}"} if token else {})})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            body = r.read()
            return r.status, json.loads(body) if body else None
    except urllib.error.HTTPError as e:
        return e.code, None

def run_once(hub, token, worker, command):
    code, env = call(hub, token, "/api/claim", {"worker": worker})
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
    except Exception as e:  # timeout / spawn failure -> retry via hub
        ok, result, error = False, "", str(e)
    stop.set()
    call(hub, token, "/api/message", {"type": "result", "task_id": tid,
         "worker": worker, "ok": ok, "result": result, "error": error})
    return True

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--hub", required=True); ap.add_argument("--token", default="")
    ap.add_argument("--worker", default="muse-worker")
    ap.add_argument("--command", required=True)
    ap.add_argument("--once", action="store_true"); ap.add_argument("--interval", type=float, default=5)
    a = ap.parse_args()
    call(a.hub, a.token, "/api/workers", {"worker": a.worker})
    while True:
        worked = run_once(a.hub, a.token, a.worker, a.command)
        if a.once:
            return 0
        if not worked:
            time.sleep(a.interval)

if __name__ == "__main__":
    sys.exit(main())
