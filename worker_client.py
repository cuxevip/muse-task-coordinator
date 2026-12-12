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
environment and stdout/stderr capped while reading; stdout beyond
the cap is drained and discarded and posted as a failure, never
returned truncated as success, and leftover background processes
in the command's process group are terminated on timeout / I/O
failure before the failure is reported.
Command stdout becomes the result; stdout JSON {"result":..,"artifacts":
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
import argparse, collections, json, os, signal, subprocess, sys, threading, time, urllib.parse, urllib.request, urllib.error, uuid

_SECRET_ENV = ("COORDINATOR_TOKEN", "COORDINATOR_OWNER_TOKEN",
               "COORDINATOR_WORKER_TOKENS", "BARK_KEY",
               "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID",
               "NOTIFY_WEBHOOK_URL", "CF_API_TOKEN",
               "CLOUDFLARE_API_TOKEN", "GITHUB_TOKEN", "GH_TOKEN")

# Grace for reader/writer threads to finish after the child exits; a
# thread still alive after this means a grandchild inherited the pipe,
# so the output/input state is unknown and must fail, not succeed.
_THREAD_JOIN_TIMEOUT = 5.0
# Grace for a terminated process group to exit before SIGKILL.
_TERMINATE_GRACE = 1.0

# Same semantics as coordinator/procutil.run_capped (kept in sync;
# this client is standalone): stdout beyond the cap is drained,
# discarded, and raised as failure instead of returned truncated;
# stderr retains only its bounded tail; reader-thread errors (e.g.
# UnicodeDecodeError) re-raise here; stdin is written from a thread
# under the same timeout deadline; thread-start failure reclaims the
# spawned command; and on timeout / I/O error / overflow / unfinished
# I/O threads the leftover process group is terminated and
# threads/pipes are reclaimed within bounded waits before the
# exception is raised (Ctrl+C during cleanup still SIGKILLs first).

def _spawn(command, env):
    # Own session/process group (POSIX) so a failure path can terminate
    # background grandchildren that inherited the pipes even after the
    # shell itself has exited: the group id is the shell's pid and
    # outlives it while members remain. Windows gets a new process
    # group; tree termination there is best-effort (see _signal_tree).
    kwargs = {}
    if os.name == "posix":
        kwargs["start_new_session"] = True
    elif os.name == "nt":
        kwargs["creationflags"] = getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    return subprocess.Popen(command, shell=True, stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, encoding="utf-8", errors="strict",
                            env=env, **kwargs)


def _group_alive(p):
    if os.name != "posix":
        return p.poll() is None
    try:
        os.killpg(p.pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _signal_tree(p, force):
    """Terminate the command's process tree/group; True if signalled.

    POSIX signals the whole group, which also reaches background
    grandchildren holding the pipes after the shell exited (unless a
    grandchild escaped into its own session, which no group signal can
    reach). Windows has no killpg: ``taskkill /T`` walks the tree
    while the shell is still alive, with terminate/kill of the shell
    as fallback; once the shell has exited its tree is no longer
    identifiable there, so that case is best-effort only.
    """
    if os.name == "posix":
        try:
            os.killpg(p.pid, signal.SIGKILL if force else signal.SIGTERM)
        except OSError:
            return False
        return True
    if os.name == "nt" and p.poll() is None:
        args = ["taskkill", "/PID", str(p.pid), "/T"]
        if force:
            args.append("/F")
        try:
            done = subprocess.run(args, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL,
                                  timeout=_TERMINATE_GRACE, check=False)
            if done.returncode == 0:
                return True
        except (OSError, subprocess.TimeoutExpired):
            pass  # fall through to terminating the shell itself
    if p.poll() is None:
        try:
            p.kill() if force else p.terminate()
        except OSError:
            return False
        return True
    return False


def _run_capped(command, input_text, timeout=3600, cap=256 * 1024):
    """shell command, stdin=input_text -> (returncode, stdout, stderr).

    stdout is read up to cap characters; stderr retains only its last
    cap characters (the tail, where the actual error usually is).
    Beyond that each stream is drained and discarded (the hub rejects
    >50KB results anyway) so the child never blocks on a full pipe.
    Raises subprocess.TimeoutExpired like subprocess.run.

    Failure is never reported as success:
    - stdout beyond ``cap`` is recorded while draining; after the
      stream is drained and cleaned up, RuntimeError is raised instead
      of returning the truncated text as a successful result (exactly
      ``cap`` characters is fine; stderr is diagnostic only, so its
      truncation alone does not fail the run, and short stderr is
      returned unchanged);
    - a reader-thread error (e.g. UnicodeDecodeError on non-UTF-8
      output) is re-raised in the calling thread;
    - stdin is written from a thread under the same timeout deadline,
      so a child that never reads stdin cannot block the caller past
      ``timeout`` (it is killed and TimeoutExpired raised);
    - if creating/starting an I/O thread fails after the command has
      spawned, the already-started command is terminated and reclaimed
      before the exception propagates (only threads that actually
      started are ever joined);
    - on timeout, I/O error, stdout overflow, interrupt, or
      reader/writer threads still alive after the join grace (a
      grandchild holds a pipe open), the leftover process group is
      terminated (SIGTERM, then SIGKILL after a bounded grace) and
      threads/pipes are reclaimed within a bounded wait before the
      exception is raised, so no background process is left holding
      the pipes. Ctrl+C during the terminate grace does not skip the
      SIGKILL: cleanup force-terminates and reclaims (bounded) first,
      then the interrupt propagates. A grandchild that escaped into
      its own session cannot be reached by the group signal; the wait
      stays bounded and the failure is still raised.
    """
    deadline = None if timeout is None else time.monotonic() + timeout
    env = {k: v for k, v in os.environ.items()
           if k not in _SECRET_ENV}
    p = _spawn(command, env)
    out, err, errors, overflow = [], collections.deque(), [], []

    def drain(stream, sink, is_stdout=False):
        total = 0
        kept = 0  # stderr tail length currently held in sink
        try:
            while True:
                chunk = stream.read(65536)
                if not chunk:
                    break
                if is_stdout:
                    if total < cap:
                        sink.append(chunk[:cap - total])
                elif cap > 0:
                    # Keep only the bounded tail: append, then drop
                    # from the front until at most cap chars remain.
                    if len(chunk) >= cap:
                        sink.clear()
                        sink.append(chunk[-cap:])
                        kept = cap
                    else:
                        sink.append(chunk)
                        kept += len(chunk)
                        while kept > cap:
                            excess = kept - cap
                            first = sink[0]
                            if len(first) <= excess:
                                sink.popleft()
                                kept -= len(first)
                            else:
                                sink[0] = first[excess:]
                                kept = cap
                total += len(chunk)
                if is_stdout and total > cap and not overflow:
                    overflow.append(total)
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
            try:
                p.stdin.close()
            except Exception:
                pass

    threads = []

    def started_threads():
        # ident is set only once a thread actually started; joining a
        # thread whose start() failed raises RuntimeError, so cleanup
        # must only ever wait on these.
        return [t for t in threads if t.ident is not None]

    def join_threads(wait):
        join_deadline = time.monotonic() + wait
        for t in started_threads():
            t.join(timeout=max(0.0, join_deadline - time.monotonic()))
        return not any(t.is_alive() for t in started_threads())

    def close_streams():
        # Only once no thread is using them: closing a pipe under a
        # blocked reader/writer can block or race fd reuse.
        if any(t.is_alive() for t in started_threads()):
            return
        for stream in (p.stdin, p.stdout, p.stderr):
            try:
                stream.close()
            except Exception:
                pass

    def wait_settled(wait):
        # Threads done, shell reaped, and no group member left.
        settle_deadline = time.monotonic() + wait
        while True:
            if not any(t.is_alive() for t in started_threads()) \
                    and p.poll() is not None and not _group_alive(p):
                return True
            remaining = settle_deadline - time.monotonic()
            if remaining <= 0:
                return False
            alive = [t for t in started_threads() if t.is_alive()]
            if alive:
                alive[0].join(timeout=min(0.02, remaining))
            else:
                time.sleep(min(0.02, remaining))

    # Started and completed are separate: a cleanup interrupted before
    # it finished must be resumed (force-kill), not treated as done.
    cleanup_started = []
    cleanup_done = []

    def force_and_reclaim():
        """SIGKILL the group and reclaim threads/pipes, bounded.

        Interrupts are deferred (returned to the caller to propagate
        after cleanup) rather than allowed to skip the SIGKILL or the
        reclaim; ordinary exceptions are swallowed so the original
        failure stands. Returns the first interrupt seen, or None.
        """
        pending = None
        # Signal, retrying if an interrupt lands before it does.
        signal_deadline = time.monotonic() + _TERMINATE_GRACE
        while True:
            try:
                _signal_tree(p, force=True)
                break
            except BaseException as e:
                if isinstance(e, Exception):
                    break
                pending = pending or e
                if time.monotonic() >= signal_deadline:
                    break
        # Reclaim threads/pipes bounded by the join grace. The group
        # itself may linger as a zombie under an init that does not
        # reap, so only wait briefly for it once the threads are done.
        join_deadline = time.monotonic() + _THREAD_JOIN_TIMEOUT
        while any(t.is_alive() for t in started_threads()) \
                or p.poll() is None:
            remaining = join_deadline - time.monotonic()
            if remaining <= 0:
                break
            alive = [t for t in started_threads() if t.is_alive()]
            try:
                if alive:
                    alive[0].join(timeout=min(0.02, remaining))
                else:
                    time.sleep(min(0.02, remaining))
            except BaseException as e:
                if not isinstance(e, Exception):
                    pending = pending or e
                # Keep reclaiming; join_deadline still bounds the wait.
        settle_deadline = time.monotonic() + min(0.2,
                                                 _THREAD_JOIN_TIMEOUT)
        while True:
            remaining = settle_deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                wait_settled(remaining)
                break
            except BaseException as e:
                if isinstance(e, Exception):
                    break
                pending = pending or e
        return pending

    def cleanup_failure():
        # Terminate leftover processes and reclaim threads/pipes within
        # bounded waits. Ordinary failures are swallowed so the
        # original failure stands; an interrupt during cleanup still
        # force-terminates and reclaims first, then propagates.
        if cleanup_done:
            return
        resumed = bool(cleanup_started)
        if not resumed:
            cleanup_started.append(True)
        pending = None
        if resumed:
            # A previous cleanup was interrupted before completing:
            # do not redo the grace or return early; force-kill now.
            pending = force_and_reclaim()
        else:
            try:
                _signal_tree(p, force=False)
                settled = wait_settled(_TERMINATE_GRACE)
            except BaseException as e:
                if not isinstance(e, Exception):
                    pending = e
                settled = False
            if not settled:
                force_pending = force_and_reclaim()
                pending = pending or force_pending
        cleanup_done.append(True)
        try:
            close_streams()
        except BaseException as e:
            if not isinstance(e, Exception):
                pending = pending or e
        if pending is not None:
            raise pending

    try:
        # Thread creation/start is inside the cleanup protection: if
        # it fails, the spawned command is terminated and reclaimed
        # before the exception propagates. Append before start() so a
        # thread that did start is always visible to cleanup; one that
        # did not has ident None and is never joined.
        for target, args in ((drain, (p.stdout, out, True)),
                             (drain, (p.stderr, err)),
                             (feed, ())):
            t = threading.Thread(target=target, args=args, daemon=True)
            threads.append(t)
            t.start()
        rc, timeout_error = None, None
        while True:
            remaining = None if deadline is None \
                else max(0.0, deadline - time.monotonic())
            try:
                # Short slices so a reader/writer error surfaces (and the
                # tree is terminated) instead of waiting out the timeout
                # with a dead reader and a pipe that will fill up.
                rc = p.wait(timeout=0.05 if remaining is None
                            else min(remaining, 0.05))
                break
            except subprocess.TimeoutExpired:
                if errors:
                    break
                if deadline is not None and time.monotonic() >= deadline:
                    timeout_error = subprocess.TimeoutExpired(command, timeout)
                    break
        if timeout_error is not None or errors:
            cleanup_failure()
            if timeout_error is not None:
                raise timeout_error
            raise errors[0]
        join_threads(_THREAD_JOIN_TIMEOUT)
        if errors or overflow or any(t.is_alive()
                                      for t in started_threads()):
            cleanup_failure()
            if errors:
                raise errors[0]
            if overflow:
                raise RuntimeError(
                    f"command stdout exceeded the output cap ({cap}); "
                    "truncated output was drained and discarded, refusing "
                    "to return it as success")
            raise RuntimeError(
                "command I/O threads did not finish after the process "
                "exited (a child process may hold stdin/stdout/stderr "
                "open); leftover process group terminated, refusing to "
                "return incomplete output as success")
        close_streams()
        return rc, "".join(out), "".join(err)
    except BaseException:
        cleanup_failure()
        raise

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
