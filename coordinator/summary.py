import re
from .queue import (TaskStatus, normalize_lone_surrogates,
                    sanitize_text_value, dumps_js_json,
                    normalize_js_number, _js_string)

_MD_SPECIAL = re.compile(r"([\\`*_{}\[\]()#+|<>])")

def md_escape(text):
    """Escape worker-produced text for Markdown export: a result must not
    inject links/images/raw HTML ([x](javascript:...) etc.) into the
    exported report a human opens."""
    return _MD_SPECIAL.sub(r"\\\1", _js_string(text or ""))

def _artifact_line(a):
    # Artifact name sits inside [..](..) on one line: fold control
    # chars (incl. newlines) so it cannot break out and inject fresh
    # Markdown into the export. Result text keeps its line breaks.
    name = md_escape(re.sub(r"[\x00-\x1f\x7f]+", " ",
                            _js_string(a.get("name", "") or "")))
    url = _js_string(a.get("url") or "")
    # Only http(s) becomes a link, with parens/space percent-encoded so
    # the URL cannot break out of the link destination.
    if url.startswith(("http://", "https://")):
        safe = url
        for ch, enc in ((" ", "%20"), ("(", "%28"), (")", "%29"),
                        ("<", "%3C"), (">", "%3E"), ("[", "%5B"),
                        ("]", "%5D"), ("\\", "%5C"), ("\r", "%0D"),
                        ("\n", "%0A"), ("\t", "%09")):
            safe = safe.replace(ch, enc)
        safe = re.sub(r"[\x00-\x1f\x7f]", lambda m: "%%%02X" % ord(m.group()), safe)
        return f"- 产物: [{name}]({safe})"
    return f"- 产物: {name}" + (f" ({md_escape(url)})" if url else "")

def summarize(queue):
    """Markdown summary of all task results, incl. artifact references."""
    counts=queue.counts()
    lines=[f"# 任务汇总 done={counts['done']} failed={counts['failed']} pending={counts['pending']} "
           f"running={counts.get('running',0)} input_required={counts.get('input_required',0)} "
           f"canceled={counts.get('canceled',0)}",""]
    for t in queue.all():
        mark={"done":"✅","failed":"❌","canceled":"🚫","input_required":"❓"}.get(t.status.value,"⏳")
        lines.append(f"## {mark} {md_escape(t.title)} ({t.id})")
        if t.status==TaskStatus.INPUT_REQUIRED and getattr(t,"input_request",None):
            q = t.input_request.get('question') if isinstance(t.input_request, dict) else t.input_request
            lines.append(f"等待输入: {md_escape(q or t.input_request)}")
        value = t.result if t.status==TaskStatus.DONE \
            else t.error or t.status.value
        if not isinstance(value, str):
            value = dumps_js_json(sanitize_text_value(value),
                                  ensure_ascii=False)
        lines.append(md_escape(value))
        for a in getattr(t, "artifacts", []) or []:
            lines.append(_artifact_line(a))
        lines.append("")
    # Encodable output even for a directly-mutated task object.
    return normalize_lone_surrogates("\n".join(lines))

def summary_dict(queue, version=""):
    """JSON summary for /api/summary (same shape on Python and Worker hubs)."""
    workers=queue.workers()
    return sanitize_text_value(
        {"version": version, "counts": queue.counts(),
            "total": len(queue.all()),
            "workers": {"total": len(workers),
                        "online": sum(1 for w in workers if w["online"]),
                        # Dispatch order + weekly free quota, so the
                        # lead assigns to whoever still has free quota
                        # and asks the "unknown" ones to report.
                        "dispatch_order": [
                            {"name": w["name"], "quota_tier": w["quota_tier"],
                             "weekly_free_quota_percent":
                                 w["weekly_free_quota_percent"],
                             "weekly_free_quota_resets_at":
                                 w["weekly_free_quota_resets_at"],
                             "online": w["online"]}
                            for w in workers]},
            "tasks": [{"id": t.id, "title": t.title, "status": t.status.value,
                       "claimed_by": t.claimed_by, "priority": t.priority,
                       "retries": t.retries, "result": t.result, "error": t.error,
                       "created_by": getattr(t, "created_by", ""),
                       "required_capabilities": list(getattr(t, "required_capabilities", []) or []),
                       "assigned_worker": getattr(t, "assigned_worker", "") or "",
                       "artifacts": list(getattr(t, "artifacts", []) or []),
                       "role": getattr(t, "role", "general"),
                       "expected_output": getattr(t, "expected_output", ""),
                       "acceptance": getattr(t, "acceptance", ""),
                       "budget": dict(getattr(t, "budget", {}) or {}),
                       "task_ledger": dict(getattr(t, "task_ledger", {}) or {}),
                       "progress_ledger": dict(getattr(t, "progress_ledger", {}) or {}),
                       "stall_count": getattr(t, "stall_count", 0),
                       "quota_yield_since": normalize_js_number(
                           getattr(t, "quota_yield_since", 0) or 0)
                           if isinstance(getattr(
                               t, "quota_yield_since", 0),
                               (int, float)) else 0,
                       "input_request": getattr(t, "input_request", None),
                       # Worker /api/summary parity (and Python
                       # /api/tasks): settled only for lack of a
                       # channel is not delivery; old tasks
                       # without the attribute read false.
                       "notification_settled_no_channel": bool(
                           getattr(t,
                                   "notification_settled_no_channel",
                                   False)),
                       "created_at": t.created_at, "finished_at": t.finished_at,
                       "updated_at": getattr(t, "updated_at", t.created_at)}
                      for t in queue.all()],
            "markdown": summarize(queue)})
