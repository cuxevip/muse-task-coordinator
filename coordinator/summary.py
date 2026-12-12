from .queue import TaskStatus

def summarize(queue):
    """Markdown summary of all task results."""
    counts=queue.counts()
    lines=[f"# 任务汇总 done={counts['done']} failed={counts['failed']} pending={counts['pending']}",""]
    for t in queue.all():
        mark="✅" if t.status==TaskStatus.DONE else "❌" if t.status==TaskStatus.FAILED else "⏳"
        lines.append(f"## {mark} {t.title} ({t.id})")
        lines.append(t.result if t.status==TaskStatus.DONE else t.error or t.status.value)
        lines.append("")
    return "\n".join(lines)
