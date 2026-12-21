# ===== 配置区（部署时填，勿提交真实凭据）=====
BARK_SERVER = "https://api.day.app"   # Bark server base
BARK_KEY = ""                         # empty disables Bark
TELEGRAM_BOT_TOKEN = ""               # empty disables Telegram
TELEGRAM_CHAT_ID = ""
WEBHOOK_URL = ""                      # generic JSON webhook, empty disables
NTFY_SERVER = ""                      # self-hosted ntfy base, empty disables
NTFY_TOKEN = ""                       # ntfy access token (Bearer), env only
NTFY_TOPIC_PREFIX = "muse-wake-"      # per-worker topic = prefix + worker
NTFY_WAKE_HMAC_KEY = ""               # optional wake payload HMAC, env only
MBARK_SERVER = ""                     # mbark base, empty disables
MBARK_TOPIC_SECRET = ""               # mbark topic secret >=32, env only
MBARK_TOPIC_PREFIX = "muse-wake-"     # per-worker topic = prefix + worker
MBARK_WAKE_HMAC_KEY = ""              # wake payload HMAC >=32, env only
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
import hashlib, hmac, inspect, re, time, urllib.parse, urllib.request, uuid
from .netguard import check_url, urlopen
from .queue import (channel_identity, normalize_lone_surrogates,
                    dumps_js_json, sanitize_text_value, _js_string)

def _post(url, payload, headers=None):
    check_url(url)  # Bark key / result text must not go plaintext
    req=urllib.request.Request(url, data=dumps_js_json(payload, separators=(", ", ": ")).encode(),
        headers={"Content-Type":"application/json", **(headers or {})})
    with urlopen(req, timeout=10) as r: r.read(65536)

def _task_body_text(task):
    """Result/error as notification text: a structured value
    ships as its JS JSON form, never a Python repr slice."""
    # Empty containers are a real body ("[]"/"{}"), not a missing
    # one: JS truthiness (Worker displayText(result || error))
    # keeps []/{} where Python's `or` would drop them for "".
    # Scalar fallback is unchanged: "", None, 0 and False fall
    # through to the error, then to "".
    value = ""
    for candidate in (task.result, task.error):
        if isinstance(candidate, (list, dict, tuple)) or candidate:
            value = candidate
            break
    if isinstance(value, str):
        return value
    return dumps_js_json(sanitize_text_value(value),
                         ensure_ascii=False)

_WORKER_RE=re.compile(r"[A-Za-z0-9_-]{1,64}\Z")
_PREFIX_RE=re.compile(r"[A-Za-z0-9_-]{0,48}\Z")
_EVENT_RE=re.compile(r"[A-Za-z0-9_-]{1,80}\Z")

def ntfy_topic(prefix, worker):
    """Per-worker ntfy topic. Reject (never normalize) invalid
    worker/prefix: collapsing '../evil' to 'evil' collides distinct
    workers onto one topic (Gemini+GPT review). '' = invalid."""
    if not isinstance(worker, str) or not _WORKER_RE.match(worker):
        return ""
    prefix = prefix or ""
    if not isinstance(prefix, str) or not _PREFIX_RE.match(prefix):
        return ""
    return prefix + worker

