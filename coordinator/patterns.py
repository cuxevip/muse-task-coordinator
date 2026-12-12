"""Orchestration patterns borrowed from peer multi-agent projects.

Only mechanisms are borrowed, not runtimes (see docs/PATTERNS.md):

- Google ADK / Microsoft Agent Framework: deterministic Sequential /
  Parallel (fan-out + fan-in barrier) / Loop (maker-checker with
  ``max_iterations`` and escalate-on-pass) workflow shapes, named
  ``output_key`` state slots instead of free-form chat hand-offs.
- Aider architect/editor: a strong-reasoning architect produces the plan
  (read-only "ask" mode), a cheaper editor applies it.
- Restate / Temporal sagas: every forward step may declare a compensating
  action; on terminal failure compensations run in reverse order, and
  transient vs terminal errors are distinguished before retrying.
- Hatchet: per-key concurrency limits with round-robin fairness across
  keys, and ``Retry-After`` aware exponential backoff.
- smolagents ManagedAgent / OpenHands microagents: a collaborator is
  described to the manager by name+description (agent-as-tool card), and
  knowledge snippets are injected only when their trigger keywords match
  (repo-wide snippets are always on).

Everything here is pure and additive: builders return task *specs*
(dicts whose keys match ``TaskQueue.add`` / the create-task API), and
:func:`enqueue` resolves symbolic ``depends_on`` names to real task ids.
No hub state, protocol, or storage format changes.
"""
from __future__ import annotations

import hashlib
import math
import re

# Keys a spec may carry that TaskQueue.add accepts directly.
_TASK_KEYS = ("title", "prompt", "context", "priority", "artifacts",
              "required_capabilities", "role", "expected_output",
              "acceptance", "budget", "task_ledger", "progress_ledger")


def _spec(step, *, name, pattern, depends_on=(), extra_context=""):
    if not isinstance(step, dict) or not isinstance(step.get("title"), str) \
            or not step["title"].strip():
        raise ValueError("each step needs a non-empty title")
    spec = {k: step[k] for k in _TASK_KEYS if k in step}
    spec.setdefault("prompt", step.get("prompt", ""))
    ctx = str(spec.get("context") or "")
    note = f"[pattern:{pattern} step:{name}]"
    if step.get("output_key"):
        note += (f" 把本步结论写入命名状态槽 output_key="
                 f"{step['output_key']}（结果首行写该键），下游按槽名读取，"
                 "不要靠聊天转述。")
    if extra_context:
        note += " " + extra_context
    spec["context"] = (ctx + "\n" + note).strip()
    spec["name"] = name
    spec["depends_on"] = list(depends_on)
    if step.get("output_key"):
        spec["output_key"] = step["output_key"]
    return spec


def sequential(steps, *, prefix="seq"):
    """ADK SequentialAgent: deterministic pipeline, each step gated on
    the previous one. Steps may declare ``output_key`` state slots."""
    if not steps:
        raise ValueError("sequential needs at least one step")
    specs, prev = [], None
    for i, step in enumerate(steps):
        name = f"{prefix}-{i + 1}"
        specs.append(_spec(step, name=name, pattern="sequential",
                           depends_on=[prev] if prev else []))
        prev = name
    return specs


def fan_out_fan_in(branches, join, *, prefix="fan"):
    """ADK ParallelAgent / MAF fan-out + fan-in barrier: branches run
    concurrently, ``join`` is gated on *all* of them (barrier), so the
    aggregator never sees a partial result set."""
    if len(branches) < 2:
        raise ValueError("fan_out_fan_in needs at least two branches")
    specs, names = [], []
    for i, step in enumerate(branches):
        name = f"{prefix}-branch-{i + 1}"
        specs.append(_spec(step, name=name, pattern="fan-out"))
        names.append(name)
    specs.append(_spec(join, name=f"{prefix}-join", pattern="fan-in",
                       depends_on=names,
                       extra_context="屏障汇合：全部并行分支完成后才领取；"
                                     "逐条调和分歧，保留证据链。"))
    return specs


