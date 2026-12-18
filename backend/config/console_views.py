"""The one write endpoint of the Outreach console: POST /admin/outreach-console/act/.

Pulse draws the pages read only. Its forms post here, to the main site, from the admin's browser. Checks, in order:
POST only; the browser's Origin (or Referer) is this site; the admin's own session is an active staff login; the pass on
the form (made by Pulse, signed with the secret both sites share) matches this admin, action and target and has not
expired; the admin holds the action's permission (outreach.console.allowed). No new public port and no write database
role on the Pulse VM. Then it redirects back to the Pulse page with a short result code.
"""

from __future__ import annotations

import logging
from urllib.parse import urlencode, urlparse

from django.http import HttpResponse, HttpResponseNotAllowed, HttpResponseRedirect
from django.views.decorators.csrf import csrf_exempt

from config import console_token
from outreach import console

log = logging.getLogger(__name__)

BACK_PREFIX = "/admin/pulse/console/"
PARAM_KEYS = ("field", "value", "why", "hours")
MAX_PARAM = 200


def _same_site(request) -> bool:
    for header in ("Origin", "Referer"):
        raw = request.headers.get(header, "")
        if raw:
            return bool(urlparse(raw).netloc) and urlparse(raw).netloc == request.get_host()
    return False


def _back(raw: str) -> str:
    """Only a console page of Pulse on this site, never another host or a protocol-relative link."""
    raw = (raw or "").strip()
    if not raw.startswith(BACK_PREFIX) or "//" in raw or "\\" in raw or any(ch in raw for ch in "\r\n\t"):
        return BACK_PREFIX
    return raw


def _redirect(back: str, **result) -> HttpResponseRedirect:
    path, _, query = back.partition("?")
    kept = [pair for pair in query.split("&") if pair and not pair.startswith(("said=", "what=", "code="))]
    kept.append(urlencode(result))
    return HttpResponseRedirect(f"{path}?{'&'.join(kept)}")


@csrf_exempt
def act(request):
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])
    user = request.user
    if not (user.is_authenticated and user.is_active and user.is_staff):
        return HttpResponse("Sign in to the admin first.", status=403, content_type="text/plain")
    if not _same_site(request):
        return HttpResponse("Wrong origin.", status=403, content_type="text/plain")
    action = request.POST.get("action", "")
    target = request.POST.get("target", "")
    back = _back(request.POST.get("next", ""))
    if not console_token.check(request.POST.get("pass", ""), user.pk, action, target):
        return _redirect(back, said="err", what=action, code="expired")
    params = {key: request.POST.get(key, "")[:MAX_PARAM] for key in PARAM_KEYS}
    try:
        result = console.run(user, action, target, params)
    except console.ConsoleError as error:
        log.info("console: %s by %s refused: %s", action, user.get_username(), error.code)
        return _redirect(back, said="err", what=action, code=error.code)
    log.info("console: %s %s by %s changed %s", action, target, user.get_username(), result.changed)
    return _redirect(back, said="ok" if result.changed else "noop", what=action, code=result.note)
