# ===== 配置区（部署时填，勿提交真实凭据）=====
BARK_SERVER = "https://api.day.app"   # Bark server base
BARK_KEY = ""                         # empty disables Bark
TELEGRAM_BOT_TOKEN = ""               # empty disables Telegram
TELEGRAM_CHAT_ID = ""
WEBHOOK_URL = ""                      # generic JSON webhook, empty disables
# ===== 配置区结束 =====
"""Completion notifications: Bark / Telegram / generic webhook (stdlib only).

Failures are swallowed: notification must never break task completion.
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
    def notify(self, title, body, event="task", task_id=""):
        sent=[]
        try:
            if self.bark_key:
                self._sender(f"{self.bark_server}/push",
                    {"device_key":self.bark_key,"title":title,"body":body,"group":"muse-coordinator"})
                sent.append("bark")
        except Exception: pass
        try:
            if self.telegram_token and self.telegram_chat:
                self._sender(f"https://api.telegram.org/bot{self.telegram_token}/sendMessage",
                    {"chat_id":self.telegram_chat,"text":f"{title}\n{body}"})
                sent.append("telegram")
        except Exception: pass
        try:
            if self.webhook_url:
                self._sender(self.webhook_url,
                    {"event":event,"task_id":task_id,"title":title,"body":body})
                sent.append("webhook")
        except Exception: pass
        return sent
    def task_finished(self, task):
        ok=task.status.value=="done"
        return self.notify(f"{'✅' if ok else '❌'} {task.title}",
            (task.result or task.error or "")[:500],
            event="task_done" if ok else "task_failed", task_id=task.id)
