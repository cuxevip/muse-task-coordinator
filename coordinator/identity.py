"""Independent worker identities (v0.7).

COORDINATOR_WORKER_TOKENS is a JSON object mapping a worker name to its
own bearer token, optionally with server-assigned capability ceiling and
max_concurrency:

  {"muse-2": {"token": "<>=32 random chars>",
              "capabilities": ["research", "coding"],
              "max_concurrency": 8},
   "muse-3": "<>=32 random chars>"}

When configured, each token is bound to exactly that worker name: the
hub rejects any register/claim/message naming another worker, clamps
self-declared capabilities to the assigned ceiling, and the legacy
shared COORDINATOR_TOKEN no longer grants worker access (fail closed,
so a leaked shared token cannot impersonate anyone). Revoking one
worker = deleting its entry; nobody else rotates.
"""
import json, re

WORKER_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
PLACEHOLDERS = {"change-me", "changeme", "replace-me", "your-token",
                "your_token", "example-token", "placeholder"}
MIN_TOKEN_LEN = 32
# Names that mean someone else in chat/routing: a worker identity
# called "owner" would post as the owner (and trigger owner wake
# dispatch), "all" is the broadcast address, "system" the hub
# itself. Enroll already refuses them; env identities must too.
# Worker names are case-sensitive, but case variants are refused
# as well -- "Owner" in a member list reads as the owner.
RESERVED_WORKERS = {"owner", "all", "system"}
DEFAULT_MAX_CONCURRENCY = 10  # owner-set: five task lines per worker
MIN_MAX_CONCURRENCY = 5  # owner floor: values 1-4 are raised to 5
MAX_MAX_CONCURRENCY = 32


def floor_concurrency(value):
    """Owner rule (2026-12-15): effective concurrency is at least 5."""
    return max(MIN_MAX_CONCURRENCY, min(MAX_MAX_CONCURRENCY, value))


def valid_worker_name(name):
    return isinstance(name, str) and bool(WORKER_NAME_RE.match(name))


def is_reserved_worker(name):
    """Case-insensitive reserved check (GPT audit P2): every
    enrollment/identity path uses this one helper, so "Owner" /
    "ALL" / "System" can never slip past one check that compares
    case-sensitively while another lowercases."""
    return isinstance(name, str) and name.lower() in RESERVED_WORKERS


def check_token_strength(name, value):
    """Raise ValueError for placeholder/short tokens (fail closed)."""
    if not value:
        return
    if value in PLACEHOLDERS or value.startswith(("change-me-", "replace-me-")):
        raise ValueError(f"{name} is still the example placeholder; set a "
                         "long random token (openssl rand -hex 32)")
    if len(value) < MIN_TOKEN_LEN:
        raise ValueError(f"{name} is too short ({len(value)} chars); use at "
                         "least 32 random characters (openssl rand -hex 32)")


def parse_worker_tokens(raw):
    """Parse COORDINATOR_WORKER_TOKENS -> {name: {token, capabilities|None,
    max_concurrency}} (default 5 when omitted). Accepts a JSON string or an already-parsed
    dict (tests / embedding). Raises ValueError on any malformed entry:
    a half-parsed identity map must never silently degrade to shared
    access. Duplicate tokens across workers (or a token reused as the
    owner/shared token, checked by callers) are rejected: one secret
    must mean one identity.
    """
    if raw is None or raw == "":
        return {}
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except Exception:
            raise ValueError("COORDINATOR_WORKER_TOKENS must be a JSON object "
                             "mapping worker name to token")
    if not isinstance(raw, dict):
        raise ValueError("COORDINATOR_WORKER_TOKENS must be a JSON object "
                         "mapping worker name to token")
    out = {}
    seen_tokens = {}
    for name, spec in raw.items():
        if not valid_worker_name(name):
            raise ValueError(f"invalid worker name in COORDINATOR_WORKER_TOKENS: {name!r}")
        if is_reserved_worker(name):
            raise ValueError(
                f"worker name {name!r} in COORDINATOR_WORKER_TOKENS is "
                "reserved (owner/all/system name the owner, the "
                "broadcast address and the hub); rename that worker")
        if isinstance(spec, str):
            spec = {"token": spec}
        if not isinstance(spec, dict):
            raise ValueError(f"worker {name}: entry must be a token string or object")
        token = spec.get("token") or ""
        if not isinstance(token, str) or not token:
            raise ValueError(f"worker {name}: missing token")
        check_token_strength(f"COORDINATOR_WORKER_TOKENS[{name}]", token)
        if token in seen_tokens:
            raise ValueError(f"workers {seen_tokens[token]} and {name} share a "
                             "token; each worker needs its own")
        seen_tokens[token] = name
        caps = spec.get("capabilities", spec.get("caps"))
        if caps is not None:
            if isinstance(caps, str):
                caps = caps.split(",")
            if not isinstance(caps, (list, tuple)):
                raise ValueError(f"worker {name}: capabilities must be a list")
            # Trusted operator config, not a request card: the
            # 64x128 declaration caps do not apply (a wider
            # pre-existing ceiling must survive upgrade). Strip
            # and dedupe like a declaration; the web hub applies
            # the lone-surrogate rule to the parsed ceiling.
            caps = list(dict.fromkeys(
                str(c).strip() for c in caps if str(c).strip()))
        mc = spec.get("max_concurrency", DEFAULT_MAX_CONCURRENCY)
        if type(mc) is not int or not 1 <= mc <= 32:
            raise ValueError(f"worker {name}: max_concurrency must be 1-32")
        out[name] = {"token": token, "capabilities": caps,
                     "max_concurrency": floor_concurrency(mc)}
    return out
