"""Run worker commands without leaking hub credentials or memory.

The task command/agent is the least trusted part of the chain (it reads
worker-produced prompt/context): it must not inherit coordinator tokens
or notify credentials from the environment, and its output is capped
while reading so a runaway command cannot OOM the worker.
"""
import collections, os, signal, subprocess, threading, time

SECRET_ENV = ("COORDINATOR_TOKEN", "COORDINATOR_OWNER_TOKEN",
              "COORDINATOR_WORKER_TOKENS", "BARK_KEY",
              "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID",
              "NOTIFY_WEBHOOK_URL", "CF_API_TOKEN",
              "CLOUDFLARE_API_TOKEN", "GITHUB_TOKEN", "GH_TOKEN")
OUTPUT_CAP_BYTES = 256 * 1024
# Grace for reader/writer threads to finish after the child exits.
# Pipes EOF promptly on exit; a thread still alive after this means a
# grandchild inherited the pipe, so the output/input state is unknown
# and must be reported as failure, never as incomplete success.
_THREAD_JOIN_TIMEOUT = 5.0
# Grace for a terminated process group to exit before SIGKILL.
_TERMINATE_GRACE = 1.0


def safe_env(env=None):
    env = dict(os.environ if env is None else env)
    for k in SECRET_ENV:
        env.pop(k, None)
    return env


def _spawn(command, env, encoding="utf-8"):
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
                            text=True, encoding=encoding,
                            errors="strict",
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


def run_capped(command, input_text, timeout=3600, cap=OUTPUT_CAP_BYTES,
               encoding="utf-8"):
    """shell command, stdin=input_text -> (returncode, stdout, stderr).

    stdout is read up to cap characters; stderr retains only its last
    cap characters (the tail, where the actual error usually is).
    Beyond that each stream is drained and discarded (the hub rejects
    >50KB results anyway) so the child never blocks on a full pipe.
    Raises subprocess.TimeoutExpired like subprocess.run.
    ``encoding`` (default UTF-8, this reader's contract) applies
    to stdin/stdout/stderr with strict decoding; CommandAdapter
    passes the stdlib locale default instead (see adapters.py).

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
    p = _spawn(command, safe_env(), encoding=encoding)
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
