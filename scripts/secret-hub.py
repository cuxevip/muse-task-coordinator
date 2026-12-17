#!/usr/bin/env python3
"""Sealed-secret transfer between hub members (v0.7.66, stdlib only).

Passwords/keys never enter group chat and never touch the hub in
plaintext: the recipient generates an X25519 keypair locally (the
private key stays in ~/.muse-hub/secret.key, mode 600, and is
never uploaded), publishes only the public key to the hub, and the
sender encrypts locally to that public key (ephemeral X25519 +
HKDF-SHA256 + ChaCha20-Poly1305). The hub stores ciphertext only,
delivers it to the named recipient only, and burns it after one
fetch by default. Decryption happens on the recipient's machine.

  secret-hub.py keygen            # make local key + publish pubkey
  secret-hub.py send --to muse-2 --label LET
                                  # secret read from stdin/getpass,
                                  # NEVER from argv (ps/history leak)
  secret-hub.py list              # pending sealed packages for me
  secret-hub.py fetch <id> [--out FILE]
                                  # decrypt locally; stdout only with
                                  # explicit --stdout
  secret-hub.py send --to muse-2 --label LET --out pkg.sealed.json
  secret-hub.py fetch --file pkg.sealed.json
                                  # offline encrypted-package file

Reads ~/.muse-hub/config.json + ~/.muse-hub/token like
poll-hub.py (hub URL validated, no redirects, proxy env ignored unless MUSE_HUB_USE_ENV_PROXY=1 (https only, cert verification on), token
never printed). Owner use: --worker owner with the owner token in
the token file / --token-file.
"""
import argparse
import base64
import getpass
import hashlib
import hmac
import json
import os
import secrets
import ssl
import struct
import sys
import urllib.error
import urllib.request
from urllib.parse import urlparse

UA = ("muse-task-coordinator/0.7.78 "
      "(+https://github.com/jimu2000/muse-task-coordinator)")
ALG = "x25519-hkdf-sha256-chacha20poly1305"
MAX_PLAINTEXT = 64 * 1024

# ---- X25519 (RFC 7748), pure python --------------------------------
_P = 2 ** 255 - 19
_A24 = 121665


def _decode_u(b):
    return int.from_bytes(b, "little") & ((1 << 255) - 1)


def _decode_scalar(b):
    k = bytearray(b)
    k[0] &= 248
    k[31] &= 127
    k[31] |= 64
    return int.from_bytes(k, "little")


def x25519(scalar_bytes, u_bytes):
    k = _decode_scalar(scalar_bytes)
    x1 = _decode_u(u_bytes)
    x2, z2, x3, z3, swap = 1, 0, x1, 1, 0
    for t in range(254, -1, -1):
        kt = (k >> t) & 1
        swap ^= kt
        if swap:
            x2, x3 = x3, x2
            z2, z3 = z3, z2
        swap = kt
        a = (x2 + z2) % _P
        aa = a * a % _P
        b = (x2 - z2) % _P
        bb = b * b % _P
        e = (aa - bb) % _P
        c = (x3 + z3) % _P
        d = (x3 - z3) % _P
        da = d * a % _P
        cb = c * b % _P
        x3 = (da + cb) ** 2 % _P
        z3 = x1 * (da - cb) ** 2 % _P
        x2 = aa * bb % _P
        z2 = e * (aa + _A24 * e) % _P
    if swap:
        x2, x3 = x3, x2
        z2, z3 = z3, z2
    out = x2 * pow(z2, _P - 2, _P) % _P
    return out.to_bytes(32, "little")


_BASE = (9).to_bytes(32, "little")


def x25519_public(priv):
    return x25519(priv, _BASE)


# ---- ChaCha20-Poly1305 AEAD (RFC 8439), pure python ---------------
def _rotl(v, c):
    return ((v << c) | (v >> (32 - c))) & 0xFFFFFFFF


def _qr(s, a, b, c, d):
    s[a] = (s[a] + s[b]) & 0xFFFFFFFF
    s[d] = _rotl(s[d] ^ s[a], 16)
    s[c] = (s[c] + s[d]) & 0xFFFFFFFF
    s[b] = _rotl(s[b] ^ s[c], 12)
    s[a] = (s[a] + s[b]) & 0xFFFFFFFF
    s[d] = _rotl(s[d] ^ s[a], 8)
    s[c] = (s[c] + s[d]) & 0xFFFFFFFF
    s[b] = _rotl(s[b] ^ s[c], 7)


