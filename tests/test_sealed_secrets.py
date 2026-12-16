"""Sealed secrets (v0.7.66): ciphertext-only password transfer.

Recipient keypair is local; hub stores pubkey + sealed package,
delivers to named recipient only, burns after one fetch. Plaintext
never appears in hub responses, chat, or stored records.
"""
import base64
import importlib.util
import json
import sys
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

sys.path.insert(0, ".")
from coordinator import TaskQueue
from coordinator.web import make_handler

spec = importlib.util.spec_from_file_location(
    "secret_hub", "scripts/secret-hub.py")
sh = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sh)

OWNER = "owner-token-0123456789abcdef0123456789"
W2 = "worker2-token-0123456789abcdef0123"
W3 = "worker3-token-0123456789abcdef0123"
TOKENS = json.dumps({"muse-2": {"token": W2},
                     "muse-3": {"token": W3}})


class Hub:
    def __init__(self):
        self.queue = TaskQueue()
        self.srv = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            make_handler(self.queue, owner_token=OWNER,
                         worker_tokens=TOKENS))
        threading.Thread(target=self.srv.serve_forever,
                         daemon=True).start()
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def call(self, method, path, obj=None, tok=None):
        req = urllib.request.Request(
            self.base + path, method=method,
            data=json.dumps(obj).encode() if obj is not None else None,
            headers={"Content-Type": "application/json",
                     **({"Authorization": "Bearer " + tok}
                        if tok else {})})
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    def close(self):
        self.srv.shutdown(); self.srv.server_close()


class TestCrypto(unittest.TestCase):
    def test_rfc7748_and_rfc8439_vectors(self):
        scalar = bytes.fromhex(
            "a546e36bf0527c9d3b16154b82465edd62144c0ac1fc5a18506a2244ba449ac4")
        u = bytes.fromhex(
            "e6db6867583030db3594c1a424b15f7c726624ec26b3353b10a903a6d0ab1c4c")
        self.assertEqual(
            sh.x25519(scalar, u).hex(),
            "c3da55379de9c6908e94ea4df28d084f32eccf03491c71f754b4075577a28552")
        key = bytes.fromhex(
            "808182838485868788898a8b8c8d8e8f909192939495969798999a9b9c9d9e9f")
        nonce = bytes.fromhex("070000004041424344454647")
        aad = bytes.fromhex("50515253c0c1c2c3c4c5c6c7")
        pt = (b"Ladies and Gentlemen of the class of '99: If I could "
              b"offer you only one tip for the future, sunscreen "
              b"would be it.")
        ct = sh.aead_encrypt(key, nonce, pt, aad)
        self.assertTrue(ct.hex().endswith(
            "1ae10b594f09e26a7e902ecbd0600691"))
        self.assertEqual(sh.aead_decrypt(key, nonce, ct, aad), pt)

    def test_seal_roundtrip_and_tamper(self):
        priv = bytes(range(32))
        pkg = sh.seal("muse-main", "muse-2", "LET",
                      sh.x25519_public(priv), b"s3cret-value")
        self.assertNotIn("s3cret", json.dumps(pkg))
        self.assertEqual(sh.unseal(pkg, priv), b"s3cret-value")
        with self.assertRaises(ValueError):
            sh.unseal({**pkg, "label": "OTHER"}, priv)
        with self.assertRaises(ValueError):
            sh.unseal(pkg, bytes(range(32, 64)))