def maker_checker(maker, checker, *, max_iterations=3, prefix="loop"):
    """ADK LoopAgent maker-checker, unrolled onto the DAG (the hub graph
    is acyclic): maker -> checker -> maker -> checker ... capped at
    ``max_iterations``. The checker escalates (passes) via the existing
    acceptance guardrail; later iterations are wasted work if an early
    checker passes, so keep the cap small and cancel the tail on pass.
    Checker must not be the maker: it gets the ``review`` capability."""
    if isinstance(max_iterations, bool) or not isinstance(max_iterations, int) \
            or not 1 <= max_iterations <= 10:
        raise ValueError("max_iterations must be an integer in 1..10")
    for step in (maker, checker):
        if not isinstance(step, dict) or not isinstance(step.get("title"), str) \
                or not step["title"].strip():
            raise ValueError("maker and checker each need a non-empty title")
    specs, prev = [], None
    for i in range(1, max_iterations + 1):
        m = dict(maker)
        m["title"] = f"{maker['title']}（第{i}轮）"
        specs.append(_spec(m, name=f"{prefix}-maker-{i}",
                           pattern="maker-checker",
                           depends_on=[prev] if prev else [],
                           extra_context="若上一轮审查已通过，本任务应被取消，"
                                         "不要重复产出。" if i > 1 else ""))
        c = dict(checker)
        c["title"] = f"{checker['title']}（第{i}轮）"
        c.setdefault("role", "review")
        caps = list(c.get("required_capabilities") or [])
        if "review" not in caps:
            caps.append("review")
        c["required_capabilities"] = caps
        c.setdefault("acceptance",
                     "逐条核对验收标准；通过才回 acceptance_passed=true"
                     "（escalate 退出循环），不通过列明缺陷退回下一轮。")
        specs.append(_spec(c, name=f"{prefix}-checker-{i}",
                           pattern="maker-checker",
                           depends_on=[f"{prefix}-maker-{i}"]))
        prev = f"{prefix}-checker-{i}"
    return specs


def architect_editor(architect, editor, *, prefix="arch"):
    """Aider architect/editor: architect reasons in read-only ask mode
    (plan only, no file edits), editor applies the plan. Capability
    requirements keep the two tiers on different collaborators."""
    if not isinstance(architect, dict) or not isinstance(editor, dict):
        raise ValueError("architect and editor must be step dicts")
    a = dict(architect)
    a.setdefault("role", "research")
    caps = list(a.get("required_capabilities") or [])
    if "architect" not in caps:
        caps.append("architect")
    a["required_capabilities"] = caps
    e = dict(editor)
    e.setdefault("role", "implementation")
    caps = list(e.get("required_capabilities") or [])
    if "editor" not in caps:
        caps.append("editor")
    e["required_capabilities"] = caps
    return [
        _spec(a, name=f"{prefix}-architect", pattern="architect-editor",
              extra_context="ask 模式：只出方案（改什么、为什么、风险），"
                            "不改文件、不执行副作用。"),
        _spec(e, name=f"{prefix}-editor", pattern="architect-editor",
              depends_on=[f"{prefix}-architect"],
              extra_context="只按上游方案落地；方案有误先回 input_required，"
                            "不要自行改设计。"),
    ]


def saga(steps, *, prefix="saga"):
    """Restate/Temporal saga: forward chain where each step may declare
    ``compensate`` (a step dict undoing it). Returns ``(forward_specs,
    compensations)``; compensations are *not* enqueued up front — call
    :func:`compensation_plan` on terminal failure."""
    if not steps:
        raise ValueError("saga needs at least one step")
    forward, compensations, prev = [], {}, None
    for i, step in enumerate(steps):
        name = f"{prefix}-{i + 1}"
        forward.append(_spec(step, name=name, pattern="saga",
                             depends_on=[prev] if prev else [],
                             extra_context="有副作用的动作带幂等键"
                                           "（任务 id + 步骤名），重试不重复执行。"))
        if step.get("compensate"):
            compensations[name] = _spec(
                step["compensate"], name=f"{name}-compensate",
                pattern="saga-compensate",
                extra_context="补偿动作必须幂等：重复执行结果一致。")
        prev = name
    return forward, compensations


def compensation_plan(compensations, completed_names):
    """Compensations for the completed steps, in reverse completion
    order, chained so they also run sequentially."""
    plan, prev = [], None
    for name in reversed(list(completed_names)):
        spec = compensations.get(name)
        if spec is None:
            continue
        spec = dict(spec)
        spec["depends_on"] = [prev] if prev else []
        plan.append(spec)
        prev = spec["name"]
    return plan


_TERMINAL_RE = re.compile(
    r"(invalid|validation|permission denied|unauthorized|forbidden|"
    r"not found|already exists|quota|验收不通过|参数错误|无权限|不存在)",
    re.IGNORECASE)


def classify_error(message):
    """Restate distinction: transient errors retry, terminal errors
    stop and (in a saga) trigger compensation. Unknown = transient,
    bounded by the hub's existing retry cap."""
    return "terminal" if _TERMINAL_RE.search(str(message or "")) else "transient"


