"""Failed staff sign-ins at /admin/login/ are counted per address; past the limit the form answers 429 for a while.

The admin had no limit of its own, so a password could be guessed at full speed. The count lives in the cache (per
process), keyed by the address the proxy saw (web.session.client_ip), never by a header the caller writes.
"""

from __future__ import annotations

from django.contrib import admin
from django.core.cache import cache
from django.http import HttpResponse

FAIL_LIMIT = 10
WINDOW_SECONDS = 15 * 60


def _key(request) -> str:
    from web.session import client_ip

    return f"admin-login-fail:{client_ip(request) or 'unknown'}"


def _failures(request) -> int:
    return int(cache.get(_key(request)) or 0)


def _record_failure(request) -> None:
    key = _key(request)
    cache.add(key, 0, WINDOW_SECONDS)
    try:
        cache.incr(key)
    except ValueError:
        cache.set(key, 1, WINDOW_SECONDS)


def install() -> None:
    if getattr(admin.site, "_chamedoon_login_guard", False):
        return
    original = admin.site.login

    def login(request, extra_context=None):
        if request.method != "POST":
            return original(request, extra_context)
        if _failures(request) >= FAIL_LIMIT:
            response = HttpResponse("Too many sign-in attempts. Try again in 15 minutes.", status=429, content_type="text/plain")
            response["Retry-After"] = str(WINDOW_SECONDS)
            return response
        response = original(request, extra_context)
        # A good password answers a redirect; a wrong one renders the form again (200).
        if response.status_code == 200:
            _record_failure(request)
        return response

    admin.site.login = login
    admin.site._chamedoon_login_guard = True