def _chacha_block(key, counter, nonce):
    consts = b"expand 32-byte k"
    state = list(struct.unpack("<4I", consts)
                 + struct.unpack("<8I", key)
                 + (counter,) + struct.unpack("<3I", nonce))
    work = state[:]
    for _ in range(10):
        _qr(work, 0, 4, 8, 12); _qr(work, 1, 5, 9, 13)
        _qr(work, 2, 6, 10, 14); _qr(work, 3, 7, 11, 15)
        _qr(work, 0, 5, 10, 15); _qr(work, 1, 6, 11, 12)
        _qr(work, 2, 7, 8, 13); _qr(work, 3, 4, 9, 14)
    return struct.pack("<16I", *[((work[i] + state[i]) & 0xFFFFFFFF)
                                 for i in range(16)])


def _chacha_xor(key, nonce, data, counter=1):
    out = bytearray()
    for i in range(0, len(data), 64):
        block = _chacha_block(key, counter, nonce)
        counter += 1
        chunk = data[i:i + 64]
        out += bytes(x ^ y for x, y in zip(chunk, block))
    return bytes(out)


def _poly1305(msg, key):
    r = int.from_bytes(key[:16], "little") & 0x0ffffffc0ffffffc0ffffffc0fffffff
    s = int.from_bytes(key[16:], "little")
    acc = 0
    p = (1 << 130) - 5
    for i in range(0, len(msg), 16):
        chunk = msg[i:i + 16]
        n = int.from_bytes(chunk, "little") + (1 << (8 * len(chunk)))
        acc = ((acc + n) * r) % p
    acc = (acc + s) % (1 << 128)
    return acc.to_bytes(16, "little")


def _pad16(b):
    return b"\x00" * ((16 - len(b) % 16) % 16)


def aead_encrypt(key, nonce, plaintext, aad):
    poly_key = _chacha_block(key, 0, nonce)[:32]
    ct = _chacha_xor(key, nonce, plaintext)
    mac_data = (aad + _pad16(aad) + ct + _pad16(ct)
                + struct.pack("<Q", len(aad))
                + struct.pack("<Q", len(ct)))
    return ct + _poly1305(mac_data, poly_key)


def aead_decrypt(key, nonce, ct_and_tag, aad):
    if len(ct_and_tag) < 16:
        raise ValueError("ciphertext too short")
    ct, tag = ct_and_tag[:-16], ct_and_tag[-16:]
    poly_key = _chacha_block(key, 0, nonce)[:32]
    mac_data = (aad + _pad16(aad) + ct + _pad16(ct)
                + struct.pack("<Q", len(aad))
                + struct.pack("<Q", len(ct)))
    if not hmac.compare_digest(_poly1305(mac_data, poly_key), tag):
        raise ValueError("authentication failed (tampered package "
                         "or wrong key)")
    return _chacha_xor(key, nonce, ct)


def _hkdf(ikm, salt, info, length=32):
    prk = hmac.new(salt, ikm, hashlib.sha256).digest()
    out, prev, counter = b"", b"", 1
    while len(out) < length:
        prev = hmac.new(prk, prev + info + bytes([counter]),
                        hashlib.sha256).digest()
        out += prev
        counter += 1
    return out[:length]


def fingerprint(pub):
    return hashlib.sha256(pub).hexdigest()


def _aad(sender, to, label):
    return (b"muse-hub-secret-v1\x00" + sender.encode()
            + b"\x00" + to.encode() + b"\x00" + label.encode())


def seal(sender, to, label, recipient_pub, plaintext):
    if len(plaintext) > MAX_PLAINTEXT:
        raise ValueError(f"secret exceeds {MAX_PLAINTEXT} bytes")
    if len(recipient_pub) != 32 or not any(recipient_pub):
        raise ValueError("bad recipient public key")
    eph_priv = secrets.token_bytes(32)
    epk = x25519_public(eph_priv)
    shared = x25519(eph_priv, recipient_pub)
    if not any(shared):
        raise ValueError("bad recipient public key (small order)")
    key = _hkdf(shared, epk + recipient_pub, b"muse-hub-secret-v1")
    nonce = secrets.token_bytes(12)
    ct = aead_encrypt(key, nonce, plaintext, _aad(sender, to, label))
    b64 = lambda b: base64.b64encode(b).decode()
    return {"alg": ALG, "from": sender, "to": to, "label": label,
            "epk": b64(epk), "nonce": b64(nonce),
            "ciphertext": b64(ct),
            "recipient_fp": fingerprint(recipient_pub)}


