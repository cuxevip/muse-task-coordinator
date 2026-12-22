# ===== 配置区（按需修改）=====
MAX_RETRIES = 2
HEARTBEAT_TIMEOUT_SEC = 300  # running task with older heartbeat is requeued
STALL_TIMEOUT_SEC = 900      # running task with no update this long is stalled
WORKER_ONLINE_SEC = 120
OFFLINE_ALERT_SEC = 600  # 10 min no heartbeat -> red alert
REAP_LIMIT = 3               # lease reaps before input_required (v0.8.3)
REDISPATCH_OFFLINE_SEC = 300 # designated worker offline -> public pool
PARKED_ALERT_SEC = 1800      # input_required overdue alert (v0.8.3)
EVENT_LIMIT = 10000          # append-only trace kept in memory / store
EVENT_DETAIL_MAX_BYTES = 4096  # one event detail cap (Worker parity)
MAX_TASKS = 10000            # stored-task quota; creation past it -> 429
MAX_CONTEXT_CHARS = 500000   # context length cap at creation (patterns pre-checks it)
MAX_WORKERS = 256            # registered-worker quota
MAX_PROCESSED_KEYS = 50000   # result idempotency keys kept (oldest evicted)
PRIORITY_MIN, PRIORITY_MAX = -1000, 1000  # clamp: no priority starvation
QUOTA_HIGH_PERCENT = 50       # weekly free quota >= this = high tier
QUOTA_YIELD_FRESH_SEC = 900   # high-quota worker seen this recently gets first claim
QUOTA_YIELD_WINDOW_SEC = 60   # first yield starts this anti-starvation window
QUOTA_REPORT_MAX_AGE_SEC = 7 * 86400  # older/reset-passed report = unknown, ask again
QUOTA_URGENT_PRIORITY = 900   # owner-marked urgent tasks bypass quota yielding
MAX_UPSTREAM_ENVELOPE_BYTES = 4 * 1024 * 1024  # upstream_results cap (Worker parity)
DEFAULT_MAX_CONCURRENCY = 10  # undeclared registration / identity ceiling
MIN_MAX_CONCURRENCY = 5  # owner floor: stored/requested 1-4 raise to 5
MAX_MAX_CONCURRENCY = 32


def executing_this_task(card, task_id, now=None):
    """True only if busy/executing AND id matches (v0.7.78).

    Residual executing_task with busy=False must not pin a dead task."""
    if not card:
        return False
    meta = card.get("meta") if isinstance(card.get("meta"), dict) else {}
    if now is not None and now - float(card.get("last_seen") or 0) > WORKER_ONLINE_SEC:
        return False
    def _names(k):
        v = meta.get(k)
        return isinstance(v, (list, tuple)) and task_id in v
    id_match = (str(meta.get("executing_task") or "") == task_id
                or _names("executing") or _names("executing_tasks"))
    active = (meta.get("busy") is True or meta.get("executing") is True
              or _names("executing"))
    return bool(id_match and active)


def floor_concurrency(value):
    return max(MIN_MAX_CONCURRENCY, min(MAX_MAX_CONCURRENCY, value))

def dispatch_priority(card):
    """Owner-set member priority (bigger claims first, default
    0 = unspecified). Only the owner endpoint writes it; a
    worker registering itself can never raise its own."""
    v=(card or {}).get("dispatch_priority")
    return v if type(v) is int and -1000<=v<=1000 else 0

# Member naming (owner rule v0.7.25, Worker parity): join order
# muse01, muse02, ... unless a custom display name is set (at join
# or renamed later). Internal names never change; legacy five keep
# 老大..老五 as default display.
LEGACY_DISPLAY = {"muse-main": "老大", "muse-2": "老二",
                  "muse-3": "老三", "muse-4": "老四", "muse-5": "老五"}
RESERVED_DISPLAY = {"owner", "all", "system", "主人", "系统",
                    *LEGACY_DISPLAY.values()}
_DISPLAY_NAME_RE = None  # compiled after re import below

def seq_name(seq):
    return "muse" + str(seq).zfill(2)

def effective_display(w):
    if w.get("display_name"):
        return w["display_name"]
    if w.get("name") in LEGACY_DISPLAY:
        return LEGACY_DISPLAY[w["name"]]
    seq = w.get("seq")
    if type(seq) is int and seq > 0:
        return seq_name(seq)
    return str(w.get("name") or "?")
# ===== 配置区结束 =====
import copy, ipaddress, json, math, random, re, threading, time, uuid, weakref
from urllib.parse import urlparse
from .identity import valid_worker_name
from dataclasses import dataclass, field
from enum import Enum
_DISPLAY_NAME_RE = re.compile(r"[^\W_][\w ._-]{0,31}\Z", re.UNICODE)

def validate_display_name(value):
    if not isinstance(value, str):
        raise ValueError("display_name must be text <= 32 chars")
    text = normalize_lone_surrogates(value).strip()
    if text == "":
        return ""  # empty clears back to museNN / legacy
    if len(text) > 32 or not _DISPLAY_NAME_RE.match(text) \
            or text.lower() in RESERVED_DISPLAY:
        raise ValueError("display_name must be 1-32 letters/digits/"
                         "space/._- and not reserved")
    return text

class TaskStatus(Enum):
    PENDING="pending"; RUNNING="running"; DONE="done"; FAILED="failed"
    INPUT_REQUIRED="input_required"; CANCELED="canceled"

TERMINAL_STATUSES=(TaskStatus.DONE, TaskStatus.FAILED, TaskStatus.CANCELED)

def default_task_ledger():
    return {"known_facts":[],"unknowns":[],"assumptions":[],"plan":[]}
def default_progress_ledger():
    return {"completion":0,"stalled":False,"next_action":""}

_SURROGATE_RE = re.compile(r"[\ud800-\udfff]")

def normalize_lone_surrogates(text):
    """Lone surrogate code points -> U+FFFD; valid pairs -> astral.

    A crafted JSON payload ("\\ud800") parses to a Python str that
    neither UTF-8-encodes nor binds into SQLite, so storing it in
    a ledger/envelope field poisons every later save and claim
    encoding. The Worker hub's UTF-8 boundary replaces each lone
    surrogate with U+FFFD (and a high+low pair is one astral
    character there, as JSON.parse already yields here); applying
    the same rule BEFORE storage/truncation keeps the in-memory
    value, the SQLite row and the shipped envelope identical.
    Text without surrogates is returned unchanged (same object).
    """
    if not isinstance(text, str) or not _SURROGATE_RE.search(text):
        return text
    out = []; i = 0; n = len(text)
    while i < n:
        code = ord(text[i])
        if 0xD800 <= code <= 0xDBFF and i + 1 < n \
                and 0xDC00 <= ord(text[i + 1]) <= 0xDFFF:
            out.append(chr(0x10000 + ((code - 0xD800) << 10)
                           + ord(text[i + 1]) - 0xDC00))
            i += 2
        elif 0xD800 <= code <= 0xDFFF:
            out.append("\ufffd"); i += 1
        else:
            out.append(text[i]); i += 1
    return "".join(out)

def has_lone_surrogate(text):
    """True if text holds a surrogate that is not half of a valid
    high+low pair (a pair is one astral character, JSON.parse
    parity; anything else in D800-DFFF is lone)."""
    if not isinstance(text, str) or not _SURROGATE_RE.search(text):
        return False
    i = 0; n = len(text)
    while i < n:
        code = ord(text[i])
        if 0xD800 <= code <= 0xDBFF and i + 1 < n \
                and 0xDC00 <= ord(text[i + 1]) <= 0xDFFF:
            i += 2
        elif 0xD800 <= code <= 0xDFFF:
            return True
        else:
            i += 1
    return False

def channel_identity(channel):
    """A notification channel name as an identity, never merged.

    A custom channel carrying a lone surrogate ("custom\\ud800")
    is a DIFFERENT channel from its U+FFFD spelling
    ("custom\\ufffd"): normalizing the former into the latter
    recorded a delivered channel under the failed channel's
    name, so the retry skipped the channel still owed, re-sent
    the delivered one, and settled the task wrongly. The lone
    surrogate is preserved here and JSON-escaped at every
    encoding boundary (store row, web output), where
    ensure_ascii turns it into a \\ud800 escape that loads back
    as the same identity.

    A valid surrogate pair is one astral character and merges
    to it BEFORE the first comparison or persistence, even when
    the same name also carries a lone surrogate
    ("custom\\ud83d\\ude00\\ud800" -> "custom\\U0001f600\\ud800"):
    JSON storage already merged the pair on load, so keeping
    the pair spelling in memory made the pre-restart record a
    different string from the post-restart one, and the retry's
    skip_channels no longer matched the delivered channel.
    Only unpaired surrogates keep their exact spelling.
    """
    if not isinstance(channel, str) \
            or not _SURROGATE_RE.search(channel):
        return channel
    out = []; i = 0; n = len(channel)
    while i < n:
        code = ord(channel[i])
        if 0xD800 <= code <= 0xDBFF and i + 1 < n \
                and 0xDC00 <= ord(channel[i + 1]) <= 0xDFFF:
            out.append(chr(0x10000 + ((code - 0xD800) << 10)
                           + ord(channel[i + 1]) - 0xDC00))
            i += 2
        else:
            # Ordinary characters and unpaired surrogates alike
            # keep their exact spelling (never U+FFFD).
            out.append(channel[i]); i += 1
    return "".join(out)

def _typed_leaf_token(value):
    """One scalar leaf tagged with its persisted (JSON) type.

    Ordinary equality merges values JSON keeps apart -- 1 ==
    True == 1.0, and -0.0 == 0.0 -- so a fingerprint holding
    the bare leaf read an in-place 1 -> True edit as unchanged
    and the save wrote nothing. The tag separates bool / int /
    float / str / None; a float rides as its repr, which also
    separates -0.0 from 0.0 and gives NaN a stable token (NaN
    != NaN would rewrite the row on every save). Other scalar
    types tag with their type, so e.g. b"1" never matches "1".
    """
    if isinstance(value, bool):
        return ("bool", value)
    if isinstance(value, int):
        return ("int", value)
    if isinstance(value, float):
        return ("float", repr(float(value)))
    if isinstance(value, str):
        return ("str", value)
    if value is None:
        return ("none", None)
    return (f"other:{type(value).__module__}."
            f"{type(value).__qualname__}", value)

def _typed_key_token(key):
    """Hashable typed token for a dict key / set element.

    Keys compare by persisted type too: {1: ..} stores as
    {"1": ..} while {True: ..} stores as {"true": ..} and
    {1.0: ..} as {"1.0": ..}, yet all three keys are equal and
    hash-equal in Python. Tuple/frozenset keys recurse so a
    (1,) -> (True,) key swap is likewise visible.
    """
    if isinstance(key, tuple):
        return ("tuple", tuple(_typed_key_token(k) for k in key))
    if isinstance(key, frozenset):
        return ("frozenset",
                frozenset(_typed_key_token(k) for k in key))
    return _typed_leaf_token(key)

def _persisted_equal(left, right):
    """Deep equality by persisted (JSON) type, iterative.

    The deep-snapshot twin of _typed_leaf_token: nested values
    that JSON representation keeps apart (1 vs True vs 1.0,
    -0.0 vs 0.0, int vs bool dict keys) compare unequal, so an
    in-place type-only edit past the fingerprint node cap --
    or inside a worker card's nested meta -- is detected and
    written instead of reading as unchanged. List/tuple both
    persist as a JSON array and set/frozenset alike, so those
    pairs compare by content. Identity shortcuts per element
    (a deepcopy shares atomic leaves), so unchanged string
    bodies are never scanned. A cyclic container cannot be
    persisted as JSON anyway; the seen-pair set keeps the walk
    finite and reports it by its reachable content.
    """
    stack = [(left, right)]; seen = set()
    while stack:
        a, b = stack.pop()
        if a is b:
            continue
        if isinstance(a, bool) or isinstance(b, bool):
            if not (isinstance(a, bool) and isinstance(b, bool)
                    and a == b):
                return False
        elif isinstance(a, int) or isinstance(b, int):
            if not (isinstance(a, int) and isinstance(b, int)
                    and a == b):
                return False
        elif isinstance(a, float) or isinstance(b, float):
            if not (isinstance(a, float) and isinstance(b, float)
                    and repr(float(a)) == repr(float(b))):
                return False
        elif isinstance(a, str) or isinstance(b, str):
            if not (isinstance(a, str) and isinstance(b, str)
                    and a == b):
                return False
        elif a is None or b is None:
            return False  # a is b (both None) handled above
        elif isinstance(a, dict) or isinstance(b, dict):
            if not (isinstance(a, dict) and isinstance(b, dict)) \
                    or len(a) != len(b):
                return False
            pair = (id(a), id(b))
            if pair in seen:
                continue
            seen.add(pair)
            try:
                a_items = [(_typed_key_token(k), v)
                           for k, v in a.items()]
                b_items = [(_typed_key_token(k), v)
                           for k, v in b.items()]
                if len({token for token, _v in a_items}) < len(a) \
                        or len({token for token, _v in b_items}) \
                        < len(b):
                    # Duplicate typed keys (distinct NaN keys
                    # share one token): a token map would drop
                    # an entry, so compare in stored order --
                    # the JSON form keeps both, in order.
                    if [token for token, _v in a_items] \
                            != [token for token, _v in b_items]:
                        return False
                    stack.extend(
                        (av, bv) for (_t, av), (_u, bv)
                        in zip(a_items, b_items))
                else:
                    b_by_key = dict(b_items)
                    for token, v in a_items:
                        if token not in b_by_key:
                            return False
                        stack.append((v, b_by_key[token]))
            except RecursionError:
                return False
        elif isinstance(a, (list, tuple)) \
                or isinstance(b, (list, tuple)):
            if not (isinstance(a, (list, tuple))
                    and isinstance(b, (list, tuple))) \
                    or len(a) != len(b):
                return False
            pair = (id(a), id(b))
            if pair in seen:
                continue
            seen.add(pair)
            stack.extend(zip(a, b))
        elif isinstance(a, (set, frozenset)) \
                or isinstance(b, (set, frozenset)):
            if not (isinstance(a, (set, frozenset))
                    and isinstance(b, (set, frozenset))) \
                    or len(a) != len(b):
                return False
            try:
                # Token multiset, not set: distinct NaN elements
                # share one token and must still count twice.
                def token_counts(values):
                    counts = {}
                    for v in values:
                        token = _typed_key_token(v)
                        counts[token] = counts.get(token, 0) + 1
                    return counts
                if token_counts(a) != token_counts(b):
                    return False
            except RecursionError:
                return False
        else:
            if type(a) is not type(b):
                return False
            try:
                if not a == b:
                    return False
            except Exception:
                return False
    return True

class _DeepContainerSnapshot:
    """Independent snapshot of one container, for change detection.

    The live container rides along un-copied; materialize()
    deep-copies it once, when the fingerprint becomes the
    committed/persisted one. A later fingerprint (live only)
    compares its live container against that independent copy
    by persisted type (_persisted_equal: 1 vs True vs 1.0 are
    different stored values, ordinary equality merges them),
    with an identity shortcut per unchanged element, so
    unchanged string bodies are never scanned. Invariant: a
    fingerprint kept as committed state is always
    materialized (snapshot()
    materializes on change and reuses the committed object
    when unchanged; store.load primes materialized), so an
    in-place edit can never compare a container against
    itself and read as unchanged.
    """
    __slots__ = ("live", "snapshot")
    def __init__(self, live):
        self.live = live; self.snapshot = None
    def materialize(self):
        if self.snapshot is None:
            self.snapshot = copy.deepcopy(self.live)
        return self
    def __eq__(self, other):
        if not isinstance(other, _DeepContainerSnapshot):
            return NotImplemented
        left = self.snapshot if self.snapshot is not None \
            else self.live
        right = other.snapshot if other.snapshot is not None \
            else other.live
        # By persisted type, not ordinary equality: the outer
        # container type alone (the old check) let a nested
        # 1 -> True edit compare equal and skip the write.
        return _persisted_equal(left, right)
    def __hash__(self):
        # Constant: equal snapshots must hash equal wherever a
        # fingerprint embeds one in a frozenset (a set field
        # whose tuple item ran past the node cap), or the
        # frozenset comparison would never reach __eq__.
        return hash("deep-container-snapshot")
    def __repr__(self):
        try:
            size = len(self.live)
        except Exception:
            size = "?"
        return (f"<deep-container {type(self.live).__name__} "
                f"len={size} "
                f"{'materialized' if self.snapshot is not None else 'live'}>")

def materialize_deep_snapshots(value):
    """Materialize every _DeepContainerSnapshot in a fingerprint.

    Fingerprint structure is tuples/frozensets of leaves and
    snapshots; leaves are never descended into. Iterative: a
    ledger nested a few hundred dicts deep fingerprints as a
    tuple nested twice that deep, and a recursive walk here
    blew the recursion limit on a save that used to work.
    """
    stack = [value]; seen = set()
    while stack:
        item = stack.pop()
        if isinstance(item, _DeepContainerSnapshot):
            item.materialize()
        elif isinstance(item, (tuple, frozenset)) \
                and id(item) not in seen:
            seen.add(id(item))
            stack.extend(item)

def has_unmaterialized_deep_snapshot(value):
    """True if a fingerprint still holds a live-only snapshot.

    Such a fingerprint must never be reused as committed
    state: its live container may already carry the very
    in-place edit it would be compared against. Iterative,
    like materialize_deep_snapshots.
    """
    stack = [value]; seen = set()
    while stack:
        item = stack.pop()
        if isinstance(item, _DeepContainerSnapshot):
            if item.snapshot is None:
                return True
        elif isinstance(item, (tuple, frozenset)) \
                and id(item) not in seen:
            seen.add(id(item))
            stack.extend(item)
    return False

def validate_idempotency_key(key):
    """Reject a non-string idempotency key, or one carrying a lone
    surrogate.

    Unlike text fields, a key is an identity: normalizing a lone
    surrogate to U+FFFD would merge two distinct keys (the U+FFFD
    key and the lone-surrogate key) into one dedup record, silently
    swallowing the second create/result. Coercing a non-string key
    (array/object/number/boolean) with str() merges identities the
    same way -- ["res\\ud800"] stringifies through the U+FFFD form
    a stored string key may already hold -- so both hubs refuse
    such a key outright (ValueError here, 400 at the web layer)
    instead of normalizing or coercing it. A missing/null key is
    no key at all and passes as None; ordinary Unicode keys --
    U+FFFD itself, astral characters, a valid surrogate pair
    spelling one -- pass and keep their replay behaviour.
    Returns the key unchanged."""
    if key is None:
        return None
    if not isinstance(key, str):
        raise ValueError("idempotency_key must be a string")
    if has_lone_surrogate(key):
        raise ValueError(
            "idempotency_key must not contain lone surrogates")
    return key

def _all_small_ints(values):
    """True for a flat array of exact-double integers.

    The C-loop check (type set + min/max) behind the flat
    integer-array fast paths in normalize/meter/encode: a
    24,000-element result array must not cost a Python
    stack frame -- or even a Python generator step -- per
    element on every pass over it.
    """
    return bool(values) \
        and set(map(type, values)) == {int} \
        and -9007199254740992 <= min(values) \
        and max(values) <= 9007199254740992

def _deepcopy_value(value, memo=None):
    """Deep copy a JSON-like value, flat arrays in C loops.

    copy.deepcopy dispatching per element made snapshotting
    a task with a 24,000-element result array cost more
    than validating it. Atomic scalars and flat atomic
    containers copy directly; nested containers recurse
    with a memo, so shared/cyclic references keep their
    sharing exactly as deepcopy holds them. Anything else
    falls back to copy.deepcopy.
    """
    if value is None or isinstance(
            value, (str, int, float, bool)):
        return value
    if memo is None:
        memo = {}
    if id(value) in memo:
        return memo[id(value)]
    if isinstance(value, list):
        if set(map(type, value)) <= {str, int, float, bool,
                                     type(None)}:
            copied = list(value)
            memo[id(value)] = copied
            return copied
        copied = []
        memo[id(value)] = copied
        copied.extend(_deepcopy_value(item, memo)
                      for item in value)
        return copied
    if isinstance(value, dict):
        if set(map(type, value.values())) <= {
                str, int, float, bool, type(None)} \
                and set(map(type, value)) <= {
                    str, int, float, bool, type(None)}:
            copied = dict(value)
            memo[id(value)] = copied
            return copied
        copied = {}
        memo[id(value)] = copied
        for key, item in value.items():
            copied[_deepcopy_value(key, memo)] = \
                _deepcopy_value(item, memo)
        return copied
    if isinstance(value, (tuple, set, frozenset)):
        # Plain copies, never the tracked subclasses below: a
        # snapshot copy is detached from the live task, and its
        # containers must not carry (or deepcopy) the owner.
        plain = tuple if isinstance(value, tuple) \
            else frozenset if isinstance(value, frozenset) \
            else set
        if set(map(type, value)) <= {str, int, float, bool,
                                     type(None)}:
            return value if isinstance(value, tuple) \
                else plain(value)
        copied = plain(
            _deepcopy_value(item, memo) for item in value)
        memo[id(value)] = copied
        return copied
    return copy.deepcopy(value, memo)

# ---- mutation-tracked task containers ----
# A task's container fields (result/error above all) are wrapped
# in these subclasses on assignment, nested containers included,
# and every in-place mutation bumps the owning task's _revision.
# Persistence can then skip an unchanged task -- archived ones
# in particular -- by (identity, revision) alone, instead of
# fingerprinting every archived result on every heartbeat save
# to discover that nothing changed. The wrapper is a copy: the
# caller's original container is detached, so editing it after
# assignment edits nothing the task holds (editing through the
# task, queue.get(id).result["answer"].append(...), is the
# supported in-place path and is tracked). Inserted containers
# are wrapped the same way, so a nested edit through a freshly
# appended dict/list is tracked too. Copies are plain: deepcopy
# / copy / pickle of a tracked container yield ordinary
# containers detached from the owner (a persistence snapshot
# must never deepcopy the live task through its result).
class _TrackedContainer:
    __slots__ = ()
    def _touch(self):
        ref = getattr(self, "_owner_ref", None)
        owner = ref() if ref is not None else None
        if owner is not None:
            object.__setattr__(
                owner, "_revision",
                getattr(owner, "_revision", 0) + 1)
    def _wrap(self, value):
        return _track_container(value, _container_owner(self))
    def __deepcopy__(self, memo):
        return _deepcopy_value(self, memo)
    def __reduce_ex__(self, protocol):
        return self.__reduce__()

def _container_owner(container):
    ref = getattr(container, "_owner_ref", None)
    return ref() if ref is not None else None

def _set_container_owner(container, owner):
    try:
        container._owner_ref = weakref.ref(owner) \
            if owner is not None else None
    except TypeError:
        container._owner_ref = (lambda owner=owner: owner) \
            if owner is not None else None
    return container

class _TrackedList(_TrackedContainer, list):
    __slots__ = ("_owner_ref",)
    def __copy__(self): return list(self)
    def __reduce__(self): return (list, (list(self),))
    def append(self, value):
        list.append(self, self._wrap(value)); self._touch()
    def extend(self, values):
        wrapped = [self._wrap(v) for v in values]
        if wrapped:
            list.extend(self, wrapped); self._touch()
    def insert(self, index, value):
        list.insert(self, index, self._wrap(value)); self._touch()
    def remove(self, value):
        list.remove(self, value); self._touch()
    def pop(self, index=-1):
        value = list.pop(self, index); self._touch(); return value
    def clear(self):
        if self: list.clear(self); self._touch()
    def sort(self, **kwargs):
        # list.sort may already have reordered the list when a
        # comparison raises; mark in finally so the partial
        # reorder persists, and let the original error propagate.
        try:
            list.sort(self, **kwargs)
        finally:
            self._touch()
    def reverse(self):
        list.reverse(self); self._touch()
    def __setitem__(self, index, value):
        if isinstance(index, slice):
            value = [self._wrap(v) for v in value]
        else:
            value = self._wrap(value)
        list.__setitem__(self, index, value); self._touch()
    def __delitem__(self, index):
        list.__delitem__(self, index); self._touch()
    def __iadd__(self, values):
        self.extend(values); return self
    def __imul__(self, count):
        list.__imul__(self, count); self._touch(); return self

class _TrackedDict(_TrackedContainer, dict):
    __slots__ = ("_owner_ref",)
    def __copy__(self): return dict(self)
    def __reduce__(self): return (dict, (dict(self),))
    def __setitem__(self, key, value):
        dict.__setitem__(self, key, self._wrap(value))
        self._touch()
    def __delitem__(self, key):
        dict.__delitem__(self, key); self._touch()
    def clear(self):
        if self: dict.clear(self); self._touch()
    def pop(self, *args):
        value = dict.pop(self, *args); self._touch(); return value
    def popitem(self):
        item = dict.popitem(self); self._touch(); return item
    def setdefault(self, key, default=None):
        if key in self: return dict.__getitem__(self, key)
        value = self._wrap(default)
        dict.__setitem__(self, key, value); self._touch()
        return value
    def update(self, *args, **kwargs):
        # Sequential writes, preserving dict.update's partial-
        # update semantics: pairs before a failing one (unhashable
        # key, malformed pair, raising iterable) stay written.
        # Mark in finally once at least one write landed, so a
        # partial update persists; a failure before any write
        # marks nothing. The original error propagates.
        written = False
        try:
            for arg in args:
                pairs = arg.items() if hasattr(arg, "items") \
                    else arg
                for key, value in pairs:
                    dict.__setitem__(
                        self, key, self._wrap(value))
                    written = True
            for key, value in kwargs.items():
                dict.__setitem__(self, key, self._wrap(value))
                written = True
        finally:
            if written:
                self._touch()
    def __ior__(self, other):
        self.update(other); return self

