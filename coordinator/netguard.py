"""Outbound URL guard: bearer tokens and task data must not travel in
plaintext or be redirected to another host.

HTTPS is required except for loopback (local hub / local webhook).
Redirects are refused outright: urllib would otherwise resend the
Authorization header to the redirect target.
"""
import urllib.parse, urllib.request

LOOPBACK = {"localhost", "127.0.0.1", "::1"}

def check_url(url, allow_http=False):
    """Raise ValueError unless url is https (or loopback http)."""
    p = urllib.parse.urlparse(url or "")
    if p.scheme == "https" and p.hostname:
        return url
    if p.scheme == "http" and p.hostname and \
            (allow_http or p.hostname in LOOPBACK):
        return url
    raise ValueError(
        f"refusing plaintext/non-https URL {url!r}: use https:// "
        "(http is only allowed for loopback, or with an explicit opt-in)")

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError(f"refusing redirect to {newurl!r}")

_OPENER = urllib.request.build_opener(_NoRedirect)

def urlopen(req, timeout=30):
    return _OPENER.open(req, timeout=timeout)