def unseal(pkg, priv):
    if pkg.get("alg") != ALG:
        raise ValueError("unsupported package alg")
    pub = x25519_public(priv)
    if pkg.get("recipient_fp") not in (None, fingerprint(pub)):
        raise ValueError("package is not sealed to this key")
    epk = base64.b64decode(pkg["epk"], validate=True)
    nonce = base64.b64decode(pkg["nonce"], validate=True)
    ct = base64.b64decode(pkg["ciphertext"], validate=True)
    if len(epk) != 32 or len(nonce) != 12:
        raise ValueError("bad package fields")
    shared = x25519(priv, epk)
    if not any(shared):
        raise ValueError("bad ephemeral key (small order)")
    key = _hkdf(shared, epk + pub, b"muse-hub-secret-v1")
    return aead_decrypt(key, nonce, ct,
                        _aad(str(pkg.get("from", "")),
                             str(pkg.get("to", "")),
                             str(pkg.get("label", ""))))


# ---- hub client -----------------------------------------------------
def _check_hub(hub):
    p = urlparse(hub or "")
    host = (p.hostname or "").lower()
    loopback = host in ("localhost", "127.0.0.1", "::1")
    if p.scheme != "https" and not (p.scheme == "http" and loopback):
        raise ValueError("hub must be https (http loopback only)")
    if p.username or p.password or p.query or p.fragment or not host:
        raise ValueError("bad hub url")
    return hub.rstrip("/")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **kw):
        raise urllib.error.HTTPError(a[0].full_url, 302,
                                     "redirect refused", None, None)


def _proxy_handler():
    """Proxy env is opt-in only (MUSE_HUB_USE_ENV_PROXY=1) and
    https-only: a stray http_proxy must not see the token, and
    http loopback traffic is never proxied. The https proxy is a
    CONNECT tunnel; TLS to the hub is still verified end to end."""
    if os.environ.get("MUSE_HUB_USE_ENV_PROXY") != "1":
        return urllib.request.ProxyHandler({})
    https_proxy = urllib.request.getproxies().get("https")
    if not https_proxy:
        return urllib.request.ProxyHandler({})
    return urllib.request.ProxyHandler({"https": https_proxy})


def _build_opener():
    # Explicit default TLS context: certificate verification is
    # never disabled, with or without the proxy opt-in.
    return urllib.request.build_opener(
        _proxy_handler(), _NoRedirect(),
        urllib.request.HTTPSHandler(
            context=ssl.create_default_context()))


_OPENER = _build_opener()


def load_local(args):
    home = os.path.expanduser("~/.muse-hub")
    cfg_path = args.config or os.path.join(home, "config.json")
    cfg = {}
    if os.path.isfile(cfg_path):
        with open(cfg_path, encoding="utf-8") as f:
            cfg = json.load(f)
    hub = _check_hub(args.hub or cfg.get("hub_url") or cfg.get("hub")
                     or "")
    worker = args.worker or cfg.get("worker") or cfg.get("name") or ""
    token_path = args.token_file or os.path.join(home, "token")
    token = ""
    if os.path.isfile(token_path):
        with open(token_path, encoding="utf-8") as f:
            token = f.read().strip()
    if not token:
        raise SystemExit("no hub token (expected ~/.muse-hub/token)")
    return hub, worker, token


def api(hub, token, method, path, body=None):
    req = urllib.request.Request(
        hub + path, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": "Bearer " + token,
                 "Content-Type": "application/json",
                 "Origin": _origin(hub),
                 "User-Agent": UA})
    try:
        with _OPENER.open(req, timeout=20) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except Exception:
            return e.code, {}


def _origin(hub):
    p = urlparse(hub)
    return f"{p.scheme}://{p.netloc}"


def key_path(args):
    return args.key_file or os.path.expanduser(
        "~/.muse-hub/secret.key")


def load_or_make_key(args, create=False):
    path = key_path(args)
    if os.path.isfile(path):
        with open(path, "rb") as f:
            priv = base64.b64decode(f.read().strip(), validate=True)
        if len(priv) != 32:
            raise SystemExit("bad local secret key file")
        return priv
    if not create:
        raise SystemExit("no local secret key; run: secret-hub.py keygen")
    priv = secrets.token_bytes(32)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(base64.b64encode(priv) + b"\n")
    return priv


def cmd_keygen(args):
    hub, worker, token = load_local(args)
    priv = load_or_make_key(args, create=True)
    pub = x25519_public(priv)
    status, body = api(hub, token, "POST", "/api/secrets/pubkey",
                       {"public_key": base64.b64encode(pub).decode()})
    if status not in (200, 201):
        raise SystemExit(f"publish pubkey failed: {status} "
                         f"{body.get('error', '')}")
    print(f"worker={body.get('worker', worker)} "
          f"fingerprint={fingerprint(pub)}")
    print("private key stays local (600), never uploaded")
    return 0


