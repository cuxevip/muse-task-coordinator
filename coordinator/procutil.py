"""Run worker commands without leaking hub credentials or memory.

The task command/agent is the least trusted part of the chain (it reads
worker-produced prompt/context): it must not inherit coordinator tokens
or notify credentials from the environment, and its output is capped
while reading so a runaway command cannot OOM the worker.
"""
import os, subprocess, threading

SECRET_ENV = ("COORDINATOR_TOKEN", "COORDINATOR_OWNER_TOKEN",
              "COORDINATOR_WORKER_TOKENS", "BARK_KEY",
              "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID",
              "NOTIFY_WEBHOOK_URL", "CF_API_TOKEN",
              "CLOUDFLARE_API_TOKEN", "GITHUB_TOKEN", "GH_TOKEN")
OUTPUT_CAP_BYTES = 256 * 1024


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
    """
    p = subprocess.Popen(command, shell=True, stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         text=True, env=safe_env())
    out, err = [], []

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
        except Exception:
            pass

    threads = [threading.Thread(target=drain, args=(p.stdout, out), daemon=True),
               threading.Thread(target=drain, args=(p.stderr, err), daemon=True)]
    for t in threads:
        t.start()
    try:
        p.stdin.write(input_text)
        p.stdin.close()
    except (BrokenPipeError, OSError):
        pass
    try:
        rc = p.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        p.kill()
        p.wait()
        raise
    for t in threads:
        t.join(timeout=5)
    return rc, "".join(out), "".join(err)
