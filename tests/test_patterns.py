import unittest

from coordinator.patterns import (
    architect_editor, classify_error, compensation_plan, enqueue,
    fan_out_fan_in, maker_checker, managed_agent_card, pick_fair,
    retry_delay, saga, select_snippets, sequential)
from coordinator.queue import TaskQueue


def step(title, **kw):
    return {"title": title, "prompt": f"do {title}", **kw}


class PatternsTest(unittest.TestCase):
    def test_sequential_gates_and_output_key(self):
        specs = sequential([step("a", output_key="facts"), step("b")])
        self.assertEqual(specs[0]["depends_on"], [])
        self.assertEqual(specs[1]["depends_on"], ["seq-1"])
        self.assertIn("output_key=facts", specs[0]["context"])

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
        self.assertIn("acceptance_passed", specs[1]["acceptance"])
        self.assertEqual(specs[2]["depends_on"], ["loop-checker-1"])
        with self.assertRaises(ValueError):
            maker_checker(step("m"), step("c"), max_iterations=99)

    def test_architect_editor_tiers_and_readonly(self):
        specs = architect_editor(step("plan"), step("edit"))
        self.assertIn("architect", specs[0]["required_capabilities"])
        self.assertIn("只出方案", specs[0]["context"])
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


if __name__ == "__main__":
    unittest.main()