def _read_secret(args):
    if args.secret_file:
        with open(args.secret_file, "rb") as f:
            data = f.read()
        return data[:-1] if data.endswith(b"\n") else data
    if not sys.stdin.isatty():
        data = sys.stdin.buffer.read()
        return data[:-1] if data.endswith(b"\n") else data
    return getpass.getpass("secret (hidden): ").encode()


def cmd_send(args):
    hub, worker, token = load_local(args)
    if not worker:
        raise SystemExit("worker name unknown; pass --worker")
    status, body = api(hub, token, "GET",
                       "/api/secrets/pubkey?worker=" + args.to)
    if status != 200:
        raise SystemExit(f"recipient pubkey: {status} "
                         f"{body.get('error', '')} "
                         f"(recipient must run secret-hub.py keygen)")
    pub = base64.b64decode(body["public_key"], validate=True)
    # Pin check: refuse if the hub hands back a different key than
    # the one the sender verified out of band.
    if args.expect_fp and body.get("fingerprint") != args.expect_fp:
        raise SystemExit("recipient fingerprint mismatch; refusing")
    plaintext = _read_secret(args)
    if not plaintext:
        raise SystemExit("empty secret")
    pkg = seal(worker, args.to, args.label, pub, plaintext)
    if args.out:
        fd = os.open(args.out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC,
                     0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(pkg, f, ensure_ascii=False, indent=1)
        print(f"sealed package written: {args.out} "
              f"(to={args.to} fp={pkg['recipient_fp'][:16]}…)")
        return 0
    status, body = api(hub, token, "POST", "/api/secrets",
                       {**pkg, "ttl_seconds": args.ttl,
                        "burn_after_fetch": not args.keep})
    if status not in (200, 201):
        raise SystemExit(f"send failed: {status} "
                         f"{body.get('error', '')}")
    print(f"sealed id={body['secret']['id']} to={args.to} "
          f"label={args.label} expires_at={body['secret']['expires_at']}")
    return 0


def cmd_list(args):
    hub, worker, token = load_local(args)
    status, body = api(hub, token, "GET", "/api/secrets")
    if status != 200:
        raise SystemExit(f"list failed: {status} {body.get('error','')}")
    for s in body.get("received", []):
        print(f"{s['id']} from={s['from']} label={s['label']} "
              f"expires_at={s['expires_at']} burn={s['burn_after_fetch']}")
    if not body.get("received"):
        print("(no pending sealed packages)")
    return 0


def cmd_fetch(args):
    priv = load_or_make_key(args)
    if args.file:
        with open(args.file, encoding="utf-8") as f:
            pkg = json.load(f)
    else:
        if not args.id:
            raise SystemExit("fetch needs <id> or --file")
        hub, worker, token = load_local(args)
        status, body = api(hub, token, "GET",
                           "/api/secrets/" + args.id)
        if status != 200:
            raise SystemExit(f"fetch failed: {status} "
                             f"{body.get('error', '')}")
        pkg = body["secret"]
    plaintext = unseal(pkg, priv)
    if args.out:
        fd = os.open(args.out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC,
                     0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(plaintext)
        print(f"decrypted locally -> {args.out} (600, "
              f"{len(plaintext)} bytes, label={pkg.get('label')})")
    elif args.stdout:
        sys.stdout.buffer.write(plaintext)
        if not plaintext.endswith(b"\n"):
            sys.stdout.buffer.write(b"\n")
    else:
        raise SystemExit("refusing to print secret by default; "
                         "pass --out FILE (600) or explicit --stdout")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--hub"); ap.add_argument("--worker")
    ap.add_argument("--config"); ap.add_argument("--token-file")
    ap.add_argument("--key-file")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("keygen")
    p = sub.add_parser("send")
    p.add_argument("--to", required=True)
    p.add_argument("--label", required=True)
    p.add_argument("--secret-file")
    p.add_argument("--out", help="write sealed package file instead "
                                  "of uploading")
    p.add_argument("--ttl", type=int, default=86400)
    p.add_argument("--keep", action="store_true",
                   help="do not burn after first fetch")
    p.add_argument("--expect-fp",
                   help="pinned recipient fingerprint (sha256 hex)")
    sub.add_parser("list")
    p = sub.add_parser("fetch")
    p.add_argument("id", nargs="?")
    p.add_argument("--file"); p.add_argument("--out")
    p.add_argument("--stdout", action="store_true")
    args = ap.parse_args(argv)
    return {"keygen": cmd_keygen, "send": cmd_send,
            "list": cmd_list, "fetch": cmd_fetch}[args.cmd](args)


if __name__ == "__main__":
    raise SystemExit(main())
