#!/usr/bin/env python3
"""Collaborator client: claim tasks from a hub (VPS or Cloudflare Worker),
run a command with the task envelope on stdin, post the result back.

  COORDINATOR_TOKEN=... python3 worker_client.py --hub https://hub.example.com \
      --worker muse-2 --caps research,coding --command 'my-agent-runner' [--once]
Token comes from COORDINATOR_TOKEN env (preferred; --token argv is visible
in ps/history) -- with independent identities (v0.7) this is YOUR worker
token from COORDINATOR_WORKER_TOKENS and --worker must be your bound name.
Hub must be https (http only for loopback / --allow-http);
redirects are refused so the token never leaks to another host.
--caps declares capabilities; only tasks whose required_capabilities are
all held are claimed. The capability card (--tools, --model-tier,
--cost-level, --max-concurrency 1-32) is registered with the hub, which
stops handing out tasks while max_concurrency tasks are running.
Exit code 0 alone does NOT attest acceptance: acceptance_passed is sent
only when the command's JSON output declares it, or the operator passes
--attest-acceptance asserting the command itself verifies the criteria.
Plain-stdout commands therefore cannot silently complete a task that
carries acceptance criteria (the hub 422s and a sanitized failure is
posted instead).
The command runs with hub/notify credentials stripped from its
environment and stdout/stderr capped while reading. Command stdout
becomes the result; stdout JSON {"result":..,"artifacts":
[{"name":..,"url":..}]} attaches artifact references. Non-zero exit posts
a failure (retry). Each result carries a fresh idempotency_key.
Command success is not submission success: if the hub rejects the result
(422 guard, 413 oversized body, 409 late/wrong claim, ...), run_once
raises ResultSubmissionError with the hub's reason (never the raw
output), --once exits non-zero, and a 422/413 additionally posts a
sanitized failure (its acceptance is checked and reported) so the task
retries/fails explicitly instead of looping forever on the same
rejected output after lease expiry. Heartbeat/result echo the claim_id
from the envelope, so a stale attempt cannot move a re-claimed task.
"""
import argparse, json, os, subprocess, sys, threading, time, urllib.parse, urllib.request, urllib.error, uuid

_SECRET_ENV = ("COORDINATOR_TOKEN", "COORDINATOR_OWNER_TOKEN",
               "COORDINATOR_WORKER_TOKENS", "BARK_KEY",
               "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID",
               "NOTIFY_WEBHOOK_URL", "CF_API_TOKEN",
               "CLOUDFLARE_API_TOKEN", "GITHUB_TOKEN", "GH_TOKEN")

# Grace for reader/writer threads to finish after the child exits; a
# thread still alive after this means a grandchild inherited the pipe,
# so the output/input state is unknown and must fail, not succeed.
_THREAD_JOIN_TIMEOUT = 5.0

def _run_capped(command, input_text, timeout=3600, cap=256 * 1024):
    # The command reads worker-produced context: it must not inherit
    # hub credentials, and runaway output must not OOM this client.
    # Same semantics as coordinator/procutil.run_capped (kept in sync;
    # this client is standalone): reader-thread errors (e.g.
    # UnicodeDecodeError) re-raise here instead of returning success,
    # stdin is written from a thread under the same timeout deadline
    # so a child that never reads stdin cannot block past ``timeout``,
    # and I/O threads still alive after the join grace raise
    # RuntimeError instead of returning incomplete output as success.
    env = {k: v for k, v in os.environ.items() if k not in _SECRET_ENV}
    deadline = None if timeout is None else time.monotonic() + timeout
    p = subprocess.Popen(command, shell=True, stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         text=True, encoding="utf-8", errors="strict",
                         env=env)
    out, err, errors = [], [], []
    def drain(stream, sink):
        total = 0
        try:
            while True:
                chunk = stream.read(65536)
                if not chunk: break
                if total < cap: sink.append(chunk[:cap - total])
                total += len(chunk)
        except Exception as e:  # surfaced in the calling thread below
            errors.append(e)
    def feed():
        try:
            p.stdin.write(input_text)
        except (BrokenPipeError, OSError):
            pass  # child closed stdin / exited without reading: fine
        except Exception as e:
            errors.append(e)
        finally:
            try: p.stdin.close()
            except Exception: pass
    threads = [threading.Thread(target=drain, args=(p.stdout, out), daemon=True),
               threading.Thread(target=drain, args=(p.stderr, err), daemon=True),
               threading.Thread(target=feed, daemon=True)]
    for t in threads: t.start()
    try:
        remaining = None if deadline is None \
            else max(0.0, deadline - time.monotonic())
        rc = p.wait(timeout=remaining)
    except subprocess.TimeoutExpired:
        p.kill(); p.wait(); raise
    join_deadline = time.monotonic() + _THREAD_JOIN_TIMEOUT
    for t in threads:
        t.join(timeout=max(0.0, join_deadline - time.monotonic()))
    if not any(t.is_alive() for t in threads):
        for stream in (p.stdin, p.stdout, p.stderr):
            try:
                stream.close()
            except Exception:
                pass
    if errors:
        raise errors[0]
    if any(t.is_alive() for t in threads):
        raise RuntimeError(
            "command I/O threads did not finish after the process "
            "exited (a child process may hold stdin/stdout/stderr "
            "open); refusing to return incomplete output as success")
    return rc, "".join(out), "".join(err)