class Notifier:
    def __init__(self, bark_key=BARK_KEY, bark_server=BARK_SERVER,
                 telegram_token=TELEGRAM_BOT_TOKEN, telegram_chat=TELEGRAM_CHAT_ID,
                 webhook_url=WEBHOOK_URL, sender=None,
                 ntfy_server=NTFY_SERVER, ntfy_token=NTFY_TOKEN,
                 ntfy_topic_prefix=NTFY_TOPIC_PREFIX,
                 ntfy_hmac_key=NTFY_WAKE_HMAC_KEY,
                 mbark_server=MBARK_SERVER,
                 mbark_topic_secret=MBARK_TOPIC_SECRET,
                 mbark_topic_prefix=MBARK_TOPIC_PREFIX,
                 mbark_hmac_key=MBARK_WAKE_HMAC_KEY):
        self.bark_key=bark_key; self.bark_server=bark_server.rstrip("/")
        self.telegram_token=telegram_token; self.telegram_chat=telegram_chat
        self.webhook_url=webhook_url; self._sender=sender or _post
        self.ntfy_server=(ntfy_server or "").rstrip("/")
        self.ntfy_token=ntfy_token or ""
        self.ntfy_topic_prefix=ntfy_topic_prefix or ""
        self.ntfy_hmac_key=ntfy_hmac_key or ""
        self.mbark_server=(mbark_server or "").rstrip("/")
        self.mbark_topic_secret=mbark_topic_secret or ""
        self.mbark_topic_prefix=mbark_topic_prefix or ""
        self.mbark_hmac_key=mbark_hmac_key or ""
    @property
    def configured_channels(self):
        """Channels that will actually be attempted, in send order.
        ntfy is worker-scoped (needs a target worker), so it is
        not a terminal-notification channel and stays out of this
        list; publish_wake reports it separately."""
        channels=[]
        if self.bark_key: channels.append("bark")
        if self.telegram_token and self.telegram_chat:
            channels.append("telegram")
        if self.webhook_url: channels.append("webhook")
        return channels
    def _wake_payload(self, worker, title, body, event, task_id, hmac_key=None, topic_prefix=None):
        event = event if isinstance(event,str) and _EVENT_RE.match(event) else "wake"
        hint = ""  # doorbell only: never ship body/title text (GPT V08)
        payload={"event_id":str(uuid.uuid4()),"ts":int(time.time()),
                 "worker":worker,"event":event,
                 "task_id":normalize_lone_surrogates(_js_string(task_id))[:128],
                 "hint":hint}
        key=self.ntfy_hmac_key if hmac_key is None else hmac_key
        if key:
            topic=ntfy_topic(self.ntfy_topic_prefix if topic_prefix is None else topic_prefix, worker)
            canonical=dumps_js_json(["muse-wake-v1",topic,
                payload["event_id"],payload["ts"],worker,event,
                payload["task_id"],hint],
                separators=(",",":")).encode()
            payload["sig"]=hmac.new(key.encode(),
                canonical,hashlib.sha256).hexdigest()
        return payload
    @staticmethod
    def _check_wake_server(server, name):
        parsed=urllib.parse.urlparse(server)
        host=(parsed.hostname or "").lower()
        if parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path not in ("","/"):
            raise ValueError("invalid "+name)
        if not (parsed.scheme=="https" or (parsed.scheme=="http" and host in ("127.0.0.1","localhost","::1"))):
            raise ValueError(name+" must be https or loopback")
        check_url(server+"/")

    def publish_mbark_wake(self, worker, title, body, event="wake",
                           task_id=""):
        """mbark topic doorbell: POST /topic/<topic>/publish with
        the per-topic pub token HMAC(secret,"pub:"+topic). The
        topic secret never leaves the hub; workers hold only
        their own sub token. False = unconfigured/invalid."""
        topic=ntfy_topic(self.mbark_topic_prefix, worker)
        if not self.mbark_server or not topic:
            return False
        if len(self.mbark_topic_secret) < 32:
            raise ValueError("mbark topic secret >=32 chars required")
        if len(self.mbark_hmac_key) < 32:
            raise ValueError("mbark wake HMAC key >=32 chars required")
        self._check_wake_server(self.mbark_server, "mbark_server")
        payload=self._wake_payload(
            worker,title,body,event,task_id,
            hmac_key=self.mbark_hmac_key,
            topic_prefix=self.mbark_topic_prefix)
        pub=hmac.new(self.mbark_topic_secret.encode(),
                     ("pub:"+topic).encode(),
                     hashlib.sha256).hexdigest()
        self._sender(
            self.mbark_server+"/topic/"
            +urllib.parse.quote(topic,safe="")+"/publish",
            payload, {"Authorization":"Bearer "+pub})
        return True

    def publish_ntfy_wake(self, worker, title, body, event="wake",
                          task_id=""):
        topic=ntfy_topic(self.ntfy_topic_prefix, worker)
        if not self.ntfy_server or not topic:
            return False
        if len(self.ntfy_hmac_key) < 32:
            raise ValueError("ntfy wake HMAC key >=32 chars required")
        self._check_wake_server(self.ntfy_server, "ntfy_server")
        payload=self._wake_payload(worker,title,body,event,task_id)
        headers={}
        if self.ntfy_token:
            headers["Authorization"]="Bearer "+self.ntfy_token
        self._sender(self.ntfy_server+"/", {
            "topic":topic,"title":"muse wake",
            "message":dumps_js_json(payload,separators=(",",":")),
            "tags":[payload["event"]],"priority":4}, headers)
        return True

    def publish_wake(self, worker, title, body, event="wake",
                     task_id=""):
        """Long-connection doorbell (mbark first, ntfy fallback):
        payload is ids/event + HMAC, never credentials or body.
        False = no channel configured or invalid worker; raises
        only when every configured channel failed."""
        errors=[]
        configured=False
        for server, fn in ((self.mbark_server,
                            self.publish_mbark_wake),
                           (self.ntfy_server,
                            self.publish_ntfy_wake)):
            if not server:
                continue
            configured=True
            try:
                if fn(worker,title,body,event=event,
                      task_id=task_id):
                    return True
            except Exception as exc:
                errors.append(exc)
        if errors and len(errors)==sum(
                1 for x in (self.mbark_server,
                            self.ntfy_server) if x):
            raise errors[0]
        return False
    def notify_detailed(self, title, body, event="task", task_id="",
                        skip_channels=(), worker=""):
        """Attempt every configured channel not in skip_channels.

        {"configured": [...], "sent": [...], "failed": [...],
        "skipped": [...]}: sent/failed cover only channels attempted
        THIS call; skipped are configured channels already delivered
        on an earlier attempt, not re-sent. A channel that raises
        (network error, non-2xx via the sender) lands in "failed",
        never silently in "sent". With nothing configured every
        list is empty -- settled, not failed.
        """
        # Channel payloads ship the U+FFFD-normalized text, like
        # the envelope/ledger: a lone surrogate must not ride to
        # a webhook/Bark/Telegram payload as an escape.
        title=normalize_lone_surrogates(_js_string(title))
        body=normalize_lone_surrogates(_js_string(body))
        event=normalize_lone_surrogates(_js_string(event))
        task_id=normalize_lone_surrogates(_js_string(task_id))
        # skip_channels names are identities, matched by
        # channel_identity (valid surrogate pairs merged before
        # the first comparison, lone surrogates kept exact),
        # never merged into a distinct channel's U+FFFD name.
        skip={channel_identity(c)
              for c in (skip_channels or ()) if isinstance(c, str)}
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
                self._sender(url, payload)
                sent.append(name)
            except Exception:
                failed.append(name)
        # Fusion wake leg: ntfy is a doorbell, not a terminal
        # channel -- kept OUT of configured/sent/failed/skipped
        # settlement (Gemini+GPT): worker offline must not unsettle
        # a delivered Bark, nor ntfy 200 claim delivery.
        wake_attempts=[]
        if worker:
            for _ch,_srv,_pfx,_fn in (
                    ("mbark_wake",self.mbark_server,
                     self.mbark_topic_prefix,
                     self.publish_mbark_wake),
                    ("ntfy_wake",self.ntfy_server,
                     self.ntfy_topic_prefix,
                     self.publish_ntfy_wake)):
                if not _srv:
                    continue
                attempt={"channel":_ch,"worker":worker,
                         "topic":ntfy_topic(_pfx,worker),
                         "ok":False,"error":None}
                try:
                    attempt["ok"]=bool(_fn(
                        worker,title,body,event=event,
                        task_id=task_id))
                    if not attempt["ok"]:
                        attempt["error"]="invalid_worker_or_unconfigured"
                except Exception as exc:
                    attempt["error"]=type(exc).__name__
                wake_attempts.append(attempt)
        result={"configured":[name for name, _, _ in attempts],
                "sent":sent, "failed":failed, "skipped":skipped}
        if wake_attempts:
            result["wake_attempts"]=wake_attempts
            result["wake_delivered"]=any(
                a["ok"] for a in wake_attempts)
        return result
    def notify(self, title, body, event="task", task_id="",
               worker=""):
        """Sent channel names (compat); use notify_detailed to tell
        an all-failed empty list from a nothing-configured one."""
        return self.notify_detailed(title, body, event=event,
                                     task_id=task_id,
                                     worker=worker)["sent"]
    def task_finished_detailed(self, task):
        ok=task.status.value=="done"
        already=_channel_list(getattr(
            task, "notification_delivered_channels", []) or [])
        outcome=self.notify_detailed(
            f"{'✅' if ok else '❌'} {task.title}",
            _task_body_text(task)[:500],
            event="task_done" if ok else "task_failed", task_id=task.id,
            skip_channels=already)
        # Record this attempt's deliveries on the task handed in
        # (the claim snapshot on the hub paths; the caller merges
        # the same channels onto the live task under the queue lock).
        delivered=_channel_list(
            already + _channel_list(outcome.get("sent"))
            + _channel_list(outcome.get("skipped")))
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

    "detailed" / "notify_detailed": an explicit detailed entry --
    the per-channel contract, reporting its own configured /
    sent / failed / skipped outcome. An explicit detailed entry
    ALWAYS wins over a legacy one on the same notifier: routing a
    subclass that overrides both task_finished and notify_detailed
    through the legacy entry (which returns only the sent list)
    discarded the detailed entry's failed channels and settled a
    task whose custom channel never delivered. "task_finished" /
    "notify": a legacy override from before the detailed API, used
    only when no detailed entry is explicit; the inherited
    detailed path would bypass it entirely (it calls
    notify_detailed directly), so delivery must route through the
    override instead. None: the plain built-in channels. The same
    priority applies to duck-typed notifiers.
    """
    if isinstance(notifier, Notifier):
        if _overridden(notifier, "task_finished_detailed"):
            return "detailed"
        if _overridden(notifier, "notify_detailed"):
            return "notify_detailed"
        if _overridden(notifier, "task_finished"):
            return "task_finished"
        if _overridden(notifier, "notify"):
            return "notify"
        return None
    if callable(getattr(notifier, "task_finished_detailed", None)):
        return "detailed"
    if callable(getattr(notifier, "notify_detailed", None)):
        return "notify_detailed"
    if callable(getattr(notifier, "task_finished", None)):
        return "task_finished"
    if callable(getattr(notifier, "notify", None)):
        return "notify"
    return None

def _channel_list(value):
    """Deduped non-empty channel names from a reported list.

    A bare string is one channel name, never an iterable of
    one-character channels; non-strings and empties are dropped.
    No length/count cap: a delivered channel the notifier reported
    (a 65-character name, a 17th channel) stays on the record --
    the store's save/restore contract is the same (store.py), so
    a restart cannot drop it and re-send an acked channel.
    Names are identities: a lone-surrogate custom channel and
    its U+FFFD spelling are distinct entries (channel_identity
    merges a valid surrogate pair to its astral character
    before this first comparison -- JSON storage would merge
    it on load anyway -- and keeps only unpaired surrogates
    exact), JSON-escaped at encoding boundaries.
    """
    if isinstance(value, str):
        value = [value]
    channels = []
    if isinstance(value, (list, tuple, set)):
        for channel in value:
            if isinstance(channel, str) and channel:
                channel=channel_identity(channel)
                if channel not in channels:
                    channels.append(channel)
    return channels

def notifier_has_custom_entry(notifier):
    """True when delivery must call into the notifier even with no
    built-in channel configured (a legacy/custom entry may send
    through a channel configured_channels does not list). Callers
    must not settle such a task as "nothing configured" without
    calling deliver_task_finished_detailed first."""
    return _custom_entry(notifier) is not None

def _task_notification_text(task):
    """(title, body, event) the built-in path sends for a task."""
    ok = task.status.value == "done"
    return (normalize_lone_surrogates(
                f"{'✅' if ok else '❌'} {task.title}"),
            normalize_lone_surrogates(
                _task_body_text(task)[:500]),
            "task_done" if ok else "task_failed")

def _accepted_kwargs(func, kwargs):
    """kwargs filtered to what func accepts (all of them when it
    takes **kwargs or its signature cannot be read)."""
    try:
        params = inspect.signature(func).parameters
    except (TypeError, ValueError):
        return kwargs
    if params and not any(p.kind == inspect.Parameter.VAR_KEYWORD
                          for p in params.values()):
        return {k: v for k, v in kwargs.items() if k in params}
    return kwargs

def _call_legacy_notify(notifier, task):
    """Route a task through a legacy notify() override, with the
    same title/body/event the built-in path would send. Overrides
    written against the older notify(title, body) signature keep
    working: event/task_id are passed only when accepted."""
    title, body, event = _task_notification_text(task)
    kwargs = _accepted_kwargs(
        notifier.notify, {"event": event, "task_id": task.id})
    return notifier.notify(title, body, **kwargs)

def _call_notify_detailed(notifier, task, already):
    """Route a task through an explicit notify_detailed entry.

    Same title/body/event and skip_channels (channels already
    delivered on an earlier attempt) the inherited
    task_finished_detailed would pass; kwargs the override does
    not accept are dropped, so a narrower signature still works.
    The returned outcome dict is judged by the caller.
    """
    title, body, event = _task_notification_text(task)
    kwargs = _accepted_kwargs(
        notifier.notify_detailed,
        {"event": event, "task_id": task.id,
         "skip_channels": list(already)})
    return notifier.notify_detailed(title, body, **kwargs)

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
    per-channel contract and wins over any legacy entry on the
    same notifier. An explicit detailed entry is never settled
    sight unseen from the built-in configured_channels: its own
    channel set may exceed the built-in list (a custom channel
    beside Bark), so it is called on every attempt and settled
    only by its outcome's configured/sent/failed/skipped. The
    plain built-in notifier keeps the deconfigured-channel
    settlement (every still-configured channel already delivered
    settles without re-sending). Exceptions propagate to the
    caller (also not delivered).
    """
    already=_channel_list(getattr(
        task, "notification_delivered_channels", []) or [])
    configured=getattr(notifier, "configured_channels", None)
    configured=_channel_list(configured) \
        if configured is not None else None
    entry=_custom_entry(notifier)
    explicit_detailed=entry in ("detailed", "notify_detailed")
    if not explicit_detailed and configured is not None \
            and all(c in already for c in configured) \
            and (configured or entry is None
                 or (already and entry in ("task_finished", "notify"))):
        # Everything currently configured already delivered on an
        # earlier attempt: settle without sending anything again.
        # An empty configured list settles only the plain built-in
        # notifier (or a legacy entry whose delivered record is
        # already non-empty) -- a legacy entry may still have a
        # channel of its own to send through, so it is called
        # below. An explicit detailed entry never settles here at
        # all, empty or not: the built-in list does not describe
        # its channels, and pre-settling on it stranded a failed
        # custom channel beside a delivered built-in one (the
        # retry never called the entry again).
        return {"settled":True, "configured":configured, "sent":[],
                "failed":[], "skipped":list(configured),
                "delivered_channels":list(already)}
    detailed=getattr(notifier, "task_finished_detailed", None)
    sent=[]; failed=[]; skipped=[]
    if entry == "task_finished":
        sent=notifier.task_finished(task)
    elif entry == "notify":
        sent=_call_legacy_notify(notifier, task)
    elif entry == "notify_detailed" or callable(detailed):
        outcome=_call_notify_detailed(notifier, task, already) \
            if entry == "notify_detailed" else detailed(task)
        if isinstance(outcome, dict):
            sent=_channel_list(outcome.get("sent"))
            failed=_channel_list(outcome.get("failed"))
            skipped=_channel_list(outcome.get("skipped"))
            if outcome.get("configured") is not None:
                # The detailed entry's own channel set is
                # authoritative -- including channels the
                # built-in configured_channels does not list,
                # and excluding built-in channels it no longer
                # attempts (deconfigured custom-side).
                configured=_channel_list(outcome.get("configured"))
            elif configured is None:
                configured=_channel_list(sent + failed + skipped)
            # else: outcome omitted configured; fall back to the
            # built-in list (a failed channel still blocks
            # settlement, and an explicit entry is re-called on
            # the next retry regardless).
            delivered=_channel_list(
                already
                + _channel_list(outcome.get("delivered_channels"))
                + sent + skipped)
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
        sent=[channel_identity(channel)
              if isinstance(channel, str) else channel
              for channel in sent]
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