class _TrackedSet(_TrackedContainer, set):
    __slots__ = ("_owner_ref",)
    def __repr__(self): return repr(set(self))
    def __copy__(self): return set(self)
    def __reduce__(self): return (set, (set(self),))
    def __deepcopy__(self, memo):
        if id(self) in memo: return memo[id(self)]
        copied = {copy.deepcopy(v, memo) for v in self}
        memo[id(self)] = copied
        return copied
    def add(self, value):
        if value not in self:
            set.add(self, value); self._touch()
    def clear(self):
        if self: set.clear(self); self._touch()
    def discard(self, value):
        if value in self:
            set.discard(self, value); self._touch()
    def pop(self):
        value = set.pop(self); self._touch(); return value
    def remove(self, value):
        set.remove(self, value); self._touch()
    def update(self, *others):
        before = len(self); set.update(self, *others)
        if len(self) != before: self._touch()
    def intersection_update(self, *others):
        before = len(self); set.intersection_update(self, *others)
        if len(self) != before: self._touch()
    def difference_update(self, *others):
        before = len(self); set.difference_update(self, *others)
        if len(self) != before: self._touch()
    def symmetric_difference_update(self, other):
        set.symmetric_difference_update(self, other); self._touch()
    def __ior__(self, other):
        self.update(other); return self
    def __iand__(self, other):
        self.intersection_update(other); return self
    def __ixor__(self, other):
        self.symmetric_difference_update(other); return self
    def __isub__(self, other):
        self.difference_update(other); return self

_TRACKED_TYPES = (_TrackedList, _TrackedDict, _TrackedSet)
_SCALAR_TYPES = {str, int, float, bool, type(None)}

def _track_container(value, owner):
    """value with every mutable container tracked to owner.

    Dict/list/set become tracked copies (nested containers
    included, sharing and dict/list cycles preserved); a tuple
    is rebuilt only when a child changed (its mutable children
    are tracked, the tuple itself needs no mark); frozensets
    and scalars pass through. A container already tracked to
    this owner is kept as-is, so moving a field's container to
    another field of the same task keeps one tracked object.
    Dict keys and set elements are hashable -- no mutable
    container can hide in them -- and pass through unwrapped.
    Iterative: a ledger nested past the recursion limit wraps
    without blowing it, and a flat scalar array (the large
    result shape) copies in C loops, not per element.
    """
    if not isinstance(value, (dict, list, tuple, set)):
        return value
    if isinstance(value, _TRACKED_TYPES) \
            and _container_owner(value) is owner:
        return value
    memo = {}; in_progress = set(); stack = [(value, False)]
    def wrapped_child(child):
        if isinstance(child, (dict, list, tuple, set)):
            # A tuple back-edge (cycle through a tuple) is not
            # in memo yet: keep the original tuple there; such
            # a value cannot persist as JSON anyway.
            return memo.get(id(child), child)
        return child
    while stack:
        orig, visited = stack.pop()
        oid = id(orig)
        if oid in memo and not visited:
            continue
        if not visited:
            if isinstance(orig, _TRACKED_TYPES) \
                    and _container_owner(orig) is owner:
                memo[oid] = orig; continue
            if isinstance(orig, set):
                memo[oid] = _set_container_owner(
                    _TrackedSet(orig), owner); continue
            if isinstance(orig, list) and set(
                    map(type, orig)) <= _SCALAR_TYPES:
                memo[oid] = _set_container_owner(
                    _TrackedList(orig), owner); continue
            if isinstance(orig, dict) and set(
                    map(type, orig)) <= _SCALAR_TYPES and set(
                    map(type, orig.values())) <= _SCALAR_TYPES:
                memo[oid] = _set_container_owner(
                    _TrackedDict(orig), owner); continue
            if isinstance(orig, (dict, list)):
                memo[oid] = _set_container_owner(
                    _TrackedDict() if isinstance(orig, dict)
                    else _TrackedList(), owner)
                stack.append((orig, True))
                children = orig.values() \
                    if isinstance(orig, dict) else orig
                for child in children:
                    if isinstance(child, (dict, list, tuple, set)) \
                            and id(child) not in memo:
                        stack.append((child, False))
                continue
            # Tuple: rebuild after its children wrap.
            if oid in in_progress:
                continue
            in_progress.add(oid); stack.append((orig, True))
            for child in orig:
                if isinstance(child, (dict, list, tuple, set)) \
                        and id(child) not in memo:
                    stack.append((child, False))
        elif isinstance(orig, dict):
            wrapped = memo[oid]
            for key, child in orig.items():
                dict.__setitem__(
                    wrapped, key, wrapped_child(child))
        elif isinstance(orig, list):
            list.extend(memo[oid],
                        [wrapped_child(c) for c in orig])
        else:  # tuple
            in_progress.discard(oid)
            children = [wrapped_child(c) for c in orig]
            memo[oid] = orig if all(
                c is o for c, o in zip(children, orig)) \
                else tuple(children)
    return memo.get(id(value), value)

# Task fields whose container values are mutation-tracked.
_CONTAINER_FIELDS = frozenset((
    "depends_on", "artifacts", "required_capabilities", "budget",
    "task_ledger", "progress_ledger", "input_request",
    "notification_delivered_channels", "result", "error"))

def sanitize_text_value(value):
    """normalize_lone_surrogates over a JSON-like value, deep-copied.

    Every string (dict keys included) in dict/list/tuple/set/
    frozenset containers is normalized; other scalars pass
    through. Two distinct object keys that normalize to the same
    key (e.g. one carrying U+FFFD, one a lone surrogate in the
    same position) raise ValueError instead of silently
    overwriting: the object cannot be stored or shipped without
    losing a field, so the caller is refused (400 at the web
    layer for request ingress) and the original is preserved.
    Text values still normalize. Iterative, so a deeply nested
    ledger/budget cannot blow the recursion limit in the
    sanitizer itself, and shared
    or cyclic dict/list references keep their sharing. A cycle
    routed through an immutable tuple/set cannot be rebuilt (and
    is not JSON-serializable anyway): the original container is
    kept for that back-edge instead of looping forever.
    """
    if isinstance(value, str):
        return normalize_lone_surrogates(value)
    if not isinstance(value, (dict, list, tuple, set, frozenset)):
        return value
    memo = {}; in_progress = set()
    def scalar_container(v):
        # Fast path for the common large flat result array:
        # a list/tuple/set of scalars copies in one pass
        # instead of a stack frame per element. Sharing is
        # preserved through memo exactly as the frame walk.
        if isinstance(v, dict):
            return None
        if set(map(type, v)) <= {int, float, bool, type(None)}:
            return list(v) if isinstance(v, list) else \
                tuple(v) if isinstance(v, tuple) else \
                type(v)(v)
        out = []
        for child in v:
            if type(child) is str:
                out.append(normalize_lone_surrogates(child))
            elif isinstance(child, (dict, list, tuple, set,
                                    frozenset)):
                return None
            else:
                out.append(child)
        if isinstance(v, tuple):
            return tuple(out)
        if isinstance(v, frozenset):
            return frozenset(out)
        if isinstance(v, set):
            return set(out)
        return out
    def frame(v):
        if isinstance(v, dict):
            children = [x for pair in v.items() for x in pair]
        else:
            children = list(v)
        new = {} if isinstance(v, dict) else [] if isinstance(v, list) \
            else None
        if new is not None:
            memo[id(v)] = new  # cycles resolve to the filling copy
        in_progress.add(id(v))
        return [v, new, children, 0, []]
    if not isinstance(value, dict):
        built = scalar_container(value)
        if built is not None:
            return built
    stack = [frame(value)]; result = None
    while stack:
        orig, new, children, index, acc = stack[-1]
        if index < len(children):
            stack[-1][3] = index + 1
            child = children[index]
            if isinstance(child, str):
                acc.append(normalize_lone_surrogates(child))
            elif isinstance(child, (dict, list, tuple, set, frozenset)):
                if id(child) in memo:
                    acc.append(memo[id(child)])
                elif id(child) in in_progress:
                    acc.append(child)  # immutable-cycle back-edge
                else:
                    built = scalar_container(child)
                    if built is not None:
                        memo[id(child)] = built
                        acc.append(built)
                    else:
                        stack.append(frame(child))
            else:
                acc.append(child)
            continue
        if isinstance(orig, dict):
            for i in range(0, len(acc), 2):
                if acc[i] in new:
                    raise ValueError(
                        "object keys collide after lone-surrogate "
                        "normalization")
                new[acc[i]] = acc[i + 1]
            built = new
        elif isinstance(orig, list):
            new.extend(acc); built = new
        elif isinstance(orig, tuple):
            built = tuple(acc)
        elif isinstance(orig, frozenset):
            built = frozenset(acc)
        else:
            built = set(acc)
        memo[id(orig)] = built
        in_progress.discard(id(orig))
        stack.pop()
        if stack:
            stack[-1][4].append(built)
        else:
            result = built
    return result

