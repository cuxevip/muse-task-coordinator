"""Worker adapters: plug any executor into the dispatcher.

- EchoAdapter: local demo.
- SubagentAdapter: spawn_fn(envelope)->handle, poll_fn(handle)->(done, ok, text).
  Wire spawn_fn to Muse subagent.spawn / any agent runtime; the envelope is
  self-contained (title+prompt+context) because collaborators share no memory.
- CommandAdapter: run a shell command, task JSON on stdin, stdout = result.
- HttpAdapter: POST envelope to a collaborator endpoint, expect result message JSON.
"""
import locale, time, urllib.request
from .protocol import task_envelope, decode
from .queue import dumps_js_json
from .netguard import check_url, urlopen
from .procutil import run_capped

class EchoAdapter:
    def __call__(self, task): return f"[{task.title}] {task.prompt}"

class SubagentAdapter:
    def __init__(self, spawn_fn, poll_fn, poll_interval=2.0, timeout=3600):
        self.spawn_fn, self.poll_fn = spawn_fn, poll_fn
        self.poll_interval, self.timeout = poll_interval, timeout
    def __call__(self, task):
        handle = self.spawn_fn(task_envelope(task))
        deadline = time.time() + self.timeout
        while time.time() < deadline:
            done, ok, text = self.poll_fn(handle)
            if done:
                if ok: return text
                raise RuntimeError(text or "subagent failed")
            time.sleep(self.poll_interval)
        raise TimeoutError(f"subagent timeout: {task.id}")

class CommandAdapter:
    def __init__(self, command, timeout=3600, encoding=None):
        # encoding=None keeps the stdlib default
        # (locale.getpreferredencoding(False)), the decoding
        # subprocess.run(text=True) gave this adapter before the
        # capped reader: a CP1252-default process still reads a
        # command's b'caf\xe9' as 'café' instead of failing the
        # task on a fixed UTF-8 decode. Pin encoding="utf-8" (or
        # any codec) to override; decoding stays strict and the
        # output cap still applies.
        self.command, self.timeout = command, timeout
        self.encoding = encoding or locale.getpreferredencoding(False)
    def __call__(self, task):
        # No hub credentials in the child env; output capped while reading.
        rc, out, err = run_capped(self.command, dumps_js_json(task_envelope(task), separators=(", ", ": ")),
                                  timeout=self.timeout,
                                  encoding=self.encoding)
        if rc != 0: raise RuntimeError(err.strip()[-500:] or f"exit {rc}")
        return out.strip()

class HttpAdapter:
    def __init__(self, url, timeout=3600, headers=None, allow_http=False):
        check_url(url, allow_http)  # task envelope must not go plaintext
        self.url, self.timeout, self.headers = url, timeout, headers or {}
    def __call__(self, task):
        req = urllib.request.Request(self.url, data=dumps_js_json(task_envelope(task), separators=(", ", ": ")).encode(),
            headers={"Content-Type": "application/json", **self.headers})
        with urlopen(req, timeout=self.timeout) as r:
            msg = decode(r.read(1024 * 1024).decode())
        if not msg.get("ok"): raise RuntimeError(msg.get("error", "remote worker failed"))
        if msg.get("artifacts") or "acceptance_passed" in msg:
            # Dispatcher re-checks the result guardrails (credentials in
            # artifacts, acceptance attestation) before storing anything.
            return {"result": msg.get("result", ""),
                    "artifacts": msg.get("artifacts") or [],
                    "acceptance_passed": msg.get("acceptance_passed")}
        return msg.get("result", "")
