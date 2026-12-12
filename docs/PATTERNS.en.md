# Orchestration Patterns: Lessons from Peer Multi-Agent Projects

Same principle as always: borrow mechanisms, not runtimes. The hub stays
a lightweight queue (Worker/VPS + any collaborator) with no vendor Agent
SDK. `coordinator/patterns.py` is a pure-function pattern layer: builders
emit task specs using the same fields as the create-task API, and
`enqueue()` resolves symbolic dependencies to real task ids. Protocol,
storage, and auth are untouched.

## Comparison

| Source | Strength | Adopted as | Status |
|---|---|---|---|
| Google ADK | Deterministic workflow agents (Sequential / Parallel / Loop) instead of an LLM guessing the next step; named `output_key` state slots; loops exit on escalate or `max_iterations` | `sequential()` / `fan_out_fan_in()` (fan-in barrier waits for every branch) / `maker_checker()` (unrolled on the DAG, capped rounds; non-final checkers carry no acceptance guardrail and report their verdict with `ok=true` to release the next round, only the final checker carries the acceptance guardrail); steps may declare `output_key`, but it is only a context/result-text convention (key on the result's first line, downstream reads it from the upstream result text) with no implemented state-slot storage | Implemented |
| Microsoft Agent Framework | Graph orchestration + checkpointing + human-in-the-loop request/response contracts; fan-out/fan-in barriers; transformer nodes for validation | Barrier join task must reconcile disagreements; human confirmation keeps using the existing `input_required`/approve path | Implemented (barrier) / existing (HITL) |
| Aider architect/editor | Strong reasoning model plans read-only (ask mode), cheaper editor model applies edits | `architect_editor()`: architect capability + prompt-level read-only constraint (not enforced, see trade-offs), editor capability + follow-the-plan constraint, bad plans bounce to `input_required` | Implemented |
| Restate / Temporal | Saga compensations in reverse order, compensations must be idempotent; transient vs terminal errors; durable timers/awakeables wait without holding a process | `saga()` + `compensation_plan()` (reverse, chained); `classify_error()`; waiting on external events keeps using `input_required` | Implemented |
| Hatchet | Per-key concurrency limits with cross-key fairness (round-robin), `Retry-After`, conditional parents (skip_if/cancel_if), cron | `pick_fair()` (per-key cap + round-robin claim order); `retry_delay()` (Retry-After wins, exponential backoff with deterministic jitter); conditional skip is cancel-the-tail for now | Implemented (fairness/backoff) |
| smolagents ManagedAgent | Collaborators exposed to the manager by name+description, called like tools; `provide_run_summary` compressed results | `managed_agent_card()`: register payload + one-line manager prompt, compressed run summary required | Implemented |
| OpenHands microagents | Repo instructions always on, knowledge snippets injected only on keyword triggers, minimal context | `select_snippets()`: repo snippets always apply, knowledge snippets only on trigger match | Implemented |
| IBM ACP (merged into A2A) | Registry discovery, manifests, sessions | Not adopted: A2A now covers this; our capability cards + registry already do. Future interop goes through an A2A compatibility layer | Skipped (archived) |

Earlier borrowings (CrewAI/MetaGPT/LangGraph/AutoGen/Anthropic/OpenAI
Agents SDK/A2A/MCP/CAMEL/Temporal) live in the table in
[DESIGN.en.md](../DESIGN.en.md) and are not repeated here.

## Usage

```python
from coordinator import TaskQueue
from coordinator.patterns import fan_out_fan_in, enqueue

q = TaskQueue()
specs = fan_out_fan_in(
    [{"title": "Research A", "prompt": "...",
      "required_capabilities": ["research"], "output_key": "facts_a"},
     {"title": "Research B", "prompt": "...",
      "required_capabilities": ["research"], "output_key": "facts_b"}],
    {"title": "Aggregate", "prompt": "Reconcile facts_a/facts_b",
     "role": "synthesis"})
ids = enqueue(q, specs, run_id="2026-12-13-research")  # idempotent rerun
```

The same specs work against a remote hub (Worker/VPS): each spec is a
create-task body; replace symbolic dependencies with created task ids in
order and POST them one by one.

## Known trade-offs

- `maker_checker` unrolls onto the DAG instead of a true loop.
  Non-final checkers carry no acceptance guardrail: a rejection still
  completes with `ok=true` and itemised defects, releasing the next
  maker round (otherwise `acceptance_passed=false` would bounce off
  the guardrail, the checker would stick in RUNNING, and the fix-up
  round could never start). Only the final checker carries the
  acceptance guardrail; ordinary tasks keep theirs unchanged. An
  early pass also completes with `ok=true` and releases the tail, so
  the orchestrator must cancel the remaining rounds promptly on an
  early pass, before they are claimed, or they run as wasted work.
  Rounds are capped at 10 to bound cost.
- The architect's read-only mode is a prompt-level constraint, not
  enforcement: `architect_editor()` only writes the ask-mode
  instruction into context; nothing stops the architect from editing
  files. Real read-only requires the execution environment to provide
  read-only mounts / filesystem permissions / a restricted tool set.
- `output_key` is only a context-text convention, not an implemented
  state slot: the conclusion is named on the result's first line and
  downstream reads it from the upstream result text. There is no
  state storage and no lookup-by-slot API; if the first-line key is
  missing, downstream can only fall back to reading the full text.
- `pick_fair`/`retry_delay` are pure functions not yet wired into the
  dispatcher/claim path; wiring them needs identical Python + Worker
  semantics and consistency tests.
- No free-form group chat as the backbone, no shared full memory, no
  heavy graph runtime (same as DESIGN).

## References

- Google ADK orchestration: https://codelabs.developers.google.com/devsite/codelabs/build-agents-with-adk-orchestrating-agent-workflows
- Microsoft Agent Framework orchestration: https://devblogs.microsoft.com/agent-framework/unlocking-enterprise-ai-complexity-multi-agent-orchestration-with-the-microsoft-agent-framework/
- Restate sagas: https://docs.restate.dev/guides/sagas
- smolagents multi-agents: https://huggingface.co/docs/smolagents/guided_tour
