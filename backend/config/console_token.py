"""Form passes for the Outreach console.

Pulse (read only, on the mini PC) draws the console pages and their forms. A form posts straight from the admin's browser
to the main site, which is the only place that writes. Pulse cannot set a CSRF cookie, so each form carries a pass that
only the two sites can make: an HMAC (PULSE_PROXY_SECRET, the secret they already share) over the admin, the action and
the target, with an expiry. The main site still checks the admin's own session and permission on every post.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import time

TTL = 2 * 60 * 60  # a page left open for two hours still works; then it is reloaded


def _secret() -> bytes:
    return os.environ.get("PULSE_PROXY_SECRET", "").encode()


def _mac(user_id: int | str, action: str, target: str, exp: int) -> str:
    message = f"console|{user_id}|{action}|{target}|{exp}".encode()
    return hmac.new(_secret(), message, hashlib.sha256).hexdigest()


def make(user_id: int | str, action: str, target: str = "", now: int | None = None) -> str:
    """"<expiry>.<signature>" for this admin, this action and this target. Empty when no secret is set."""
    if not _secret():
        return ""
    exp = (int(time.time()) if now is None else now) + TTL
    return f"{exp}.{_mac(user_id, action, str(target), exp)}"


def check(token: str, user_id: int | str, action: str, target: str = "", now: int | None = None) -> bool:
    if not _secret() or not token or "." not in token:
        return False
    raw_exp, _, signature = token.partition(".")
    if not raw_exp.isdigit():
        return False
    if int(raw_exp) < (int(time.time()) if now is None else now):
        return False
    return hmac.compare_digest(_mac(user_id, action, str(target), int(raw_exp)), signature)
