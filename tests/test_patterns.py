import subprocess
import sys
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
        # A supplied acceptance is dropped on non-final rounds (it would
        # reintroduce the stuck-RUNNING rejection) and kept on the final.
        specs = maker_checker(step("make"),
                              step("check", acceptance="tests pass"),
                              max_iterations=3)
        checkers = [s for s in specs if "-checker-" in s["name"]]
        self.assertNotIn("acceptance", checkers[0])
        self.assertNotIn("acceptance", checkers[1])
        self.assertEqual(checkers[2]["acceptance"], "tests pass")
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


class RunCappedTest(unittest.TestCase):
    """procutil.run_capped and worker_client._run_capped must stay in
    sync: I/O failures are reported, never returned as success."""

    IMPLS = (("procutil", procutil, procutil.run_capped),
             ("worker_client", worker_client, worker_client._run_capped))

    def test_normal_roundtrip(self):
        cmd = (f"{sys.executable} -c \"import sys;"
               "sys.stdout.write(sys.stdin.read())\"")
        for name, _mod, fn in self.IMPLS:
            with self.subTest(impl=name):
                self.assertEqual(fn(cmd, "hello"), (0, "hello", ""))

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

    def test_unfinished_reader_threads_report_failure(self):
        # Grandchild inherits stdout/stderr and holds them open after
        # the child exits: join grace expires -> failure, not the
        # incomplete "hi" as success.
        cmd = (f"{sys.executable} -c \"import subprocess,sys;"
               "subprocess.Popen([sys.executable,'-c',"
               "'import time;time.sleep(3)']);"
               "print('hi',flush=True)\"")
        for name, mod, fn in self.IMPLS:
            with self.subTest(impl=name):
                original = mod._THREAD_JOIN_TIMEOUT
                mod._THREAD_JOIN_TIMEOUT = 0.3
                try:
                    start = time.monotonic()
                    with self.assertRaises(RuntimeError):
                        fn(cmd, "", timeout=30)
                    self.assertLess(time.monotonic() - start, 3)
                finally:
                    mod._THREAD_JOIN_TIMEOUT = original


if __name__ == "__main__":
    unittest.main()