LOOPBACK = {"localhost", "127.0.0.1", "::1"}
def check_hub_url(hub, allow_http=False):
    """Bearer token + task context must not travel in plaintext."""
    p = urllib.parse.urlparse(hub or "")
    if p.scheme == "https" and p.hostname:
        return hub
    if p.scheme == "http" and p.hostname and (allow_http or p.hostname in LOOPBACK):
        return hub
    raise ValueError(f"refusing plaintext hub URL {hub!r}: use https:// "
                     "(http only for loopback, or pass --allow-http)")

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    # urllib would resend Authorization to the redirect target.
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise HubError(f"hub redirected to {newurl!r}; refusing to follow "
                       "with the bearer token")
_OPENER = urllib.request.build_opener(_NoRedirect)

def call(hub, token, path, obj, allow_http=False):
    check_hub_url(hub, allow_http)
    req = urllib.request.Request(hub.rstrip("/") + path,
        data=json.dumps(obj).encode(),
        headers={"Content-Type": "application/json", "User-Agent": "muse-task-coordinator/0.7",
                 **({"Authorization": f"Bearer {token}"} if token else {})})
    try:
        with _OPENER.open(req, timeout=30) as r:
            body = r.read()
            return r.status, json.loads(body) if body else None
    except urllib.error.HTTPError as e:
        try:
            body = e.read()
            return e.code, json.loads(body) if body else None
        except Exception:
            return e.code, None

class HubError(RuntimeError):
    """Hub request failed; str() carries status + hub reason only."""

class ResultSubmissionError(HubError):
    """The hub did not accept the result; the round is not complete."""

def _hub_reason(code, body):
    if isinstance(body, dict) and body.get("error"):
        return f"hub rejected result (HTTP {code}): {body['error']}"
    return f"hub rejected result (HTTP {code})"

def _concurrency(value):
    n = int(value)
    if not 1 <= n <= 32:
        raise argparse.ArgumentTypeError("max-concurrency must be between 1 and 32")
    return n

def register_worker(hub, token, worker, capabilities=None, tools=None,
                    model_tier="unknown", cost_level="unknown", max_concurrency=1,
                    allow_http=False):
    """Register the worker capability card; returns (status, body)."""
    return call(hub, token, "/api/workers",
                {"worker": worker, "capabilities": list(capabilities or []),
                 "tools": list(tools or []), "model_tier": model_tier,
                 "cost_level": cost_level, "max_concurrency": max_concurrency},
                allow_http=allow_http)

