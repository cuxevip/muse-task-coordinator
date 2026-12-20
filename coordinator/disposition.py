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
    status = getattr(task.status, "value", task.status)
    if status in ("done", "canceled", "failed"):
        return "ARCHIVE"
    if status == "running":
        # Budget circuit breaker (round 4): over time/retry budget
        # escalates instead of burning tokens in a loop.
        raw_budget = getattr(task, "budget", None)
        budget = raw_budget if isinstance(raw_budget, dict) else {}
        run_age = now - (getattr(task, "updated_at", 0)
                         or task.created_at)
        if budget.get("seconds") and run_age > budget["seconds"]:
            return "ESCALATE"
        if budget.get("max_retries") is not None and \
                (getattr(task, "retries", 0) or 0) >= budget["max_retries"]:
            return "ESCALATE"
        return "EXECUTE"
    ctx = str(getattr(task, "context", "") or "")
    ctype = context_type(ctx)
    age = now - (getattr(task, "updated_at", 0) or task.created_at)

    # MERGE: duplicate wake/real with same worker+title+type.
    title = " ".join(str(task.title or "").split()).lower()
    key = (getattr(task, "assigned_worker", None), ctype, title)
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


ROUTINE_ACK = ("收到", "已阅", "好的", "ok", "OK", "了解", "明白",
               "谢谢", "👍", "🫡")


IMMEDIATE_KEYWORDS = ("失败", "卡住", "授权", "报错", "紧急",
                      "掉线", "离线", "唤醒", "input_required",
                      "@老大", "老大，", "老大:", "老大：",
                      "请老大看", "请老大处理", "请老大确认",
                      "请老大介入", "请老大拍板", "请老大排查",
                      "老大定", "老大拍板", "老大确认", "老大处理",
                      "老大修", "老大看")


def intent_gate(sender: str, text: str, to: str = "") -> str:
    """Round 6: classify chat intent without a model.

    Returns "archive" (zero wake), "batch", or "immediate".
    Owner/main always immediate; a member message addressed to
    muse-main directly, or naming 老大 for a decision/fix, is
    immediate -- v0.8.0: those used to sit in the 10-minute
    routine batch, so 老大 never saw member asks in time
    (owner report 2026-12-20). Short pure-ack member messages
    archive; urgent keywords immediate; rest batch.
    """
    if sender in ("owner", "muse-main", "system"):
        return "immediate"
    body = str(text or "").strip()
    if str(to or "") == "muse-main":
        return "immediate"
    if "bug" in body.lower() or any(k in body
                                    for k in IMMEDIATE_KEYWORDS):
        return "immediate"
    if len(body) <= 12 and any(body.startswith(k) or body == k
                               for k in ROUTINE_ACK):
        return "archive"
    return "batch"