def retry_delay(attempt, *, base=5.0, cap=300.0, retry_after=None, seed=""):
    """Hatchet-style backoff: exponential with deterministic jitter;
    an explicit ``Retry-After`` from the downstream wins (still capped)."""
    if isinstance(attempt, bool) or not isinstance(attempt, int) or attempt < 0:
        raise ValueError("attempt must be a non-negative integer")
    base, cap = float(base), float(cap)
    if not (math.isfinite(base) and math.isfinite(cap)) or base < 0 or cap < 0:
        raise ValueError("base and cap must be finite and non-negative")
    if retry_after is not None:
        retry_after = float(retry_after)
        if not math.isfinite(retry_after):
            raise ValueError("retry_after must be finite")
        return max(0.0, min(retry_after, cap))
    delay = min(cap, base * (2 ** min(attempt, 62)))
    if seed:
        frac = int(hashlib.sha256(f"{seed}:{attempt}".encode()).hexdigest()[:8],
                   16) / 0xFFFFFFFF
        delay *= 0.5 + frac  # 0.5x..1.5x, stable per task+attempt
    return round(delay, 3)


def pick_fair(ready, running_by_key, *, key_of, limit_per_key=1):
    """Hatchet per-key concurrency + round-robin fairness: drop tasks
    whose key already runs ``limit_per_key`` copies, then interleave
    keys so one noisy tenant/project cannot monopolise the claim order.
    ``ready`` items are dicts/objects already sorted by priority."""
    if isinstance(limit_per_key, bool) or not isinstance(limit_per_key, int) \
            or limit_per_key < 1:
        raise ValueError("limit_per_key must be a positive integer")
    buckets, order, taken = {}, [], {}
    for task in ready:
        key = key_of(task)
        if running_by_key.get(key, 0) + taken.get(key, 0) >= limit_per_key:
            continue
        taken[key] = taken.get(key, 0) + 1
        if key not in buckets:
            buckets[key] = []
            order.append(key)
        buckets[key].append(task)
    picked = []
    while order:
        nxt = []
        for key in order:
            picked.append(buckets[key].pop(0))
            if buckets[key]:
                nxt.append(key)
        order = nxt
    return picked


def managed_agent_card(name, description, *, capabilities=(), tools=(),
                       model_tier="", cost_level="", max_concurrency=1,
                       provide_run_summary=True):
    """smolagents ManagedAgent: register payload plus the manager-facing
    description, so the main Muse routes by declared competence instead
    of guessing. ``provide_run_summary`` asks for a compressed run
    summary in the result (conclusion + evidence, not a transcript)."""
    if not isinstance(name, str) or not name.strip() \
            or not isinstance(description, str) or not description.strip():
        raise ValueError("managed agent card needs name and description")
    for label, seq in (("capabilities", capabilities), ("tools", tools)):
        if isinstance(seq, (str, bytes)) or not all(
                isinstance(x, str) for x in seq):
            raise ValueError(f"{label} must be a sequence of strings")
    if isinstance(max_concurrency, bool) or not isinstance(max_concurrency, int):
        raise ValueError("max_concurrency must be an integer")
    card = {"name": name, "capabilities": list(capabilities),
            "tools": list(tools), "model_tier": model_tier,
            "cost_level": cost_level,
            "max_concurrency": max(1, min(32, max_concurrency))}
    prompt = f"- {name}: {description}"
    if capabilities:
        prompt += f"（能力: {', '.join(capabilities)}）"
    if provide_run_summary:
        prompt += "；回传须带压缩运行摘要（结论+证据），不贴全程记录。"
    return {"register": card, "manager_prompt": prompt}


def select_snippets(snippets, text):
    """OpenHands microagents: ``repo`` snippets always apply, ``knowledge``
    snippets only when a trigger keyword appears in the task text, so
    context stays minimal instead of dumping every instruction file."""
    hay = str(text or "").lower()
    chosen = []
    for snip in snippets or []:
        if not isinstance(snip, dict):
            continue
        if snip.get("type") == "repo":
            chosen.append(snip)
        elif any(isinstance(t, str) and t.strip() and t.lower() in hay
                 for t in snip.get("triggers") or []):
            chosen.append(snip)
    return chosen


def enqueue(queue, specs, *, run_id=""):
    """Add specs to a TaskQueue, resolving symbolic depends_on names to
    task ids. With ``run_id``, each task gets a stable idempotency key
    so re-running the same plan does not duplicate tasks."""
    seen = set()
    for spec in specs:
        if not isinstance(spec, dict) or not spec.get("name"):
            raise ValueError("each spec needs a name")
        if spec["name"] in seen:
            raise ValueError(f"duplicate spec name: {spec['name']}")
        unknown = [d for d in spec.get("depends_on") or [] if d not in seen]
        if unknown:
            raise ValueError(
                f"spec {spec['name']} depends on unknown or later specs: {unknown}")
        seen.add(spec["name"])
    ids = {}
    for spec in specs:
        kwargs = {k: spec[k] for k in _TASK_KEYS if k in spec}
        kwargs["depends_on"] = [ids[d] for d in spec.get("depends_on") or []]
        if run_id:
            kwargs["idempotency_key"] = f"{run_id}:{spec['name']}"
        ids[spec["name"]] = queue.add(**kwargs).id
    return ids