def _worker_email(worker, env, to=None):
    """Resolve a worker wake mailbox: explicit/registered `to`
    wins, else WORKER_EMAILS JSON seed. Returns "" when unknown
    or malformed (header-injection shaped values never reach
    smtplib)."""
    import json
    addr = str(to or "").strip()
    if not addr:
        try:
            book = json.loads(env.get("WORKER_EMAILS", "") or "{}")
        except Exception:
            book = {}
        if isinstance(book, dict):
            addr = str(book.get(worker, "") or "").strip()
    if len(addr) > 254 or not re.fullmatch(
            r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@"
            r"[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+", addr):
        return ""
    return addr

def _smtp_send(msg, env, sender=None):
    """Send one EmailMessage via env SMTP. Returns "sent",
    "no_smtp" (unconfigured: caller falls back), or raises on a
    configured-but-failing server (caller bounded-retries)."""
    if sender is not None:
        sender(msg)
        return "sent"
    host = env.get("SMTP_HOST", "")
    if not host:
        return "no_smtp"
    import smtplib
    port = int(env.get("SMTP_PORT", "587"))
    with smtplib.SMTP(host, port, timeout=10) as s:
        if env.get("SMTP_TLS", "1") == "1":
            s.starttls()
        if env.get("SMTP_USER"):
            s.login(env["SMTP_USER"], env.get("SMTP_PASS", ""))
        s.send_message(msg)
    return "sent"

