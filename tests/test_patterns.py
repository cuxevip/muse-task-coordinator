import os
import shlex
import signal
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest

from coordinator import procutil
from coordinator.patterns import (
    architect_editor, classify_error, compensation_plan, enqueue,
    fan_out_fan_in, maker_checker, managed_agent_card, pick_fair,
    retry_delay, saga, select_snippets, sequential)
from coordinator.protocol import apply_message, claim_msg, result_msg
from coordinator.queue import TaskQueue, TaskStatus

import worker_client


def step(title, **kw):
    return {"title": title, "prompt": f"do {title}", **kw}


class PatternsTest(unittest.TestCase):
    def test_sequential_gates_and_output_key(self):
        specs = sequential([step("a", output_key="facts"), step("b")])
        self.assertEqual(specs[0]["depends_on"], [])
        self.assertEqual(specs[1]["depends_on"], ["seq-1"])
        self.assertIn("output_key=facts", specs[0]["context"])
        # Text convention only, not an implemented state slot.
        self.assertIn("无已实现的状态槽", specs[0]["context"])

    def test_fan_in_barrier_waits_all_branches(self):
        specs = fan_out_fan_in([step("x"), step("y"), step("z")], step("join"))
        self.assertEqual(specs[-1]["depends_on"],
                         ["fan-branch-1", "fan-branch-2", "fan-branch-3"])
        with self.assertRaises(ValueError):
            fan_out_fan_in([step("only")], step("join"))

    def test_maker_checker_unrolls_capped_and_forces_review(self):
        specs = maker_checker(step("make"), step("check"), max_iterations=2)
        self.assertEqual([s["name"] for s in specs],
                         ["loop-maker-1", "loop-checker-1",
                          "loop-maker-2", "loop-checker-2"])
        self.assertIn("review", specs[1]["required_capabilities"])
        # Non-final checker: no acceptance guardrail, verdict via ok=true.
        self.assertNotIn("acceptance", specs[1])
        self.assertIn("ok=true", specs[1]["context"])
        # Final checker keeps the acceptance guardrail.
        self.assertIn("acceptance_passed", specs[3]["acceptance"])
        self.assertEqual(specs[2]["depends_on"], ["loop-checker-1"])
        with self.assertRaises(ValueError):
            maker_checker(step("m"), step("c"), max_iterations=99)

    def test_maker_checker_acceptance_only_on_final_round(self):
        # A supplied acceptance is dropped as a guardrail on non-final
        # rounds (it would reintroduce the stuck-RUNNING rejection) and
        # kept on the final -- but the criteria themselves are preserved
        # verbatim in the non-final checkers' context, or they would be
        # told to verify criteria they can no longer see.
        criteria = "tests pass\ncoverage >= 90%"
        specs = maker_checker(step("make"),
                              step("check", acceptance=criteria),
                              max_iterations=3)
        checkers = [s for s in specs if "-checker-" in s["name"]]
        self.assertNotIn("acceptance", checkers[0])
        self.assertNotIn("acceptance", checkers[1])
        for checker in checkers[:2]:
            self.assertIn("原审查标准", checker["context"])
            self.assertIn(criteria, checker["context"])
        self.assertEqual(checkers[2]["acceptance"], criteria)
        # No supplied criteria: nothing to preserve, no empty label.
        plain = maker_checker(step("make"), step("check"), max_iterations=2)
        self.assertNotIn("原审查标准", plain[1]["context"])
        # Single round: that checker is final, so it is guarded.
        solo = maker_checker(step("make"), step("check"), max_iterations=1)
        self.assertIn("acceptance", solo[1])
        # An empty supplied acceptance does not unguard the final round.
        blank = maker_checker(step("make"), step("check", acceptance=""),
                              max_iterations=1)
        self.assertTrue(blank[1]["acceptance"].strip())

    def test_maker_checker_rejection_releases_next_round(self):
        # Regression: a non-final checker rejecting the work must
        # complete and release the fix-up maker, not bounce off the
        # acceptance guardrail and stick in RUNNING.
        q = TaskQueue()
        q.register_worker("w", capabilities=["review"])
        ids = enqueue(q, maker_checker(step("make"), step("check"),
                                       max_iterations=2),
                      run_id="loop-reject")
        maker1 = q.get(ids["loop-maker-1"])
        checker1 = q.get(ids["loop-checker-1"])
        maker2 = q.get(ids["loop-maker-2"])
        checker2 = q.get(ids["loop-checker-2"])
        self.assertEqual(checker1.acceptance, "")
        self.assertTrue(checker2.acceptance)
        apply_message(q, claim_msg(maker1.id, "w"))
        apply_message(q, result_msg(maker1.id, "w", True, result="v1",
                                    claim_id=maker1.claim_id))
        apply_message(q, claim_msg(checker1.id, "w"))
        # Rejection verdict: ok=true, acceptance_passed=false, defects.
        apply_message(q, result_msg(checker1.id, "w", True,
                                    result="缺陷: 测试未过",
                                    acceptance_passed=False,
                                    claim_id=checker1.claim_id))
        self.assertEqual(checker1.status, TaskStatus.DONE)
        self.assertIn(maker2.id, [t.id for t in q.ready()])
        # Final checker guardrail unchanged: unattested ok is refused
        # and leaves it RUNNING; attested pass completes it.
        apply_message(q, claim_msg(maker2.id, "w"))
        apply_message(q, result_msg(maker2.id, "w", True, result="v2",
                                    claim_id=maker2.claim_id))
        apply_message(q, claim_msg(checker2.id, "w"))
        with self.assertRaises(ValueError):
            apply_message(q, result_msg(checker2.id, "w", True,
                                        result="still bad",
                                        acceptance_passed=False,
                                        claim_id=checker2.claim_id))
        self.assertEqual(checker2.status, TaskStatus.RUNNING)
        apply_message(q, result_msg(checker2.id, "w", True, result="ok",
                                    acceptance_passed=True,
                                    claim_id=checker2.claim_id))
        self.assertEqual(checker2.status, TaskStatus.DONE)

    def test_architect_editor_tiers_and_readonly(self):
        specs = architect_editor(step("plan"), step("edit"))
        self.assertIn("architect", specs[0]["required_capabilities"])
        self.assertIn("只出方案", specs[0]["context"])
        # Read-only is a prompt constraint, not enforcement.
        self.assertIn("提示词约束，非强制只读", specs[0]["context"])
        self.assertIn("editor", specs[1]["required_capabilities"])
        self.assertEqual(specs[1]["depends_on"], ["arch-architect"])

    def test_saga_compensation_reverse_order(self):
        fwd, comp = saga([
            step("book-flight", compensate=step("cancel-flight")),
            step("book-hotel", compensate=step("cancel-hotel")),
            step("pay")])
        self.assertEqual([s["name"] for s in fwd],
                         ["saga-1", "saga-2", "saga-3"])
        plan = compensation_plan(comp, ["saga-1", "saga-2"])
        self.assertEqual([s["title"] for s in plan],
                         ["cancel-hotel", "cancel-flight"])
        self.assertEqual(plan[1]["depends_on"], ["saga-2-compensate"])

    def test_classify_error_terminal_vs_transient(self):
        self.assertEqual(classify_error("permission denied"), "terminal")
        self.assertEqual(classify_error("connection reset"), "transient")

    def test_retry_delay_retry_after_wins_and_caps(self):
        self.assertEqual(retry_delay(3, retry_after=42), 42)
        self.assertEqual(retry_delay(3, retry_after=99999), 300.0)
        self.assertLessEqual(retry_delay(1, seed="t1"), 15.0)
        self.assertEqual(retry_delay(1, seed="t1"), retry_delay(1, seed="t1"))

    def test_retry_delay_jitter_never_exceeds_cap(self):
        # Regression: jitter (up to 1.5x) applied after capping used to
        # push the delay past cap, e.g. base=cap=100 seed "x" -> 123.283.
        self.assertLessEqual(retry_delay(0, base=100, cap=100, seed="x"),
                             100.0)
        for seed in range(50):
            self.assertLessEqual(retry_delay(10, seed=str(seed)), 300.0)
            self.assertLessEqual(
                retry_delay(3, base=50, cap=60, seed=f"s{seed}"), 60.0)
        # Rounding must not push a sub-millisecond cap over either.
        self.assertLessEqual(
            retry_delay(0, base=1, cap=0.0009, seed="x"), 0.0009)

    def test_pick_fair_per_key_limit_and_round_robin(self):
        ready = [{"k": "a", "n": 1}, {"k": "a", "n": 2},
                 {"k": "b", "n": 3}, {"k": "b", "n": 4}]
        picked = pick_fair(ready, {"a": 1}, key_of=lambda t: t["k"],
                           limit_per_key=1)
        self.assertEqual([t["n"] for t in picked], [3])
        picked = pick_fair(ready, {}, key_of=lambda t: t["k"], limit_per_key=5)
        self.assertEqual([t["n"] for t in picked], [1, 3, 2, 4])

    def test_managed_agent_card(self):
        card = managed_agent_card("researcher", "查资料给证据",
                                  capabilities=["research"], max_concurrency=99)
        self.assertEqual(card["register"]["max_concurrency"], 32)
        self.assertIn("researcher", card["manager_prompt"])
        self.assertIn("压缩运行摘要", card["manager_prompt"])

    def test_select_snippets_triggered_only(self):
        snips = [{"type": "repo", "body": "always"},
                 {"type": "knowledge", "triggers": ["dns"], "body": "dns"},
                 {"type": "knowledge", "triggers": ["oci"], "body": "oci"}]
        chosen = select_snippets(snips, "Fix the DNS record")
        self.assertEqual([s["body"] for s in chosen], ["always", "dns"])

    def test_enqueue_resolves_deps_and_idempotent_rerun(self):
        q = TaskQueue()
        specs = fan_out_fan_in([step("x"), step("y")], step("join"))
        ids = enqueue(q, specs, run_id="run1")
        join = q.get(ids["fan-join"])
        self.assertEqual(sorted(join.depends_on),
                         sorted([ids["fan-branch-1"], ids["fan-branch-2"]]))
        again = enqueue(q, specs, run_id="run1")
        self.assertEqual(ids, again)
        self.assertEqual(len(q.all()), 3)

    def test_enqueue_idempotency_key_unambiguous(self):
        # Regression: "run:name" joining collided across the boundary --
        # run "a:b" + name "c" vs run "a" + name "b:c" silently
        # deduplicated two different tasks into one.
        q = TaskQueue()
        first = enqueue(q, [{"name": "c", "title": "t1", "prompt": "p"}], run_id="a:b")
        second = enqueue(q, [{"name": "b:c", "title": "t2", "prompt": "p"}], run_id="a")
        self.assertNotEqual(first["c"], second["b:c"])
        self.assertEqual(len(q.all()), 2)
        # Same pair still deduplicates; long run_id stays within the
        # queue's 256-char key limit via the fixed-length digest.
        self.assertEqual(enqueue(q, [{"name": "c", "title": "t1", "prompt": "p"}],
                                 run_id="a:b"), first)
        self.assertEqual(len(q.all()), 2)
        keys = []

        class FakeQueue:
            def add(self, **kwargs):
                keys.append(kwargs["idempotency_key"])
                return types.SimpleNamespace(id=kwargs["idempotency_key"])

        enqueue(FakeQueue(), [{"name": "n", "title": "t", "prompt": "p"}],
                run_id="r" * 500)
        enqueue(FakeQueue(), [{"name": "n", "title": "t", "prompt": "p"}],
                run_id="r" * 500)
        enqueue(FakeQueue(), [{"name": "n:x", "title": "t", "prompt": "p"}], run_id="r")
        self.assertEqual(keys[0], keys[1])       # stable for same pair
        self.assertNotEqual(keys[0], keys[2])    # distinct pair, distinct key
        self.assertLessEqual(len(keys[0]), 256)


    def test_enqueue_idempotency_key_surrogate_spellings(self):
        # Round 14 #4: with a lone surrogate in run_id, the digest
        # used to fall back to ASCII-escaped JSON, which spells an
        # astral name and its surrogate-pair spelling identically
        # -- the second spec deduplicated into the first task and
        # was never created. ensure_ascii=False + surrogatepass
        # keeps the two identities distinct (and a lone surrogate
        # distinct from U+FFFD), while valid text keeps its
        # existing digest byte for byte.
        import hashlib, json
        from coordinator.patterns import _idempotency_key
        legal = hashlib.sha256(json.dumps(
            ["run", "n"], ensure_ascii=False,
            separators=(",", ":")).encode("utf-8")).hexdigest()
        self.assertEqual(_idempotency_key("run", "n"),
                         "pattern-sha256:" + legal)
        self.assertNotEqual(
            _idempotency_key("run\ud800", "\U0001f600"),
            _idempotency_key("run\ud800", "\ud83d\ude00"))
        self.assertNotEqual(_idempotency_key("run\ud800", "n"),
                            _idempotency_key("run\ufffd", "n"))
        self.assertNotEqual(_idempotency_key("run", "n\ud800"),
                            _idempotency_key("run", "n\ufffd"))
        q = TaskQueue()
        specs = [{"name": "\U0001f600", "title": "t1", "prompt": "p"},
                 {"name": "\ud83d\ude00", "title": "t2", "prompt": "p"}]
        ids = enqueue(q, specs, run_id="run\ud800")
        self.assertEqual(len(q.all()), 2)
        self.assertNotEqual(ids["\U0001f600"], ids["\ud83d\ude00"])
        # Re-running the same plan still deduplicates each spec to
        # its own task (the generated hex keys are unaffected by
        # the queue's lone-surrogate key refusal).
        self.assertEqual(enqueue(q, specs, run_id="run\ud800"), ids)
        self.assertEqual(len(q.all()), 2)

    def test_input_validation(self):
        with self.assertRaises(ValueError):
            sequential([{"title": 123}])
        with self.assertRaises(ValueError):
            maker_checker(step("m"), step("c"), max_iterations=2.5)
        with self.assertRaises(ValueError):
            maker_checker({}, step("c"))
        with self.assertRaises(ValueError):
            retry_delay(10 ** 6, retry_after=float("inf"))
        self.assertLessEqual(retry_delay(10 ** 6), 300.0)
        with self.assertRaises(ValueError):
            managed_agent_card("x", "y", capabilities="research")
        self.assertEqual(
            select_snippets([{"type": "knowledge", "triggers": [""]}], "x"), [])
        q = TaskQueue()
        with self.assertRaises(ValueError):
            enqueue(q, [{"name": "a", "title": "a", "depends_on": ["b"]}])
        self.assertEqual(q.all(), [])


    def test_merged_context_over_cap_fails_at_spec_build(self):
        # Individually legal context + acceptance merge past the
        # queue's 500000-char context cap on the non-final checker
        # (criteria preserved in its context): the spec builder
        # must refuse before enqueue() creates the maker and
        # strands it without a checker or an id mapping.
        maker = step("make")
        checker = step("check", context="x" * 495000,
                       acceptance="y" * 9000)
        with self.assertRaises(ValueError) as cm:
            maker_checker(maker, checker, max_iterations=2)
        self.assertIn("context exceeds 500000", str(cm.exception))
        q = TaskQueue()
        with self.assertRaises(ValueError):
            enqueue(q, maker_checker(maker, checker,
                                     max_iterations=2))
        self.assertEqual(q.all(), [])  # no half-created pair
        # Under the cap the full criteria and the final-round
        # guardrail survive intact.
        checker = step("check", context="x" * 1000,
                       acceptance="y" * 9000)
        specs = maker_checker(maker, checker, max_iterations=2)
        self.assertIn("y" * 9000, specs[1]["context"])
        self.assertIn("末轮", specs[3]["context"])
        ids = enqueue(q, specs)
        self.assertEqual(len(ids), 4)
        self.assertEqual(len(q.all()), 4)