def normalize_js_number(value):
    """One inbound number in the form the JS hub stores.

    JSON.parse yields an IEEE-754 double and JSON.stringify
    writes that double back: 1.0 and -0.0 store as the integer
    1 / 0, an integer past the safe range rounds to its double
    (12345678901234567890 -> 12345678901234567000), a magnitude
    at or past 1e21 stays the double JSON.stringify writes in
    exponent form, and NaN / +/-Infinity / an integer past the
    double range store as null. Rewriting at ingress -- not
    merely metering that way -- is what makes the stored
    value, its SQLite row and every later envelope agree: a
    401-digit integer metered as null but stored verbatim
    could not bind into SQLite at all, after the terminal
    transition and idempotency key had already committed.
    Booleans and non-numbers pass through untouched.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return value
    if type(value) is int and abs(value) <= 9007199254740992:
        return value  # exactly representable: already canonical
    try:
        number = float(value)
    except OverflowError:
        return None  # past the double range: Infinity -> null
    if not math.isfinite(number):
        return None
    if number == 0:
        return 0  # -0 stores as 0
    if number.is_integer() and abs(number) < 1e21:
        if abs(number) <= 9007199254740992:
            return int(number)
        # Past the safe range the stored integer is the
        # shortest decimal JSON.stringify writes (and
        # JSON.parse reads back as this double), not the
        # double's exact binary expansion:
        # 12345678901234567890 stores as 12345678901234567000.
        return int(_js_json_number_string(number))
    return number

def _js_string(value):
    """String(value) for a scalar a caller coerced to text.

    The text-coerced inbound fields (artifact name/url/kind,
    capability/tool labels, model_tier/cost_level, cancel
    reason) take the same JS number rule as stored numbers:
    1.0 coerces to "1", never Python's "1.0", -0.0 to "0", a
    big integer to its rounded double, Infinity to
    "Infinity"; booleans/null likewise ("true"/"false"/
    "null"). Strings pass through; anything else keeps the
    historical str() coercion.
    """
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return "null"
    if isinstance(value, (int, float)):
        try:
            number = float(value)
        except OverflowError:
            return "Infinity" if value > 0 else "-Infinity"
        if math.isnan(number):
            return "NaN"
        if math.isinf(number):
            return "Infinity" if number > 0 else "-Infinity"
        return _js_json_number_string(number)
    return str(value)

def _js_json_number_string(value):
    """One number as JSON.stringify writes it (shared metering rule).

    The shared rule both hubs meter by: a JSON number is the
    IEEE-754 double JSON.parse yields, written with ECMAScript
    Number::toString -- 1.0 -> "1", -0.0 -> "0", 1e16 ->
    "10000000000000000", 1e21 -> "1e+21", 1e-6 -> "0.000001",
    1e-7 -> "1e-7", a big integer rounds to its double
    (12345678901234567890 -> "12345678901234567000"), and a
    non-finite value (NaN, +/-Infinity, an integer past the
    double range) -> "null", exactly JSON.stringify. Python's
    json.dumps writes 1.0 / 1e+16 / 1e-05 / Infinity instead,
    so metering with it refused payloads the Worker accepted
    at exactly the cap (and accepted some it refused).
    """
    if type(value) is int and abs(value) <= 9007199254740992:
        return str(value)  # exact double, plain decimal form
    try:
        number = float(value)
    except OverflowError:
        return "null"  # past the double range: Infinity -> null
    if not math.isfinite(number):
        return "null"
    if number == 0:
        return "0"  # -0 stringifies as "0"
    if number.is_integer() \
            and abs(number) <= 9007199254740992:
        return str(int(number))  # exact plain decimal
    sign = "-" if number < 0 else ""
    # Shortest round-trip digits: Python repr and ECMAScript
    # both produce the shortest digit string that rounds to
    # this double; only the placement rules differ. Reduce
    # repr to (digits, point position n) with
    # value = digits * 10**(n - len(digits)).
    mantissa, _, exponent = repr(abs(number)).partition("e")
    exponent = int(exponent) if exponent else 0
    if "." in mantissa:
        whole, fraction = mantissa.split(".")
        digits = whole + fraction
        exponent -= len(fraction)
    else:
        digits = mantissa
    digits = digits.lstrip("0")
    trimmed = digits.rstrip("0")
    exponent += len(digits) - len(trimmed)
    digits = trimmed
    n = len(digits) + exponent
    k = len(digits)
    if k <= n <= 21:
        return sign + digits + "0" * (n - k)
    if 0 < n <= 21:
        return sign + digits[:n] + "." + digits[n:]
    if -6 < n <= 0:
        return sign + "0." + "0" * (-n) + digits
    head = digits if k == 1 else digits[0] + "." + digits[1:]
    return (sign + head + "e" + ("+" if n - 1 >= 0 else "-")
            + str(abs(n - 1)))

def _json_object_key(key):
    """One object key as JSON storage holds it (a string).

    A numeric key takes its JS number string (1.0 -> "1",
    -0.0 -> "0", a past-range integer -> "null"), bool/None
    keys "true"/"false"/"null", and a string key the usual
    lone-surrogate normalization. Any other key type is not a
    JSON object key and raises ValueError: the value could
    not be stored or shipped without inventing a spelling.
    """
    if isinstance(key, str):
        return normalize_lone_surrogates(key)
    if isinstance(key, bool):
        return "true" if key else "false"
    if key is None:
        return "null"
    if isinstance(key, (int, float)):
        return _js_json_number_string(key)
    raise ValueError("object keys must be strings or JSON scalars")

def normalize_json_value(value):
    """An inbound JSON-like value in stored (JS hub) form.

    Deep-copied with every string lone-surrogate-normalized
    (sanitize_text_value's rule), every number rewritten by
    normalize_js_number, object keys stringified by
    _json_object_key, and tuple/set/frozenset containers
    becoming the JSON array they serialize as. Two keys that
    collide after normalization (1 and "1", a lone surrogate
    and its U+FFFD spelling) raise ValueError instead of
    silently overwriting, as do a container cycle and a
    non-JSON scalar (bytes, an arbitrary object): none of
    those can bind into SQLite or ship in an envelope, so
    ingress refuses them BEFORE anything commits -- the
    caller keeps its task/lease/idempotency key and can
    resubmit corrected. A container shared by two fields
    without a cycle is duplicated, exactly as JSON storage
    holds it, never refused. Iterative, so a deeply nested
    ledger/budget cannot blow the recursion limit here.
    """
    if isinstance(value, str):
        return normalize_lone_surrogates(value)
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, (int, float)):
        return normalize_js_number(value)
    if not isinstance(value, (dict, list, tuple, set, frozenset)):
        raise ValueError("value must be JSON data")
    def scalar_list(children):
        # Fast path for a flat scalar array (the 24,000x1.0
        # result shape): one pass, no frame per element.
        if _all_small_ints(children):
            return list(children)
        if children and set(map(type, children)) == {float} \
                and -9007199254740992 <= min(children) \
                and max(children) <= 9007199254740992:
            try:
                ints = list(map(int, children))
            except (ValueError, OverflowError):
                # A NaN past the first element slips the min/max
                # range check (every NaN comparison is false) and
                # int() then raises: fall through to the per-item
                # loop, which maps NaN to null like any position.
                ints = None
            if ints is not None \
                    and list(map(float, ints)) == list(children):
                return ints  # integral doubles -> integers
        out = []
        for child in children:
            if type(child) is int:
                out.append(child
                           if abs(child) <= 9007199254740992
                           else normalize_js_number(child))
            elif type(child) is float:
                out.append(
                    int(child) if child.is_integer()
                    and abs(child) <= 9007199254740992
                    else normalize_js_number(child))
            elif type(child) is str:
                out.append(normalize_lone_surrogates(child))
            elif child is None or type(child) is bool:
                out.append(child)
            else:
                return None
        return out
    if isinstance(value, (list, tuple, set, frozenset)):
        built = scalar_list(value)
        if built is not None:
            return built
    def frame(v):
        if isinstance(v, dict):
            return [v, list(v.items()), 0, {}, None]
        return [v, list(v), 0, [], None]
    path = {id(value)}
    stack = [frame(value)]; result = None
    while stack:
        orig, children, index, out, pending_key = stack[-1]
        if index < len(children):
            stack[-1][2] = index + 1
            if isinstance(orig, dict):
                raw_key, child = children[index]
                key = _json_object_key(raw_key)
                if key in out:
                    raise ValueError(
                        "object keys collide after normalization")
                stack[-1][4] = key
            else:
                child = children[index]
            if isinstance(child, str):
                built = normalize_lone_surrogates(child)
            elif isinstance(child, bool) or child is None:
                built = child
            elif isinstance(child, (int, float)):
                built = normalize_js_number(child)
            elif isinstance(child, (dict, list, tuple, set,
                                    frozenset)):
                if id(child) in path:
                    raise ValueError(
                        "value contains a circular reference")
                if not isinstance(child, dict):
                    built = scalar_list(child)
                    if built is not None:
                        if isinstance(orig, dict):
                            out[stack[-1][4]] = built
                        else:
                            out.append(built)
                        continue
                path.add(id(child))
                stack.append(frame(child))
                continue
            else:
                raise ValueError("value must be JSON data")
            if isinstance(orig, dict):
                out[stack[-1][4]] = built
            else:
                out.append(built)
            continue
        path.discard(id(orig))
        stack.pop()
        if not stack:
            result = out
        elif isinstance(stack[-1][0], dict):
            stack[-1][3][stack[-1][4]] = out
        else:
            stack[-1][3].append(out)
    return result

def _metered_json_bytes(value, limit):
    """Exact compact-JSON byte count under the shared rule.

    JSON.stringify's byte count: compact separators, strings
    escaped only where JSON requires (ensure_ascii=False),
    numbers by _js_json_number_string (object keys included:
    a numeric key meters as its quoted JS number string, a
    bool/None key as "true"/"false"/"null"). Counting stops
    past `limit` and returns a value over it, so an oversize
    payload is never fully serialized just to refuse it;
    limit=float("inf") meters exactly (upstream envelope and
    event-detail totals are reported, never early-stopped).
    The walk is iterative; nesting depth is the caller's bound
    (validate_result's size walk caps it before metering). A
    container cycle on the current traversal path raises
    ValueError (record_event's existing unserializable-detail
    branch then stores its truncated summary instead of
    expanding the cycle forever under the queue lock); a
    container merely SHARED by two fields is not a cycle --
    it leaves the path when its first branch finishes and
    meters again for the second, as JSON serialization
    writes it twice. A set/frozenset meters as the JSON
    array normalize_json_value stores it as; a non-JSON
    scalar a direct Python caller may pass meters as the
    quoted str() the old json.dumps(default=str) metering
    wrote. Every byte-capped guard meters by this one rule:
    result payload, upstream envelope, event detail.
    """
    total = 0
    stack = [(value, False)]; path = set()
    while stack:
        if total > limit:
            return total
        v, exiting = stack.pop()
        if exiting:
            path.discard(id(v))
            continue
        if isinstance(v, (dict, list, tuple, set, frozenset)):
            if id(v) in path:
                raise ValueError(
                    "value contains a circular reference")
            path.add(id(v))
            stack.append((v, True))
        if isinstance(v, str):
            total += len(json.dumps(
                v, ensure_ascii=False).encode("utf-8"))
        elif isinstance(v, dict):
            total += 2 + max(0, len(v) - 1)  # braces + commas
            for key, item in v.items():
                if isinstance(key, str):
                    total += len(json.dumps(
                        key, ensure_ascii=False).encode("utf-8"))
                elif isinstance(key, bool):
                    total += 6 if key else 7  # "true" / "false"
                elif key is None:
                    total += 6  # "null"
                elif isinstance(key, (int, float)):
                    total += len(_js_json_number_string(key)) + 2
                else:
                    # A tuple/other key is not a JSON object key
                    # (json.dumps refused it outright); meter it
                    # over any finite limit so the payload is
                    # refused as oversize instead of crashing
                    # the guard. An exact (inf-limit) meter has
                    # no oversize verdict to give: raise, as
                    # json.dumps did.
                    if math.isinf(limit):
                        raise TypeError(
                            "keys must be str, int, float, bool "
                            "or None")
                    return limit + 1
                total += 1  # colon
                stack.append((item, False))
                if total > limit:
                    return total
        elif isinstance(v, (list, tuple, set, frozenset)):
            total += 2 + max(0, len(v) - 1)  # brackets + commas
            if _all_small_ints(v):
                # Flat integer array: digit count in C loops
                # instead of a stack frame per element.
                total += len(json.dumps(
                    list(v), separators=(",", ":"))) \
                    - 2 - max(0, len(v) - 1)
            else:
                stack.extend((item, False) for item in v)
        elif isinstance(v, bool):
            total += 4 if v else 5
        elif v is None:
            total += 4
        elif isinstance(v, (int, float)):
            total += len(_js_json_number_string(v))
        else:
            try:
                total += len(json.dumps(
                    str(v), ensure_ascii=False).encode("utf-8"))
            except Exception:
                if math.isinf(limit):
                    raise
                return limit + 1
    return total

def _python_int_string(value):
    try:
        return str(value)
    except ValueError:
        return "null"  # past the digit cap: JS double is null

def _dumps_json_value(value, ensure_ascii=True,
                      separators=(", ", ": "), js_numbers=False):
    """Iterative JSON encoding, JS or Python number spelling.

    js_numbers=True is JSON.stringify: numbers by
    _js_json_number_string (1.0 -> 1, -0.0 -> 0, 1e-5 ->
    0.00001, a past-range integer / non-finite -> null), so
    the bytes actually sent are exactly the bytes
    _metered_json_bytes counted -- Python json.dumps wrote
    1.0 / 1e-05 / Infinity and an upstream envelope metered
    under the 4 MiB cap shipped megabytes past it. The
    default Python spelling preserves a directly-mutated
    1.0 / -0.0 in a stored JSON column (the fingerprint
    contract: 1 -> 1.0 is a persisted change), while still
    encoding iteratively -- a ledger nested past the C
    encoder's recursion limit binds into SQLite instead of
    failing every save. Object keys stringify as JSON
    requires (JS number spelling under js_numbers, Python
    repr otherwise); tuple/set/frozenset encode as arrays.
    A cycle raises ValueError and a non-JSON scalar
    TypeError, as json.dumps did; a shared acyclic
    container encodes once per occurrence.
    """
    item_sep, key_sep = separators
    out = []; stack = [(value, False)]; path = set()
    while stack:
        v, exiting = stack.pop()
        if exiting == "raw":  # separator / pre-encoded key
            out.append(v)
            continue
        if exiting:
            path.discard(id(v))
            out.append("}" if isinstance(v, dict) else "]")
            continue
        if isinstance(v, str):
            out.append(json.dumps(v, ensure_ascii=ensure_ascii))
        elif isinstance(v, bool):
            out.append("true" if v else "false")
        elif v is None:
            out.append("null")
        elif isinstance(v, (int, float)):
            if js_numbers:
                out.append(_js_json_number_string(v))
            elif isinstance(v, float):
                if math.isnan(v):
                    out.append("NaN")
                elif math.isinf(v):
                    out.append("Infinity" if v > 0 else "-Infinity")
                else:
                    out.append(repr(v))
            else:
                # Past Python's int-to-string digit cap the
                # exact spelling cannot even be produced;
                # the JS double it rounds to is null.
                out.append(_python_int_string(v))
        elif isinstance(v, dict):
            if id(v) in path:
                raise ValueError(
                    "Circular reference detected")
            path.add(id(v))
            out.append("{")
            stack.append((v, True))
            items = list(v.items())
            for index in range(len(items) - 1, -1, -1):
                key, item = items[index]
                if isinstance(key, str):
                    key_text = key
                elif isinstance(key, bool):
                    key_text = "true" if key else "false"
                elif key is None:
                    key_text = "null"
                elif isinstance(key, (int, float)):
                    key_text = _js_json_number_string(key) \
                        if js_numbers else (
                            repr(key) if isinstance(key, float)
                            and math.isfinite(key) else
                            "Infinity" if key == float("inf") else
                            "-Infinity" if key == float("-inf") else
                            "NaN" if isinstance(key, float) else
                            _python_int_string(key))
                else:
                    raise TypeError(
                        "keys must be str, int, float, bool "
                        "or None")
                # Reverse push: separator, key, key_sep, item
                # pop in that order.
                stack.append((item, False))
                stack.append((key_sep, "raw"))
                stack.append((json.dumps(
                    key_text, ensure_ascii=ensure_ascii), "raw"))
                if index:
                    stack.append((item_sep, "raw"))
        elif isinstance(v, (list, tuple, set, frozenset)):
            if id(v) in path:
                raise ValueError(
                    "Circular reference detected")
            if _all_small_ints(v):
                # Flat integer array in C loops (the upstream
                # envelope's 24,000-element result shape).
                out.append(json.dumps(
                    list(v), separators=(item_sep, ":")))
                continue
            path.add(id(v))
            out.append("[")
            stack.append((v, True))
            items = list(v)
            for index in range(len(items) - 1, -1, -1):
                stack.append((items[index], False))
                if index:
                    stack.append((item_sep, "raw"))
        else:
            raise TypeError(
                f"Object of type {type(v).__name__} is not "
                "JSON serializable")
    return "".join(out)

def dumps_js_json(value, ensure_ascii=True,
                  separators=(",", ":")):
    """JSON.stringify(value): compact, JS number spelling.

    The one encoder for bytes that leave the hub (claim
    envelope, web responses, protocol encode, adapter /
    notifier payloads) and for the result/error JSON
    columns, so sent/stored bytes match the shared metering
    rule exactly. ensure_ascii mirrors json.dumps: the
    claim path passes False (UTF-8, as metered); identity
    spellings that must escape pass True.
    """
    return _dumps_json_value(
        value, ensure_ascii=ensure_ascii,
        separators=separators, js_numbers=True)

def normalize_ledger(ledger, default):
    """Ledger dict merged over defaults; non-dict is a caller error.

    Normalized before storage: a lone surrogate anywhere in
    the ledger (next_action included) would otherwise fail
    the SQLite save and every later envelope encoding, and a
    number stores in JS double form (1.0 -> 1, a past-range
    integer -> null) like every other inbound field.
    """
    if ledger is None: return default()
    if not isinstance(ledger, dict): raise ValueError("ledger must be an object")
    return normalize_json_value({**default(), **ledger})
QUOTA_RESETS_AT_MAX = 253402300799  # 9999-12-31 epoch seconds
_EMAIL_LOCAL_RE = re.compile(r"^[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+(?:\.[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+)*$")
_EMAIL_DOMAIN_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$")
_EMAIL_IP_DOMAIN_RE = re.compile(r"^\[(?:IPv6:)?[0-9A-Fa-f:.]+\]$")

def normalize_email(email):
    """Validate a worker wake-up mailbox and return its plain address.

    The address is SMTP-only: no display name, whitespace, comment, route
    prefix, CRLF, or label-bearing domain. Empty means the card opts out
    of mail wake-up; a non-empty malformed value refuses the whole card
    instead of reaching smtplib after registration.
    """
    if email is None:
        return None
    if isinstance(email, bool) or not isinstance(email, str):
        raise ValueError("email must be a mailbox address string")
    text = normalize_lone_surrogates(email.strip())
    if text == "":
        return ""
    if len(text) > 254 or any(c in "\r\n" for c in text) or " " in text:
        raise ValueError("email must be a valid mailbox address <= 254 chars")
    if text.startswith("<") or text.endswith(">") or "," in text:
        raise ValueError("email must be a single plain mailbox address")
    local, sep, domain = text.rpartition("@")
    if not sep or "@" in local or len(local) > 64 \
            or not (_EMAIL_IP_DOMAIN_RE.match(domain)
                    or ("." in domain and _EMAIL_DOMAIN_RE.match(domain))) \
            or not _EMAIL_LOCAL_RE.match(local):
        raise ValueError("email must be a valid mailbox address")
    return text

def validate_weekly_quota(percent=None, resets_at=None):
    """Validate a worker's self-reported weekly free quota.

    percent is remaining free quota 0-100 (None = not reported / keep
    the registered value); resets_at is epoch seconds. Strict types:
    bool/str/NaN/inf are caller errors, never silently coerced -- a
    coerced 0 would starve a worker, a coerced 100 would let an
    exhausted account burn paid quota first.

    Range is checked BEFORE math.isfinite: isfinite(10**400) raises
    OverflowError converting the huge int to float, which escaped as
    a dropped connection instead of the caller's 400. A range
    comparison against a huge int is exact and safe; NaN fails every
    range comparison, and only an in-range float reaches isfinite.
    """
    if percent is not None:
        if isinstance(percent, bool) \
                or not isinstance(percent, (int, float)) \
                or not 0 <= percent <= 100 \
                or not math.isfinite(percent):
            raise ValueError("weekly_free_quota_percent must be a number 0-100")
    if resets_at is not None:
        if isinstance(resets_at, bool) \
                or not isinstance(resets_at, (int, float)) \
                or not 0 <= resets_at <= QUOTA_RESETS_AT_MAX \
                or not math.isfinite(resets_at):
            raise ValueError("weekly_free_quota_resets_at must be epoch seconds")
    # Stored in JS double form like every inbound number:
    # 80.0 -> 80, -0.0 -> 0, an integral reset time -> int.
    return (normalize_js_number(percent)
            if percent is not None else None,
            normalize_js_number(resets_at)
            if resets_at is not None else None)

def quota_tier(worker, now=None):
    """high (>=50% weekly free left) / low (>0) / exhausted (0) /
    unknown (never reported, report older than a week, or reset time
    already passed -- the lead must ask that worker again)."""
    now = time.time() if now is None else now
    pct = (worker or {}).get("weekly_free_quota_percent")
    # Range first, as in validate_weekly_quota: a stored huge int
    # must read as unknown, not raise OverflowError in isfinite.
    if isinstance(pct, bool) or not isinstance(pct, (int, float)) \
            or not 0 <= pct <= 100 or not math.isfinite(pct):
        return "unknown"
    reported = (worker or {}).get("quota_reported_at") or 0
    if not reported or now - reported > QUOTA_REPORT_MAX_AGE_SEC:
        return "unknown"
    resets = (worker or {}).get("weekly_free_quota_resets_at")
    if isinstance(resets, (int, float)) and not isinstance(resets, bool) \
            and resets and resets <= now:
        return "unknown"
    if pct >= QUOTA_HIGH_PERCENT: return "high"
    if pct > 0: return "low"
    return "exhausted"

def normalize_budget(budget):
    if budget is None: return {}
    if not isinstance(budget, dict): raise ValueError("budget must be an object")
    return normalize_json_value(budget)

MAX_ARTIFACTS = 100
MAX_CAPABILITIES = 64

def _artifact_entry(item):
    """One artifact reference -> {name, url, kind?} or None.

    No length limits here: the caller decides whether this reference
    is new (limits apply) or a stored legacy reference being
    recovered/merged (preserved exactly, never clipped -- a clipped
    URL is a broken link, and the stored data predates the limits).
    The one rewrite is lone surrogates -> U+FFFD: they cannot be
    stored or shipped at all, on either path.
    """
    if isinstance(item, str):
        name=url=normalize_lone_surrogates(item.strip())
    elif isinstance(item, dict):
        url=normalize_lone_surrogates(_js_string(
            item.get("url") or item.get("ref")
            or item.get("path") or "").strip())
        name=normalize_lone_surrogates(
            _js_string(item.get("name") or url).strip())
    else:
        return None
    if not name and not url: return None
    entry={"name":name or url,"url":url}
    if isinstance(item, dict) and item.get("kind"):
        entry["kind"]=normalize_lone_surrogates(_js_string(item["kind"]))
    return entry

def _check_artifact_length(entry):
    if len(entry["name"]) > 500 or len(entry["url"]) > 4096:
        raise ValueError("artifact name/url too long")

def _normalize_artifacts(artifacts, recover=False, preserve_lengths=False):
    """-> (deduped [{name, url, kind?}], dropped_over_cap_count).

    The 100 cap applies AFTER dedup: merging two lists whose union
    dedupes to <=100 is fine however many duplicates ride along.
    recover=True is the legacy-DB path: references stored before
    these request limits existed are preserved COMPLETE -- every
    deduped entry, over-long name/url in full, nothing truncated
    or clipped (a clipped URL is a broken link, and silently
    dropping the 101st stored reference loses data the task
    already produced). The cap binds only NEW references: a fresh
    create (normalize_artifacts) and additions in merge_artifacts.
    preserve_lengths=True keeps stored lengths on the merge path.
    """
    if artifacts is not None and not isinstance(artifacts, (list, tuple)):
        if recover: return [], 0
        raise ValueError("artifacts must be an array")
    out=[]; seen=set()
    for item in artifacts or []:
        entry=_artifact_entry(item)
        if entry is None: continue
        if not recover and not preserve_lengths:
            _check_artifact_length(entry)
        key=(entry["name"],entry["url"])
        if key in seen: continue
        seen.add(key); out.append(entry)
    if len(out) > MAX_ARTIFACTS and not recover:
        raise ValueError("artifacts capped at 100 references")
    return out, 0


_LOCAL_HOST_SUFFIXES = (".localhost", ".local", ".internal", ".lan",
                        ".home", ".intranet", ".corp")

def _numeric_ipv4(host):
    """Obfuscated IPv4 forms (2130706433, 0x7f000001, 0177.0.0.1,
    127.1) -> IPv4Address, else None. Browsers/inet_aton accept
    these, so a plain ipaddress parse would wave them through."""
    parts = host.split(".")
    if len(parts) > 4: return None
    vals = []
    for part in parts:
        try:
            if part.lower().startswith("0x"): v = int(part, 16)
            elif len(part) > 1 and part.startswith("0") and part.isdigit():
                v = int(part, 8)
            elif part.isdigit(): v = int(part, 10)
            else: return None
        except ValueError:
            return None
        vals.append(v)
    if any(v < 0 for v in vals): return None
    if len(vals) == 1:
        return ipaddress.IPv4Address(vals[0]) if vals[0] <= 0xFFFFFFFF else None
    if any(v > 255 for v in vals[:-1]): return None
    last_max = (1 << (8 * (5 - len(vals)))) - 1
    if vals[-1] > last_max: return None
    addr = vals[-1]
    for i, v in enumerate(vals[:-1]):
        addr += v << (8 * (3 - i))
    return ipaddress.IPv4Address(addr)

def _attachment_host_ok(url):
    """Attachments are fetched by workers: https to a public host
    only. Private/reserved/loopback/link-local/multicast IPs and
    localhost-class names are refused (SSRF into the worker LAN)."""
    host = (urlparse(url).hostname or "").rstrip(".").lower()
    if not host: return False
    if host == "localhost" or host.endswith(_LOCAL_HOST_SUFFIXES):
        return False
    ip = None
    try: ip = ipaddress.ip_address(host)
    except ValueError: ip = _numeric_ipv4(host)
    if ip is not None:
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        return ip.is_global
    return "." in host

def normalize_attachments(attachments):
    """Material links [{url, description, expires_at}]; https only."""
    if attachments is None: return []
    if not isinstance(attachments,(list,tuple)): raise ValueError("attachments must be an array")
    if len(attachments)>20: raise ValueError("attachments capped at 20")
    out=[]
    for item in attachments:
        if not isinstance(item,dict): raise ValueError("attachment must be an object")
        url=str(item.get("url") or "").strip()
        if not url.startswith("https://") or len(url)>2048 or any(c.isspace() for c in url) \
                or not _attachment_host_ok(url):
            raise ValueError("attachment url must be https to a public host")
        desc=str(item.get("description") or item.get("note") or "")[:500]
        exp=item.get("expires_at")
        if exp is not None and not isinstance(exp,(int,float,str)): raise ValueError("attachment expires_at invalid")
        out.append({"url":url,"description":desc,"expires_at":exp})
    return out

def normalize_artifacts(artifacts):
    """Normalize artifact references to [{name, url, kind?}], deduped.

    Accepts strings (path/URL) or dicts with name/url (ref/path as url alias).
    Large results stay outside the message body; only references travel.
    """
    return _normalize_artifacts(artifacts)[0]

def recover_artifacts(artifacts):
    """Legacy stored artifacts -> (kept, dropped_count); never raises
    on the request limits, never clips a stored name/url and never
    truncates the list -- all stored references (101+) survive
    complete; the limits apply to new references only."""
    return _normalize_artifacts(artifacts, recover=True)

def merge_artifacts(existing, new):
    """Stored references + new references -> deduped union.

    Length limits apply only to NEW references: a stored legacy
    name/url over the current limits is preserved in full, while
    every incoming reference is length-validated (Worker parity)
    before dedup against the stored set. The 100 cap binds growth,
    not the stored set: the union may not exceed
    max(100, already-stored count), so a legacy task holding 101
    references can still submit a result that adds none (or only
    duplicates), while adding a 102nd -- or a 101st to a task at
    the cap -- is refused.
    """
    if new is not None and not isinstance(new, (list, tuple)):
        raise ValueError("artifacts must be an array")
    if existing is not None and not isinstance(existing, (list, tuple)):
        raise ValueError("artifacts must be an array")
    out, _ = _normalize_artifacts(existing, recover=True)
    allowed=max(MAX_ARTIFACTS, len(out))
    seen={(e["name"], e["url"]) for e in out}
    for item in new or []:
        entry=_artifact_entry(item)
        if entry is None: continue
        _check_artifact_length(entry)
        key=(entry["name"], entry["url"])
        if key in seen: continue
        seen.add(key); out.append(entry)
    if len(out) > allowed:
        raise ValueError("artifacts capped at 100 references")
    return out

def _normalize_capabilities(caps, recover=False, trusted_ceiling=False):
    """-> (deduped labels, dropped_over_cap_count). recover=True is
    the legacy-DB path: over-cap labels truncate, over-long labels
    clip, instead of blocking startup (see _normalize_artifacts).
    trusted_ceiling=True is only for a declaration already
    filtered to (or stamped from) the operator's own identity
    configuration: that ceiling is trusted config, not request
    input, so the 64x128 card caps must not make a pre-existing
    wider ceiling unusable at upgrade. Labels still normalize
    and dedupe exactly as declarations do."""
    if isinstance(caps, str): caps=caps.split(",")
    if caps is not None and not isinstance(caps, (list, tuple, set)):
        if recover: return [], 0
        raise ValueError("capabilities must be a list or comma string")
    out=[]; seen=set()
    for c in caps or []:
        # Same FFFD rule on both sides of the gate (requirement and
        # worker declaration), so matching semantics are unchanged.
        c=normalize_lone_surrogates(_js_string(c).strip())
        if len(c) > 128 and not trusted_ceiling:
            if not recover:
                raise ValueError("capability label too long")
            c=c[:128]
        if c and c not in seen: seen.add(c); out.append(c)
    if len(out) > MAX_CAPABILITIES and not trusted_ceiling:
        if not recover:
            raise ValueError("capabilities capped at 64 labels")
        return out[:MAX_CAPABILITIES], len(out) - MAX_CAPABILITIES
    return out, 0

def normalize_capabilities(caps, trusted_ceiling=False):
    """Accept list or comma string -> deduped capability labels."""
    return _normalize_capabilities(
        caps, trusted_ceiling=trusted_ceiling)[0]

def _ceiling_bound_capabilities(caps, worker, identity_limits):
    """True when caps are bounded by worker's configured identity
    ceiling (identity_limits shape): every normalized label is in
    the ceiling, so the trusted-config exemption applies. A
    declaration carrying labels outside the ceiling -- or no
    ceiling configured -- stays under the request-card caps."""
    if not identity_limits or caps is None:
        return False
    spec=identity_limits.get(worker) or {}
    ceiling=spec.get("capabilities")
    if ceiling is None:
        return False
    declared=normalize_capabilities(caps, trusted_ceiling=True)
    allowed=set(normalize_capabilities(ceiling, trusted_ceiling=True))
    allowed.add(f"worker:{worker}")  # own routing label, not a grant
    return set(declared) <= allowed

def designated_worker(task):
    """Worker a task is routed to, or "" (anyone) / None (conflict).

    Directed routing (misclaim fix, Worker parity): assigned_worker
    or a legacy required capability "worker:<name>". Judged on the
    designated name itself, never on who declares the label: the
    identity ceiling strips worker:* from declarations, which
    stranded designees while unclamped workers could misclaim.
    """
    names=set()
    assigned=getattr(task,"assigned_worker","") or ""
    if assigned:
        names.add(assigned)
    for c in getattr(task,"required_capabilities",[]) or []:
        if isinstance(c,str) and c.startswith("worker:") and len(c)>7:
            names.add(c[7:])
    if not names:
        return ""
    if len(names)>1:
        return None
    return next(iter(names))

def recover_capabilities(caps):
    """Legacy stored capability labels -> (kept, dropped_count);
    never raises on the request limits."""
    return _normalize_capabilities(caps, recover=True)

LEGACY_CAPABILITY_REASON = "legacy_capability_label"

def legacy_capability_labels(task_or_labels):
    """Stored required-capability labels carrying a lone surrogate.

    Such a label can only come from a pre-normalization database
    row (new ingress normalizes a declared lone surrogate to
    U+FFFD before storage): its identity is the exact old spelling,
    distinct from the U+FFFD spelling. The hubs cannot honour the
    old spelling at claim time -- a fresh declaration of it
    normalizes to U+FFFD, and an identity ceiling is configured in
    the normalized form -- so a task requiring one is blocked from
    claiming (LEGACY_CAPABILITY_REASON) until the owner explicitly
    migrates the stored label, instead of the label being silently
    merged into U+FFFD and claimable by a U+FFFD ceiling that never
    held the old label. Accepts a task or a label list."""
    labels = getattr(task_or_labels, "required_capabilities",
                     task_or_labels) or []
    return [label for label in labels
            if isinstance(label, str) and has_lone_surrogate(label)]

def recover_capability_labels(caps):
    """Legacy gate labels -> exact deduped labels, with no cap/clip.

    Required capabilities (and a recovered worker card's capabilities)
    are an authorization gate, not a new request: truncating the list
    or clipping a label would silently weaken/change what a claim must
    hold. Preserve every stored label so an over-cap legacy task stays
    gated on all of them; new requests still go through
    normalize_capabilities and its 64-label / 128-char limits.

    A stored label carrying a lone surrogate is preserved EXACTLY
    (no strip, no U+FFFD merge): it is a distinct old identity
    (see legacy_capability_labels), and merging it here is what
    let a U+FFFD-only ceiling claim the old task after upgrade.
    A valid surrogate pair is one astral character and still
    normalizes to it; ordinary labels strip/normalize as before.
    """
    if isinstance(caps, str): caps=caps.split(",")
    if not isinstance(caps, (list, tuple, set)): return []
    out=[]; seen=set()
    for c in caps:
        raw=str(c)
        c=raw if has_lone_surrogate(raw) \
            else normalize_lone_surrogates(raw.strip())
        if c and c not in seen: seen.add(c); out.append(c)
    return out

def _stored_capability_set(caps):
    """Capability set of an already-stored card: exact labels, so a
    recovered over-cap card can still satisfy a recovered over-cap
    requirement. Explicit caller-supplied caps stay request-capped."""
    return set(recover_capability_labels(caps))

def normalize_depends_on(depends_on):
    """Validate depends_on -> deduped list of task-id strings.

    Anything else (a bare id string, a number, non-string items) is a
    caller error raised before the task or its idempotency key is stored,
    so a corrected retry with the same key can still create the task.
    """
    if depends_on is None: return []
    if isinstance(depends_on, (list, tuple)) and len(depends_on) > 8192:
        raise ValueError("depends_on capped at 8192 task ids")
    if not isinstance(depends_on, (list, tuple)):
        raise ValueError("depends_on must be a list of task ids")
    out=[]; seen=set()
    for dep in depends_on:
        if not isinstance(dep, str) or not dep.strip():
            raise ValueError("depends_on must be a list of task ids")
        dep=normalize_lone_surrogates(dep.strip())
        if dep not in seen: seen.add(dep); out.append(dep)
    return out

class UpstreamTooLarge(ValueError):
    """Upstream results exceed the claim-envelope cap; web maps to 413.

    Raised BEFORE any lease is saved (claim paths) and at envelope
    construction, so a task whose dependencies' results total more
    than MAX_UPSTREAM_ENVELOPE_BYTES stays pending with no claim_id
    minted instead of being leased and then failing to encode.

    Carries the structured fields both hubs report (Worker parity):
    `code` is always "upstream_too_large", `upstream_limit_bytes` is
    MAX_UPSTREAM_ENVELOPE_BYTES, and `upstream_bytes` is the EXACT
    compact-JSON byte total of the upstream_results object -- the
    metering below never stops early on a path that reports it, so
    it is never a partial lower bound dressed up as the total. It
    is None only when a caller constructs the error without a
    measured size (the web layer then reports null, never a guess).
    """
    code = "upstream_too_large"
    def __init__(self, upstream_bytes=None,
                 upstream_limit_bytes=MAX_UPSTREAM_ENVELOPE_BYTES,
                 message=None):
        if isinstance(upstream_bytes, str) and message is None:
            # Legacy construction UpstreamTooLarge("...message...").
            message, upstream_bytes = upstream_bytes, None
        self.upstream_bytes = upstream_bytes
        self.upstream_limit_bytes = upstream_limit_bytes
        if message is None:
            measured = (f"serialize to {upstream_bytes} bytes, "
                        if upstream_bytes is not None else "")
            message = ("upstream_too_large: upstream results "
                       + measured
                       + f"exceeding the {upstream_limit_bytes} byte "
                         "(4 MiB) claim limit; the task stays pending "
                         "and no lease was saved -- split it or "
                         "recreate it with fewer dependencies / "
                         "smaller upstream results (large output "
                         "belongs in artifacts)")
        super().__init__(message)

def upstream_result_entry(task):
    """One upstream_results entry, shared by the envelope builder and
    the claim-path size check so both measure exactly what ships.
    Normalized here too, so even a directly-mutated/legacy
    parent title/result/artifacts meter and ship as the same
    encodable JS-form value instead of failing UTF-8
    encoding after a lease (a stored 1.0 ships as 1, a
    past-range integer as null -- the metered form)."""
    return normalize_json_value(
        {"title": task.title, "result": task.result,
         "artifacts": list(getattr(task, "artifacts", []) or [])})

def _upstream_contribution_bytes(dep, entry):
    """Exact bytes one `"dep":entry` pair adds to upstream_results,
    including its comma slot: for n>=1 entries the object total is
    1 + sum(contributions) (the {} plus n-1 commas, folded in).
    Metered by the shared JS rule (_metered_json_bytes): an
    upstream result carrying 1.0 meters as the Worker meters it,
    not 2 bytes wider per float."""
    return 1 \
        + _metered_json_bytes(dep, float("inf")) \
        + 1 \
        + _metered_json_bytes(entry, float("inf"))

def _upstream_dep_bytes(dep, task):
    """Contribution bytes for one upstream task id -- the unit
    claim_next caches per scan, so a parent shared by many ready
    candidates is serialized once per claim, not once per
    candidate."""
    return _upstream_contribution_bytes(
        normalize_lone_surrogates(dep), upstream_result_entry(task))

def _upstream_envelope_bytes(upstream_results, stop_over_cap=False):
    """Compact-JSON byte size of the upstream_results object.

    The measure is the shared JS metering rule
    (_metered_json_bytes: compact separators, JS number
    formatting) -- the JSON.stringify byte count the Worker hub
    uses for the same cap. Entries meter one at a time, so
    metering never materializes the whole upstream
    serialization at once (each result is itself capped at
    50 KB on submission).

    stop_over_cap=True is an internal probe for claim_next's skip
    scan: it returns as soon as the running total passes the cap,
    so the value is then only a lower bound proving "oversize" and
    must never be reported as upstream_bytes. Every reporting path
    meters in full (stop_over_cap=False), matching the Worker's
    exact upstream_bytes.
    """
    if not upstream_results:
        return 2  # {}
    total = 1
    for dep, entry in upstream_results.items():
        total += _upstream_contribution_bytes(dep, entry)
        if stop_over_cap and total > MAX_UPSTREAM_ENVELOPE_BYTES:
            return total
    return total

def check_upstream_envelope_size(upstream_results):
    """Exact byte size of upstream_results as compact JSON, or raise
    UpstreamTooLarge (carrying that exact total) past
    MAX_UPSTREAM_ENVELOPE_BYTES."""
    total = _upstream_envelope_bytes(upstream_results)
    if total > MAX_UPSTREAM_ENVELOPE_BYTES:
        raise UpstreamTooLarge(total)
    return total

def repair_depends_on(value):
    """Legacy stored depends_on -> (kept_ids, dropped_count).

    Rows written before validation may mix a valid parent id with junk
    (numbers, nulls). Keep every valid parent so the child stays gated
    until that parent finishes; dropping the whole list would silently
    un-gate it. A bare string id is kept as a single dependency.
    """
    if value is None: return [], 0
    if isinstance(value, str):
        return ([normalize_lone_surrogates(value.strip())], 0) \
            if value.strip() else ([], 1)
    if not isinstance(value, (list, tuple)): return [], 1
    out=[]; seen=set(); dropped=0
    for dep in value:
        if isinstance(dep, str) and dep.strip():
            dep=normalize_lone_surrogates(dep.strip())
            if dep not in seen: seen.add(dep); out.append(dep)
        else:
            dropped+=1
    return out, dropped

@dataclass
class Task:
    title: str
    prompt: str
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    status: TaskStatus = TaskStatus.PENDING
    result: str = ""
    error: str = ""
    retries: int = 0
    created_at: float = field(default_factory=time.time)
    finished_at: float = 0.0
    depends_on: list = field(default_factory=list)
    context: str = ""        # self-contained background for collaborators
    claimed_by: str = ""
    heartbeat_at: float = 0.0
    priority: int = 0  # higher runs first; ties break by created_at
    idempotency_key: str = ""  # same key re-submitted returns this task
    artifacts: list = field(default_factory=list)  # [{name,url}] references
    required_capabilities: list = field(default_factory=list)  # claim needs all
    assigned_worker: str = ""
    attachments: list = field(default_factory=list)
    deadline_at: float = 0.0  # epoch seconds, 0 = no deadline
    deadline_action: str = ""  # "" = mark overdue only; "fail" = auto-fail
    stale_notified: bool = False  # set only on confirmed stale delivery (v0.7.7)
    stale_notify_last_attempt: float = 0.0  # retry throttle
    role: str = "general"          # research/implementation/review/synthesis/...
    expected_output: str = ""      # what a good result looks like
    acceptance: str = ""           # criteria; ok result must attest acceptance_passed
    budget: dict = field(default_factory=dict)  # e.g. {"tokens":..,"seconds":..}
    task_ledger: dict = field(default_factory=default_task_ledger)
    progress_ledger: dict = field(default_factory=default_progress_ledger)
    stall_count: int = 0
    input_request: dict = None     # set while status == input_required
    approved_at: float = None      # owner approval time (envelope auth)
    input_required_count: int = 0  # anti-spam dedup/cooldown state
    input_required_by: str = ""  # supplement authz: who raised it
    input_required_key: str = ""
    input_required_notify_at: float = 0.0
    updated_at: float = field(default_factory=time.time)
    claim_id: str = ""      # nonce of the current claim; stale attempts differ
    created_by: str = ""    # principal that created it (idempotency scope)
    # Legacy marker: the stored row predates created_by (absent/NULL
    # in the DB), as opposed to an explicitly empty creator. Only
    # the create path migrates it, and only to the deployment-mode
    # operator scope (owner/shared/anon) currently authorized to
    # create when that principal replays the idempotency key; it is
    # never indexed under the empty scope and never migrates for a
    # worker identity (workers cannot create tasks).
    created_by_legacy: bool = False
    notified: bool = False  # terminal notification settled: delivered
    # (at-least-once), no channel configured, or none owed (cascade
    # failure). Clear on a done/failed task means genuinely
    # undelivered and recoverable -- archive maintenance refuses it.
    # Pending terminal-notification recovery, SEPARATE from
    # created_by_legacy: set when a pre-identity terminal task is
    # recovered with its notification undelivered, so the executor's
    # claim_id-less result replay can still deliver it exactly once.
    # A create-key replay migrating created_by clears only the
    # legacy marker, never this one; only complete_notification
    # (delivery confirmed) clears it. A fresh claim also clears it:
    # that attempt's notification is a new one.
    notification_recovery_pending: bool = False
    # Channels this attempt's terminal notification already reached
    # (e.g. ["bark"] when telegram failed): a retry skips them
    # instead of re-sending, and `notified` settles only when every
    # configured channel is delivered or no longer configured.
    # Cleared by a fresh claim (that attempt owes a new notice).
    notification_delivered_channels: list = field(default_factory=list)
    # Settled only because NO notification channel was configured:
    # `notified` is set so archiving is not blocked, but nothing was
    # delivered. Distinct from confirmed delivery in the rollback
    # inventory, and explicitly resendable once a channel exists.
    notification_settled_no_channel: bool = False
    # First quota yield for the current pending round (epoch
    # seconds, 0 = not yielded): a low/unknown-quota worker
    # defers to an eligible high-quota worker only within
    # QUOTA_YIELD_WINDOW_SEC of this instant, so a high
    # worker who never actually claims cannot starve the
    # task forever. Persisted with the task; set once (a
    # registration refresh or a repeated yield never extends
    # it) and cleared on claim and on terminal transitions.
    quota_yield_since: float = 0.0
    # Automatic lease-reap count (v0.8.3), independent of business
    # retries; persisted so the reap cap survives restarts.
    reap_count: int = 0
    # Persistence revision: bumped on every attribute assignment
    # (direct mutation included) and on every in-place edit of a
    # container field (the tracked containers above mark their
    # owning task), so the store can tell a changed row from an
    # untouched archived one by (identity, revision) alone --
    # no fingerprint rescan of unmodified archived results on a
    # heartbeat save (see TaskQueue.snapshot). Not part of the
    # task's identity or wire form.
    _revision: int = field(default=0, repr=False, compare=False)

    def __setattr__(self, name, value):
        if name in _CONTAINER_FIELDS:
            value = _track_container(value, self)
        object.__setattr__(self, name, value)
        if name != "_revision":
            object.__setattr__(
                self, "_revision", getattr(self, "_revision", 0) + 1)

    def __deepcopy__(self, memo):
        # Snapshot copies (apply outcome, persistence,
        # notification claim) must be independent of the live
        # task, but a flat 24,000-element result array copies
        # in C loops via _deepcopy_value instead of
        # copy.deepcopy's per-element dispatch.
        copied = copy.copy(self)
        memo[id(self)] = copied
        for name, value in self.__dict__.items():
            object.__setattr__(
                copied, name, _deepcopy_value(value, memo))
        return copied

def _scc_units(order, edges):
    """Strongly connected components of `order` under `edges`.

    A dependency cycle is one atomic unit for archive/unarchive:
    its members can only move together, so both operations group
    candidates into these units first (a self-loop is a unit of
    one). Members keep `order` position; units are sorted by their
    earliest member, which is the candidate priority both
    operations schedule by. Iterative Kosaraju: candidate sets can
    hold MAX_TASKS ids, past any recursion limit.
    """
    nodes=list(order); node_set=set(nodes)
    fwd={n:[m for m in edges.get(n, ()) if m in node_set] for n in nodes}
    rev={n:[] for n in nodes}
    for n, targets in fwd.items():
        for m in targets: rev[m].append(n)
    visited=set(); finish=[]
    for root in nodes:
        if root in visited: continue
        stack=[(root, iter(fwd[root]))]; visited.add(root)
        while stack:
            node, targets=stack[-1]
            advanced=False
            for nxt in targets:
                if nxt not in visited:
                    visited.add(nxt)
                    stack.append((nxt, iter(fwd[nxt])))
                    advanced=True; break
            if not advanced:
                finish.append(node); stack.pop()
    index={n:i for i, n in enumerate(nodes)}
    assigned=set(); units=[]
    for root in reversed(finish):
        if root in assigned: continue
        unit=[]; stack=[root]; assigned.add(root)
        while stack:
            node=stack.pop(); unit.append(node)
            for nxt in rev[node]:
                if nxt not in assigned:
                    assigned.add(nxt); stack.append(nxt)
        units.append(sorted(unit, key=index.__getitem__))
    units.sort(key=lambda unit: index[unit[0]])
    return units

class TaskQueue:
    """Thread-safe task queue with dependency gating, event trace, dedup."""
    def __init__(self):
        self._tasks={}; self._workers={}; self._lock=threading.RLock()
        # Archived terminal tasks (see archive_terminal): out of the
        # active quota/board/claim paths, but retained complete --
        # with their create-idempotency records -- and restorable
        # via unarchive_tasks. get() still finds them so dedup and
        # result replays keep working; all()/counts()/ready() and
        # the MAX_TASKS quota count active tasks only.
        self._archived={}
        self._events=[]; self._event_seq=0
        self._idem={}          # scoped create idempotency_key -> task_id
        # Result keys, insertion-ordered for eviction. Value is the
        # (task_id, worker) attribution bound in the same record, or
        # None for an unattributed legacy bare key: migration of a
        # bare key to scoped form requires that same-record binding,
        # never separate facts (claimed_by, a result event) combined.
        self._processed={}
        self._notification_claims=set()  # in-flight terminal notifications
        # task_id -> "delivered"/"settled" for notifications completed
        # in memory whose persistence is not yet confirmed (the save
        # after the send failed, or has not run). A retry re-saves
        # (补存) these instead of skipping them as already_notified,
        # and only reports the recovery once that commit succeeds.
        # Insertion-ordered; cleared by a confirmed save (store /
        # web persist wrapper), never by the send alone.
        self._notification_unpersisted={}
        # task_id -> [channels] for PARTIAL deliveries: channels
        # that delivered while another configured channel failed,
        # recorded in memory but not yet confirmed saved. Without
        # this, a failed save after a partial send reported an
        # empty persistence_pending, and a restart before any
        # successful save re-sent the delivered channel. The task
        # itself stays un-notified (still owed the failed channel)
        # until complete_notification settles it, which supersedes
        # this tracking with _notification_unpersisted above.
        self._notification_channel_unpersisted={}
        # Collection revisions for change-scoped persistence: the
        # store rewrites workers / processed keys only when these
        # move (a heartbeat touches neither processed keys nor,
        # usually, events), instead of rewriting every row of
        # every table on every save. Events need no counter: the
        # append-only seq fingerprint identifies them.
        self._workers_revision=0
        self._processed_revision=0
        # (task_id, legacy labels) already warned about by an
        # ordinary claim scan: the blocked-legacy event fires once
        # per affected task per process, not on every poll.
        self._legacy_claim_warned=set()

    # ---- event trace (append-only) ----
    def record_event(self, type, task_id="", worker="", detail=None):
        with self._lock:
            self._event_seq+=1
            # Normalize before storage: a lone surrogate in the
            # detail/worker/task_id (e.g. a forged message naming
            # one) must not poison the event trace's save/encoding
            # -- and is preserved as U+FFFD instead of the whole
            # detail being dropped as "unserializable". Numbers
            # store in JS double form (1.0 -> 1, past-range ->
            # null) like every inbound field. A detail that
            # cannot normalize (a container cycle, a non-JSON
            # scalar, colliding keys) takes the same truncated
            # summary the metering failure below produces --
            # never an unbounded walk under the queue lock. A
            # merely shared acyclic container normalizes (and
            # meters) once per occurrence, never refused.
            try:
                detail=normalize_json_value(dict(detail or {}))
            except Exception:
                detail={"truncated":True,
                        "reason":"unserializable detail"}
            type=normalize_lone_surrogates(type) \
                if isinstance(type, str) else type
            task_id=normalize_lone_surrogates(task_id) \
                if isinstance(task_id, str) else task_id
            worker=normalize_lone_surrogates(worker) \
                if isinstance(worker, str) else worker
            try:
                # Shared JS metering rule, exact (the truncated
                # form reports this byte count): a detail
                # carrying 1.0 meters as the Worker meters it.
                size=_metered_json_bytes(detail, float("inf"))
            except Exception:
                detail={"truncated":True,"reason":"unserializable detail"}; size=0
            if size>EVENT_DETAIL_MAX_BYTES:
                keys=list(detail)[:20]
                detail={"truncated":True,"bytes":size,"keys":keys}
                if _metered_json_bytes(detail, float("inf"))>EVENT_DETAIL_MAX_BYTES:
                    detail={"truncated":True,"bytes":size,"key_count":len(keys)}
            ev={"seq":self._event_seq,"ts":time.time(),"type":type,
                "task_id":task_id or "","worker":worker or "","detail":detail}
            self._events.append(ev)
            if len(self._events)>EVENT_LIMIT: del self._events[:len(self._events)-EVENT_LIMIT]
            return dict(ev)
    def events(self, task_id=None, type=None, since=0, limit=100):
        limit=max(1,min(int(limit or 100),1000))
        with self._lock:
            evs=[dict(e) for e in self._events
                 if e["seq"]>int(since or 0)
                 and (not task_id or e["task_id"]==task_id)
                 and (not type or e["type"]==type)]
        return evs[-limit:]
    @staticmethod
    def _slice_events_locked(events, since=0, limit=100):
        limit=max(1,min(int(limit or 100),1000))
        since=max(0,int(since or 0))
        first=events[0]["seq"] if events else 0
        latest=events[-1]["seq"] if events else 0
        gap=bool(since and first and since < first-1)
        evs=[dict(e) for e in events if e["seq"]>since][:limit]
        return {"events":evs,
                "next_cursor":evs[-1]["seq"] if evs else since,
                "latest_seq":latest,"gap":gap,
                "has_more":bool(evs and evs[-1]["seq"]<latest)}
    def events_after(self, since=0, limit=100):
        """Persistent-queue cursor replay (v0.8.1): FIRST `limit`
        events strictly after `since` (events() returns the LAST
        limit, which would skip a backlog). next_cursor advances
        only after handling; gap=True when `since` fell out of
        the retained window (resync from pending, never silently
        miss). Events persist in SQLite across hub restarts."""
        with self._lock:
            return self._slice_events_locked(
                self._events, since, limit)
    def wake_snapshot(self, worker, since=0, limit=100):
        """Cursor + claimable backlog, ONE lock snapshot (no
        torn events/tasks pair): replay after `since` plus
        pending assigned to worker (or unassigned).
        resync_required flags gap/truncated pending: client
        must reconcile pending before advancing cursor."""
        with self._lock:
            snap=self._slice_events_locked(
                self._events, since, limit)
            pending=[{"id":t.id,"title":t.title,
                      "priority":t.priority,
                      "assigned_worker":t.assigned_worker or "",
                      "created_at":t.created_at}
                     for t in self._tasks.values()
                     if t.status==TaskStatus.PENDING
                     and (not t.assigned_worker
                          or t.assigned_worker==worker)]
        pending.sort(key=lambda x:(-x["priority"],
                                   x["created_at"]))
        snap["worker"]=worker
        snap["pending"]=pending[:200]
        snap["pending_total"]=len(pending)
        snap["pending_truncated"]=len(pending)>200
        snap["resync_required"]=bool(
            snap["gap"] or snap["pending_truncated"])
        return snap
    # ---- idempotent messages ----
    def mark_processed(self, key, task_id="", worker="",
                       replace_unverified=False):
        """True if key is new (caller should apply), False if duplicate.

        Keys are scoped by the caller (task+worker+key) and the
        record binds that task+worker attribution alongside the key;
        past the quota the oldest keys evict -- a replay that old is
        stopped by the terminal/claim check instead of the dedup
        record.

        replace_unverified is the scoped-result path after the
        lease and guards have verified: a pre-existing record
        under the scoped-shaped key whose attribution does NOT
        bind this task+worker is a baseline bare key that merely
        has the scoped shape (or binds someone else), never proof
        this result already applied -- the caller applies it and
        this call replaces that record with the verified scoped
        one at the END of the retained window: the result was
        accepted just now, so its dedup record is the newest,
        not however old the mismatched record it displaced was
        (at a full window, keeping the displaced record's
        oldest slot let the very next result evict this
        just-acknowledged key, and its replay then met 409
        instead of the dedup response). Only migrate_
        processed_key -- the same already-accepted result under
        its old bare key -- keeps the original slot. A record
        already bound to this task+worker stays a duplicate
        (False).
        """
        # A key is an identity, never normalized or coerced into
        # another key: a non-string key, or a lone surrogate
        # anywhere in it, is refused (see validate_idempotency_key)
        # instead of merging with the U+FFFD key. A valid pair
        # still normalizes to its astral character, the form the
        # protocol scoped it in.
        validate_idempotency_key(key)
        if not key: return True
        key=normalize_lone_surrogates(key)
        task_id=normalize_lone_surrogates(task_id) \
            if isinstance(task_id, str) else task_id
        worker=normalize_lone_surrogates(worker) \
            if isinstance(worker, str) else worker
        with self._lock:
            if key in self._processed:
                if not (replace_unverified and task_id and worker
                        and self._processed.get(key)
                        != (task_id, worker)):
                    return False
                # Replace the unverified same-shape record and
                # move it to the retained window's end (delete
                # + reinsert): this acceptance is new, however
                # old the displaced record was.
                del self._processed[key]
                self._processed[key]=(task_id, worker)
                self._processed_revision+=1
                return True
            self._processed[key]=(task_id, worker) \
                if task_id and worker else None
            while len(self._processed)>MAX_PROCESSED_KEYS:
                del self._processed[next(iter(self._processed))]
            self._processed_revision+=1
            return True
    def was_processed(self, key):
        # Lookup twin of mark_processed: a non-string or
        # lone-surrogate key was never accepted, so it matches
        # nothing -- in particular not the distinct U+FFFD key it
        # used to normalize/coerce into.
        if not isinstance(key, str) or not key: return False
        if has_lone_surrogate(key): return False
        key=normalize_lone_surrogates(key)
        with self._lock: return key in self._processed
    def processed_attribution(self, key):
        """(task_id, worker) bound in key's own record, or None.

        None means the record is absent or unattributed (a legacy
        bare key): it binds neither task nor executor and must never
        be migrated or used as a global dedup on separate evidence.
        A lone-surrogate key binds nothing (see was_processed).
        """
        if not isinstance(key, str) or not key: return None
        if has_lone_surrogate(key): return None
        key=normalize_lone_surrogates(key)
        with self._lock:
            value=self._processed.get(key)
            if isinstance(value, tuple) and len(value)==2 \
                    and all(isinstance(v, str) and v for v in value):
                return value
            return None
    def migrate_processed_key(self, old, new):
        """Rename a processed key in place, keeping its eviction slot.

        Used only when a pre-scoping bare result key's own record
        binds the task+worker it is migrated for (see
        processed_attribution): the record's age (hence eviction
        order) is the original processing time, not the migration
        time, and its attribution rides along. False when old is
        absent or new already present (nothing renamed). A lone
        surrogate in either key raises, like mark_processed: the
        rename must never land on the U+FFFD key's record.
        """
        validate_idempotency_key(old)
        validate_idempotency_key(new)
        if not old or not new: return False
        old=normalize_lone_surrogates(old)
        new=normalize_lone_surrogates(new)
        with self._lock:
            if old not in self._processed or new in self._processed:
                return False
            self._processed = {
                (new if k == old else k): v
                for k, v in self._processed.items()}
            self._processed_revision+=1
            return True

    def add(self, title, prompt, depends_on=None, context="", priority=0,
            description="",
            idempotency_key="", artifacts=None, required_capabilities=None,
            role="general", expected_output="", acceptance="", budget=None,
            task_ledger=None, progress_ledger=None, stall_count=0,
            input_request=None, created_by="", assigned_worker="", attachments=None, target_worker=None, designated_worker=None, assignee=None, deadline_at=0, deadline_seconds=None, deadline_action=""):
        # The key is an identity, not text: a non-string key, or a
        # lone surrogate in it, is refused before any dedup lookup,
        # never coerced/normalized into the distinct U+FFFD key
        # (which would return that key's task and swallow this
        # create). Missing/null is no key; a valid pair still
        # normalizes to its astral character below.
        validate_idempotency_key(idempotency_key)
        key=normalize_lone_surrogates(idempotency_key) \
            if idempotency_key else ""
        # No length check yet: a stored legacy key may exceed the
        # current 256-char limit, and an authorized replay of that
        # exact key must return the original task (below). The
        # limit binds only a key that matches nothing stored --
        # i.e. a genuinely new key -- which is refused there.
        # Type/length validation before storing anything: a numeric title
        # used to poison the board (html.escape 500 forever), priority
        # 1e999 crashed, unbounded priority starved every other task.
        # Every envelope text field is normalized before storage
        # (lone surrogates -> U+FFFD, valid pairs -> astral), and
        # the length/required checks judge the stored form: a raw
        # surrogate title/prompt/context/role/... would otherwise
        # fail the SQLite save and every envelope encoding, the
        # same poisoning as heartbeat next_action.
        cleaned={}
        for fname, value, cap in (("title", title, 500), ("prompt", prompt, 200000),
                                  ("description", description, 200000),
                                  ("context", context, MAX_CONTEXT_CHARS),
                                  ("role", role, 64),
                                  ("expected_output", expected_output, 10000),
                                  ("acceptance", acceptance, 10000)):
            if value is not None and not isinstance(value, str):
                raise ValueError(f"{fname} must be a string")
            value=normalize_lone_surrogates(value) \
                if isinstance(value, str) else value
            if value and len(value) > cap:
                raise ValueError(f"{fname} exceeds {cap} characters")
            cleaned[fname]=value
        title, prompt, context = (cleaned["title"], cleaned["prompt"],
                                  cleaned["context"])
        role, expected_output, acceptance = (
            cleaned["role"], cleaned["expected_output"],
            cleaned["acceptance"])
        if not str(title or "").strip():
            raise ValueError("title is required")
        # description alias (Worker parity): fold into prompt, or
        # into context when prompt is already given; never drop it
        # silently and never store an empty-prompt envelope.
        description = cleaned["description"]
        if str(description or "").strip():
            if not str(prompt or "").strip():
                prompt = description
            elif description.strip() != prompt.strip():
                context = (f"{description}\n\n{context}"
                           if context else description)
        if isinstance(priority, bool) or not isinstance(priority, (int, float)) \
                or (isinstance(priority, float) and not math.isfinite(priority)):
            raise ValueError("priority must be a finite number")
        priority = max(PRIORITY_MIN, min(PRIORITY_MAX, int(priority)))
        try:
            stall_count = int(stall_count or 0)
        except (TypeError, ValueError, OverflowError):
            raise ValueError("stall_count must be an integer")
        if not 0 <= stall_count <= 9223372036854775807:
            # The SQLite INTEGER column cannot bind past this;
            # refuse at ingress instead of after the create
            # (and its idempotency key) has committed.
            raise ValueError("stall_count out of range")
        # Validate/normalize every field before storing anything: a bad
        # depends_on (or ledger/budget) must not leave a task or consume
        # the idempotency key, so a corrected retry can still create it.
        # Directed dispatch: empty/missing = anyone may claim; a
        # non-empty value must be a registrable worker name, refused
        # before storage so a bad value consumes no idempotency key.
        if target_worker is not None:
            assigned_worker = target_worker
        if assigned_worker is None:
            assigned_worker = ""
        if not isinstance(assigned_worker, str) or (
                assigned_worker and not valid_worker_name(assigned_worker)):
            raise ValueError("assigned_worker must be a valid worker name")
        # assignee: Beads/GitHub-style spelling of the same field.
        if assignee is not None:
            if not isinstance(assignee, str) or (
                    assignee and not valid_worker_name(assignee)):
                raise ValueError("assignee must be a valid worker name")
            if assigned_worker and assignee \
                    and assigned_worker != assignee:
                raise ValueError("assigned_worker and assignee disagree")
            if assignee:
                assigned_worker = assignee
        # designated_worker: third spelling of the routing field;
        # ignoring it made the task claimable by anyone.
        if designated_worker is not None:
            if not isinstance(designated_worker, str) or (
                    designated_worker
                    and not valid_worker_name(designated_worker)):
                raise ValueError(
                    "designated_worker must be a valid worker name")
            if assigned_worker and designated_worker \
                    and assigned_worker != designated_worker:
                raise ValueError("assigned_worker and "
                                 "designated_worker disagree")
            if designated_worker:
                assigned_worker = designated_worker
        # Legacy required_capabilities=["worker:<name>"] folds into
        # assigned_worker hard routing at create (Worker parity).
        _req = required_capabilities
        if isinstance(_req, str):
            _req = _req.split(",")
        if isinstance(_req, (list, tuple)):
            _routed = {str(c).strip()[7:] for c in _req
                       if str(c).strip().startswith("worker:")}
            if any(not valid_worker_name(n) for n in _routed):
                raise ValueError("worker:<name> capability must "
                                 "name a valid worker")
            if len(_routed) > 1:
                raise ValueError("multiple worker:<name> "
                                 "capabilities designate "
                                 "different workers")
            if _routed:
                _name = next(iter(_routed))
                if assigned_worker and assigned_worker != _name:
                    raise ValueError("assigned_worker disagrees "
                                     "with worker:<name> capability")
                assigned_worker = _name
        deps=normalize_depends_on(depends_on)
        fields=dict(depends_on=deps, context=context or "", priority=priority,
               idempotency_key=key, artifacts=normalize_artifacts(artifacts),
               required_capabilities=normalize_capabilities(required_capabilities),
               role=str(role or "general"), expected_output=str(expected_output or ""),
               acceptance=str(acceptance or ""), budget=normalize_budget(budget),
               task_ledger=normalize_ledger(task_ledger, default_task_ledger),
               progress_ledger=normalize_ledger(progress_ledger, default_progress_ledger),
               stall_count=stall_count, assigned_worker=assigned_worker, attachments=normalize_attachments(attachments),
               deadline_at=(float(deadline_at) if type(deadline_at) in (int,float) and deadline_at else (time.time()+float(deadline_seconds) if type(deadline_seconds) in (int,float) and deadline_seconds else 0.0)),
               deadline_action=deadline_action if deadline_action in ("","fail") else "",
               created_by=normalize_lone_surrogates(_js_string(created_by or "")),
               input_request=normalize_json_value(input_request)
               if isinstance(input_request, dict) else None)
        # Idempotency keys are scoped to the creating principal: another
        # creator reusing/guessing the same key gets its own task, never
        # this task's envelope, and cannot pre-claim the key. The one
        # controlled exception is the operator scope across an
        # auth-mode change: a legacy task with the absent-created_by
        # marker (or one created under another operator scope,
        # owner/shared/anon) migrates to the principal currently
        # authorized to create in this deployment mode -- "shared"
        # in shared-token mode, "owner" in owner/identity mode,
        # "anon" in loopback no-auth mode (the web hub derives
        # created_by from the authenticated principal and only lets
        # that operator reach this path; a worker identity is
        # refused creation before it) -- when it replays the key, so
        # a mode change never duplicates the task. An explicitly
        # empty creator is not the legacy marker and never migrates.
        creator = fields['created_by']
        scoped = f"{creator}\0{key}" if key else ""
        with self._lock:
            if scoped:
                # Match a stored key FIRST (active or archived --
                # archiving preserves the idempotency record, so a
                # replay still returns the original instead of
                # creating a duplicate), however long that stored
                # legacy key is. Authorization is unchanged: the
                # match is scoped to this creator, or the controlled
                # operator-scope migration; anyone else matches
                # nothing and falls through to the new-key limit.
                existing=self.get_by_idempotency_key(scoped)
                migrated=False
                if existing is None and creator in ("owner", "shared", "anon"):
                    for cand in list(self._tasks.values()) \
                            + list(self._archived.values()):
                        if cand.idempotency_key == key and (
                                getattr(cand, "created_by_legacy", False)
                                or cand.created_by in ("owner", "shared", "anon")):
                            existing=cand; migrated=True; break
                if existing is not None:
                    if migrated:
                        old_scope=f"{existing.created_by}\0{key}"
                        if self._idem.get(old_scope) == existing.id:
                            del self._idem[old_scope]
                        existing.created_by=creator
                        existing.created_by_legacy=False
                        # notification_recovery_pending is NOT
                        # cleared here: creator migration must not
                        # lose an undelivered terminal notification.
                        self._idem[scoped]=existing.id
                    self.record_event(
                        "task_deduplicated", existing.id,
                        detail={"deduplicated":True,
                                **({"migrated_creator":creator}
                                   if migrated else {})})
                    return existing
            # After dedup replay (Worker parity): refuse a new
            # empty envelope without consuming the key.
            if not str(prompt or "").strip():
                raise ValueError("prompt is required "
                                 "(description is accepted as an alias)")
            if context and len(context) > MAX_CONTEXT_CHARS:
                raise ValueError(
                    f"context exceeds {MAX_CONTEXT_CHARS} characters")
            if len(key) > 256: raise ValueError("idempotency_key too long")
            # A dependency on an archived task can never be claimed
            # (claim paths search the active set only), so accepting
            # it would strand the new task pending until someone
            # happens to restore the parent. Refuse up front --
            # before the task or its idempotency key is stored, so
            # the corrected retry after restoring works -- and say
            # how to fix it. (A replay above still returns the
            # original task; only new creation is refused. Worker
            # parity.)
            for dep in deps:
                if dep in self._archived:
                    raise ValueError(
                        f"depends_on references archived task {dep}; "
                        "restore it first (unarchive) before creating "
                        "a dependent task")
            if len(self._tasks) >= MAX_TASKS:
                raise ValueError("task quota exceeded")
            t=Task(title=title,prompt=prompt or "",**fields)
            while t.id in self._tasks:  # full UUID; collision never overwrites
                t.id=uuid.uuid4().hex
            t.updated_at=t.created_at
            self._tasks[t.id]=t
            if scoped: self._idem[scoped]=t.id
            self.record_event("task_created", t.id,
                              detail={"title":t.title,"priority":t.priority,
                                      "depends_on":list(t.depends_on),
                                      "created_by":t.created_by})
            return t
    def get_by_idempotency_key(self, key):
        # Lookup only: a non-string or lone-surrogate key was never
        # accepted as a create key, so it matches nothing -- not
        # the distinct U+FFFD key it used to coerce/normalize into
        # (see was_processed).
        if not isinstance(key, str) or not key: return None
        if has_lone_surrogate(key): return None
        with self._lock:
            tid=self._idem.get(normalize_lone_surrogates(key))
            if not tid: return None
            return self._tasks.get(tid) or self._archived.get(tid)
    def get(self, tid):
        """Active or archived task by id (archived tasks stay
        addressable for dedup/replay; claim/board paths exclude
        them -- see archive_terminal)."""
        with self._lock:
            return self._tasks.get(tid) or self._archived.get(tid)
    def get_archived(self, tid):
        with self._lock: return self._archived.get(tid)
    def all(self):
        with self._lock: return list(self._tasks.values())
    def archived(self):
        with self._lock: return list(self._archived.values())
    def ready(self, capabilities=None):
        """Pending tasks whose dependencies are done.

        capabilities=None: no capability filter (dispatcher / board).
        Otherwise only tasks whose required_capabilities are all held.
        A task requiring a legacy lone-surrogate label is never
        ready: it is blocked pending owner migration of the label
        (see legacy_capability_labels), on every claim path.
        """
        caps=None if capabilities is None else set(normalize_capabilities(capabilities))
        with self._lock: return self._ready_locked(caps)
    def _ready_locked(self, caps, include_legacy=False):
        ready=[t for t in self._tasks.values() if t.status==TaskStatus.PENDING
                and str(getattr(t,"prompt","") or "").strip()
                and (include_legacy
                     or not legacy_capability_labels(t))
                and all(self._tasks.get(d) and self._tasks[d].status==TaskStatus.DONE
                        for d in (t.depends_on or []))
                and (caps is None or set(getattr(t,"required_capabilities",[]) or [])<=caps)]
        return sorted(ready, key=lambda t: (-t.priority, t.created_at))
    def counts(self):
        with self._lock:
            c={s.value:0 for s in TaskStatus}
            for t in self._tasks.values(): c[t.status.value]+=1
            return c
    def _active_count_locked(self, name):
        return sum(1 for t in self._tasks.values()
                   if t.status==TaskStatus.RUNNING and t.claimed_by==name)
    def _active_counts_locked(self):
        """Running-task count per worker, ONE scan for a whole claim:
        the claimant's own capacity check and every quota-yield
        candidate share it instead of rescanning all tasks per
        candidate per ready task."""
        counts={}
        for t in self._tasks.values():
            if t.status==TaskStatus.RUNNING and t.claimed_by:
                counts[t.claimed_by]=counts.get(t.claimed_by,0)+1
        return counts
    def _max_concurrency_locked(self, name):
        w=self._workers.get(name) or {}
        # Owner board edit wins over card/identity/request values.
        owner=w.get("max_concurrency_owner")
        if type(owner) is int and 1<=owner<=32:
            return floor_concurrency(owner)
        value=w.get("max_concurrency",DEFAULT_MAX_CONCURRENCY)
        return floor_concurrency(value) \
            if type(value) is int and 1<=value<=32 \
            else DEFAULT_MAX_CONCURRENCY
    def _has_owner_concurrency_locked(self, name):
        owner=(self._workers.get(name) or {}).get(
            "max_concurrency_owner")
        return type(owner) is int and 1<=owner<=32
    def _claim_locked(self, t, worker):
        # Sanitize the ledger BEFORE minting the lease: a stored
        # object whose keys collide after normalization is refused
        # with the task still pending, never stranded running
        # under a claim_id the caller never received.
        ledger=sanitize_text_value(
            {**default_progress_ledger(),
             **t.progress_ledger,"stalled":False}) \
            if isinstance(getattr(t,"progress_ledger",None),dict) \
            else None
        t.status=TaskStatus.RUNNING; t.claimed_by=worker
        t.quota_yield_since=0.0  # claimed: the yield round ends
        t.claim_id=uuid.uuid4().hex; t.notified=False
        t.notification_recovery_pending=False  # new attempt, new notice
        t.notification_delivered_channels=[]  # ...owed on every channel
        t.notification_settled_no_channel=False
        self._notification_unpersisted.pop(t.id, None)
        self._notification_channel_unpersisted.pop(t.id, None)
        t.heartbeat_at=t.updated_at=time.time()
        if ledger is not None:
            t.progress_ledger=ledger
        self.record_event("task_claimed",t.id,worker=worker)
    def _upstream_total_locked(self, t, cache=None, stop_over_cap=False):
        """Exact upstream_results byte total for t, from per-dep
        contribution bytes.

        `cache` is one claim scan's {dep_id: contribution} map:
        a parent shared by many ready candidates is serialized
        ONCE per scan and every later candidate just sums cached
        integers -- the scan never assembles an upstream dict or
        envelope for a candidate it has not selected. The cache
        lives only for the scan, under the queue lock, so no
        parent can change between metering and selection.
        stop_over_cap returns as soon as the running total passes
        the cap (a lower bound proving oversize, never reported);
        deps past that point are not serialized until some
        candidate (or the exact first-candidate total) needs them.
        Only active dependencies count, matching the claim gate,
        deduped exactly as the envelope's upstream_results object.
        """
        deps=[dep for dep in dict.fromkeys(t.depends_on or [])
              if dep in self._tasks]
        if not deps:
            return 2  # {}
        total=1
        for dep in deps:
            contribution=cache.get(dep) if cache is not None else None
            if contribution is None:
                contribution=_upstream_dep_bytes(dep, self._tasks[dep])
                if cache is not None:
                    cache[dep]=contribution
            total+=contribution
            if stop_over_cap and total > MAX_UPSTREAM_ENVELOPE_BYTES:
                return total
        return total
    def _check_upstream_locked(self, t, worker, cache=None):
        """Refuse a fresh claim whose upstream envelope is oversize.

        Runs inside the claim critical section, before _claim_locked
        mints the lease: an oversize dependency set raises
        UpstreamTooLarge with the task still pending and no claim_id
        created, instead of leasing first and failing while encoding
        the envelope (which stranded the task running with the
        client never receiving the lease). The total is metered in
        full (exact upstream_bytes), reusing the scan cache when
        claim_next already measured some of these parents.
        """
        total=self._upstream_total_locked(t, cache=cache)
        if total > MAX_UPSTREAM_ENVELOPE_BYTES:
            e=UpstreamTooLarge(total)
            self.record_event(
                "task_claim_rejected", t.id, worker=worker,
                detail={"reason": "upstream_too_large",
                        "upstream_bytes": e.upstream_bytes,
                        "limit_bytes": MAX_UPSTREAM_ENVELOPE_BYTES})
            raise e
    def _upstream_oversize_locked(self, t, cache=None):
        """True when t's upstream envelope exceeds the cap.

        Early-stopping probe for claim_next's skip scan: it proves
        oversize without metering (or reporting) the full total of
        every skipped candidate on every poll, reusing the scan's
        per-parent byte cache. No event and no lease: a skipped
        candidate stays pending exactly as found.
        """
        return self._upstream_total_locked(
            t, cache=cache, stop_over_cap=True) \
            > MAX_UPSTREAM_ENVELOPE_BYTES
    def rollback_claim(self, tid, worker, claim_id):
        """Undo exactly the lease (tid, worker, claim_id) -> pending.

        For a claim whose envelope could not be encoded/delivered
        after claim_next returned it: the task goes back to pending
        with no claim_id instead of staying running under a lease
        the client never received. A lease that has since moved on
        (re-claimed, canceled, completed) is left untouched.
        """
        with self._lock:
            t=self._tasks.get(tid)
            if t is None or t.status!=TaskStatus.RUNNING \
                    or t.claimed_by!=worker or not claim_id \
                    or getattr(t,"claim_id","")!=claim_id:
                return False
            t.status=TaskStatus.PENDING; t.claimed_by=""
            t.heartbeat_at=0.0; t.claim_id=""; t.updated_at=time.time()
            self.record_event(
                "task_claim_rejected", t.id, worker=worker,
                detail={"reason": "upstream_too_large",
                        "limit_bytes": MAX_UPSTREAM_ENVELOPE_BYTES,
                        "lease_rolled_back": True})
            return True
    def claim_task(self, tid, worker, capabilities=None, max_concurrency=None,
                   weekly_free_quota_percent=None,
                   weekly_free_quota_resets_at=None,
                   identity_limits=None):
        """Atomically claim one task by id (direct claim message).

        capabilities=None means "use the registered capability card";
        an explicit value (even []) overrides it. Enforces required
        capabilities and the worker's max_concurrency in the same
        critical section as the status change. max_concurrency is an
        additional caller/identity ceiling: the effective limit is
        min(registered card, max_concurrency), so it can only tighten
        the card, never raise it, and a lower caller value is kept.
        Returns (task|None, holds_claim, rejection_reason|None); a
        rejection leaves the task untouched and records
        task_claim_rejected. Re-claiming a task already running under
        this worker is idempotent -- same claim_id, same status --
        but a quota report riding on it still updates the card (the
        worker's freshest report must not be dropped just because
        the claim itself was a replay). identity_limits, when given,
        is the CURRENT identity configuration ({name: {capabilities,
        max_concurrency}}) quota yielding may defer to; None means
        no identity configuration (registered cards decide). A fresh
        claim whose upstream envelope exceeds
        MAX_UPSTREAM_ENVELOPE_BYTES raises UpstreamTooLarge before
        any lease is saved (task stays pending, no claim_id minted).
        """
        if max_concurrency is not None and (
                type(max_concurrency) is not int
                or not 1 <= max_concurrency <= 32):
            raise ValueError("max_concurrency must be between 1 and 32")
        (weekly_free_quota_percent,
         weekly_free_quota_resets_at) = validate_weekly_quota(
            weekly_free_quota_percent,
            weekly_free_quota_resets_at)
        with self._lock:
            t=self._tasks.get(tid)
            if t is None:
                archived=self._archived.get(tid)
                if archived is not None:  # retained, never claimable
                    self.record_event("task_claim_rejected",tid,
                                      worker=worker if isinstance(worker,str) else "",
                                      detail={"reason":"archived"})
                    return archived,False,"archived"
                return None,False,None
            if not worker:
                self.record_event("task_claim_rejected",t.id,
                                  detail={"reason":"worker_required"})
                return t,False,"worker_required"
            if not valid_worker_name(worker):
                # Same name rule as register_worker, enforced at claim
                # time too: a claim under an unregistrable name would
                # hold the task with no card and no quota accounting.
                self.record_event(
                    "task_claim_rejected",t.id,
                    worker=worker if isinstance(worker,str) else "",
                    detail={"reason":"invalid_worker_name"})
                return t,False,"invalid_worker_name"
            if capabilities is None:
                card=self._workers.get(worker) or {}
                caps=_stored_capability_set(card.get("capabilities"))
            else:
                caps=set(normalize_capabilities(
                    capabilities,
                    trusted_ceiling=_ceiling_bound_capabilities(
                        capabilities, worker, identity_limits)))
            required=set(getattr(t,"required_capabilities",[]) or [])
            legacy=legacy_capability_labels(t)
            if legacy:
                # Old lone-surrogate label identity: never merged
                # into U+FFFD, so a U+FFFD ceiling/declaration (or
                # even a recovered exact-spelling card) cannot
                # claim this task until the owner migrates the
                # stored label. Explicit reason + event, task and
                # lease untouched -- including a same-name replay
                # of a lease already running: the refusal must not
                # hand the existing claim_id to a successor
                # (Worker parity).
                self.record_event(
                    "task_claim_rejected",t.id,worker=worker,
                    detail={"reason":LEGACY_CAPABILITY_REASON,
                            "legacy_capability_labels":len(legacy),
                            "migration_required":True})
                return t,False,LEGACY_CAPABILITY_REASON
            if not str(getattr(t,"prompt","") or "").strip():
                self.record_event("task_claim_rejected",t.id,worker=worker,
                                  detail={"reason":"empty_prompt"})
                return t,False,"empty_prompt"
            assigned=designated_worker(t)
            if assigned is None or (assigned and assigned!=worker):
                # Directed dispatch: never hand the lease (or an
                # existing claim_id) to a non-designee, whatever
                # capability labels they declare.
                self.record_event("task_claim_rejected",t.id,worker=worker,
                                  detail={"reason":"assigned_worker",
                                          "assigned_worker":assigned or ""})
                return t,False,"assigned_worker"
            if not required<=caps|{f"worker:{worker}"}:
                self.record_event("task_claim_rejected",t.id,worker=worker,
                                  detail={"required_capabilities":sorted(required)})
                return t,False,"capabilities"
            if t.status==TaskStatus.RUNNING and t.claimed_by==worker:
                # Idempotent replay: refresh the quota report only;
                # claim_id/status/heartbeat are untouched and no
                # concurrency or yield re-check can revoke the hold.
                self._update_quota_locked(
                    worker, weekly_free_quota_percent,
                    weekly_free_quota_resets_at)
                return t,True,None
            if t.status!=TaskStatus.PENDING:
                return t,False,None
            # Direct claim obeys the same dependency gate as claim_next:
            # every parent must be done before this task may run.
            if not all(self._tasks.get(d) and
                       self._tasks[d].status==TaskStatus.DONE
                       for d in (t.depends_on or [])):
                self.record_event("task_claim_rejected",t.id,worker=worker,
                                  detail={"reason":"dependencies_unmet",
                                          "depends_on":list(t.depends_on or [])})
                return t,False,"dependencies_unmet"
            limit=self._max_concurrency_locked(worker)
            if max_concurrency is not None and \
                    not self._has_owner_concurrency_locked(worker):
                limit=min(limit, floor_concurrency(max_concurrency))
            counts=self._active_counts_locked()
            if counts.get(worker,0)>=limit:
                self.record_event("task_claim_rejected",t.id,worker=worker,
                                  detail={"reason":"max_concurrency"})
                return t,False,"max_concurrency"
            self._update_quota_locked(worker, weekly_free_quota_percent,
                                      weekly_free_quota_resets_at)
            reason=self._quota_yield_reason_locked(
                worker, t,
                self._quota_yield_context_locked(
                    worker, identity_limits, counts))
            if reason:
                self.record_event("task_claim_rejected",t.id,worker=worker,
                                  detail={"reason":reason})
                return t,False,reason
            # Capacity gate last, still before the lease: a claim
            # that would otherwise succeed fails explicitly (413 at
            # the web hub) instead of leasing an unencodable task.
            self._check_upstream_locked(t, worker)
            self._claim_locked(t,worker)
            return t,True,None
    def claim_next(self, worker, capabilities=None, max_concurrency=None,
                   weekly_free_quota_percent=None,
                   weekly_free_quota_resets_at=None,
                   identity_limits=None):
        """Atomically claim the next ready task for a worker, or None.

        Capacity check, task selection and the status change happen in
        one critical section, so concurrent claims by the same worker
        can never exceed the effective limit. capabilities=None uses
        the registered card; an explicit value overrides it.
        max_concurrency is a per-request ceiling only: the effective
        limit is min(registered card, max_concurrency) computed
        inside the lock, so a claim request can tighten the card for
        this claim but can never raise it (the web hub folds any
        identity ceiling into this value before calling). Omitting it
        uses the registered card limit alone. The card itself is
        never rewritten here -- only register_worker changes it.
        identity_limits is the current identity configuration quota
        yielding may defer to (see claim_task). A ready candidate
        whose upstream envelope exceeds MAX_UPSTREAM_ENVELOPE_BYTES
        is SKIPPED (stays pending, no lease, no per-poll event) and
        the scan continues in the original ready order to the first
        claimable task, so one oversize task cannot starve every
        later task behind it; only when every candidate this worker
        could otherwise take is oversize does claim_next raise
        UpstreamTooLarge (exact-metered on the first such candidate)
        before any lease is saved. Direct claim_task still refuses
        the named oversize task itself. A task requiring a legacy
        lone-surrogate capability label is likewise skipped (never
        claimed by a U+FFFD ceiling/declaration, nor by a recovered
        exact-spelling card) pending owner migration of the label,
        with one aggregated skip event when another task is claimed
        and one warned rejection event per affected task when
        nothing else is claimable; it never starves later work.
        """
        if max_concurrency is not None and (
                type(max_concurrency) is not int
                or not 1 <= max_concurrency <= 32):
            raise ValueError("max_concurrency must be between 1 and 32")
        (weekly_free_quota_percent,
         weekly_free_quota_resets_at) = validate_weekly_quota(
            weekly_free_quota_percent,
            weekly_free_quota_resets_at)
        with self._lock:
            if not valid_worker_name(worker): return None
            if capabilities is None:
                card=self._workers.get(worker) or {}
                caps=_stored_capability_set(card.get("capabilities"))
            else:
                caps=set(normalize_capabilities(
                    capabilities,
                    trusted_ceiling=_ceiling_bound_capabilities(
                        capabilities, worker, identity_limits)))
            limit=self._max_concurrency_locked(worker)
            if max_concurrency is not None and \
                    not self._has_owner_concurrency_locked(worker):
                limit=min(limit, floor_concurrency(max_concurrency))
            counts=self._active_counts_locked()
            if counts.get(worker,0)>=limit:
                return None
            self._update_quota_locked(worker, weekly_free_quota_percent,
                                      weekly_free_quota_resets_at)
            # One yield context for the whole claim: eligible
            # high-quota candidates and the running counts are
            # computed once, not per ready task / per candidate.
            context=self._quota_yield_context_locked(
                worker, identity_limits, counts)
            # Quota-first dispatch: skip tasks a fresh high-quota
            # collaborator can take (they poll within minutes), but
            # still claim tasks only this worker is eligible for.
            # Oversize-upstream candidates are skipped the same way
            # (Worker parity): the scan keeps the original ready
            # order and takes the first candidate that fits, so a
            # stuck oversize task never blocks later ready work.
            # Skipping records no lease and no per-candidate event --
            # polling workers would otherwise flood the trace with
            # the same rejection every few seconds; one aggregated
            # event per claim that skipped anything (and the 413
            # event below when nothing fits) keeps it auditable.
            first_oversize = None
            skipped_oversize = 0
            first_legacy = None
            skipped_legacy = 0
            # One per-parent byte cache for the whole scan: shared
            # upstream results serialize once per claim however
            # many candidates depend on them, candidates are
            # judged by summing cached integers, and the envelope
            # itself is assembled only for the selected task
            # (by the caller, after this returns it).
            upstream_cache = {}
            # Legacy-labelled candidates ride the scan (capability
            # filtering done here) so a worker who could have taken
            # the task but for the old label spelling gets the
            # explicit blocked event below instead of a silent
            # no-work poll; they are never claimed.
            for t in self._ready_locked(None, include_legacy=True):
                assigned=designated_worker(t)
                if assigned is None or (assigned and assigned!=worker):
                    continue  # directed to another worker; silent skip
                required=set(
                    getattr(t, "required_capabilities", []) or [])
                legacy=legacy_capability_labels(t)
                if legacy:
                    normalized={normalize_lone_surrogates(label)
                                for label in required}
                    if (required<=caps or normalized<=caps) \
                            and not self._quota_yield_reason_locked(
                                worker, t, context):
                        if first_legacy is None:
                            first_legacy = t
                        skipped_legacy += 1
                    continue
                if not required<=caps|{f"worker:{worker}"}:
                    continue
                if self._quota_yield_reason_locked(worker, t, context):
                    continue
                if self._upstream_oversize_locked(t, upstream_cache):
                    if first_oversize is None:
                        first_oversize = t
                    skipped_oversize += 1
                    continue
                if skipped_oversize:
                    self.record_event(
                        "task_claim_skipped", first_oversize.id,
                        worker=worker,
                        detail={"reason": "upstream_too_large",
                                "skipped_candidates": skipped_oversize,
                                "claimed_task_id": t.id,
                                "limit_bytes":
                                    MAX_UPSTREAM_ENVELOPE_BYTES})
                if skipped_legacy:
                    self.record_event(
                        "task_claim_skipped", first_legacy.id,
                        worker=worker,
                        detail={"reason": LEGACY_CAPABILITY_REASON,
                                "skipped_candidates": skipped_legacy,
                                "claimed_task_id": t.id,
                                "migration_required": True})
                self._claim_locked(t,worker)
                return t
            if skipped_legacy:
                # Nothing claimable, and this worker could have
                # taken the legacy-labelled task but for the old
                # spelling: one explicit rejection event per
                # affected task per process (polls stay quiet
                # after that), so the owner sees the migration
                # blocker instead of a silent 204 forever.
                warn_key=(first_legacy.id,
                          tuple(sorted(
                              legacy_capability_labels(first_legacy))))
                if warn_key not in self._legacy_claim_warned:
                    self._legacy_claim_warned.add(warn_key)
                    self.record_event(
                        "task_claim_rejected", first_legacy.id,
                        worker=worker,
                        detail={"reason": LEGACY_CAPABILITY_REASON,
                                "skipped_candidates": skipped_legacy,
                                "migration_required": True})
            if first_oversize is not None:
                # Every candidate this worker could otherwise take
                # is oversize: refuse explicitly (413 at the web
                # hub) instead of a silent 204, exact-metering the
                # first such candidate for the structured response.
                # _check_upstream_locked records the rejection event
                # and raises before any lease is saved. It reuses
                # the scan cache, serializing only the first
                # candidate's parents the early-stopping probe had
                # not needed yet, for its exact total.
                self._check_upstream_locked(
                    first_oversize, worker, cache=upstream_cache)
                # Unreachable under the lock (the probe just proved
                # oversize); if it ever fit, claim it rather than
                # dropping a claimable task on the floor.
                self._claim_locked(first_oversize, worker)
                return first_oversize
            return None
    @staticmethod
    def _container_fingerprint(task):
        """Structural fingerprint of a task's container fields.

        Attribute assignment bumps Task._revision, but an in-place
        container edit (artifacts.append, ledger plan append, a
        nested key assignment) does not. The fingerprint -- the
        container structure with scalar/string leaves held by
        reference, each tagged with its persisted type
        (_typed_leaf_token: a nested 1 -> True or 1 -> 1.0 edit
        changes the stored JSON, so it must change the
        fingerprint, where ordinary equality merged them) --
        lets persistence detect those edits by identity-shortcut
        equality, without scanning any body text. Node-capped
        per task so a pathological ledger
        cannot make every heartbeat walk it whole in Python;
        past the cap the WHOLE container rides as a
        _DeepContainerSnapshot instead of a truncated prefix:
        the committed fingerprint holds an independent deep
        copy of it, and the next save compares the live
        container against that copy, so an in-place edit past
        the cap (replacing the last of 256 plan items, same
        length, no revision bump) is still detected and
        written, while an unchanged container compares by
        element identity without scanning its text and the
        unchanged task body is still skipped entirely.
        Captured under the queue lock with the snapshot, so a
        mutation landing during the save still differs from
        it on the next save.
        """
        budget=[256]
        def walk(value, seen):
            budget[0]-=1
            if isinstance(value, dict):
                if id(value) in seen:
                    return ("cycle", id(value))
                if budget[0]<=0:
                    return ("deep", _DeepContainerSnapshot(value))
                seen=seen | {id(value)}
                items=[]
                for key, item in value.items():
                    if budget[0]<=0:
                        return ("deep",
                                _DeepContainerSnapshot(value))
                    # Keys by persisted type too: {1: ..} and
                    # {True: ..} store under different JSON
                    # keys ("1" vs "true") though the Python
                    # keys compare and hash equal.
                    key_token=walk(key, seen) \
                        if isinstance(key, (tuple, frozenset)) \
                        else _typed_leaf_token(key)
                    items.append((key_token, walk(item, seen)))
                return ("dict", tuple(items))
            if isinstance(value, (list, tuple)):
                if id(value) in seen:
                    return ("cycle", id(value))
                if budget[0]<=0:
                    return ("deep", _DeepContainerSnapshot(value))
                seen=seen | {id(value)}
                items=[]
                for item in value:
                    if budget[0]<=0:
                        return ("deep",
                                _DeepContainerSnapshot(value))
                    items.append(walk(item, seen))
                return ("list", tuple(items))
            if isinstance(value, (set, frozenset)):
                if budget[0]<=0:
                    return ("deep", _DeepContainerSnapshot(value))
                return ("set", frozenset(
                    walk(item, seen) for item in value))
            return _typed_leaf_token(value)
        fields = tuple(walk(getattr(task, name, None), frozenset())
                       for name in ("depends_on", "artifacts",
                                    "required_capabilities", "budget",
                                    "task_ledger", "progress_ledger",
                                    "input_request",
                                    "notification_delivered_channels"))
        # Structured result/error ride the fingerprint too.
        # An in-place edit through queue.get(id)
        # (result["answer"].append(...)) now bumps _revision via
        # the tracked containers, so snapshot() only reaches
        # this fingerprint for a task already known changed;
        # the fingerprint remains the committed-state record a
        # changed save compares against. A scalar (above all a
        # plain-text result) keeps the fast path: a constant
        # placeholder, never scanned or hashed -- assignment of
        # a new scalar bumps _revision anyway.
        values = tuple(
            walk(value, frozenset())
            if isinstance(value, (dict, list, tuple, set, frozenset))
            else None
            for value in (getattr(task, "result", None),
                          getattr(task, "error", None)))
        return fields + values
    def snapshot(self, persisted=None):
        """One consistent snapshot for persistence.

        Persistence writes from this snapshot, so a result applied while
        a save is in flight can never persist its idempotency key
        without the task transition (or vice versa).

        Without `persisted`, every task/worker/event/key is deep
        copied, as before. With the store's last-committed state
        for THIS queue, only changed records are copied: a task
        whose (identity, _revision) still matches its committed
        entry contributes only its id and revision -- in-place
        container edits bump _revision through the tracked
        containers, so its prompt/result bodies are neither
        copied, fingerprinted, scanned, nor hashed -- and a
        heartbeat save costs O(changed rows + id sets), never
        O(archive bodies). Workers/events/
        processed keys likewise come back as None when their
        fingerprint is unchanged (events: only the appended tail
        when they grew). Full id lists always ride along so the
        store can sync departures/moves between the two tables in
        the same transaction.
        """
        with self._lock:
            now=time.time()
            if persisted is not None \
                    and persisted.get("queue") is not self:
                persisted=None  # another queue's state proves nothing
            def select(source, table):
                cached=(persisted or {}).get(table) or {}
                changed=[]; revisions={}
                for task in source.values():
                    revision=getattr(task, "_revision", 0)
                    entry=cached.get(task.id)
                    if entry is not None and entry[0] is task \
                            and entry[1]==revision:
                        # Unchanged since the committed save:
                        # attribute assignment and in-place
                        # container edits both bump _revision
                        # (tracked containers mark their task),
                        # so an untouched archived result is
                        # skipped by identity+revision alone --
                        # never fingerprinted, scanned, or
                        # deep-compared on a heartbeat save,
                        # however large the archive grows. The
                        # committed fingerprint rides along
                        # as-is for the next changed save.
                        revisions[task.id]=(
                            task, revision, entry[2])
                        continue
                    fingerprint=self._container_fingerprint(task)
                    # A committed fingerprint is reused as-is
                    # when it still matches: its deep snapshots
                    # are the independent copies the next save
                    # must compare against, and re-materializing
                    # them from the live containers would make
                    # every later in-place edit compare a
                    # container against itself. A fingerprint
                    # that changed (or was never materialized)
                    # materializes now, before it can become
                    # the committed state.
                    fingerprint_matches=entry is not None \
                        and entry[2]==fingerprint \
                        and not has_unmaterialized_deep_snapshot(
                            entry[2])
                    if fingerprint_matches:
                        fingerprint=entry[2]
                    else:
                        materialize_deep_snapshots(fingerprint)
                    revisions[task.id]=(task, revision, fingerprint)
                    if entry is None or entry[0] is not task \
                            or entry[1]!=revision \
                            or not fingerprint_matches:
                        changed.append(copy.deepcopy(task))
                return changed, revisions
            tasks, task_revisions=select(self._tasks, "tasks")
            archived, archived_revisions=select(
                self._archived, "archived_tasks")
            def card_fingerprint(card):
                # Independent nested snapshots: a direct
                # in-place card edit (capabilities appended, a
                # nested meta value changed through the card
                # get_worker() handed out, which shares the
                # live nested dicts) differs from the committed
                # fingerprint even where no revision bump
                # happened. A shallow dict()/tuple() copy
                # shared the nested containers, so the edit
                # updated the fingerprint along with the card
                # and the next save wrote nothing. Scalars and
                # keys ride typed (_typed_leaf_token) and the
                # nested snapshots compare by persisted type,
                # so meta.limits.daily 1 -> True (or 1 -> 1.0)
                # is a change, not ordinary-equality noise.
                return tuple(
                    (_typed_leaf_token(key),
                     _DeepContainerSnapshot(value)
                     if isinstance(value, (dict, list, tuple,
                                           set, frozenset))
                     else _typed_leaf_token(value))
                    for key, value in sorted(
                        card.items(), key=lambda kv: repr(kv[0])))
            workers_fingerprint=(
                self._workers_revision,
                tuple((name, card_fingerprint(card))
                      for name, card in sorted(
                          self._workers.items(),
                          key=lambda kv: repr(kv[0]))))
            committed_workers_fingerprint=(persisted or {}).get(
                "workers_fingerprint")
            if committed_workers_fingerprint is not None \
                    and committed_workers_fingerprint \
                        ==workers_fingerprint \
                    and not has_unmaterialized_deep_snapshot(
                        committed_workers_fingerprint):
                workers=None
                # Reuse the committed fingerprint object: its
                # snapshots are the independent copies the
                # next save compares against.
                workers_fingerprint=committed_workers_fingerprint
            else:
                materialize_deep_snapshots(workers_fingerprint)
                counts=self._active_counts_locked()
                workers=[copy.deepcopy(self._worker_dict_locked(
                    w, now, counts)) for w in self._workers.values()]
            events_fingerprint=(
                self._events[0]["seq"] if self._events else 0,
                self._events[-1]["seq"] if self._events else 0,
                len(self._events))
            events_mode="full"
            if persisted is not None and persisted.get(
                    "events_fingerprint")==events_fingerprint:
                events=None; events_mode="unchanged"
            elif persisted is not None and persisted.get(
                    "events_fingerprint") is not None and persisted[
                        "events_fingerprint"][1] \
                    <= events_fingerprint[1]:
                # Append-only growth (plus front trim): only the
                # new tail needs writing; the store deletes the
                # trimmed prefix by first retained seq.
                last=persisted["events_fingerprint"][1]
                events=copy.deepcopy(
                    [e for e in self._events if e["seq"]>last])
                events_mode="append"
            else:
                events=copy.deepcopy(self._events)
            processed_fingerprint=(
                self._processed_revision, len(self._processed),
                next(iter(self._processed), None),
                next(reversed(self._processed), None))
            if persisted is not None and persisted.get(
                    "processed_fingerprint")==processed_fingerprint:
                processed=None; attribution=None
            else:
                processed_keys=list(self._processed)
                # Insertion order is the eviction order: persistence
                # must restore exactly this retained window, oldest
                # first, or a restart would evict the wrong keys.
                # Attribution rides in the same snapshot so a key
                # and its task+worker binding persist together.
                processed=processed_keys
                attribution={
                    k: v for k, v in self._processed.items()
                    if isinstance(v, tuple) and len(v)==2}
            return {"tasks":tasks, "archived":archived,
                    # Task ids as the tasks themselves carry them
                    # (a directly mutated id syncs as a move, not
                    # a duplicate row under both spellings).
                    "task_ids":[t.id for t in self._tasks.values()],
                    "archived_ids":[t.id for t in
                                    self._archived.values()],
                    "task_revisions":task_revisions,
                    "archived_revisions":archived_revisions,
                    "workers":workers,
                    "workers_fingerprint":workers_fingerprint,
                    "events":events, "events_mode":events_mode,
                    "events_fingerprint":events_fingerprint,
                    "events_first_seq":events_fingerprint[0] or None,
                    "processed":processed,
                    "processed_attribution":attribution,
                    "processed_fingerprint":processed_fingerprint,
                    "queue_ref":self}

    # ---- terminal notification (at-least-once, no duplicates) ----
    def claim_notification(self, tid):
        """Reserve the terminal notification for tid; snapshot or None.

        Returns a deep copy to notify from, or None when the task is not
        terminal, already notified, or another thread is notifying now.
        The persisted `notified` flag is only set by complete_notification
        after delivery, so a crash before delivery leaves the flag clear
        and an idempotent replay re-triggers the notification.
        """
        with self._lock:
            t=self._tasks.get(tid) or self._archived.get(tid)
            if t is None or t.status not in (TaskStatus.DONE, TaskStatus.FAILED):
                return None
            if (getattr(t,"notified",False)
                    and not getattr(
                        t,"notification_settled_no_channel",False)) \
                    or tid in self._notification_claims:
                return None
            self._notification_claims.add(tid)
            return copy.deepcopy(t)
    def _record_delivered_channels_locked(self, t, channels):
        # Channel names are identities (see channel_identity):
        # a lone-surrogate custom channel and its U+FFFD
        # spelling stay distinct records, never merged.
        merged=[]
        for c in (getattr(t, "notification_delivered_channels", [])
                  or []):
            if isinstance(c, str) and c:
                c=channel_identity(c)
                if c not in merged:
                    merged.append(c)
        for channel in channels or []:
            if isinstance(channel, str) and channel:
                channel=channel_identity(channel)
                if channel not in merged:
                    merged.append(channel)
        t.notification_delivered_channels=merged
        return merged
    def complete_notification(self, tid, delivered_channels=None,
                              outcome="delivered"):
        """Delivery confirmed: set `notified` and clear the pending
        recovery marker -- the ONLY place that marker clears
        (besides a fresh claim starting a new attempt).

        delivered_channels merges into the task's per-channel record
        (a retry that finally reaches the last channel keeps the
        earlier channels on record). Completion is tracked as
        unpersisted until a save confirms it: if that save fails,
        the next owner retry re-saves instead of skipping the task
        as already_notified, and reports the recovery only after
        the commit lands. outcome is "delivered" (a channel sent)
        or "settled" (nothing configured / nothing left to send),
        remembered so the re-save reports the same outcome.
        """
        with self._lock:
            t=self._tasks.get(tid) or self._archived.get(tid)
            if t is not None:
                merged=self._record_delivered_channels_locked(
                    t, delivered_channels)
                t.notified=True
                t.notification_recovery_pending=False
                # Only the explicit no-channel settle marks it,
                # and only when nothing was ever delivered: a
                # task with a delivered channel on record (Bark
                # sent, webhook failed, then every channel was
                # deconfigured and a retry settled it) was NOT
                # "never delivered" -- marking it would list it
                # as settled-no-channel in the rollback report
                # and resurrect it as pending when a channel is
                # configured again. It still settles/archivable;
                # the delivered record stands. A plain "settled"
                # (custom entry delivered, or remaining channels
                # deconfigured) is likewise delivery.
                t.notification_settled_no_channel=(
                    outcome=="settled_no_channel" and not merged)
                self._notification_unpersisted[tid]=(
                    "settled" if outcome=="settled_no_channel"
                    else outcome if outcome in ("delivered", "settled")
                    else "delivered")
                # Completion tracking supersedes any partial
                # channel tracking: the same save must confirm
                # both, and persistence_pending reports the task
                # once, under the completion outcome.
                self._notification_channel_unpersisted.pop(tid, None)
            self._notification_claims.discard(tid)
    def notification_unpersisted(self):
        """{task_id: outcome} completed in memory, save unconfirmed."""
        with self._lock:
            return dict(self._notification_unpersisted)
    def mark_notifications_persisted(self, task_ids=None):
        """A save committed: forget unpersisted completions it held.

        task_ids=None clears all (a caller that captured the set
        before saving passes exactly those ids, so a completion
        that landed during the save stays tracked for re-save).
        """
        with self._lock:
            if task_ids is None:
                self._notification_unpersisted.clear()
            else:
                for tid in task_ids:
                    self._notification_unpersisted.pop(tid, None)
    def notification_channel_unpersisted(self):
        """{task_id: [channels]} partial channel acknowledgements
        recorded in memory, save unconfirmed (see fail_notification).
        The task is still un-notified; only the delivered-channel
        record is at risk if the process restarts before a save."""
        with self._lock:
            return {tid: list(channels) for tid, channels in
                    self._notification_channel_unpersisted.items()}
    def mark_notification_channels_persisted(self, acked=None):
        """A save committed: forget channel acks it held.

        acked=None clears all (no store: in-memory is final). A
        {task_id: [channels]} mapping forgets exactly those
        channels -- the store passes the snapshot rows it just
        committed, so a channel ack that landed after the snapshot
        (not in the committed row) stays tracked; a caller that
        captured the mapping before saving passes that capture.
        """
        with self._lock:
            if acked is None:
                self._notification_channel_unpersisted.clear()
                return
            for tid, channels in acked.items():
                tracked=self._notification_channel_unpersisted.get(tid)
                if not tracked:
                    continue
                # Compare by channel identity: a snapshot row
                # carrying the pair spelling of a name and the
                # tracked canonical spelling are one channel.
                acked_set={channel_identity(c) for c in channels
                           if isinstance(c, str)}
                remaining=[c for c in tracked
                           if channel_identity(c) not in acked_set]
                if remaining:
                    self._notification_channel_unpersisted[tid]=remaining
                else:
                    self._notification_channel_unpersisted.pop(tid, None)
    def release_notification(self, tid):
        with self._lock: self._notification_claims.discard(tid)
    def fail_notification(self, tid, delivered_channels=None):
        """Delivery attempted and failed: release the claim and keep
        the task recoverable -- `notified` stays clear (archive
        maintenance keeps refusing it) and the recovery marker is
        set, so the executor's replay (even claim_id-less, without
        a key) re-triggers delivery instead of the failure being
        recorded as delivered. Only complete_notification settles
        it. Worker parity: a failed send writes no notified record.
        Recovery no longer depends on that replay alone: the
        owner maintenance retry (pending_notifications + the web
        retry-notifications route) resends without the client.
        Channels that DID deliver in a partial failure are recorded
        on the task, so the retry skips them and only the failed
        channels are re-sent; `notified` settles only once every
        configured channel is delivered (or deconfigured). Newly
        recorded channel acks are tracked as unpersisted until a
        save confirms them (notification_channel_unpersisted): if
        that save fails the caller reports the task in
        persistence_pending instead of an empty list, and the
        tracking survives until a commit lands, so a restart
        cannot silently re-send a delivered channel. A failure
        that adds no new channel ack tracks nothing new.
        """
        with self._lock:
            t=self._tasks.get(tid) or self._archived.get(tid)
            if t is not None and t.status in (TaskStatus.DONE,
                                              TaskStatus.FAILED) \
                    and (not getattr(t, "notified", False)
                         or getattr(
                             t,"notification_settled_no_channel",
                             False)):
                before={channel_identity(c) for c in (getattr(
                    t, "notification_delivered_channels", [])
                    or []) if isinstance(c, str)}
                merged=self._record_delivered_channels_locked(
                    t, delivered_channels)
                new=[c for c in merged if c not in before]
                if new:
                    tracked=self._notification_channel_unpersisted \
                        .setdefault(tid, [])
                    for channel in new:
                        if channel not in tracked:
                            tracked.append(channel)
                # A send was attempted and failed: known
                # undelivered now, no longer merely settled.
                t.notified=False
                t.notification_settled_no_channel=False
                t.notification_recovery_pending=True
            self._notification_claims.discard(tid)
    def notification_pending_count(self,
                                   include_settled_no_channel=False):
        """Active done/failed tasks whose notification is undelivered.

        Settled-no-channel tasks count only when the caller knows a
        channel is now configured (include_settled_no_channel);
        archived unsettled tasks never count here (explicit-by-id
        only, like the Worker hub).
        """
        with self._lock:
            return sum(1 for t in self._tasks.values()
                       if t.status in (TaskStatus.DONE, TaskStatus.FAILED)
                       and (not getattr(t, "notified", False)
                            or (include_settled_no_channel and getattr(
                                t,"notification_settled_no_channel",
                                False))))
    def pending_notifications(self, task_ids=None, limit=None,
                              include_settled_no_channel=False):
        """Undelivered terminal notifications, for owner retry.

        task_ids=None selects every active done/failed task with
        `notified` clear (plus settled-no-channel tasks when the
        caller knows a channel is now configured), oldest finished
        first; archived unsettled tasks are explicit-by-id only
        and never bulk-selected or counted in pending_count
        (Worker parity). An explicit list keeps input order and
        reports a skip reason per ineligible id (not_found /
        archived for a settled archived task / not_terminal /
        notification_not_required for canceled / already_notified
        / in_progress / limit). Selection only: the caller claims
        each candidate with claim_notification before sending.
        """
        if limit is None:
            limit=min(1000, MAX_TASKS)
        if type(limit) is not int or not 1<=limit<=MAX_TASKS:
            raise ValueError(f"limit must be between 1 and {MAX_TASKS}")
        explicit=task_ids is not None
        if explicit:
            if not isinstance(task_ids,(list,tuple)) \
                    or len(task_ids)>MAX_TASKS \
                    or any(not isinstance(t,str) or not t for t in task_ids):
                raise ValueError("task_ids must be a list of task ids")
            task_ids=list(dict.fromkeys(task_ids))
        def owed(t):
            return (not getattr(t, "notified", False)
                    or getattr(t,"notification_settled_no_channel",
                               False))
        with self._lock:
            if explicit:
                order=list(task_ids)
            else:
                order=[t.id for t in sorted(
                    (t for t in self._tasks.values()
                     if t.status in (TaskStatus.DONE, TaskStatus.FAILED)
                     and (not getattr(t, "notified", False)
                          or (include_settled_no_channel and getattr(
                              t,"notification_settled_no_channel",
                              False)))),
                    key=lambda t:(t.finished_at or t.created_at,t.id))]
            candidates=[]; skipped={}
            for tid in order:
                t=self._tasks.get(tid)
                archived=False
                if t is None:
                    t=self._archived.get(tid); archived=t is not None
                if t is None:
                    reason="not_found"
                elif t.status==TaskStatus.CANCELED:
                    reason="notification_not_required"
                elif t.status not in (TaskStatus.DONE, TaskStatus.FAILED):
                    reason="not_terminal"
                elif not owed(t):
                    reason="archived" if archived else "already_notified"
                elif tid in self._notification_claims:
                    reason="in_progress"
                elif len(candidates)>=limit:
                    reason="limit"
                else:
                    candidates.append(tid); continue
                if explicit:
                    skipped[tid]=reason
                elif reason=="limit":
                    break  # bulk excess is simply left pending
            return {"task_ids":candidates, "skipped":skipped,
                    "pending_count":self.notification_pending_count(
                        include_settled_no_channel)}
    def confirm_notifications(self, task_ids):
        """Register receiver-reconciled delivery WITHOUT resending.

        Owner maintenance for legacy unconfirmed / unsettled
        terminal notifications the receiver confirms DID arrive:
        marking confirmed delivery (notified set, recovery and
        settled-no-channel markers clear) releases the task for
        archiving without a duplicate send. Active and archived
        done/failed tasks qualify; a completion whose save has not
        landed re-reports as confirmed so the caller re-saves it.
        Returns {"confirmed":[ids], "skipped":{id:reason}}.
        """
        if not isinstance(task_ids,(list,tuple)) \
                or len(task_ids)>MAX_TASKS \
                or any(not isinstance(t,str) or not t for t in task_ids):
            raise ValueError("task_ids must be a list of task ids")
        confirmed=[]; skipped={}
        with self._lock:
            for tid in dict.fromkeys(task_ids):
                t=self._tasks.get(tid) or self._archived.get(tid)
                if t is None:
                    skipped[tid]="not_found"; continue
                if t.status==TaskStatus.CANCELED:
                    skipped[tid]="notification_not_required"; continue
                if t.status not in (TaskStatus.DONE, TaskStatus.FAILED):
                    skipped[tid]="not_terminal"; continue
                if tid in self._notification_claims:
                    skipped[tid]="in_progress"; continue
                if getattr(t,"notified",False) and not getattr(
                        t,"notification_settled_no_channel",False) \
                        and tid not in self._notification_unpersisted:
                    skipped[tid]="already_notified"; continue
                t.notified=True
                t.notification_recovery_pending=False
                t.notification_settled_no_channel=False
                self._notification_unpersisted[tid]="delivered"
                self.record_event(
                    "notification_confirmed", tid,
                    worker=getattr(t,"claimed_by","") or "",
                    detail={"trigger":"owner_maintenance",
                            "via":"reconciliation"})
                confirmed.append(tid)
        return {"confirmed":confirmed, "skipped":skipped}

    # ---- weekly free-quota dispatch ----
    @staticmethod
    def _apply_quota_report_locked(w, percent, resets_at, now):
        """One quota report onto a card (register and claim share it).

        A fresh percent with NO reset time must not be discarded by
        the PREVIOUS report's reset time already passing: that old
        reset described the old week, so an expired stored reset is
        cleared and the new percent tiers on its own freshness. A
        still-future stored reset is kept (same week), and an
        explicitly reported reset -- even an already-past one --
        is stored as given, so quota_tier reads unknown until the
        worker reports a current week.
        """
        if percent is not None:
            w["weekly_free_quota_percent"]=percent
            w["quota_reported_at"]=now
            if resets_at is None:
                old=w.get("weekly_free_quota_resets_at")
                if isinstance(old, (int, float)) \
                        and not isinstance(old, bool) and old \
                        and old <= now:
                    w["weekly_free_quota_resets_at"]=None
        if resets_at is not None:
            w["weekly_free_quota_resets_at"]=resets_at
    def _update_quota_locked(self, worker, percent, resets_at):
        if percent is None and resets_at is None: return
        w=self._workers.get(worker)
        if w is None: return
        now=time.time()
        self._apply_quota_report_locked(w, percent, resets_at, now)
        w["last_seen"]=now
        self._workers_revision+=1
    def _quota_yield_context_locked(self, worker, identity_limits=None,
                                    counts=None):
        """Eligible yield targets for one claim, computed once.

        A yielding worker (low/unknown to high; exhausted, the
        lowest priority, to any non-exhausted tier) yields only
        to a worker who could actually take the task NOW: seen within
        QUOTA_YIELD_FRESH_SEC, and -- when identity_limits carries
        the current identity configuration -- still configured
        there (a revoked worker's stale high card must not attract
        yields forever), with capabilities clamped to the identity
        ceiling and concurrency capped at min(card, identity).
        identity_limits=None means no identity configuration, so
        registered cards decide; an empty dict means configured
        with nobody eligible. counts is the claim's single
        running-count scan, shared by every candidate check.
        """
        now=time.time()
        me=self._workers.get(worker) or {}
        tier=quota_tier(me, now)
        my_priority=dispatch_priority(me)
        candidates=[]
        if True:
            for name, other in self._workers.items():
                if name == worker: continue
                spec=None
                if identity_limits is not None:
                    spec=identity_limits.get(name)
                    if spec is None: continue  # revoked / unconfigured
                other_tier=quota_tier(other, now)
                other_priority=dispatch_priority(other)
                # Outrank = owner priority first, then quota pair
                # (low/unknown yield to high; exhausted yields to
                # any non-exhausted). Equal everything: no yield,
                # whoever polls first claims (random by race).
                if other_priority < my_priority: continue
                if other_priority == my_priority:
                    if tier == "exhausted":
                        if other_tier == "exhausted": continue
                    elif tier in ("low", "unknown"):
                        if other_tier != "high": continue
                    else: continue  # high, equal priority: no yield
                if now - (other.get("last_seen") or 0) \
                        > QUOTA_YIELD_FRESH_SEC:
                    continue
                caps=_stored_capability_set(other.get("capabilities"))
                limit=self._max_concurrency_locked(name)
                if spec is not None:
                    ceiling=spec.get("capabilities")
                    if ceiling is not None:
                        caps&= _stored_capability_set(ceiling)
                    cap_mc=spec.get("max_concurrency",
                                     DEFAULT_MAX_CONCURRENCY)
                    if type(cap_mc) is int and 1<=cap_mc<=32 and \
                            not self._has_owner_concurrency_locked(name):
                        limit=min(limit, floor_concurrency(cap_mc))
                candidates.append((name, caps, limit))
        random.shuffle(candidates)  # no fixed-name bias
        return {"tier":tier, "candidates":candidates, "now":now,
                "counts":counts if counts is not None
                else self._active_counts_locked()}
    def _quota_yield_reason_locked(self, worker, task, context=None):
        """None = may claim; else why this worker must yield.

        Spend collaborators' weekly free quota first, but never
        starve anyone: quota is priority order only. A low/unknown
        worker yields to a currently-eligible high-quota (>=50%
        free left) worker, and an exhausted worker (lowest
        priority) yields to any eligible non-exhausted worker
        (see _quota_yield_context_locked) who
        holds the task's required capabilities and has a free
        slot. Capability mismatch excludes a candidate BEFORE its
        running count is consulted. High-quota workers never
        yield; urgent tasks (priority>=900, owner-marked) bypass
        yielding so work never stalls waiting for quota.

        Anti-starvation: yielding is bounded by the task's
        first yield. The first time a low/unknown worker is
        turned away for an eligible high-quota candidate,
        task.quota_yield_since stamps that instant (persisted
        with the task) and the yield holds only within
        QUOTA_YIELD_WINDOW_SEC of it; a repeated yield, and a
        high worker merely refreshing its registration, never
        move the stamp, so the window cannot be extended by
        polling. Once it has passed, a low/unknown worker may
        claim even though the high candidate is still eligible
        -- the preferred worker had its minute. Exhausted
        yields under the same window, and with no eligible
        non-exhausted candidate (alone, everyone exhausted,
        others offline/full/incapable) it claims at once.
        Claiming (any worker) and terminal transitions clear
        the stamp, so the next pending round yields afresh.
        """
        if (getattr(task, "priority", 0) or 0) >= QUOTA_URGENT_PRIORITY:
            return None
        if context is None:
            context=self._quota_yield_context_locked(worker)
        if (getattr(task,"assigned_worker","") or "") == worker:
            return None  # directed: no one else may take it, no yield
        required=set(getattr(task, "required_capabilities", []) or [])
        counts=context["counts"]
        for name, caps, limit in context["candidates"]:
            if not required <= caps: continue
            if counts.get(name,0) < limit:
                now=context.get("now") or time.time()
                since=getattr(task, "quota_yield_since", 0) or 0
                if isinstance(since, bool) \
                        or not isinstance(since, (int, float)) \
                        or not math.isfinite(since) or since <= 0 \
                        or since > now:
                    # First yield of this round (a future stamp
                    # is clock skew, not a longer window).
                    task.quota_yield_since=now
                    return "quota_priority"
                if now - since >= QUOTA_YIELD_WINDOW_SEC:
                    return None  # window passed: may claim
                return "quota_priority"
        return None
    # ---- collaborator registry ----
    def register_worker(self, name, capabilities=None, meta=None, tools=None,
                        model_tier=None, cost_level=None, max_concurrency=None,
                        weekly_free_quota_percent=None,
                        weekly_free_quota_resets_at=None,
                        capabilities_trusted=False, email=None,
                        owner_set_concurrency=False, display_name=None):
        """Register/refresh a worker capability card.

        Card fields left as None keep their registered values; defaults are
        tools=[], model_tier/cost_level="unknown", max_concurrency
        default/floor 5, ceiling 32 (1-4 raised to 5). Owner board
        edits (owner_set_concurrency) win over identity ceilings.
        """
        if not valid_worker_name(name):
            raise ValueError("worker name must match [A-Za-z0-9][A-Za-z0-9._-]{0,63}")
        if max_concurrency is not None:
            # Strict int: 1.5 / true / "2" are caller errors, not 1.
            if type(max_concurrency) is not int or not 1<=max_concurrency<=32:
                raise ValueError("max_concurrency must be between 1 and 32")
        (weekly_free_quota_percent,
         weekly_free_quota_resets_at) = validate_weekly_quota(
            weekly_free_quota_percent,
            weekly_free_quota_resets_at)
        # Validate the whole card BEFORE mutating it: an unbounded /
        # deeply nested meta used to be stored, then every persist()
        # deepcopy hit RecursionError -- one worker poisoned the hub
        # for everyone until restart. Caps/tools already cap at
        # 64 labels x 128 chars via normalize_capabilities.
        # model_tier/cost_level are text-coerced fields (JS form:
        # 1.0 -> "1"), so the 64-char cap applies to the coerced
        # text; a container is not a tier and refuses outright.
        coerced_card={}
        for field, value in (("model_tier", model_tier),
                             ("cost_level", cost_level)):
            if value is None:
                continue
            if not isinstance(value, (str, int, float, bool)):
                raise ValueError(f"{field} must be text <= 64 chars")
            text=normalize_lone_surrogates(_js_string(value))
            if len(text) > 64:
                raise ValueError(f"{field} must be text <= 64 chars")
            coerced_card[field]=text
        # Normalize meta before touching the card: an object-key
        # collision (or a cycle / non-JSON value) in it refuses
        # the whole registration instead of leaving a
        # half-updated card behind the 400, and its numbers
        # store in JS double form like every inbound field.
        # The size/depth caps then measure the normalized form
        # that would actually be stored (a 10**400 cap value
        # normalizes to null, not a 401-digit stored integer).
        if meta is not None and not isinstance(meta, dict):
            raise ValueError("meta must be an object")
        clean_meta=normalize_json_value(dict(meta or {})) \
            if meta is not None else None
        if clean_meta is not None:
            stack=[(clean_meta, 1)]; seen=0
            while stack:
                node, depth = stack.pop()
                if depth > 8:
                    raise ValueError("meta nested too deeply (max 8)")
                if isinstance(node, dict):
                    seen += len(node)
                    stack.extend((v, depth+1) for v in node.values())
                elif isinstance(node, list):
                    seen += len(node)
                    stack.extend((v, depth+1) for v in node)
                if seen > 512:
                    raise ValueError("meta has too many entries (max 512)")
            # Compact JS JSON bytes, the Worker's serializedBytes
            # rule: default separators would refuse a meta at
            # exactly 4096 compact bytes (one space over).
            if len(dumps_js_json(clean_meta,
                                 ensure_ascii=False).encode()) > 4096:
                raise ValueError("meta too large (max 4096 bytes serialized)")
        # Normalize caps/tools up front too: a bad label must not
        # half-update the stored card.
        norm_caps = normalize_capabilities(
            capabilities, trusted_ceiling=capabilities_trusted) \
            if capabilities is not None else None
        norm_tools = normalize_capabilities(tools) \
            if tools is not None else None
        clean_email = normalize_email(email) if email is not None else None
        clean_display = validate_display_name(display_name) \
            if display_name is not None else None
        now=time.time()
        with self._lock:
            is_new=name not in self._workers
            if is_new and len(self._workers) >= MAX_WORKERS:
                raise ValueError("worker quota exceeded")
            self._ensure_member_seq_locked()
            if clean_display:
                self._assert_display_unique_locked(name, clean_display)
            w=self._workers.get(name, {"name":name,"registered_at":now,"tasks_done":0,"tasks_failed":0})
            if type(w.get("seq")) is not int or w["seq"] <= 0:
                w["seq"] = max([0] + [x["seq"] for x in
                    self._workers.values()
                    if type(x.get("seq")) is int]) + 1
            if norm_caps is not None: w["capabilities"]=norm_caps
            if norm_tools is not None: w["tools"]=norm_tools
            w.update(coerced_card)
            if max_concurrency is not None:
                w["max_concurrency"]=floor_concurrency(max_concurrency)
                if owner_set_concurrency:
                    w["max_concurrency_owner"]=w["max_concurrency"]
            if clean_email is not None: w["email"]=clean_email
            if clean_display is not None:
                if clean_display: w["display_name"]=clean_display
                else: w.pop("display_name", None)
            self._apply_quota_report_locked(
                w, weekly_free_quota_percent,
                weekly_free_quota_resets_at, now)
            w.setdefault("capabilities",[]); w.setdefault("tools",[])
            w.setdefault("model_tier","unknown"); w.setdefault("cost_level","unknown")
            w.setdefault("max_concurrency",DEFAULT_MAX_CONCURRENCY); w.setdefault("email","")
            w.update(meta=clean_meta
                     if meta is not None else w.get("meta",{}),
                     last_seen=now)
            self._workers[name]=w; self._workers_revision+=1
            out=self._worker_dict_locked(w, now)
            if is_new: self.record_event("worker_registered", worker=name,
                detail={"capabilities":norm_caps or [], "seq":w["seq"],
                        "display_name":effective_display(w)})
            return out
    def _ensure_member_seq_locked(self):
        nxt = max([0] + [x["seq"] for x in self._workers.values()
                         if type(x.get("seq")) is int and x["seq"] > 0])
        missing = [x for x in self._workers.values()
                   if type(x.get("seq")) is not int or x["seq"] <= 0]
        missing.sort(key=lambda x: (x.get("registered_at") or 0,
                                    str(x.get("name"))))
        for x in missing:
            nxt += 1; x["seq"] = nxt
    def _assert_display_unique_locked(self, self_name, display):
        want = display.lower()
        self._ensure_member_seq_locked()
        me = self._workers.get(self_name)
        if re.fullmatch(r"muse\d+", want) and not (
                me and type(me.get("seq")) is int
                and seq_name(me["seq"]) == want):
            raise ValueError("display_name " + display +
                " is a join-order name reserved for its member")
        for x in self._workers.values():
            if x.get("name") == self_name:
                continue
            taken = [x.get("name"), x.get("display_name"),
                     effective_display(x),
                     LEGACY_DISPLAY.get(x.get("name")),
                     seq_name(x["seq"]) if type(x.get("seq")) is int
                     else ""]
            if any(t and str(t).lower() == want for t in taken):
                raise ValueError("display_name already taken: " + display)
    def _worker_dict_locked(self, w, now=None, active_counts=None):
        now=now or time.time()
        out=dict(w)
        out.setdefault("capabilities",[]); out.setdefault("tools",[])
        out.setdefault("model_tier","unknown"); out.setdefault("cost_level","unknown")
        out.setdefault("max_concurrency",DEFAULT_MAX_CONCURRENCY); out.setdefault("meta",{})
        _mc=out.get("max_concurrency_owner", out.get("max_concurrency"))
        out["max_concurrency"]=floor_concurrency(_mc) \
            if type(_mc) is int and 1<=_mc<=32 else DEFAULT_MAX_CONCURRENCY
        if not (type(out.get("max_concurrency_owner")) is int
                and 1<=out["max_concurrency_owner"]<=32):
            out.pop("max_concurrency_owner", None)
        out.setdefault("weekly_free_quota_percent",None)
        out.setdefault("weekly_free_quota_resets_at",None)
        out.setdefault("quota_reported_at",None)
        out["quota_tier"]=quota_tier(out, now)
        out["dispatch_priority"]=dispatch_priority(out)
        # One shared running-count scan for a whole card list
        # (snapshot/workers), not one scan per card.
        if active_counts is None:
            active_counts=self._active_counts_locked()
        seq = w.get("seq")
        out["seq"] = seq if type(seq) is int and seq > 0 else None
        out["default_name"] = seq_name(seq) if out["seq"] else w["name"]
        out["custom_name"] = w.get("display_name") or ""
        out["display_name"] = effective_display(w)
        out["active_count"]=active_counts.get(w["name"], 0)
        out["online"]=now-w.get("last_seen",0)<=WORKER_ONLINE_SEC
        out["offline_seconds"]=max(0,int(now-w.get("last_seen",0))) \
            if w.get("last_seen") else None
        # Busy/executing (v0.7.73): heartbeat meta carries
        # busy + executing_task + spool_pending; a member with
        # running work is busy, not offline -- watchdog/board
        # must not misreport a long task as a dead poller.
        _meta=w.get("meta") if isinstance(w.get("meta"),dict) else {}
        _meta_fresh = bool(w.get("last_seen") and
                           now - w.get("last_seen", 0) <= 600)
        out["busy"]=bool(out["active_count"] or
                         (_meta_fresh and
                          (_meta.get("busy") or _meta.get("executing"))))
        out["executing_task"]=str(_meta.get("executing_task")
                                  or "")[:128]
        try:
            out["spool_pending"]=max(0,int(_meta.get(
                "spool_pending") or 0))
        except (TypeError,ValueError):
            out["spool_pending"]=0
        out["presence"]=("online" if out["online"] else
            "busy" if out["busy"] else
            "alert" if w.get("last_seen") and
            now-w["last_seen"]>OFFLINE_ALERT_SEC else "offline")
        return out
    def get_worker(self, name):
        with self._lock:
            w=self._workers.get(name)
            return self._worker_dict_locked(w) if w else None
    def delete_worker(self, name):
        """Owner deletes a member card entirely (display name,
        priority, quota, counters go with it). Revoking the
        enrolled token alone leaves the card in the member
        table; this is the removal half. Tasks/history stay.
        Returns True when a card existed."""
        if not valid_worker_name(name):
            raise ValueError("invalid worker name")
        with self._lock:
            if name not in self._workers:
                return False
            del self._workers[name]
            self._workers_revision+=1
            return True
    def set_worker_priority(self, name, priority):
        """Owner-only member priority (bigger claims first,
        0 = unspecified/random). Presetting a not-yet-joined
        member creates its bare card."""
        if not valid_worker_name(name):
            raise ValueError("invalid worker name")
        if type(priority) is not int or not -1000<=priority<=1000:
            raise ValueError("priority must be an integer -1000..1000")
        with self._lock:
            if name not in self._workers:
                if not self.touch_worker(name):
                    raise ValueError("worker registry full")
            self._workers[name]["dispatch_priority"]=priority
            self._workers_revision+=1
            return self._worker_dict_locked(self._workers[name])
    def touch_worker(self, name, create=True):
        """Refresh a worker card's last_seen; create it only if allowed.

        The message path auto-creates a bare card for a first-seen
        worker, but that must obey the same MAX_WORKERS quota as
        register_worker -- otherwise any sender could grow the registry
        without bound by inventing names. create=False (e.g. a message
        naming a nonexistent task) never creates a card; an existing
        card's heartbeat still updates either way. At quota a new name
        simply gets no card; the caller decides what that means (the
        protocol refuses a fresh claim but never blocks a claimed
        task's result/heartbeat over a full registry). Returns True
        when a card exists after the touch.
        """
        if not valid_worker_name(name): return False
        with self._lock:
            w=self._workers.get(name)
            if w is None:
                if not create or len(self._workers) >= MAX_WORKERS:
                    return False
                w={"name":name,"registered_at":time.time(),
                   "capabilities":[],"tools":[],"model_tier":"unknown",
                   "cost_level":"unknown","max_concurrency":DEFAULT_MAX_CONCURRENCY,"meta":{},
                   "weekly_free_quota_percent":None,
                   "weekly_free_quota_resets_at":None,
                   "quota_reported_at":None,
                   "tasks_done":0,"tasks_failed":0}
                self._ensure_member_seq_locked()
                w["seq"] = max([0] + [x["seq"] for x in
                    self._workers.values()
                    if type(x.get("seq")) is int]) + 1
                self._workers[name]=w
            w["last_seen"]=time.time()
            self._workers_revision+=1
            return True
    def workers(self, online_sec=WORKER_ONLINE_SEC):
        """Worker cards in dispatch order: owner-set priority
        first, then quota tier (high, low, unknown, exhausted),
        more quota first; fully equal members shuffle randomly
        (default all-zero priority = random, no name bias)."""
        now=time.time()
        with self._lock:
            self._ensure_member_seq_locked()
            out=[]
            counts=self._active_counts_locked()
            for w in self._workers.values():
                d=self._worker_dict_locked(w, now, counts)
                d["online"]=now-w.get("last_seen",0)<=online_sec
                out.append(d)
            rank={"high":0,"low":1,"unknown":2,"exhausted":3}
            random.shuffle(out)  # equal members: random, no name bias
            out.sort(key=lambda d: (-d["dispatch_priority"],
                                    rank[d["quota_tier"]],
                                    -(d["weekly_free_quota_percent"] or 0),
                                    not d["online"]))
            for i, d in enumerate(out): d["dispatch_rank"]=i+1
            return out
    # ---- owner / maintenance operations ----
    def archive_terminal(self, limit=None, task_ids=None):
        """Archive terminal tasks out of the active quota.

        The MAX_TASKS quota counts ACTIVE tasks; without a way to
        retire finished work a hub at quota could never create
        again. Archiving is the controlled, recoverable exit:
        only terminal tasks (done/failed/canceled) move, oldest
        first, at most `limit` per call (or exactly `task_ids`
        when given). A task is NEVER archived while an active
        task depends on it (dependency gating and upstream
        results need it in place; archive the dependent first),
        nor while its terminal notification is undelivered
        (done/failed with notified clear or a recovery pending --
        delivery must not be stranded by archiving). Archived
        tasks are retained complete (persisted in their own
        table), their create-idempotency records stay live so a
        replay still returns the original task instead of
        duplicating it, processed result keys are untouched, and
        unarchive_tasks restores them. Returns
        {"archived":[ids], "skipped":{id:reason}}; in bulk mode
        (no task_ids) ineligible tasks are simply passed over.

        A terminal dependency cycle is ONE atomic unit under
        `limit`: candidates are grouped into strongly connected
        units (see _scc_units) and scheduled in candidate order,
        where archiving a unit also requires archiving every
        eligible dependent that must precede it (its closure).
        A unit whose closure does not fit the remaining limit is
        skipped WHOLE -- never truncated, which would strand the
        remaining members depending on an archived task -- and
        later, smaller units may still archive. A unit depended
        on by an active task outside the eligible candidates
        (pending, notification-pending, or not in an explicit
        batch) stays put however large the limit.
        """
        if limit is None:
            limit=min(1000, MAX_TASKS)
        if type(limit) is not int or not 1<=limit<=MAX_TASKS:
            raise ValueError(f"limit must be between 1 and {MAX_TASKS}")
        explicit=task_ids is not None
        if explicit:
            if not isinstance(task_ids,(list,tuple)) \
                    or len(task_ids)>MAX_TASKS \
                    or any(not isinstance(t,str) or not t for t in task_ids):
                raise ValueError("task_ids must be a list of task ids")
            task_ids=list(dict.fromkeys(task_ids))
        with self._lock:
            if explicit:
                remaining=list(task_ids)
            else:
                remaining=[t.id for t in sorted(
                    (t for t in self._tasks.values()
                     if t.status in TERMINAL_STATUSES),
                    key=lambda t:(t.finished_at or t.created_at,t.id))]
            def base_reason(tid):
                t=self._tasks.get(tid)
                if t is None:
                    return "already_archived" if tid in self._archived \
                        else "not_found"
                if t.status not in TERMINAL_STATUSES:
                    return "not_terminal"
                if t.status in (TaskStatus.DONE,TaskStatus.FAILED) and (
                        not getattr(t,"notified",False)
                        or getattr(t,"notification_recovery_pending",False)
                        or tid in self._notification_claims):
                    return "notification_pending"
                return None
            eligible=[tid for tid in remaining if base_reason(tid) is None]
            eligible_set=set(eligible)
            dependents={}
            for x in self._tasks.values():
                for dep in (x.depends_on or []):
                    dependents.setdefault(dep, set()).add(x.id)
            units=_scc_units(eligible, {
                tid:[d for d in (self._tasks[tid].depends_on or [])
                     if d in eligible_set] for tid in eligible})
            unit_of={tid:ui for ui, unit in enumerate(units)
                     for tid in unit}
            # Direct prerequisites of a unit: eligible dependent
            # units that must archive before it. A dependent that
            # is active but not an eligible candidate blocks the
            # unit outright -- it cannot be archived away first.
            prereq_units=[]; blocked=[]
            for ui, unit in enumerate(units):
                members=set(unit); pre=set(); is_blocked=False
                for tid in unit:
                    for dependent in dependents.get(tid, ()):
                        if dependent in members: continue
                        if dependent in eligible_set:
                            pre.add(unit_of[dependent])
                        else:
                            is_blocked=True
                prereq_units.append(pre); blocked.append(is_blocked)
            # Propagate blocking ONCE, backwards: a unit whose
            # closure contains a directly-blocked unit can never
            # archive in this call, and so on up the chain. One
            # reverse BFS over the prerequisite graph replaces
            # rediscovering the same blocked dependent inside
            # every ancestor's closure (quadratic on a long chain
            # ending in one pending dependent).
            blocked_units={ui for ui, is_blocked in enumerate(blocked)
                           if is_blocked}
            if blocked_units:
                required_by=[[] for _ in units]
                for ui, pre in enumerate(prereq_units):
                    for p in pre: required_by[p].append(ui)
                stack=list(blocked_units)
                while stack:
                    u=stack.pop()
                    for nxt in required_by[u]:
                        if nxt not in blocked_units:
                            blocked_units.add(nxt); stack.append(nxt)
            # Exact closure of every unblocked unit as a task
            # bitset, computed ONCE in prerequisite-first order:
            # closure_bits[ui] = own tasks | union of prereq
            # closures. Judging a root against the remaining
            # limit is then one AND + bit_count over at most
            # MAX_TASKS bits, instead of re-walking its closure.
            # The naive per-root walk is quadratic on a long
            # terminal chain (10000 tasks, limit 5000: each of
            # the first 5000 roots walks 5001 units before
            # proving itself over limit, all under the queue
            # lock). The bitset is the reusable over-limit
            # bound -- exact, not just a lower bound -- and
            # masking out archived_bits re-judges it against
            # both the shrinking remaining slots and closures
            # shrunk by units archived earlier in this batch, so
            # a smaller downstream unit still moves in the same
            # call. Blocked units need no bitset: blocking
            # propagated to every requirer, so no unblocked
            # unit's closure contains a blocked one.
            closure_bits=[0]*len(units)
            if units:
                task_bit={tid:1<<i for i,tid in enumerate(eligible)}
                remaining_prereqs=[0]*len(units)
                required_by=[[] for _ in units]
                for ui, pre in enumerate(prereq_units):
                    if ui in blocked_units: continue
                    remaining_prereqs[ui]=len(pre)
                    for p in pre: required_by[p].append(ui)
                ready=[ui for ui in range(len(units))
                       if ui not in blocked_units
                       and not remaining_prereqs[ui]]
                while ready:
                    u=ready.pop()
                    bits=0
                    for tid in units[u]: bits|=task_bit[tid]
                    for p in prereq_units[u]:
                        bits|=closure_bits[p]
                    closure_bits[u]=bits
                    for nxt in required_by[u]:
                        remaining_prereqs[nxt]-=1
                        if not remaining_prereqs[nxt]:
                            ready.append(nxt)
            archived=[]; archived_units=set(); limit_skipped=set()
            archived_bits=0
            slots=limit
            def closure(ui):
                """(kind, unit_set, size): everything that must
                archive for unit ui, itself included. kind is
                "limit" (closure exceeds the remaining limit;
                search stops early) or "ok". Blocked units are
                precomputed above and never reach here."""
                seen=set(); stack=[ui]; size=0
                while stack:
                    u=stack.pop()
                    if u in seen or u in archived_units: continue
                    seen.add(u); size+=len(units[u])
                    if size>slots: return "limit", seen, size
                    stack.extend(prereq_units[u]-seen)
                return "ok", seen, size
            # Units are already in candidate priority order; a
            # unit selected here takes its whole closure with it,
            # so a later independent task can never steal the
            # quota an earlier cycle needed to move whole.
            for ui in range(len(units)):
                if ui in archived_units or ui in blocked_units:
                    continue
                # Over-limit roots are judged from the precomputed
                # closure bitset (archived units masked out), not
                # by re-walking the chain for every root. Only
                # this root is limit-skipped, for the
                # skipped-reason report: the units inside its
                # closure are NOT marked blocked or limit-skipped
                # -- a smaller dependent unit may still archive
                # on its own later in this same call, and nothing
                # here is permanent beyond the call.
                if (closure_bits[ui] & ~archived_bits).bit_count() \
                        > slots:
                    limit_skipped.add(ui); continue
                # The closure fits: enumerate it for the move.
                # Every unit enumerated here archives in this
                # batch, so total enumeration across fitting
                # roots is O(units + prereq edges), never the
                # quadratic over-limit re-walk.
                kind, members, size=closure(ui)
                if kind=="limit":  # unreachable; bitset is exact
                    limit_skipped.add(ui); continue
                # Archive the closure dependent-first (a unit
                # before the units it depends on), priority order
                # breaking ties; the cycle itself moves whole.
                indegree={u:0 for u in members}
                before={u:[] for u in members}
                for u in members:
                    for pre in prereq_units[u] & members:
                        before[pre].append(u); indegree[u]+=1
                ready=sorted(u for u in members if not indegree[u])
                while ready:
                    u=ready.pop(0)
                    for tid in units[u]:
                        t=self._tasks.pop(tid); self._archived[tid]=t
                        archived.append(tid)
                        self.record_event("task_archived",tid,
                                          detail={"status":t.status.value})
                    archived_units.add(u)
                    for nxt in before[u]:
                        indegree[nxt]-=1
                        if not indegree[nxt]:
                            ready.append(nxt); ready.sort()
                archived_bits|=closure_bits[ui]
                slots-=size
            skipped={}
            if explicit:
                archived_set=set(archived)
                for tid in remaining:
                    if tid in archived_set: continue
                    reason=base_reason(tid)
                    if reason is None:
                        ui=unit_of[tid]
                        # A limit-skipped unit reports "limit" --
                        # its members depend on each other, which
                        # must not mask the real cause -- unless an
                        # ineligible active dependent also stands
                        # in the way, which is depended_on.
                        outside=[d for d in dependents.get(tid, ())
                                 if d in self._tasks
                                 and d not in eligible_set]
                        if ui in limit_skipped and not outside:
                            reason="limit"
                        elif any(d in self._tasks
                                 for d in dependents.get(tid, ())):
                            reason="depended_on"
                        else:
                            reason="limit"
                    skipped[tid]=reason
            # Counts captured in this same critical section as the
            # move, so a response built from them can never mix a
            # pre-move active count with a post-restore archived
            # count (or vice versa).
            return {"archived":archived,"skipped":skipped,
                    "active_count":len(self._tasks),
                    "archived_count":len(self._archived)}
    def unarchive_tasks(self, task_ids):
        """Restore archived tasks to the active set (quota-bound).

        Restores in dependency order within the batch: a task
        whose dependency is still archived (and not restored by
        this call) is skipped, so a restored child never sits
        gated on a missing parent. When the active quota is full
        the remainder is skipped with reason "quota" -- archive
        something else first. Idempotency records never moved, so
        nothing needs re-indexing either way.

        Selection order is the shared two-hub rule (Worker parity):
        rounds by dependency depth within the batch -- a task is
        eligible in the round after its last archived batch
        dependency, round 1 when it has none -- and input order
        within a round, cut at the quota. So with two slots and
        task_ids [A, B, C] where B depends on A, both hubs restore
        A and C (round 1) and skip B for quota, never A then the
        newly-unblocked B ahead of C.

        An archived dependency cycle is ONE atomic unit in that
        order: when the complete cycle is in the batch it
        restores together (its depth comes from dependencies
        outside the cycle), and quota that cannot take the whole
        cycle skips it whole with reason "quota" while smaller
        later units may still restore. An archived dependency
        outside the batch -- including the missing half of a
        cycle -- still blocks the whole unit with
        "dependency_archived", as does a dependency unit skipped
        for quota.
        """
        if not isinstance(task_ids,(list,tuple)) \
                or len(task_ids)>MAX_TASKS \
                or any(not isinstance(t,str) or not t for t in task_ids):
            raise ValueError("task_ids must be a list of task ids")
        task_ids=list(dict.fromkeys(task_ids))
        with self._lock:
            batch=[tid for tid in task_ids if tid in self._archived]
            batch_set=set(batch)
            units=_scc_units(batch, {
                tid:[d for d in (self._archived[tid].depends_on or [])
                     if d in batch_set] for tid in batch})
            unit_of={tid:ui for ui, unit in enumerate(units)
                     for tid in unit}
            dep_units=[]; external_blocked=[]
            for ui, unit in enumerate(units):
                deps=set(); is_blocked=False
                for tid in unit:
                    for dep in (self._archived[tid].depends_on or []):
                        if dep in batch_set:
                            if unit_of[dep]!=ui: deps.add(unit_of[dep])
                        elif dep in self._archived:
                            is_blocked=True
                dep_units.append(deps); external_blocked.append(is_blocked)
            # Depth (round) per unit over the condensation DAG,
            # Kahn order; None when an archived dependency outside
            # the batch blocks the unit or anything it rests on.
            depth=[None]*len(units)
            waiting=[set(deps) for deps in dep_units]
            dependents_of=[[] for _ in units]
            for ui, deps in enumerate(dep_units):
                for dep in deps: dependents_of[dep].append(ui)
            ready=[ui for ui in range(len(units)) if not waiting[ui]]
            while ready:
                ui=ready.pop(0)
                if not external_blocked[ui] and all(
                        depth[dep] is not None for dep in dep_units[ui]):
                    depth[ui]=1+max(
                        (depth[dep] for dep in dep_units[ui]), default=0)
                for nxt in dependents_of[ui]:
                    waiting[nxt].discard(ui)
                    if not waiting[nxt]: ready.append(nxt)
            order=sorted(range(len(units)),
                         key=lambda ui:(depth[ui] is None,
                                        depth[ui] or 0, ui))
            restored=[]; restored_units=set(); quota_skipped=set()
            slots=MAX_TASKS-len(self._tasks)
            for ui in order:
                if depth[ui] is None: continue
                if not dep_units[ui]<=restored_units:
                    continue  # dependency unit quota-skipped
                if len(units[ui])>slots:
                    quota_skipped.add(ui); continue
                for tid in units[ui]:
                    t=self._archived.pop(tid); self._tasks[tid]=t
                    restored.append(tid)
                    self.record_event("task_unarchived",tid,
                                      detail={"status":t.status.value})
                restored_units.add(ui); slots-=len(units[ui])
            skipped={}
            restored_set=set(restored)
            for tid in task_ids:
                if tid in restored_set: continue
                if tid not in self._archived:
                    skipped[tid]="not_archived" if tid in self._tasks \
                        else "not_found"
                elif unit_of[tid] in quota_skipped:
                    # Members depend on each other; that must not
                    # mask the quota cause as dependency_archived.
                    skipped[tid]="quota"
                elif any(d in self._archived
                         for d in (self._archived[tid].depends_on or [])):
                    skipped[tid]="dependency_archived"
                else:
                    skipped[tid]="quota"
            # Same-critical-section counts (see archive_terminal).
            return {"restored":restored,"skipped":skipped,
                    "active_count":len(self._tasks),
                    "archived_count":len(self._archived)}
    def rollback_create_key_report(self):
        """Rollback precheck report (Worker report shape).

        Code predating archive/tombstones deduplicates creation
        against the active set alone, by the BARE key (no creator
        scope). Only task ids are reported, never the raw keys.
        Two distinct hazards, reported separately and never
        double-listed (Worker parity):

        - Archived key (archived_create_key_*): an archived task
          whose key no active task carries and no other task
          conflicts with. Rolling back loses it from the dedup
          index, so a replay would create a duplicate; restoring
          the task (or pausing creation-key replays) clears it.
          This alone is a warning, not a blocker:
          safe_to_rollback stays true.
        - Conflict (create_key_conflict_*): one bare key carried
          by two or more distinct tasks -- archived vs active
          from another creator scope, two archived, or two
          active. The old bare-key index can hold only one, so a
          replay returns whichever it indexed, not necessarily
          the creator's original; restoring an archived carrier
          alone does not clear it (both carriers are then active
          under one bare key, still ambiguous). Conflict carriers
          are listed ONLY under create_key_conflict_* (with the
          archived/active split in create_key_conflicts, the
          Worker's structure), never also under
          archived_create_key_*: the archived list is exactly the
          restorable, conflict-free set. A conflict is a blocker
          and safe_to_rollback is false while one stands.

        pending_notification_task_ids is the read-only inventory
        of active and archived done/failed tasks whose
        notification is still undelivered or settled only for
        lack of a channel (oldest finished first), so an operator
        can record or batch the manual re-send list before
        rolling back; archived ids are explicit-by-id only and
        never counted in retry pending_count.
        settled_no_channel_notification_task_ids is the subset
        settled without any delivery (no channel configured).
        unpersisted_notification_task_ids lists completions
        already delivered in memory whose save has not landed
        (_notification_unpersisted): notified already reads true,
        so the pending list excludes them, but rolling back
        before flushing them loses the delivery record -- the
        operator submits these ids to retry-notifications too
        (it re-saves without resending) and confirms
        persistence_pending is empty. Enumerating changes
        nothing: no lease is reaped (this report is the no-reap
        maintenance route), no notification is claimed or sent.
        archived_dependency_parent_task_ids lists archived done
        tasks (no same-id active copy): potential depends_on
        parents old code cannot see, so a child created after
        rollback referencing one would be accepted but never
        claimable -- restore the ones creators may still
        reference, or confirm those parent ids are retired.
        unconfirmed_notification_task_ids is the Worker-parity
        field for legacy attempt records; Python sets notified
        only after confirmed delivery, so it is always empty.
        """
        with self._lock:
            # Bare key -> [(task, archived)] over both tables.
            by_key={}
            for archived, source in ((False, self._tasks),
                                     (True, self._archived)):
                for t in source.values():
                    key=t.idempotency_key
                    if isinstance(key, str) and key:
                        by_key.setdefault(key, []).append(
                            (t, archived))
            missing_ids=[]; conflicts=[]
            conflict_archived_ids=[]; conflict_active_ids=[]
            for carriers in by_key.values():
                # A same-id copy in both tables is one task, not
                # a conflict (Worker distinct-id rule); the
                # active copy is the carrier old code can see.
                if len({t.id for t, _ in carriers})==1:
                    carriers=[c for c in carriers if not c[1]] \
                        or carriers[:1]
                if len(carriers)==1:
                    t, archived=carriers[0]
                    if archived:
                        missing_ids.append(t.id)
                    continue
                entry={"archived_task_ids":[],
                       "active_task_ids":[]}
                for t, archived in carriers:
                    entry["archived_task_ids" if archived
                          else "active_task_ids"].append(t.id)
                conflicts.append(entry)
                conflict_archived_ids.extend(
                    entry["archived_task_ids"])
                conflict_active_ids.extend(
                    entry["active_task_ids"])
            # Archived order (insertion), as the restore
            # checklist has always listed them; active conflict
            # carriers keep active insertion order. The flat
            # conflict list follows the Worker's per-conflict
            # archived-then-active grouping.
            archived_order={tid: i for i, tid in
                            enumerate(self._archived)}
            active_order={tid: i for i, tid in
                          enumerate(self._tasks)}
            missing_ids.sort(key=archived_order.__getitem__)
            conflict_archived_ids.sort(
                key=archived_order.__getitem__)
            conflict_active_ids.sort(
                key=active_order.__getitem__)
            for entry in conflicts:
                entry["archived_task_ids"].sort(
                    key=archived_order.__getitem__)
                entry["active_task_ids"].sort(
                    key=active_order.__getitem__)
            conflict_task_ids=[
                tid for entry in conflicts
                for tid in (entry["archived_task_ids"]
                            + entry["active_task_ids"])]
            # Active AND archived unsettled (archived before
            # archiving was blocked, or settled with no channel):
            # same inventory as the Worker hub, explicit-by-id
            # resendable. Same-id active copy wins, listed once.
            inventory={t.id:t for t in self._archived.values()}
            inventory.update(self._tasks)
            pending_notification_task_ids=[
                t.id for t in sorted(
                    (t for t in inventory.values()
                     if t.status in (TaskStatus.DONE,
                                     TaskStatus.FAILED)
                     and (not getattr(t, "notified", False)
                          or getattr(
                              t,"notification_settled_no_channel",
                              False))),
                    key=lambda t:(t.finished_at or t.created_at,
                                  t.id))]
            settled_no_channel_notification_task_ids=[
                t.id for t in sorted(
                    (t for t in inventory.values()
                     if t.status in (TaskStatus.DONE,
                                     TaskStatus.FAILED)
                     and getattr(
                         t,"notification_settled_no_channel",False)),
                    key=lambda t:(t.finished_at or t.created_at,
                                  t.id))]
            unpersisted_notification_task_ids=[
                tid for tid in self._notification_unpersisted
                if tid in inventory]
            archived_dependency_parent_task_ids=[
                tid for tid, t in self._archived.items()
                if t.status==TaskStatus.DONE
                and tid not in self._tasks]
            warnings=[]; blockers=[]
            if missing_ids:
                warnings.append("archived_create_keys_present")
            if conflicts:
                warnings.append("create_key_conflicts_present")
                blockers.append("create_key_conflicts_present")
            if archived_dependency_parent_task_ids:
                warnings.append(
                    "archived_dependency_parents_present")
            return {
                "safe_to_rollback": not conflicts,
                "convertible": True,
                "blockers": blockers,
                "archived_create_key_count": len(missing_ids),
                "archived_create_key_task_ids": missing_ids,
                "archived_create_key_missing_count":
                    len(missing_ids),
                "archived_create_key_missing_task_ids":
                    list(missing_ids),
                "create_key_conflict_count": len(conflicts),
                "create_key_conflict_task_ids":
                    conflict_task_ids,
                "create_key_conflicts": conflicts,
                "archived_create_key_conflict_task_ids":
                    conflict_archived_ids,
                "active_create_key_conflict_task_ids":
                    conflict_active_ids,
                "pending_notification_task_ids":
                    pending_notification_task_ids,
                "unpersisted_notification_task_ids":
                    unpersisted_notification_task_ids,
                "unconfirmed_notification_task_ids": [],
                "settled_no_channel_notification_task_ids":
                    settled_no_channel_notification_task_ids,
                "archived_dependency_parent_task_ids":
                    archived_dependency_parent_task_ids,
                "rollback_warnings": warnings,
            }
    def cascade_failed(self, parent_id, reason="failed"):
        """Fail non-terminal dependents of a failed/canceled task, recursively.

        A cascade failure produces no terminal notification and has
        no executor who could replay one, so it is explicitly
        settled as "no notification owed" (`notified` set, recovery
        marker clear -- the same settled state as a hub with no
        notification channel configured). Without this the task
        would read as notification-pending forever: unarchivable
        itself, and blocking its parent's archive as a dependent.
        A task with a genuinely undelivered notification (executor
        result, notified clear) is untouched and stays restricted.
        Worker parity.
        """
        now=time.time(); failed=[]
        with self._lock:
            queue=[parent_id]
            while queue:
                pid=queue.pop(0)
                for t in self._tasks.values():
                    if pid in (t.depends_on or []) and t.status in (TaskStatus.PENDING, TaskStatus.INPUT_REQUIRED):
                        t.status=TaskStatus.FAILED
                        t.error=normalize_lone_surrogates(
                            f"dependency {pid} {reason}")
                        t.finished_at=now; t.updated_at=now
                        t.claimed_by=""; t.heartbeat_at=0.0; t.claim_id=""
                        t.quota_yield_since=0.0  # terminal: clear
                        t.input_request=None
                        t.notified=True  # no notification owed (above)
                        t.notification_recovery_pending=False
                        t.notification_settled_no_channel=False
                        t.notification_delivered_channels=[]
                        self._notification_unpersisted.pop(t.id, None)
                        self._notification_channel_unpersisted.pop(t.id, None)
                        failed.append((t.id,pid)); queue.append(t.id)
            for tid,pid in failed:
                self.record_event("dependency_failed", tid,
                                  detail={"dependency":pid,"reason":reason,
                                          "notification":"not_required"})
            return [tid for tid,_ in failed]
    def approve_task(self, tid, response=None, approval_id=""):
        """input_required -> pending; approval_id makes saga replay idempotent."""
        # State check and write in one critical section: a concurrent
        # second approval (or cancel) can never also succeed/append.
        with self._lock:
            t=self._tasks.get(tid)
            if t is None: return None
            marker = "\n[auth-approval:" + str(approval_id) + "]" if approval_id else ""
            if marker and marker in str(t.context or ""):
                return t  # crash replay after task commit: do not append twice
            if t.status!=TaskStatus.INPUT_REQUIRED:
                raise ValueError("task is not awaiting input")
            # Empty-prompt legacy task: approving back to pending
            # only re-claims/re-blocks; owner supplies prompt or cancels.
            if not str(getattr(t,"prompt","") or "").strip():
                _p = response.get("prompt") if isinstance(response, dict) else None
                if isinstance(_p, str) and _p.strip():
                    t.prompt = _p
                else:
                    raise ValueError("task prompt is empty; approve "
                                     "with {prompt: ...} or cancel it")
            response=normalize_json_value(response)
            text=response if isinstance(response, str) else dumps_js_json(
                response if response is not None else {},
                ensure_ascii=False,
                separators=(", ", ": "))
            t.context=normalize_lone_surrogates(t.context or "") \
                +"\n\nOwner response:\n"+text+marker
            t.status=TaskStatus.PENDING; t.input_request=None
            t.approved_at=time.time()
            t.claimed_by=""; t.heartbeat_at=0.0; t.claim_id=""
            t.updated_at=time.time()
            if approval_id:
                _sites = response.get("auth_approved_sites", []) \
                    if isinstance(response, dict) else []
                _detail = {"auth_approved_sites": list(_sites),
                           "approval_id": str(approval_id)}
            else:
                _detail = {"response": response}
            self.record_event("owner_approved", t.id, worker="owner",
                              detail=_detail)
            if approval_id:
                self.record_event("task_resumed", t.id, worker="owner",
                                  detail={
                                      "site": (_sites[0] if _sites else ""),
                                      "approval_id": str(approval_id),
                                      "from_status": "input_required",
                                      "to_status": "pending"})
            return t
    def requeue_owner_wake(self, tid, max_retries=3, now=None):
        """Re-dispatch a stale unclaimed owner-chat wake (pending
        only, v0.7.84: input_required already reached the worker
        and waits on owner confirmation; requeueing it is an empty
        agent wake loop). Returns (task, action).
        """
        now = time.time() if now is None else now
        with self._lock:
            t = self._tasks.get(tid)
            if t is None or not str(t.context or "").startswith(
                    "owner_chat_wake") or t.status is not (
                        TaskStatus.PENDING):
                return t, None
            if int(getattr(t, "retries", 0) or 0) >= max_retries:
                t.status = TaskStatus.FAILED
                t.error = "owner wake unexecuted after 3 re-dispatches"
                t.finished_at = now
                action = "failed"
            else:
                t.status = TaskStatus.PENDING
                t.claimed_by = ""
                t.heartbeat_at = 0.0
                t.claim_id = ""
                t.input_request = None
                t.retries = int(getattr(t, "retries", 0) or 0) + 1
                t.created_at = now
                t.updated_at = now
                t.deadline_at = now + 300
                t.stale_notified = False
                action = "requeued"
            self.record_event("wake_" + action, t.id,
                              worker=t.assigned_worker or "",
                              detail={"retries": t.retries})
            return t, action

    def park_stale_running(self, now=None, threshold=1800):
        """Park running tasks with no heartbeat/progress past
        threshold (suspected stuck on a new-link authorization
        card): -> input_required so the queue keeps moving and
        other tasks stay claimable. Returns parked tasks."""
        now = time.time() if now is None else now
        parked = []
        with self._lock:
            for t in list(self._tasks.values()):
                if t.status != TaskStatus.RUNNING:
                    continue
                last = max(getattr(t, "heartbeat_at", 0) or 0,
                           getattr(t, "updated_at", 0) or 0) \
                    or (t.created_at or 0)
                if now - last < threshold:
                    continue
                worker = t.claimed_by or t.assigned_worker or ""
                # P1-03: protect only explicit executing-this-task
                # heartbeat; poller heartbeat alone stays fresh even
                # when the executor is stuck on an auth card.
                card = self._workers.get(worker) if worker else None
                _meta = card.get("meta") if card and isinstance(
                    card.get("meta"), dict) else {}
                if (card and executing_this_task(card, t.id, now)):
                    continue
                t.status = TaskStatus.INPUT_REQUIRED
                t.input_request = {
                    "reason": "任务长时间无进展自动停放，疑似卡在"
                              "新链接授权/安全检查；请确认后放行，"
                              "不要自旋重试。",
                    "parked_stale": True, "worker": worker}
                t.claimed_by = ""; t.claim_id = ""
                t.heartbeat_at = 0.0; t.updated_at = now
                self.record_event("task_parked_stale", t.id,
                                  worker=worker,
                                  detail={"threshold": threshold})
                parked.append(t)
        return parked

    def cancel_task(self, tid, reason=""):
        """Non-terminal -> canceled; dependents cascade to failed.

        Returns the task, None if unknown; ValueError if already terminal.
        """
        with self._lock:
            t=self._tasks.get(tid)
            if t is None: return None
            if t.status in TERMINAL_STATUSES:
                raise ValueError("task is already terminal")
            worker=t.claimed_by
            t.status=TaskStatus.CANCELED; t.finished_at=time.time(); t.updated_at=t.finished_at
            t.quota_yield_since=0.0  # terminal: clear
            if reason:
                t.error=normalize_lone_surrogates(_js_string(reason))
            t.claimed_by=""; t.heartbeat_at=0.0; t.claim_id=""
            self.record_event("task_canceled", t.id, worker=worker,
                              detail={"reason":_js_string(reason or "")})
            self.cascade_failed(t.id, reason="canceled")
            return t
    def manage_task(self, tid, action, assigned_worker=""):
        """Owner task management: retry/reassign/delete (v0.7.31)."""
        with self._lock:
            t=self._tasks.get(tid)
            if t is None: return None
            if action=="delete":
                # v0.8.4: owner delete is a real delete for any
                # status (board "select all -> delete" used to skip
                # every non-terminal task). Cancel first so
                # dependents cascade to failed and the worker claim
                # is invalidated; _lock is an RLock, so cancel_task
                # re-enters safely. Batch dependents deleted later
                # in the same batch are already terminal by then.
                if t.status not in TERMINAL_STATUSES:
                    self.cancel_task(tid, reason="deleted by owner")
                del self._tasks[tid]
                self.record_event("task_deleted", tid, detail={})
                return t
            if action=="retry":
                t.status=TaskStatus.PENDING; t.claimed_by=""; t.claim_id=""
                t.heartbeat_at=0.0; t.finished_at=0.0; t.input_request=None
                t.approved_at=time.time(); t.updated_at=time.time()
                if assigned_worker: t.assigned_worker=assigned_worker
                self.record_event("task_retried", tid, detail={})
                return t
            if action=="reassign":
                # v0.7.96 dedup: reassigning to the same worker
                # while not running is a no-op (no duplicate
                # event, no updated_at churn). RUNNING still
                # resets to PENDING below even for same target.
                if (t.assigned_worker or "") == (assigned_worker or "") \
                        and t.status != TaskStatus.RUNNING:
                    return t
                t.assigned_worker=assigned_worker or ""
                if t.status==TaskStatus.RUNNING:
                    t.status=TaskStatus.PENDING; t.claimed_by=""
                    t.claim_id=""; t.heartbeat_at=0.0
                t.updated_at=time.time()
                self.record_event("task_reassigned", tid,
                    detail={"assigned_worker":t.assigned_worker})
                return t
            raise ValueError("bad manage action")
    def update_ledger(self, tid, task_ledger=None, progress_ledger=None):
        """Merge ledger updates; returns task or None. ValueError on non-dict."""
        for led in (task_ledger, progress_ledger):
            if led is not None and not isinstance(led, dict):
                raise ValueError("ledger must be an object")
        # Owner ledger writes are a ledger ingress like heartbeat:
        # normalize before the merge (next_action included), so
        # the stored ledger, its SQLite row and the envelope agree.
        task_ledger=normalize_json_value(task_ledger) \
            if task_ledger is not None else None
        progress_ledger=normalize_json_value(progress_ledger) \
            if progress_ledger is not None else None
        with self._lock:
            t=self._tasks.get(tid)
            if t is None: return None
            if task_ledger: t.task_ledger=sanitize_text_value({**default_task_ledger(), **(t.task_ledger or {}), **task_ledger})
            if progress_ledger: t.progress_ledger=sanitize_text_value({**default_progress_ledger(), **(t.progress_ledger or {}), **progress_ledger})
            t.updated_at=time.time()
            self.record_event("ledger_updated", t.id,
                              detail={"task_ledger":task_ledger or {},
                                      "progress_ledger":progress_ledger or {}})
            return t
    def detect_stalls(self, timeout=STALL_TIMEOUT_SEC, now=None):
        """Mark running tasks with no update for `timeout` sec as stalled.

        Already-stalled tasks are not re-counted until progress clears the
        flag. Returns newly detected task ids.
        """
        now=now or time.time(); detected=[]
        with self._lock:
            for t in self._tasks.values():
                if t.status!=TaskStatus.RUNNING: continue
                if now-(getattr(t,"updated_at",0) or t.created_at)<=timeout: continue
                led=sanitize_text_value(
                    {**default_progress_ledger(),
                     **(t.progress_ledger or {})})
                if led.get("stalled"): continue
                led["stalled"]=True; led["stall_detected_at"]=now
                t.progress_ledger=led; t.stall_count=int(t.stall_count or 0)+1
                t.updated_at=now; detected.append((t.id,t.claimed_by))
            for tid,worker in detected:
                self.record_event("stall_detected", tid, worker=worker,
                                  detail={"stall_timeout_sec":timeout})
            return [tid for tid,_ in detected]
    def redispatch_offline_designated(self, now=None, timeout=300):
        """Return offline designated tasks redirected to the public pool.

        Only pending, unclaimed tasks with satisfied dependencies qualify.
        The old worker capability is removed together with assigned_worker,
        preventing the old worker from retaining exclusive routing.
        """
        now = time.time() if now is None else float(now)
        timeout = max(0.0, float(timeout))
        excluded = {"muse-main", "system", "owner"}
        redispatched = []

        with self._lock:
            for t in list(self._tasks.values()):
                if t.status != TaskStatus.PENDING:
                    continue

                # Never interfere with tasks already claimed.
                if getattr(t, "claimed_by", ""):
                    continue

                # Wake tasks have their own redispatch mechanism.
                context = getattr(t, "context", "") or ""
                if context.startswith("owner_chat_wake"):
                    continue

                target = designated_worker(t)

                # Empty means public pool; None means conflicting routes.
                if not target or target is None:
                    continue

                if target in excluded:
                    continue

                # Owner-urgent directed tasks keep their route
                # (stale-urgent alerting depends on the
                # designation), and a fresh task gets the full
                # timeout before redispatch so the worker's
                # first heartbeat can still claim it.
                if int(getattr(t, "priority", 0) or 0) >= 900:
                    continue
                if now - float(getattr(t, "created_at", 0) or 0) \
                        <= timeout:
                    continue

                # Every dependency must exist and be DONE.
                dependencies = getattr(t, "depends_on", []) or []
                dependencies_ready = True

                for dep_id in dependencies:
                    dep = self._tasks.get(dep_id)
                    if dep is None or dep.status != TaskStatus.DONE:
                        dependencies_ready = False
                        break

                if not dependencies_ready:
                    continue

                # Missing worker card means offline.
                card = self._workers.get(target)
                if card is not None:
                    last_seen = card.get("last_seen", 0) or 0
                    try:
                        last_seen = float(last_seen)
                    except (TypeError, ValueError):
                        last_seen = 0.0

                    if now - last_seen <= timeout:
                        continue

                old_worker = target

                t.assigned_worker = ""
                t.required_capabilities = [
                    capability
                    for capability in (
                        getattr(t, "required_capabilities", []) or []
                    )
                    if not (
                        isinstance(capability, str)
                        and capability == "worker:" + old_worker
                    )
                ]
                t.updated_at = now

                # Preserve other capabilities and task state.
                self.record_event(
                    "task_designated_redispatched",
                    t.id,
                    worker=old_worker,
                    detail={
                        "reason": "designated_worker_offline",
                        "timeout": timeout,
                        "last_seen": (
                            float(card.get("last_seen", 0) or 0)
                            if card is not None else 0.0
                        ),
                        "destination": "public_pool",
                    },
                )

                redispatched.append({
                    "task_id": t.id,
                    "old_worker": old_worker,
                    "reason": "designated_worker_offline",
                })

        return redispatched
    def alert_old_input_required(self, now=None, threshold=1800):
        """Return overdue input_required tasks not alerted in this episode.

        parked_alerted_at is persisted inside input_request.
        Leaving input_required and clearing input_request naturally
        resets the alert episode.
        """
        now = time.time() if now is None else float(now)
        threshold = max(0.0, float(threshold))
        alerted = []

        with self._lock:
            for t in list(self._tasks.values()):
                if t.status != TaskStatus.INPUT_REQUIRED:
                    continue

                request = getattr(t, "input_request", None)
                if not isinstance(request, dict):
                    request = {}

                if request.get("parked_alerted_at"):
                    continue

                updated_at = getattr(t, "updated_at", 0) or 0
                try:
                    updated_at = float(updated_at)
                except (TypeError, ValueError):
                    updated_at = 0.0

                if updated_at <= 0 or now - updated_at <= threshold:
                    continue

                new_request = dict(request)
                new_request["parked_alerted_at"] = now
                t.input_request = new_request
                t.updated_at = now

                worker = (
                    getattr(t, "claimed_by", "")
                    or getattr(t, "assigned_worker", "")
                    or ""
                )

                self.record_event(
                    "task_input_required_overdue",
                    t.id,
                    worker=worker,
                    detail={
                        "threshold": threshold,
                        "parked_alerted_at": now,
                    },
                )

                alerted.append({
                    "task_id": t.id,
                    "worker": worker,
                    "reason": "input_required_overdue",
                })

        return alerted

    def reap_stale(self, timeout=HEARTBEAT_TIMEOUT_SEC, now=None):
        """Requeue expired running leases with bounded independent retries.

        Worker presence protects a running lease from false reap when
        the executor is alive but has not written executing.json.

        This presence protection intentionally does NOT apply to
        park_stale_running(), which must still park an executor stuck
        on an authorization card after its independent stall threshold.

        reap_count is independent of business retries:
          1..3: return to pending
          4+:   input_required
        """
        now = time.time() if now is None else float(now)
        timeout = max(0.0, float(timeout))
        online_window = WORKER_ONLINE_SEC
        max_reaps = REAP_LIMIT

        out = []

        with self._lock:
            for t in list(self._tasks.values()):
                if t.status != TaskStatus.RUNNING:
                    continue

                heartbeat = getattr(t, "heartbeat_at", 0) or 0
                try:
                    heartbeat = float(heartbeat)
                except (TypeError, ValueError):
                    heartbeat = 0.0

                if not heartbeat or now - heartbeat <= timeout:
                    continue

                worker = (
                    getattr(t, "claimed_by", "")
                    or getattr(t, "assigned_worker", "")
                    or ""
                )

                card = self._workers.get(worker) if worker else None

                # A live poller protects the lease from heartbeat-only
                # reaping. Missing/invalid last_seen is not considered live.
                if card:
                    last_seen = card.get("last_seen", 0) or 0
                    try:
                        last_seen = float(last_seen)
                    except (TypeError, ValueError):
                        last_seen = 0.0

                    meta = card.get("meta") if isinstance(
                        card.get("meta"), dict) else {}
                    active = (meta.get("busy") is True
                              or meta.get("executing") is True)
                    if (last_seen > 0
                            and now - last_seen <= online_window
                            and active):
                        continue

                # Preserve the existing explicit execution protection.
                if card and executing_this_task(card, t.id, now):
                    continue

                try:
                    reap_count = int(getattr(t, "reap_count", 0) or 0)
                except (TypeError, ValueError, OverflowError):
                    reap_count = 0

                reap_count = max(0, reap_count) + 1
                t.reap_count = reap_count
                t.updated_at = now

                if reap_count > max_reaps:
                    t.status = TaskStatus.INPUT_REQUIRED
                    t.error = (
                        "heartbeat expired repeatedly; automatic requeue "
                        "limit exceeded"
                    )
                    t.input_request = {
                        "reason": (
                            "任务连续多次租约过期，已达到自动回队上限；"
                            "请检查 worker 状态和执行环境后人工确认。"
                        ),
                        "reap_limit": max_reaps,
                        "reap_count": reap_count,
                        "worker": worker,
                        "reap_limit_exceeded": True,
                    }

                    t.claimed_by = ""
                    t.claim_id = ""
                    t.heartbeat_at = 0.0

                    self.record_event(
                        "task_reap_limit_exceeded",
                        t.id,
                        worker=worker,
                        detail={
                            "reap_count": reap_count,
                            "reap_limit": max_reaps,
                            "reason": "heartbeat_expired",
                        },
                    )

                    out.append(t.id)
                    continue

                t.status = TaskStatus.PENDING
                t.error = "heartbeat expired, requeued"
                t.claimed_by = ""
                t.claim_id = ""
                t.heartbeat_at = 0.0

                # A fresh pending round must not inherit the old
                # designated worker's claim lease.
                t.quota_yield_since = 0.0

                self.record_event(
                    "task_requeued",
                    t.id,
                    worker=worker,
                    detail={
                        "reason": "heartbeat_expired",
                        "reap_count": reap_count,
                        "reap_limit": max_reaps,
                    },
                )

                out.append(t.id)

        return out