def run_once(hub, token, worker, command, capabilities=None,
             attest_acceptance=False, allow_http=False):
    """Claim and run one task.

    True: result accepted by the hub. False: no task available.
    Raises ResultSubmissionError if the hub rejects the result, and
    HubError if the claim itself fails -- neither is reported as success.
    """
    code, env = call(hub, token, "/api/claim",
                     {"worker": worker, "capabilities": list(capabilities or [])},
                     allow_http=allow_http)
    if code == 204:
        return False
    if code != 200 or not env or "task" not in env:
        raise HubError(_hub_reason(code, env).replace("result", "claim", 1))
    tid = env["task"]["id"]
    claim_id = env["task"].get("claim_id") or ""
    stop = threading.Event()
    def beat():
        while not stop.wait(60):
            try:
                call(hub, token, "/api/message",
                     {"type":"heartbeat","task_id":tid,"worker":worker,
                      **({"claim_id":claim_id} if claim_id else {})},
                     allow_http=allow_http)
            except Exception:
                pass  # a missed ping must not kill the worker thread
    threading.Thread(target=beat, daemon=True).start()
    try:
        rc, stdout, stderr = _run_capped(command, json.dumps(env))
        ok, result, error = rc == 0, stdout.strip(), stderr.strip()[-500:]
        artifacts = []
        acceptance_passed = bool(ok and attest_acceptance)
        if ok:
            try:
                parsed = json.loads(result)
                if isinstance(parsed, dict) and ("result" in parsed or "artifacts" in parsed
                                                 or "acceptance_passed" in parsed):
                    result = str(parsed.get("result") or "")
                    artifacts = parsed.get("artifacts") or []
                    if isinstance(parsed.get("acceptance_passed"), bool):
                        acceptance_passed = parsed["acceptance_passed"]
            except Exception:
                pass
    except Exception as e:  # timeout / spawn failure -> retry via hub
        ok, result, error, artifacts = False, "", str(e), []
        acceptance_passed = False
    stop.set()
    code, body = call(hub, token, "/api/message", {"type": "result", "task_id": tid,
         "worker": worker, "ok": ok, "result": result, "error": error,
         "artifacts": artifacts, "acceptance_passed": acceptance_passed,
         **({"claim_id": claim_id} if claim_id else {}),
         "idempotency_key": uuid.uuid4().hex}, allow_http=allow_http)
    if code == 200 and not (isinstance(body, dict) and body.get("ok") is False):
        return True
    reason = _hub_reason(code, body)
    if code in (413, 422):
        # Deterministic rejection (413 oversized body / 422 guard:
        # oversize, credential-shaped, acceptance): resubmitting the
        # same output can never succeed. Post a sanitized failure --
        # reason only, never the raw output -- so retries are counted
        # and the task eventually fails explicitly instead of being
        # reclaimed and re-run forever after lease expiry. Verify the
        # compensating submission itself was accepted; if it was not,
        # say so instead of implying the task was failed explicitly.
        try:
            code2, body2 = call(hub, token, "/api/message",
                {"type": "result", "task_id": tid,
                 "worker": worker, "ok": False, "result": "",
                 "error": reason[:500], "artifacts": [],
                 "acceptance_passed": False,
                 **({"claim_id": claim_id} if claim_id else {}),
                 "idempotency_key": uuid.uuid4().hex}, allow_http=allow_http)
            if code2 != 200 or (isinstance(body2, dict)
                                and body2.get("ok") is False):
                reason += (f"; sanitized failure submission also rejected "
                           f"(HTTP {code2})")
        except Exception as e:
            reason += f"; sanitized failure submission failed ({e})"
    raise ResultSubmissionError(reason)

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--hub", required=True)
    ap.add_argument("--token", default=os.environ.get("COORDINATOR_TOKEN", ""),
                    help="bearer token; prefer COORDINATOR_TOKEN env var "
                         "(argv is visible in ps/history)")
    ap.add_argument("--allow-http", action="store_true",
                    help="allow plaintext http hub (token sent unencrypted; "
                         "trusted LAN only)")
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
    ap.add_argument("--attest-acceptance", action="store_true",
                    help="operator asserts the command verifies acceptance "
                         "criteria; only then does exit 0 send "
                         "acceptance_passed=true")
    ap.add_argument("--once", action="store_true"); ap.add_argument("--interval", type=float, default=5)
    a = ap.parse_args()
    try:
        check_hub_url(a.hub, a.allow_http)
    except ValueError as e:
        print(str(e), file=sys.stderr); return 2
    caps = [c.strip() for c in a.caps.split(",") if c.strip()]
    tools = [t.strip() for t in a.tools.split(",") if t.strip()]
    try:
        code, body = register_worker(a.hub, a.token, a.worker, caps, tools=tools,
                        model_tier=a.model_tier, cost_level=a.cost_level,
                        max_concurrency=a.max_concurrency, allow_http=a.allow_http)
    except Exception as e:
        print(f"worker registration failed: {e}", file=sys.stderr)
        return 1
    if code >= 400:
        print(_hub_reason(code, body).replace("result", "registration", 1),
              file=sys.stderr)
        return 1
    while True:
        try:
            worked = run_once(a.hub, a.token, a.worker, a.command, caps,
                              attest_acceptance=a.attest_acceptance, allow_http=a.allow_http)
        except HubError as e:
            # Rejected result / failed claim: say why (hub reason only,
            # no raw output), exit non-zero for --once, keep polling
            # after a pause in resident mode.
            print(str(e), file=sys.stderr)
            if a.once:
                return 1
            time.sleep(a.interval)
            continue
        except Exception as e:  # hub unreachable etc.
            print(f"hub request failed: {e}", file=sys.stderr)
            if a.once:
                return 1
            time.sleep(a.interval)
            continue
        if a.once:
            return 0
        if not worked:
            time.sleep(a.interval)

if __name__ == "__main__":
    sys.exit(main())
