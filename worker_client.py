#!/usr/bin/env python3
"""Collaborator client: claim tasks from a hub (VPS or Cloudflare Worker),
run a command with the task envelope on stdin, post the result back.

  COORDINATOR_TOKEN=... python3 worker_client.py --hub https://hub.example.com \
      --worker muse-2 --caps research,coding --command 'my-agent-runner' [--once]
Token resolution, first hit wins: --token / COORDINATOR_TOKEN env, then
the local token file written by switch-hub.py onboarding
(~/.muse-hub/token, mode 600; --token-file to override). Hub URL and
worker name likewise default from ~/.muse-hub/config.json (--config to
override), so after the one-command preauthorization claim
(switch-hub.py --claim) this client runs with no env setup at all:
  worker_client.py --caps research,coding --command 'my-agent-runner'
--token argv is visible in ps/history; prefer env or the token file.
With independent identities (v0.7) this is YOUR worker token and
--worker must be your bound name.
Hub must be https (http only for loopback / --allow-http);
redirects are refused so the token never leaks to another host.
--caps declares capabilities; only tasks whose required_capabilities are
all held are claimed. The capability card (--tools, --model-tier,
--cost-level, --max-concurrency 1-32) is registered with the hub, which
stops handing out tasks while max_concurrency tasks are running.
--weekly-free-quota-percent 0-100 reports this account's remaining
weekly free quota (ask the worker / check its usage page) ONCE, at
startup registration: resident polling claims do not re-report the
same startup observation, so it ages out (unknown after 7 days or
past its reset) instead of being kept fresh forever; re-check usage
and restart with a fresh value to update it as it burns down. The
hub dispatches to high-quota (>=50%) collaborators first,
low/unknown workers yield tasks a fresh high-quota worker can take,
and an exhausted (0%) worker is lowest priority, yielding to any
eligible non-exhausted worker -- but quota is priority order only,
never starvation: yielding is capped at a 60s window and an
exhausted worker with no eligible candidate claims at once.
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
import argparse, collections, json, os, signal, ssl, subprocess, sys, threading, time, urllib.parse, urllib.request, urllib.error, uuid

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
    - after the child exits, reader/writer threads are joined only
      for the time remaining to the command deadline (capped by the
      join grace), never a fresh full grace past it; if the deadline
      expires with I/O unfinished, the leftover group is cleaned up
      first and TimeoutExpired is raised;
    - each I/O thread records completion in its ``finally``; a pipe
      is closed only once its thread has confirmed completion (or
      never started), never merely because ``is_alive()`` is false,
      and an unconfirmed pipe is left unclosed instead of a
      synchronous ``close()`` that could wait on the pipe lock held
      by a blocked reader/writer, so failure return stays bounded;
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

    def drain(stream, sink, is_stdout, done):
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
        finally:
            # Independent completion proof: set only after the last
            # use of the stream, whatever path drain took.
            done.set()

    def feed(done):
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
            finally:
                done.set()

    # (thread, done_event, stream) per I/O thread. ``done`` is set in
    # the thread's finally, after its last use of the stream; it, not
    # is_alive(), is the proof a pipe is safe to close.
    threads = []

    def unfinished_threads():
        # Completion not confirmed in the thread's finally: still, or
        # possibly still, using its stream. The done event alone is
        # authoritative -- ident/is_alive() are not: a thread whose
        # start() was interrupted may have no ident yet and still run.
        # The only other way done gets set is a start() that raised
        # before the thread ran (see the start loop), which confirms
        # the stream was never used.
        return [(t, done) for t, done, _stream in threads
                if not done.is_set()]

    def wait_unfinished(entry, wait):
        # Join a started thread; wait on the event for one whose
        # start() has not (yet) produced an ident, since joining an
        # unstarted thread raises. Either way the done event, set in
        # finally after the last stream use, decides completion.
        t, done = entry
        if t.ident is not None:
            t.join(timeout=wait)
        else:
            done.wait(timeout=wait)

    def join_threads(wait):
        join_deadline = time.monotonic() + wait
        for entry in unfinished_threads():
            wait_unfinished(
                entry,
                max(0.0, join_deadline - time.monotonic()))
        return not unfinished_threads()

    reclaiming = set()

    def close_streams():
        # Close a pipe only once its I/O thread has confirmed
        # completion in finally (or never started, so no thread is
        # using it). is_alive() alone is not that proof, and closing
        # under a blocked reader/writer can wait on the pipe lock or
        # race fd reuse, so an unconfirmed pipe is never closed
        # synchronously: a daemon reclaimer closes it once completion
        # is confirmed (e.g. an escaped grandchild finally exits and
        # the reader reaches EOF), and the failure path returns
        # within its bound instead of hanging in close().
        by_stream = {id(stream): done
                     for _t, done, stream in threads}
        for stream in (p.stdin, p.stdout, p.stderr):
            done = by_stream.get(id(stream))
            if done is not None and not done.is_set():
                if id(stream) not in reclaiming:
                    reclaiming.add(id(stream))

                    def reclaim(stream=stream, done=done):
                        done.wait()
                        try:
                            stream.close()
                        except Exception:
                            pass

                    try:
                        threading.Thread(target=reclaim,
                                         daemon=True).start()
                    except Exception:
                        pass  # process exit reclaims it instead
                continue
            try:
                stream.close()
            except Exception:
                pass

    def wait_settled(wait):
        # Threads done, shell reaped, and no group member left.
        settle_deadline = time.monotonic() + wait
        while True:
            if not unfinished_threads() and p.poll() is not None \
                    and not _group_alive(p):
                return True
            remaining = settle_deadline - time.monotonic()
            if remaining <= 0:
                return False
            alive = unfinished_threads()
            if alive:
                wait_unfinished(alive[0], min(0.02, remaining))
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
        while unfinished_threads() or p.poll() is None:
            remaining = join_deadline - time.monotonic()
            if remaining <= 0:
                break
            alive = unfinished_threads()
            try:
                if alive:
                    wait_unfinished(alive[0], min(0.02, remaining))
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
        # thread that did start is always visible to cleanup. A
        # start() raising an ordinary exception before any ident
        # exists confirms the thread never ran, so its done event is
        # set and its pipe may be closed; an interrupt (BaseException)
        # during start() confirms nothing -- done stays unset, cleanup
        # waits bounded on the event, and the pipe is not closed
        # synchronously under a thread that may still be starting.
        for target, args, stream in (
                (drain, (p.stdout, out, True), p.stdout),
                (drain, (p.stderr, err, False), p.stderr),
                (feed, (), p.stdin)):
            done = threading.Event()
            t = threading.Thread(target=target, args=args + (done,),
                                 daemon=True)
            threads.append((t, done, stream))
            try:
                t.start()
            except Exception:
                if t.ident is None:
                    done.set()
                raise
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
        # Join only for what is left of the command deadline (capped
        # by the join grace), never a fresh full grace past it: a
        # child exiting just before the deadline with a grandchild
        # holding the pipes must not stretch the run by the whole
        # grace. Deadline expiry cleans up first, then fails as a
        # timeout; unfinished I/O inside the deadline fails below.
        join_wait = _THREAD_JOIN_TIMEOUT if deadline is None else min(
            _THREAD_JOIN_TIMEOUT,
            max(0.0, deadline - time.monotonic()))
        join_threads(join_wait)
        unfinished = unfinished_threads()
        # Classify before cleanup: cleanup's own bounded duration
        # must not turn an in-deadline unfinished-I/O failure into a
        # timeout, nor hide that the deadline expired during the join.
        deadline_expired = bool(
            unfinished and deadline is not None
            and time.monotonic() >= deadline)
        if errors or overflow or unfinished:
            cleanup_failure()
            if errors:
                raise errors[0]
            if overflow:
                raise RuntimeError(
                    f"command stdout exceeded the output cap ({cap}); "
                    "truncated output was drained and discarded, refusing "
                    "to return it as success")
            if deadline_expired:
                raise subprocess.TimeoutExpired(command, timeout)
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
def _proxy_handler():
    """Proxy env is opt-in only (MUSE_HUB_USE_ENV_PROXY=1) and
    https-only: a stray http_proxy must not see the token, and
    http loopback traffic is never proxied. The https proxy is a
    CONNECT tunnel; TLS to the hub is still verified end to end."""
    if os.environ.get("MUSE_HUB_USE_ENV_PROXY") != "1":
        return urllib.request.ProxyHandler({})
    https_proxy = urllib.request.getproxies().get("https")
    if not https_proxy:
        return urllib.request.ProxyHandler({})
    return urllib.request.ProxyHandler({"https": https_proxy})


def _build_opener():
    # Explicit default TLS context: certificate verification is
    # never disabled, with or without the proxy opt-in.
    return urllib.request.build_opener(
        _proxy_handler(), _NoRedirect(),
        urllib.request.HTTPSHandler(
            context=ssl.create_default_context()))


_OPENER = _build_opener()

def call_with_headers(hub, token, path, obj, allow_http=False,
                      timeout=30):
    """call() plus response headers (Retry-After on 204)."""
    check_hub_url(hub, allow_http)
    req = urllib.request.Request(hub.rstrip("/") + path,
        data=json.dumps(obj).encode(),
        headers={"Content-Type": "application/json", "User-Agent": "muse-task-coordinator/0.7",
                 **({"Authorization": f"Bearer {token}"} if token else {})})
    try:
        with _OPENER.open(req, timeout=timeout) as r:
            body = r.read()
            return r.status, json.loads(body) if body else None, dict(r.headers)
    except urllib.error.HTTPError as e:
        try:
            body = e.read()
            return e.code, json.loads(body) if body else None, dict(e.headers or {})
        except Exception:
            return e.code, None, dict(e.headers or {})

def _truncate_reason(reason, limit=500):
    """Head+tail truncation: keep the tail diagnostics."""
    if len(reason) <= limit:
        return reason
    head = limit * 3 // 5
    tail = limit - head - 5
    return reason[:head] + " ... " + reason[-tail:]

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

_ORIG_CALL = call

class HubError(RuntimeError):
    """Hub request failed; str() carries status + hub reason only."""

class ResultSubmissionError(HubError):
    """The hub did not accept the result; the round is not complete."""

def _hub_reason(code, body):
    if isinstance(body, dict) and body.get("error"):
        return f"hub rejected result (HTTP {code}): {body['error']}"
    return f"hub rejected result (HTTP {code})"

def _quota_percent(value):
    n = float(value)
    if not 0 <= n <= 100:
        raise argparse.ArgumentTypeError(
            "weekly-free-quota-percent must be 0-100")
    return n

def _concurrency(value):
    n = int(value)
    if not 1 <= n <= 32:
        raise argparse.ArgumentTypeError("max-concurrency must be between 1 and 32")
    return n

def _quota_fields(percent, resets_at):
    fields = {}
    if percent is not None:
        fields["weekly_free_quota_percent"] = percent
    if resets_at is not None:
        fields["weekly_free_quota_resets_at"] = resets_at
    return fields

def register_worker(hub, token, worker, capabilities=None, tools=None,
                    model_tier="unknown", cost_level="unknown", max_concurrency=10,
                    allow_http=False, weekly_free_quota_percent=None,
                    weekly_free_quota_resets_at=None):
    """Register the worker capability card; returns (status, body)."""
    return call(hub, token, "/api/workers",
                {"worker": worker, "capabilities": list(capabilities or []),
                 "tools": list(tools or []), "model_tier": model_tier,
                 "cost_level": cost_level, "max_concurrency": max_concurrency,
                 **_quota_fields(weekly_free_quota_percent,
                                 weekly_free_quota_resets_at)},
                allow_http=allow_http)

def run_once(hub, token, worker, command, capabilities=None,
             attest_acceptance=False, allow_http=False,
             weekly_free_quota_percent=None,
             weekly_free_quota_resets_at=None, wait_seconds=0):
    """Claim and run one task.

    True: result accepted by the hub. False: no task available.
    Raises ResultSubmissionError if the hub rejects the result, and
    HubError if the claim itself fails -- neither is reported as success.
    Quota arguments, when passed, are a fresh observation reported on
    this claim; main() deliberately passes none while polling so the
    startup observation ages out instead of being refreshed forever.
    """
    claim_body = {"worker": worker,
                  "capabilities": list(capabilities or []),
                  **_quota_fields(weekly_free_quota_percent,
                                  weekly_free_quota_resets_at)}
    if wait_seconds:
        claim_body["wait"] = wait_seconds
    if wait_seconds and call is _ORIG_CALL:
        code, env, headers = call_with_headers(
            hub, token, "/api/claim", claim_body,
            allow_http=allow_http,
            timeout=max(30, wait_seconds + 10))
    else:
        code, env = call(hub, token, "/api/claim", claim_body,
                         allow_http=allow_http)
        headers = {}
    if code == 204:
        # Honour Retry-After (capped) instead of busy polling.
        try:
            retry_after = float(headers.get("Retry-After") or 0)
        except (TypeError, ValueError):
            retry_after = 0
        if retry_after > 0:
            time.sleep(min(retry_after, 30))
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
                 "error": _truncate_reason(reason), "artifacts": [],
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


def load_local_hub_config(config_path=None, token_file=None):
    """Defaults from switch-hub.py onboarding (~/.muse-hub/).

    Returns {"hub", "worker", "token"} with "" for anything missing.
    config.json carries hub_url/worker/token_file; the token itself
    lives in the 600 token file and is never printed here.
    """
    config_path = os.path.expanduser(
        config_path or "~/.muse-hub/config.json")
    cfg = {}
    try:
        with open(config_path, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            cfg = data
    except (OSError, ValueError):
        pass
    token_path = os.path.expanduser(
        token_file or cfg.get("token_file") or "~/.muse-hub/token")
    token = ""
    try:
        with open(token_path, encoding="utf-8") as f:
            token = f.read().strip()
    except OSError:
        pass
    return {"hub": (cfg.get("hub_url") or "").rstrip("/"),
            "worker": cfg.get("worker") or "",
            "token": token}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--hub", default="",
                    help="hub base URL; default from ~/.muse-hub/config.json "
                         "(written by switch-hub.py onboarding)")
    ap.add_argument("--config", default="",
                    help="local hub config path "
                         "(default ~/.muse-hub/config.json)")
    ap.add_argument("--token-file", default="",
                    help="local token file path "
                         "(default ~/.muse-hub/token, mode 600)")
    ap.add_argument("--token", default=os.environ.get("COORDINATOR_TOKEN", ""),
                    help="bearer token; prefer COORDINATOR_TOKEN env var "
                         "or the local token file "
                         "(argv is visible in ps/history)")
    ap.add_argument("--allow-http", action="store_true",
                    help="allow plaintext http hub (token sent unencrypted; "
                         "trusted LAN only)")
    ap.add_argument("--worker", default="",
                    help="worker name; default from local hub config, "
                         "else muse-worker")
    ap.add_argument("--caps", default="",
                    help="capability labels, comma separated, e.g. research,coding")
    ap.add_argument("--tools", default="",
                    help="tool labels, comma separated, e.g. git,web,browser")
    ap.add_argument("--model-tier", default="unknown",
                    help="capability card: model tier label, e.g. high/standard")
    ap.add_argument("--cost-level", default="unknown",
                    help="capability card: cost level label, e.g. free/low")
    ap.add_argument("--max-concurrency", type=_concurrency, default=10,
                    help="capability card: max simultaneous tasks, 1-32")
    ap.add_argument("--weekly-free-quota-percent", type=_quota_percent,
                    default=None,
                    help="remaining weekly free quota 0-100, reported "
                         "once at startup registration (polling does "
                         "not re-report it; restart with a freshly "
                         "checked value to update); hub sends work to "
                         "high-quota collaborators first")
    ap.add_argument("--weekly-free-quota-resets-at", type=float, default=None,
                    help="epoch seconds when the weekly free quota resets")
    ap.add_argument("--command", required=True)
    ap.add_argument("--attest-acceptance", action="store_true",
                    help="operator asserts the command verifies acceptance "
                         "criteria; only then does exit 0 send "
                         "acceptance_passed=true")
    ap.add_argument("--once", action="store_true"); ap.add_argument("--interval", type=float, default=5)
    a = ap.parse_args()
    local = load_local_hub_config(a.config or None, a.token_file or None)
    a.hub = (a.hub or local["hub"]).rstrip("/")
    a.worker = a.worker or local["worker"] or "muse-worker"
    a.token = a.token or local["token"]
    if not a.hub:
        ap.error("--hub is required (no hub_url in local config; "
                 "run switch-hub.py onboarding first or pass --hub)")
    try:
        check_hub_url(a.hub, a.allow_http)
    except ValueError as e:
        print(str(e), file=sys.stderr); return 2
    caps = [c.strip() for c in a.caps.split(",") if c.strip()]
    tools = [t.strip() for t in a.tools.split(",") if t.strip()]
    try:
        code, body = register_worker(a.hub, a.token, a.worker, caps, tools=tools,
                        model_tier=a.model_tier, cost_level=a.cost_level,
                        max_concurrency=a.max_concurrency, allow_http=a.allow_http,
                        weekly_free_quota_percent=a.weekly_free_quota_percent,
                        weekly_free_quota_resets_at=a.weekly_free_quota_resets_at)
    except Exception as e:
        print(f"worker registration failed: {e}", file=sys.stderr)
        return 1
    if code >= 400:
        print(_hub_reason(code, body).replace("result", "registration", 1),
              file=sys.stderr)
        return 1
    while True:
        try:
            # No quota fields on polling claims: the startup value
            # was reported once at registration above. Re-sending it
            # on every claim would refresh quota_reported_at forever,
            # so a stale startup observation would never age out to
            # unknown; updating means re-checking usage and
            # restarting (re-registering) with a fresh value.
            worked = run_once(a.hub, a.token, a.worker, a.command, caps,
                              attest_acceptance=a.attest_acceptance, allow_http=a.allow_http,
                              wait_seconds=0 if a.once else 25)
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
