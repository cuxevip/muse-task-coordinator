# ===== 配置区（部署时填，勿提交真实凭据）=====
BARK_SERVER = "https://api.day.app"   # Bark server base
BARK_KEY = ""                         # empty disables Bark
TELEGRAM_BOT_TOKEN = ""               # empty disables Telegram
TELEGRAM_CHAT_ID = ""
WEBHOOK_URL = ""                      # generic JSON webhook, empty disables
# ===== 配置区结束 =====
"""Completion notifications: Bark / Telegram / generic webhook (stdlib only).

Delivery outcome is three-way, and callers must not conflate them
(Worker parity): every configured channel delivered, some configured
channel failed, or no channel is configured at all. Only the first
and last settle a terminal task's notification (the last has nothing
pending, so archive maintenance may retire the task); a failure
leaves the task un-notified and recoverable, so an idempotent replay
re-sends instead of the failure being recorded as delivered.

Delivery is tracked PER CHANNEL on the task
(notification_delivered_channels): a partial failure records the
channels that did deliver, and a retry skips exactly those instead
of re-sending to them, re-attempting only the channels still owed.
`notified` settles only when every currently-configured channel is
on the delivered record (a deconfigured channel is no longer owed).
"""
import inspect, json, urllib.request
from .netguard import check_url, urlopen

def _post(url, payload, headers=None):
    check_url(url)  # Bark key / result text must not go plaintext
    req=urllib.request.Request(url, data=json.dumps(payload).encode(),
        headers={"Content-Type":"application/json", **(headers or {})})
    with urlopen(req, timeout=10) as r: r.read(65536)

class Notifier:
    def __init__(self, bark_key=BARK_KEY, bark_server=BARK_SERVER,
                 telegram_token=TELEGRAM_BOT_TOKEN, telegram_chat=TELEGRAM_CHAT_ID,
                 webhook_url=WEBHOOK_URL, sender=None):
        self.bark_key=bark_key; self.bark_server=bark_server.rstrip("/")
        self.telegram_token=telegram_token; self.telegram_chat=telegram_chat
        self.webhook_url=webhook_url; self._sender=sender or _post
    @property
    def configured_channels(self):
        """Channels that will actually be attempted, in send order."""
        channels=[]
        if self.bark_key: channels.append("bark")
        if self.telegram_token and self.telegram_chat:
            channels.append("telegram")
        if self.webhook_url: channels.append("webhook")
        return channels
    def notify_detailed(self, title, body, event="task", task_id="",
                        skip_channels=()):
        """Attempt every configured channel not in skip_channels.

        {"configured": [...], "sent": [...], "failed": [...],
        "skipped": [...]}: sent/failed cover only channels attempted
        THIS call; skipped are configured channels already delivered
        on an earlier attempt, not re-sent. A channel that raises
        (network error, non-2xx via the sender) lands in "failed",
        never silently in "sent". With nothing configured every
        list is empty -- settled, not failed.
        """
        skip=set(skip_channels or ())
        attempts=[]
        if self.bark_key:
            attempts.append(("bark", f"{self.bark_server}/push",
                {"device_key":self.bark_key,"title":title,"body":body,
                 "group":"muse-coordinator"}))
        if self.telegram_token and self.telegram_chat:
            attempts.append(("telegram",
                f"https://api.telegram.org/bot{self.telegram_token}/sendMessage",
                {"chat_id":self.telegram_chat,"text":f"{title}\n{body}"}))
        if self.webhook_url:
            attempts.append(("webhook", self.webhook_url,
                {"event":event,"task_id":task_id,"title":title,"body":body}))
        sent=[]; failed=[]; skipped=[]
        for name, url, payload in attempts:
            if name in skip:
                skipped.append(name); continue
            try:
                self._sender(url, payload); sent.append(name)
            except Exception:
                failed.append(name)
        return {"configured":[name for name, _, _ in attempts],
                "sent":sent, "failed":failed, "skipped":skipped}
    def notify(self, title, body, event="task", task_id=""):
        """Sent channel names (compat); use notify_detailed to tell
        an all-failed empty list from a nothing-configured one."""
        return self.notify_detailed(title, body, event=event,
                                     task_id=task_id)["sent"]
    def task_finished_detailed(self, task):
        ok=task.status.value=="done"
        already=list(getattr(task, "notification_delivered_channels",
                             []) or [])
        outcome=self.notify_detailed(
            f"{'✅' if ok else '❌'} {task.title}",
            (task.result or task.error or "")[:500],
            event="task_done" if ok else "task_failed", task_id=task.id,
            skip_channels=already)
        # Record this attempt's deliveries on the task handed in
        # (the claim snapshot on the hub paths; the caller merges
        # the same channels onto the live task under the queue lock).
        delivered=list(already)
        for channel in outcome["sent"]:
            if channel not in delivered: delivered.append(channel)
        task.notification_delivered_channels=delivered
        outcome["delivered_channels"]=delivered
        return outcome
    def task_finished(self, task):
        return self.task_finished_detailed(task)["sent"]

