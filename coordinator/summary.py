from .queue import TaskStatus

def summarize(queue):
    """Markdown summary of all task results, incl. artifact references."""
    counts=queue.counts()
    lines=[f"# 任务汇总 done={counts['done']} failed={counts['failed']} pending={counts['pending']} "
           f"running={counts.get('running',0)} input_required={counts.get('input_required',0)} "
           f"canceled={counts.get('canceled',0)}",""]
    for t in queue.all():
        mark={"done":"✅","failed":"❌","canceled":"🚫","input_required":"❓"}.get(t.status.value,"⏳")
        lines.append(f"## {mark} {t.title} ({t.id})")
        if t.status==TaskStatus.INPUT_REQUIRED and getattr(t,"input_request",None):
            lines.append(f"等待输入: {t.input_request.get('question') or t.input_request}")
        lines.append(t.result if t.status==TaskStatus.DONE else t.error or t.status.value)
        for a in getattr(t, "artifacts", []) or []:
            lines.append(f"- 产物: [{a['name']}]({a['url']})" if a.get("url")
                         else f"- 产物: {a['name']}")
        lines.append("")
    return "\n".join(lines)

def summary_dict(queue, version=""):
    """JSON summary for /api/summary (same shape on Python and Worker hubs)."""
    workers=queue.workers()
    return {"version": version, "counts": queue.counts(),
            "total": len(queue.all()),
            "workers": {"total": len(workers),
                        "online": sum(1 for w in workers if w["online"])},
            "tasks": [{"id": t.id, "title": t.title, "status": t.status.value,
                       "claimed_by": t.claimed_by, "priority": t.priority,
                       "retries": t.retries, "result": t.result, "error": t.error,
                       "idempotency_key": getattr(t, "idempotency_key", ""),
                       "required_capabilities": list(getattr(t, "required_capabilities", []) or []),
                       "artifacts": list(getattr(t, "artifacts", []) or []),
                       "role": getattr(t, "role", "general"),
                       "expected_output": getattr(t, "expected_output", ""),
                       "acceptance": getattr(t, "acceptance", ""),
                       "budget": dict(getattr(t, "budget", {}) or {}),
                       "task_ledger": dict(getattr(t, "task_ledger", {}) or {}),
                       "progress_ledger": dict(getattr(t, "progress_ledger", {}) or {}),
                       "stall_count": getattr(t, "stall_count", 0),
                       "input_request": getattr(t, "input_request", None),
                       "created_at": t.created_at, "finished_at": t.finished_at,
                       "updated_at": getattr(t, "updated_at", t.created_at)}
                      for t in queue.all()],
            "markdown": summarize(queue)}
