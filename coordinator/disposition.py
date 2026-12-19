"""Automatic task disposition classifier (v0.7.87).

Design adopted from Gemini + GPT review (2026-12-19): the board
mixed wake events, collaboration requests and real tasks into one
queue.  Every parked task is classified into exactly one action:

  EXECUTE   real/owner task, fresh, worker online -> leave to run
  BATCH     member/mail wake, fresh -> coalesce, do not wake yet
  MERGE     duplicate (same worker + normalized title + type)
  CANCEL    stale wake/update past its type TTL
  ESCALATE  real task parked too long -> digest to owner, never
            auto-cancel (hard protection for real tasks)
  ARCHIVE   terminal beyond retention

Hard protection beats scoring: real tasks (no wake context) and
owner wakes are never auto-cancelled by age alone.
"""
from __future__ import annotations

WAKE_TTL = {
    "member_chat_wake": 3600,      # 1h: routine member noise
    "mail_wake": 21600,            # 6h: comment mail
    "scheduled_update": 0,         # superseded version: now
}
REAL_PARK_ESCALATE = 86400         # real task parked 24h -> digest
OWNER_WAKE_TTL = 259200            # 72h


def context_type(ctx: str) -> str:
    ctx = str(ctx or "")
    for prefix in ("member_chat_wake", "owner_chat_wake",
                   "mail_wake", "scheduled_update"):
        if ctx.startswith(prefix):
            return prefix
    return "real"


def classify(task, now: float, seen_keys: set,
             current_version: str = "") -> str:
    """Return disposition action for one task.

    ``seen_keys`` accumulates merge keys in created order; the
    caller iterates oldest-first so the oldest survives.
    """
    status = task.status.value
    if status in ("done", "canceled", "failed"):
        return "ARCHIVE"
    if status == "running":
        return "EXECUTE"
    ctx = str(task.context or "")
    ctype = context_type(ctx)
    age = now - (getattr(task, "updated_at", 0) or task.created_at)

    # MERGE: duplicate wake/real with same worker+title+type.
    title = " ".join(str(task.title or "").split()).lower()
    key = (task.assigned_worker, ctype, title)
    if title and key in seen_keys:
        return "MERGE"
    seen_keys.add(key)

    if ctype == "scheduled_update":
        if current_version and \
                ctx != "scheduled_update v" + current_version:
            return "CANCEL"
        return "BATCH"
    if ctype in WAKE_TTL and ctype != "scheduled_update":
        return "CANCEL" if age >= WAKE_TTL[ctype] else "BATCH"
    if ctype == "owner_chat_wake":
        if status == "input_required" and age >= OWNER_WAKE_TTL:
            return "CANCEL"
        return "EXECUTE"
    # Real task: hard protection, never auto-cancel by age.
    if age >= REAL_PARK_ESCALATE:
        return "ESCALATE"
    return "EXECUTE"
