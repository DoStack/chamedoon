"""chamedoon.info/<code>: the short link an admin adds to a forward in an outside group (adminyar.forwards)."""

from __future__ import annotations

import logging

from django.http import Http404, HttpResponseRedirect
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from adminyar import forwards
from adminyar.models import TargetGroup

logger = logging.getLogger("adminyar")


@never_cache
@require_GET
def short_link(request, code: str):
    group = TargetGroup.objects.select_related("channel").filter(code=code.lower()).first()
    if group is None:
        raise Http404
    try:
        forwards.record_click(group, request.META.get("HTTP_USER_AGENT", ""))
    except Exception:  # noqa: BLE001 - counting must never block the redirect
        logger.exception("short link click not counted")
    return HttpResponseRedirect(forwards.target_url(group))
