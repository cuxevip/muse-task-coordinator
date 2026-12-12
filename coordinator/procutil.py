"""Run worker commands without leaking hub credentials or memory.

The task command/agent is the least trusted part of the chain (it reads
worker-produced prompt/context): it must not inherit coordinator tokens
or notify credentials from the environment, and its output is capped
while reading so a runaway command cannot OOM the worker.
"""
import os, subprocess, threading, time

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


def safe_env(env=None):
    env = dict(os.environ if env is None else env)
    for k in SECRET_ENV:
        env.pop(k, None)
    return env


def run_capped(command, input_text, timeout=3600, cap=OUTPUT_CAP_BYTES):
    """shell command, stdin=input_text -> (returncode, stdout, stderr).

    stdout/stderr are each read up to cap bytes; beyond that the stream
    is drained and discarded (the hub rejects >50KB results anyway).
    Raises subprocess.TimeoutExpired like subprocess.run.

    Failure is never reported as success:
    - a reader-thread error (e.g. UnicodeDecodeError on non-UTF-8
      output) is re-raised in the calling thread;
    - stdin is written from a thread under the same timeout deadline,
      so a child that never reads stdin cannot block the caller past
      ``timeout`` (it is killed and TimeoutExpired raised);
    - if reader/writer threads are still alive after the join grace
      (a grandchild holds the pipe open), RuntimeError is raised
      instead of returning possibly-incomplete output.
    """
    deadline = None if timeout is None else time.monotonic() + timeout
    p = subprocess.Popen(command, shell=True, stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         text=True, encoding="utf-8", errors="strict",
                         env=safe_env())
    out, err, errors = [], [], []

    def drain(stream, sink):
        total = 0
        try:
            while True:
                chunk = stream.read(65536)
                if not chunk:
                    break
                if total < cap:
                    sink.append(chunk[:cap - total])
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
            try:
                p.stdin.close()
            except Exception:
                pass

    threads = [threading.Thread(target=drain, args=(p.stdout, out), daemon=True),
               threading.Thread(target=drain, args=(p.stderr, err), daemon=True),
               threading.Thread(target=feed, daemon=True)]
    for t in threads:
        t.start()
    try:
        remaining = None if deadline is None \
            else max(0.0, deadline - time.monotonic())
        rc = p.wait(timeout=remaining)
    except subprocess.TimeoutExpired:
        p.kill()
        p.wait()
        raise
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