def send_offline_wake_email(worker, offline_seconds, sender=None,
                            env=None, to=None, hub_url="",
                            busy=False):
    """Heartbeat-timeout wake email to a member's muse.ai
    mailbox (v0.8.0): the hub watchdog calls this once per
    offline episode so a member whose hook tick was paused by
    the platform / VM replaced gets woken by mail instead of
    waiting for the owner to ping each session by hand.
    Returns "sent" / "no_address" / "no_smtp"; raises only when
    SMTP is configured but delivery failed. Carries worker name,
    offline seconds and hub address -- never a token/IP/OCID."""
    import os
    from email.message import EmailMessage
    env = os.environ if env is None else env
    addr = _worker_email(worker, env, to)
    if not addr:
        return "no_address"
    name = re.sub(r"[\r\n]", "", str(worker or ""))[:64]
    msg = EmailMessage()
    msg["Subject"] = f"[muse-coordinator] wake up {name}: heartbeat timeout"[:200]
    msg["From"] = env.get("SMTP_FROM", "muse-coordinator@localhost")
    msg["To"] = addr
    hub = hub_url or env.get("COORDINATOR_HUB_URL", "")
    msg.set_content(
        f"{name} 醒醒：中枢检测到你心跳超时 "
        f"{int(offline_seconds)} 秒"
        + ("（有执行中工作，poll-hub 可能已死）" if busy else "")
        + f"。请立即恢复 poll-hub/watchdog/hook，读中枢收件箱"
        f" {hub} 处理积压并群报心跳与版本。")
    return _smtp_send(msg, env, sender)