def _overridden(notifier, name):
    """True when a Notifier subclass/instance replaces `name`."""
    try:
        if name in vars(notifier):
            return True
    except TypeError:
        pass  # __slots__ subclass without an instance dict
    return getattr(type(notifier), name, None) is not getattr(Notifier, name)

def _custom_entry(notifier):
    """Which custom entry point a notifier provides, if any.

    "detailed": an explicit task_finished_detailed (or a
    notify_detailed override feeding the inherited one) -- the
    per-channel contract. "task_finished" / "notify": a legacy
    override from before the detailed API; the inherited detailed
    path would bypass it entirely (it calls notify_detailed
    directly), so delivery must route through the override
    instead. None: the plain built-in channels. A duck-typed
    notifier's detailed method wins over its task_finished, as
    before; without one, task_finished is its legacy entry.
    """
    if isinstance(notifier, Notifier):
        if _overridden(notifier, "task_finished_detailed"):
            return "detailed"
        if _overridden(notifier, "task_finished"):
            return "task_finished"
        if _overridden(notifier, "notify_detailed"):
            return "detailed"
        if _overridden(notifier, "notify"):
            return "notify"
        return None
    if callable(getattr(notifier, "task_finished_detailed", None)):
        return "detailed"
    if callable(getattr(notifier, "task_finished", None)):
        return "task_finished"
    return None

def notifier_has_custom_entry(notifier):
    """True when delivery must call into the notifier even with no
    built-in channel configured (a legacy/custom entry may send
    through a channel configured_channels does not list). Callers
    must not settle such a task as "nothing configured" without
    calling deliver_task_finished_detailed first."""
    return _custom_entry(notifier) is not None

def _call_legacy_notify(notifier, task):
    """Route a task through a legacy notify() override, with the
    same title/body/event the built-in path would send. Overrides
    written against the older notify(title, body) signature keep
    working: event/task_id are passed only when accepted."""
    ok = task.status.value == "done"
    title = f"{'✅' if ok else '❌'} {task.title}"
    body = (task.result or task.error or "")[:500]
    kwargs = {"event": "task_done" if ok else "task_failed",
              "task_id": task.id}
    try:
        params = inspect.signature(notifier.notify).parameters
    except (TypeError, ValueError):
        params = {}
    if params and not any(p.kind == inspect.Parameter.VAR_KEYWORD
                          for p in params.values()):
        kwargs = {k: v for k, v in kwargs.items() if k in params}
    return notifier.notify(title, body, **kwargs)