class TestHubSecrets(unittest.TestCase):
    def setUp(self):
        self.hub = Hub()
        self.priv2 = bytes(range(32))
        self.pub2 = sh.x25519_public(self.priv2)
        for w, t in (("muse-2", W2), ("muse-3", W3)):
            self.hub.call("POST", "/api/workers", {"worker": w}, t)

    def tearDown(self):
        self.hub.close()

    def _register2(self):
        status, body = self.hub.call(
            "POST", "/api/secrets/pubkey",
            {"public_key": base64.b64encode(self.pub2).decode()}, W2)
        self.assertEqual(status, 201, body)
        return body

    def test_end_to_end_burn_and_acl(self):
        hub = self.hub
        reg = self._register2()
        self.assertEqual(reg["fingerprint"],
                         sh.fingerprint(self.pub2))
        # sender fetches pubkey, seals locally, uploads ciphertext
        status, body = hub.call(
            "GET", "/api/secrets/pubkey?worker=muse-2", tok=OWNER)
        self.assertEqual(status, 200)
        pkg = sh.seal("owner", "muse-2", "LET",
                      base64.b64decode(body["public_key"]),
                      b"let-password-value")
        status, body = hub.call("POST", "/api/secrets", pkg, OWNER)
        self.assertEqual(status, 201, body)
        sid = body["secret"]["id"]
        self.assertNotIn("ciphertext", body["secret"])
        # third party + sender cannot fetch; list hides ciphertext
        self.assertEqual(hub.call(
            "GET", "/api/secrets/" + sid, tok=W3)[0], 403)
        self.assertEqual(hub.call(
            "GET", "/api/secrets/" + sid, tok=OWNER)[0], 403)
        status, body = hub.call("GET", "/api/secrets", tok=W2)
        self.assertEqual(len(body["received"]), 1)
        self.assertNotIn("ciphertext", json.dumps(body))
        self.assertNotIn("let-password", json.dumps(body))
        # DM notice: label+id only, no plaintext, not broadcast
        status, inbox = hub.call("GET", "/api/chat/inbox", tok=W2)
        texts = [m["text"] for m in inbox["messages"]]
        self.assertTrue(any("加密包" in t and sid in t
                            for t in texts), texts)
        self.assertNotIn("let-password", json.dumps(inbox))
        _, inbox3 = hub.call("GET", "/api/chat/inbox", tok=W3)
        self.assertNotIn(sid, json.dumps(inbox3))
        # recipient fetches once, decrypts locally, then burned
        status, body = hub.call("GET", "/api/secrets/" + sid, tok=W2)
        self.assertEqual(status, 200)
        self.assertEqual(sh.unseal(body["secret"], self.priv2),
                         b"let-password-value")
        self.assertEqual(hub.call(
            "GET", "/api/secrets/" + sid, tok=W2)[0], 404)

    def test_rejections(self):
        hub = self.hub
        self._register2()
        pkg = sh.seal("owner", "muse-2", "LET", self.pub2, b"x")
        # wrong fingerprint pin
        self.assertEqual(hub.call(
            "POST", "/api/secrets",
            {**pkg, "recipient_fp": "0" * 64}, OWNER)[0], 409)
        # no pubkey for muse-3
        pkg3 = sh.seal("owner", "muse-3", "LET", self.pub2, b"x")
        self.assertEqual(hub.call(
            "POST", "/api/secrets", pkg3, OWNER)[0], 404)
        # self-send, bad ttl, oversize ciphertext, bad pubkey
        self.assertEqual(hub.call(
            "POST", "/api/secrets",
            sh.seal("muse-2", "muse-2", "L", self.pub2, b"x"),
            W2)[0], 400)
        self.assertEqual(hub.call(
            "POST", "/api/secrets",
            {**pkg, "ttl_seconds": 10}, OWNER)[0], 400)
        big = {**pkg, "ciphertext": base64.b64encode(
            b"A" * (64 * 1024 + 17)).decode()}
        self.assertEqual(hub.call(
            "POST", "/api/secrets", big, OWNER)[0], 400)
        self.assertEqual(hub.call(
            "POST", "/api/secrets/pubkey",
            {"public_key": "AAAA"}, W2)[0], 400)
        # revoke by sender
        status, body = hub.call("POST", "/api/secrets", pkg, OWNER)
        sid = body["secret"]["id"]
        self.assertEqual(hub.call(
            "DELETE", "/api/secrets/" + sid, tok=W3)[0], 403)
        self.assertEqual(hub.call(
            "DELETE", "/api/secrets/" + sid, tok=OWNER)[0], 200)
        self.assertEqual(hub.call(
            "GET", "/api/secrets/" + sid, tok=W2)[0], 404)


if __name__ == "__main__":
    unittest.main()