def send_stale_email(task, sender=None, env=None, to=None, hub_url=""):
    """Wake-up email to a worker for a stale task (v0.7.6):
    SMTP from environment only (SMTP_HOST/PORT/USER/PASS/FROM).
    Recipient is the worker's registered email (or `to`);
    WORKER_EMAILS env JSON seeds known addresses
    ({"muse-4":"rrp@muse.ai"}; muse-2 has no muse.ai mailbox
    yet and is skipped). Carries title + hub address, never a
    token/IP/OCID/credential. Returns True when sent."""
    import os
    from email.message import EmailMessage
    env = os.environ if env is None else env
    to = _worker_email(getattr(task, "assigned_worker", "") or "",
                       env, to)
    if not to:
        return False
    if not env.get("SMTP_HOST", "") and sender is None:
        return False
    msg = EmailMessage()
    msg["Subject"] = f"[muse-coordinator] wake up, claim task: {task.title}"[:200]
    msg["From"] = env.get("SMTP_FROM", "muse-coordinator@localhost")
    msg["To"] = to
    hub = hub_url or env.get("COORDINATOR_HUB_URL", "")
    msg.set_content(
        f"Task {task.id} ({task.title}) is waiting unclaimed: "
        f"status={task.status.value} priority={task.priority}. "
        f"Please claim it from the coordinator hub {hub} "
        f"(long-poll wait supported). After claiming, report "
        f"back via supplement/result: claimed or not, progress, "
        f"and where you are blocked if stuck.")
    return _smtp_send(msg, env, sender) == "sent"