def deliver_task_finished_detailed(notifier, task):
    """Send task's terminal notification -> outcome dict.

    {"settled": bool, "configured": [...], "sent": [newly sent],
    "failed": [...], "skipped": [already delivered, not re-sent],
    "delivered_channels": [cumulative record]}. Settled means
    every configured channel is on the delivered record, or no
    channel is configured (nothing pending -- archivable). Any
    configured channel still owed means not settled: the caller
    records delivered_channels on the live task and leaves it
    un-notified/recoverable, so the next retry skips the delivered
    channels and re-attempts only the rest. A custom notifier
    without the detailed API is read by its return value: an empty
    sent list is a failure (its own channel is not in
    configured_channels, so an empty built-in list never settles
    it sight unseen); None keeps the legacy "no exception means
    delivered" meaning for notifiers written before the sent-list
    contract. A Notifier subclass overriding only task_finished()
    or only notify() keeps that legacy entry -- the inherited
    detailed path would bypass both -- while an explicit
    task_finished_detailed/notify_detailed override keeps the
    per-channel contract. Exceptions propagate to the caller
    (also not delivered).
    """
    already=[c for c in (getattr(
        task, "notification_delivered_channels", []) or [])
        if isinstance(c, str) and c]
    configured=getattr(notifier, "configured_channels", None)
    configured=list(configured) if configured is not None else None
    entry=_custom_entry(notifier)
    if configured is not None and all(c in already for c in configured) \
            and (configured or entry is None
                 or (already and entry in ("task_finished", "notify"))):
        # Everything currently configured already delivered on an
        # earlier attempt: settle without sending anything again.
        # An empty configured list settles only the plain built-in
        # notifier (or a legacy entry whose delivered record is
        # already non-empty) -- a custom entry may still have a
        # channel of its own to send through, and an explicit
        # detailed entry's real channel set lives in its outcome,
        # so both are called below.
        return {"settled":True, "configured":configured, "sent":[],
                "failed":[], "skipped":list(configured),
                "delivered_channels":list(already)}
    detailed=getattr(notifier, "task_finished_detailed", None)
    sent=[]; failed=[]; skipped=[]
    if entry == "task_finished":
        sent=notifier.task_finished(task)
    elif entry == "notify":
        sent=_call_legacy_notify(notifier, task)
    elif callable(detailed):
        outcome=detailed(task)
        if isinstance(outcome, dict):
            sent=list(outcome.get("sent") or [])
            failed=list(outcome.get("failed") or [])
            skipped=list(outcome.get("skipped") or [])
            if configured is None:
                configured=list(outcome.get("configured")
                                or sent + failed + skipped)
            delivered=list(already)
            for channel in sent:
                if channel not in delivered: delivered.append(channel)
            settled=not failed and all(
                c in delivered for c in configured)
            task.notification_delivered_channels=delivered
            return {"settled":settled, "configured":configured,
                    "sent":sent, "failed":failed, "skipped":skipped,
                    "delivered_channels":delivered}
        sent=outcome
    else:
        sent=notifier.task_finished(task)
    if sent is None:
        return {"settled":True, "configured":configured or [],
                "sent":[], "failed":[], "skipped":skipped,
                "delivered_channels":list(already)}
    if isinstance(sent, (list, tuple, set)):
        sent=list(sent)
        delivered=list(already)
        for channel in sent:
            if isinstance(channel, str) and channel \
                    and channel not in delivered:
                delivered.append(channel)
        if configured:
            settled=all(c in delivered for c in configured)
        else:
            # No built-in channel configured (or none declared):
            # a legacy/custom entry settles only by reporting a
            # send; an empty list is its failure signal, never
            # "nothing owed" -- that case settled above without
            # reaching here.
            settled=bool(sent)
        task.notification_delivered_channels=delivered
        return {"settled":settled, "configured":configured or [],
                "sent":sent, "failed":failed, "skipped":skipped,
                "delivered_channels":delivered}
    settled=bool(sent)
    return {"settled":settled, "configured":configured or [],
            "sent":sent if settled else [], "failed":failed,
            "skipped":skipped, "delivered_channels":list(already)}

def deliver_task_finished(notifier, task):
    """Send task's terminal notification; True iff it is settled
    (see deliver_task_finished_detailed for the channel record)."""
    return deliver_task_finished_detailed(notifier, task)["settled"]
