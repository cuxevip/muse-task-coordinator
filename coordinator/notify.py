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
"""
import json, urllib.request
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
    def notify_detailed(self, title, body, event="task", task_id=""):
        """Attempt every configured channel -> outcome dict.

        {"configured": [...], "sent": [...], "failed": [...]}: a
        channel that raises (network error, non-2xx via the sender)
        lands in "failed", never silently in "sent". With nothing
        configured all three lists are empty -- settled, not failed.
        """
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
        sent=[]; failed=[]
        for name, url, payload in attempts:
            try:
                self._sender(url, payload); sent.append(name)
            except Exception:
                failed.append(name)
        return {"configured":[name for name, _, _ in attempts],
                "sent":sent, "failed":failed}
    def notify(self, title, body, event="task", task_id=""):
        """Sent channel names (compat); use notify_detailed to tell
        an all-failed empty list from a nothing-configured one."""
        return self.notify_detailed(title, body, event=event,
                                     task_id=task_id)["sent"]
    def task_finished_detailed(self, task):
        ok=task.status.value=="done"
        return self.notify_detailed(
            f"{'✅' if ok else '❌'} {task.title}",
            (task.result or task.error or "")[:500],
            event="task_done" if ok else "task_failed", task_id=task.id)
    def task_finished(self, task):
        return self.task_finished_detailed(task)["sent"]

def deliver_task_finished(notifier, task):
    """Send task's terminal notification; True iff it is settled.

    Settled means every configured channel delivered, or no channel
    is configured (nothing pending -- archivable). Any configured
    channel failing returns False: the caller must leave the task
    un-notified/recoverable, never record delivery. A custom
    notifier without the detailed API is read by its return value:
    an empty sent list is a failure unless it declares no configured
    channels; None keeps the legacy "no exception means delivered"
    meaning for notifiers written before the sent-list contract.
    Exceptions propagate to the caller (also not delivered).
    """
    detailed=getattr(notifier, "task_finished_detailed", None)
    if callable(detailed):
        outcome=detailed(task)
        if isinstance(outcome, dict):
            return not outcome.get("failed")
        sent=outcome
    else:
        sent=notifier.task_finished(task)
    if sent is None: return True
    if isinstance(sent, (list, tuple, set)):
        if sent: return True
        configured=getattr(notifier, "configured_channels", None)
        return configured is not None and not list(configured)
    return bool(sent)