class RunCappedTest(unittest.TestCase):
    """procutil.run_capped and worker_client._run_capped must stay in
    sync: I/O failures are reported, never returned as success."""

    IMPLS = (("procutil", procutil, procutil.run_capped),
             ("worker_client", worker_client, worker_client._run_capped))

    @staticmethod
    def _pid_alive(pid):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        # A zombie is dead even if init has not reaped it yet.
        try:
            with open(f"/proc/{pid}/stat") as f:
                state = f.read().rsplit(") ", 1)[-1].split()[0]
            return state != "Z"
        except OSError:
            return not os.path.isdir("/proc")

    def _assert_pid_dead(self, pid, timeout=3):
        deadline = time.monotonic() + timeout
        while self._pid_alive(pid) and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertFalse(self._pid_alive(pid),
                         f"background process {pid} was left running")

    @staticmethod
    def _read_pidfile(pidfile):
        """Grandchild pid, or None until the pid file is completely
        written ("<pid> <pgid>\\n"): existence alone does not mean the
        grandchild is ready or its pid is fully recorded."""
        try:
            with open(pidfile) as f:
                content = f.read()
        except OSError:
            return None
        if not content.endswith("\n"):
            return None
        fields = content.split()
        if len(fields) != 2 or not all(x.isdigit() for x in fields):
            return None
        return int(fields[0])

    def _wait_pidfile(self, pidfile, timeout=10):
        deadline = time.monotonic() + timeout
        while True:
            pid = self._read_pidfile(pidfile)
            if pid is not None:
                return pid
            if time.monotonic() >= deadline:
                self.fail(f"grandchild pid file {pidfile} not "
                          f"completely written within {timeout}s")
            time.sleep(0.01)

    @staticmethod
    def _force_kill_pidfile_group(pidfile):
        """Last-resort cleanup so a failing test leaves no sleeper:
        SIGKILL the recorded process group (shell + parent +
        grandchild), not just the grandchild."""
        try:
            with open(pidfile) as f:
                fields = f.read().split()
            pid, pgid = int(fields[0]), int(fields[1])
        except (OSError, ValueError, IndexError):
            return
        for kill, target in ((os.killpg, pgid), (os.kill, pid)):
            try:
                kill(target, getattr(signal, "SIGKILL", signal.SIGTERM))
            except OSError:
                pass

    @staticmethod
    def _background_cmd(pidfile, parent_tail, *, ignore_term=False,
                        redirect_grandchild=False, escaped=False):
        # Parent spawns a grandchild that records its pid then sleeps
        # 30s (far beyond any test bound, so only group termination
        # can end it), waits for the pid file so the pid is known even
        # if cleanup kills the grandchild immediately, then runs
        # parent_tail. The grandchild inherits the pipes unless
        # redirect_grandchild sends its stdio to DEVNULL. With
        # escaped=True it starts its own session, so no group signal
        # can reach it while it still holds the inherited pipes.
        grandchild = (
            "import os,signal,time;"
            + ("signal.signal(signal.SIGTERM,signal.SIG_IGN);"
               if ignore_term else "")
            + f"f=open({pidfile!r},'w');"
              "f.write(f'{os.getpid()} {os.getpgid(0)}\\n');"
              "f.close();time.sleep(30)")
        popen_kw = (",stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,"
                    "stderr=subprocess.DEVNULL" if redirect_grandchild
                    else ",start_new_session=True" if escaped else "")
        parent = (
            "import os,subprocess,sys,time;"
            f"subprocess.Popen([sys.executable,'-c',{grandchild!r}]"
            f"{popen_kw});"
            "deadline=time.time()+5\n"
            f"while not os.path.exists({pidfile!r}) "
            "and time.time()<deadline: time.sleep(0.01)\n"
            + parent_tail)
        return f"{sys.executable} -c {shlex.quote(parent)}"

    def _assert_background_killed(self, mod, fn, make_cmd, exc, *,
                                  timeout=30, cap=None, input_text=""):
        """Run a command whose background grandchild must be terminated
        before ``exc`` propagates; returns (elapsed, exception). The
        grandchild is force-killed in ``finally`` if cleanup failed,
        so a failing test never leaves a sleeper behind."""
        with tempfile.TemporaryDirectory() as td:
            pidfile = os.path.join(td, "pid")
            original = mod._THREAD_JOIN_TIMEOUT
            mod._THREAD_JOIN_TIMEOUT = 0.3
            try:
                kwargs = {} if cap is None else {"cap": cap}
                start = time.monotonic()
                with self.assertRaises(exc) as caught:
                    fn(make_cmd(pidfile), input_text, timeout=timeout,
                       **kwargs)
                elapsed = time.monotonic() - start
                pid = self._wait_pidfile(pidfile, timeout=3)
                self._assert_pid_dead(pid)
                return elapsed, caught.exception
            finally:
                mod._THREAD_JOIN_TIMEOUT = original
                self._force_kill_pidfile_group(pidfile)

    def test_normal_roundtrip(self):
        cmd = (f"{sys.executable} -c \"import sys;"
               "sys.stdout.write(sys.stdin.read())\"")
        for name, _mod, fn in self.IMPLS:
            with self.subTest(impl=name):
                self.assertEqual(fn(cmd, "hello"), (0, "hello", ""))

    def test_stdout_over_cap_raises_after_draining(self):
        # Truncated stdout must not come back as success: the excess is
        # drained (200k >> pipe buffer, so not draining would deadlock
        # the child) and discarded, then RuntimeError is raised.
        # Exactly cap characters is fine, cap+1 is not; stderr is
        # diagnostic only, so its truncation alone does not fail.
        for name, _mod, fn in self.IMPLS:
            with self.subTest(impl=name):
                exact = (f"{sys.executable} -c \"import sys;"
                         "sys.stdout.write('x'*1024)\"")
                self.assertEqual(fn(exact, "", cap=1024),
                                 (0, "x" * 1024, ""))
                over = (f"{sys.executable} -c \"import sys;"
                        "sys.stdout.write('x'*200000)\"")
                start = time.monotonic()
                with self.assertRaises(RuntimeError) as caught:
                    fn(over, "", cap=1024)
                self.assertIn("exceeded the output cap",
                              str(caught.exception))
                self.assertLess(time.monotonic() - start, 10)
                err_over = (f"{sys.executable} -c \"import sys;"
                            "sys.stderr.write('e'*5000);print('ok')\"")
                rc, out, err = fn(err_over, "", cap=1024)
                self.assertEqual((rc, out), (0, "ok\n"))
                self.assertEqual(err, "e" * 1024)

    def test_stderr_truncation_keeps_bounded_tail(self):
        # stderr is diagnostic: when it exceeds the cap the retained
        # text must be the bounded tail (where the actual error is),
        # not the head. Short stderr is returned unchanged, exactly
        # cap is unchanged, and stdout over-cap still raises (covered
        # above).
        for name, _mod, fn in self.IMPLS:
            with self.subTest(impl=name):
                short = (f"{sys.executable} -c \"import sys;"
                         "sys.stderr.write('short error\\n');print('ok')\"")
                self.assertEqual(fn(short, "", cap=1024),
                                 (0, "ok\n", "short error\n"))
                exact = (f"{sys.executable} -c \"import sys;"
                         "sys.stderr.write('s'*1024)\"")
                self.assertEqual(fn(exact, "", cap=1024),
                                 (0, "", "s" * 1024))
                # Far beyond one read chunk, so tail-keeping must trim
                # across chunks, not just within the last one.
                over = (f"{sys.executable} -c \"import sys;"
                        "sys.stderr.write('a'*200000+'b'*1024+'TAIL')\"")
                rc, out, err = fn(over, "", cap=1024)
                self.assertEqual((rc, out), (0, ""))
                self.assertEqual(err, "b" * 1020 + "TAIL")
                self.assertNotIn("a", err)
                small = (f"{sys.executable} -c \"import sys;"
                         "sys.stderr.write('0123456789ABCDE')\"")
                self.assertEqual(fn(small, "", cap=10),
                                 (0, "", "56789ABCDE"))

    def test_reader_decode_error_propagates(self):
        # Non-UTF-8 output used to die in the reader thread and return
        # (0, "", "") success.
        for stream in ("stdout", "stderr"):
            cmd = (f"{sys.executable} -c \"import sys;"
                   f"sys.{stream}.buffer.write(b'\\xff\\xfe')\"")
            for name, _mod, fn in self.IMPLS:
                with self.subTest(impl=name, stream=stream):
                    with self.assertRaises(UnicodeDecodeError):
                        fn(cmd, "")

    def test_stdin_write_bound_by_timeout(self):
        # Child never reads stdin and outlives the timeout: the large
        # input must not block the caller past the deadline.
        cmd = f"{sys.executable} -c \"import time;time.sleep(30)\""
        for name, _mod, fn in self.IMPLS:
            with self.subTest(impl=name):
                start = time.monotonic()
                with self.assertRaises(subprocess.TimeoutExpired):
                    fn(cmd, "x" * 500000, timeout=1)
                self.assertLess(time.monotonic() - start, 10)

    def test_exits_without_reading_stdin(self):
        cmd = f"{sys.executable} -c \"pass\""
        for name, _mod, fn in self.IMPLS:
            with self.subTest(impl=name):
                start = time.monotonic()
                self.assertEqual(fn(cmd, "x" * 500000, timeout=5),
                                 (0, "", ""))
                self.assertLess(time.monotonic() - start, 5)

    @unittest.skipUnless(os.name == "posix",
                         "process-group termination is POSIX")
    def test_unfinished_reader_threads_kill_background(self):
        # Grandchild inherits stdout/stderr and holds them open after
        # the child exits: join grace expires -> the leftover process
        # group is terminated and threads/pipes reclaimed before the
        # failure is raised, not the incomplete "hi" as success and
        # not a sleeper left holding the pipes.
        for name, mod, fn in self.IMPLS:
            with self.subTest(impl=name):
                elapsed, _exc = self._assert_background_killed(
                    mod, fn,
                    lambda pidfile: self._background_cmd(
                        pidfile, "print('hi',flush=True)"),
                    RuntimeError)
                self.assertLess(elapsed, 3)

    @unittest.skipUnless(os.name == "posix",
                         "process-group termination is POSIX")
    def test_unfinished_stdin_writer_kills_background(self):
        # Grandchild inherits stdin's read end and never reads: the
        # writer thread blocks on the large input after the child
        # exits; cleanup must kill the grandchild (unblocking the
        # writer with a broken pipe) before raising.
        for name, mod, fn in self.IMPLS:
            with self.subTest(impl=name):
                elapsed, _exc = self._assert_background_killed(
                    mod, fn,
                    lambda pidfile: self._background_cmd(
                        pidfile, "print('hi',flush=True)"),
                    RuntimeError, input_text="x" * 500000)
                self.assertLess(elapsed, 5)

    @unittest.skipUnless(os.name == "posix",
                         "process-group termination is POSIX")
    def test_background_ignoring_sigterm_is_sigkilled(self):
        # SIGTERM alone must not be the end of cleanup: after the
        # bounded grace the group gets SIGKILL, still well inside the
        # grandchild's 30s sleep.
        for name, mod, fn in self.IMPLS:
            with self.subTest(impl=name):
                elapsed, _exc = self._assert_background_killed(
                    mod, fn,
                    lambda pidfile: self._background_cmd(
                        pidfile, "print('hi',flush=True)",
                        ignore_term=True),
                    RuntimeError)
                self.assertLess(elapsed, 5)

    @unittest.skipUnless(os.name == "posix",
                         "process-group termination is POSIX")
    def test_timeout_kills_background_grandchild(self):
        # Timeout kills the whole group, not just the shell: the
        # background grandchild holding the pipes dies too.
        for name, mod, fn in self.IMPLS:
            with self.subTest(impl=name):
                elapsed, _exc = self._assert_background_killed(
                    mod, fn,
                    lambda pidfile: self._background_cmd(
                        pidfile, "time.sleep(30)"),
                    subprocess.TimeoutExpired, timeout=1)
                self.assertLess(elapsed, 5)

    @unittest.skipUnless(os.name == "posix",
                         "process-group termination is POSIX")
    def test_reader_join_capped_by_command_deadline(self):
        # Child exits just before the deadline while a grandchild
        # holds the pipes: the reader join gets only the time left
        # to the deadline, not a fresh full join grace past it.
        # Cleanup still kills the grandchild first, then the failure
        # is TimeoutExpired (a fixed-grace join would instead raise
        # the unfinished-I/O RuntimeError after the grace).
        for name, mod, fn in self.IMPLS:
            with self.subTest(impl=name):
                elapsed, _exc = self._assert_background_killed(
                    mod, fn,
                    lambda pidfile: self._background_cmd(
                        pidfile,
                        "time.sleep(0.8);print('hi',flush=True)"),
                    subprocess.TimeoutExpired, timeout=1)
                self.assertLess(elapsed, 5)

    @unittest.skipUnless(os.name == "posix",
                         "process-group termination is POSIX")
    def test_escaped_session_grandchild_bounded_failure(self):
        # Grandchild escapes into its own session holding stdout, so
        # group SIGTERM/SIGKILL cannot reach it and the reader thread
        # never confirms completion: the run must still fail within
        # its bounds -- not hang joining the reader, and not close
        # stdout synchronously under the blocked reader (which can
        # wait on the pipe lock). The grandchild is therefore still
        # alive when the failure returns; the test then kills it
        # directly so nothing is left behind.
        for name, mod, fn in self.IMPLS:
            with self.subTest(impl=name):
                with tempfile.TemporaryDirectory() as td:
                    pidfile = os.path.join(td, "pid")
                    cmd = self._background_cmd(
                        pidfile, "print('hi',flush=True)",
                        escaped=True)
                    original_join = mod._THREAD_JOIN_TIMEOUT
                    mod._THREAD_JOIN_TIMEOUT = 0.3
                    pid = None
                    try:
                        start = time.monotonic()
                        with self.assertRaisesRegex(
                                RuntimeError, "did not finish"):
                            fn(cmd, "", timeout=30)
                        elapsed = time.monotonic() - start
                        pid = self._wait_pidfile(pidfile, timeout=3)
                        self.assertTrue(
                            self._pid_alive(pid),
                            "escaped grandchild should outlive the "
                            "bounded failure return")
                        self.assertLess(elapsed, 5)
                    finally:
                        mod._THREAD_JOIN_TIMEOUT = original_join
                        self._force_kill_pidfile_group(pidfile)
                    if pid is not None:
                        self._assert_pid_dead(pid)

    @unittest.skipUnless(os.name == "posix",
                         "process-group termination is POSIX")
    def test_interrupt_kills_background_grandchild(self):
        # The command runs in its own session, so terminal SIGINT no
        # longer reaches it directly: KeyboardInterrupt must terminate
        # the group (shell + background grandchild) before propagating.
        # SIGINT is injected only once the grandchild is ready (pid
        # file completely written), under its own readiness timeout --
        # not after a fixed delay that can fire before the grandchild
        # exists on a loaded machine.
        for name, mod, fn in self.IMPLS:
            with self.subTest(impl=name):
                captured = {}
                stop = threading.Event()
                injected = threading.Event()
                errors = []

                def make_cmd(pidfile):
                    captured["pidfile"] = pidfile
                    return self._background_cmd(pidfile, "time.sleep(30)")

                def watcher():
                    deadline = time.monotonic() + 10
                    while not stop.is_set():
                        pidfile = captured.get("pidfile")
                        if pidfile and self._read_pidfile(pidfile):
                            break
                        if time.monotonic() >= deadline:
                            errors.append(
                                "grandchild pid file not completely "
                                "written within 10s readiness timeout")
                            break
                        stop.wait(0.01)
                    if stop.is_set():
                        return
                    injected.set()
                    os.kill(os.getpid(), signal.SIGINT)

                thread = threading.Thread(target=watcher, daemon=True)
                thread.start()
                try:
                    elapsed, _exc = self._assert_background_killed(
                        mod, fn, make_cmd, KeyboardInterrupt)
                finally:
                    stop.set()
                    thread.join(timeout=2)
                self.assertFalse(thread.is_alive())
                self.assertEqual(errors, [])
                self.assertTrue(injected.is_set())
                self.assertLess(elapsed, 5)

    @unittest.skipUnless(os.name == "posix",
                         "process-group termination is POSIX")
    def test_thread_start_failure_reclaims_command(self):
        # If creating/starting an I/O thread fails after the command
        # spawned, the command must be terminated and reclaimed before
        # the exception propagates, and only threads that actually
        # started may be joined (joining an unstarted thread raises).
        # Fail each of the three starts in turn, after the grandchild
        # is ready so the reclaim is observable.
        for name, mod, fn in self.IMPLS:
            for fail_at in (1, 2, 3):
                with self.subTest(impl=name, fail_at=fail_at):
                    with tempfile.TemporaryDirectory() as td:
                        pidfile = os.path.join(td, "pid")
                        cmd = self._background_cmd(pidfile,
                                                   "time.sleep(30)")
                        real_thread = threading.Thread
                        starts = []
                        case = self

                        class FailingThread(real_thread):
                            def start(self):
                                starts.append(1)
                                if len(starts) == fail_at:
                                    case._wait_pidfile(pidfile,
                                                       timeout=10)
                                    raise RuntimeError(
                                        "can't start new thread "
                                        "(injected)")
                                return super().start()
                        original_join = mod._THREAD_JOIN_TIMEOUT
                        mod._THREAD_JOIN_TIMEOUT = 0.3
                        # Both impls use the stdlib threading module.
                        threading.Thread = FailingThread
                        try:
                            start = time.monotonic()
                            with self.assertRaisesRegex(
                                    RuntimeError, "injected"):
                                fn(cmd, "", timeout=30)
                            elapsed = time.monotonic() - start
                            pid = self._wait_pidfile(pidfile, timeout=3)
                            self._assert_pid_dead(pid)
                        finally:
                            threading.Thread = real_thread
                            mod._THREAD_JOIN_TIMEOUT = original_join
                            self._force_kill_pidfile_group(pidfile)
                        self.assertLess(elapsed, 5)

    @unittest.skipUnless(os.name == "posix",
                         "process-group termination is POSIX")
    def test_interrupt_during_cleanup_still_sigkills(self):
        # Ctrl+C during cleanup must not skip the SIGKILL: the
        # grandchild ignores SIGTERM, so only force-termination ends
        # it. Interrupt both during the terminate grace and at the
        # SIGKILL itself; cleanup must still force-kill, reclaim
        # bounded, and only then propagate KeyboardInterrupt. The
        # grace SIGINT is injected synchronously on cleanup's first
        # join after SIGTERM (explicit handshake below), never via a
        # Timer that scheduling delay could land after cleanup had
        # already finished.
        for name, mod, fn in self.IMPLS:
            for point in ("grace", "reclaim"):
                with self.subTest(impl=name, point=point):
                    with tempfile.TemporaryDirectory() as td:
                        pidfile = os.path.join(td, "pid")
                        cmd = self._background_cmd(
                            pidfile, "print('hi',flush=True)",
                            ignore_term=True)
                        original_signal = mod._signal_tree
                        original_join = mod._THREAD_JOIN_TIMEOUT
                        mod._THREAD_JOIN_TIMEOUT = 0.3
                        calls, injected, armed = [], [], []

                        def signal_wrapper(p, force,
                                           _orig=original_signal,
                                           _point=point):
                            calls.append(force)
                            if _point == "reclaim" and force \
                                    and not injected:
                                # Interrupt before the SIGKILL
                                # lands; the retry must still kill.
                                injected.append(True)
                                os.kill(os.getpid(), signal.SIGINT)
                            result = _orig(p, force)
                            if _point == "grace" and not force:
                                # SIGTERM sent: cleanup is entering
                                # the terminate grace. Arm the join
                                # handshake so SIGINT is delivered
                                # synchronously inside that grace,
                                # however long scheduling takes --
                                # cleanup cannot finish first.
                                armed.append(True)
                            return result

                        original_join_method = threading.Thread.join

                        def join_wrapper(thread, timeout=None):
                            if armed and not injected:
                                injected.append(True)
                                os.kill(os.getpid(), signal.SIGINT)
                            return original_join_method(thread, timeout)

                        mod._signal_tree = signal_wrapper
                        threading.Thread.join = join_wrapper
                        try:
                            start = time.monotonic()
                            with self.assertRaises(KeyboardInterrupt):
                                fn(cmd, "", timeout=30)
                            elapsed = time.monotonic() - start
                            pid = self._wait_pidfile(pidfile, timeout=3)
                            self._assert_pid_dead(pid)
                        finally:
                            mod._signal_tree = original_signal
                            mod._THREAD_JOIN_TIMEOUT = original_join
                            threading.Thread.join = original_join_method
                            self._force_kill_pidfile_group(pidfile)
                        self.assertTrue(injected)
                        self.assertTrue(calls and calls[0] is False)
                        self.assertIn(True, calls)
                        self.assertLess(elapsed, 5)

    @unittest.skipUnless(os.name == "posix",
                         "process-group termination is POSIX")
    def test_decode_error_kills_background_grandchild(self):
        # Reader-thread failure with a grandchild still holding
        # stderr: group terminated and I/O reclaimed before the
        # UnicodeDecodeError propagates.
        for name, mod, fn in self.IMPLS:
            with self.subTest(impl=name):
                elapsed, _exc = self._assert_background_killed(
                    mod, fn,
                    lambda pidfile: self._background_cmd(
                        pidfile,
                        "sys.stdout.buffer.write(b'\\xff\\xfe');"
                        "sys.stdout.buffer.flush()"),
                    UnicodeDecodeError)
                self.assertLess(elapsed, 5)

    @unittest.skipUnless(os.name == "posix",
                         "process-group termination is POSIX")
    def test_stdout_overflow_kills_background_grandchild(self):
        # Overflow recorded, then the grandchild holds stdout open so
        # draining cannot reach EOF: cleanup terminates the group,
        # draining finishes, and the overflow (not a generic
        # unfinished-I/O error) is raised. Also covers a grandchild
        # that closed the pipes: I/O finishes, but the overflow
        # failure path still terminates the leftover group.
        for name, mod, fn in self.IMPLS:
            for redirect in (False, True):
                with self.subTest(impl=name, redirect=redirect):
                    elapsed, exc = self._assert_background_killed(
                        mod, fn,
                        lambda pidfile, r=redirect: self._background_cmd(
                            pidfile,
                            "sys.stdout.write('x'*5000);"
                            "sys.stdout.flush()",
                            redirect_grandchild=r),
                        RuntimeError, cap=1024)
                    self.assertIn("exceeded the output cap", str(exc))
                    self.assertLess(elapsed, 5)


if __name__ == "__main__":
    unittest.main()
