"""POST /api/internal/agent-events/: events from agents that do not live in this app.

Senders: the Instagram agent on VM 101 and the host-health script on bigde-vps. Auth: header `X-Agent-Events-Secret`
equal to AGENT_EVENTS_SECRET (constant-time compare; no secret configured = every call refused). Only these agents may
write here, each event needs its own `ext_id` (a resent event is stored once), and nothing is ever updated or deleted.
"""

from __future__ import annotations

import hmac
import json
from datetime import datetime, timedelta

from django.conf import settings
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from activity.record import record

ALLOWED_AGENTS = {"instagram", "host_health", "ig_engage"}
MAX_EVENTS = 200
MAX_BODY = 256 * 1024
MAX_METRICS = 4096


def _authorized(request) -> bool:
    expected = (getattr(settings, "AGENT_EVENTS_SECRET", "") or "").strip()
    provided = (request.headers.get("X-Agent-Events-Secret") or "").strip()
    return bool(expected and provided) and hmac.compare_digest(provided.encode(), expected.encode())


def _text(value, limit: int) -> str:
    return str(value or "").strip()[:limit]


def clean(item: dict, now: datetime) -> tuple[dict | None, str]:
    """A checked event, or (None, why)."""
    if not isinstance(item, dict):
        return None, "not an object"
    agent = _text(item.get("agent"), 16)
    if agent not in ALLOWED_AGENTS:
        return None, "agent not allowed"
    ext_id, action, outcome = _text(item.get("ext_id"), 80), _text(item.get("action"), 32), _text(item.get("outcome"), 16)
    if not ext_id or not action or not outcome:
        return None, "ext_id, action and outcome are required"
    try:
        ts = datetime.fromisoformat(str(item.get("ts")).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None, "bad ts"
    if ts.tzinfo is None:
        return None, "ts needs a timezone"
    if ts > now + timedelta(hours=1) or ts < now - timedelta(days=400):
        return None, "ts out of range"
    metrics = item.get("metrics") or {}
    if not isinstance(metrics, dict) or len(json.dumps(metrics, default=str)) > MAX_METRICS:
        return None, "metrics must be a small object"
    link = _text(item.get("link"), 300)
    if link and not link.startswith("https://"):
        return None, "link must be https"
    return {
        "agent": agent, "action": action, "outcome": outcome, "ts": ts, "ext_id": ext_id, "metrics": metrics, "link": link,
        "actor": _text(item.get("actor"), 64), "target_kind": _text(item.get("target_kind"), 16), "target_id": _text(item.get("target_id"), 64),
        "target_label": _text(item.get("target_label"), 160), "reason": _text(item.get("reason"), 500),
    }, ""


@csrf_exempt
@require_POST
def agent_events(request):
    if not _authorized(request):
        return JsonResponse({"ok": False, "error": "forbidden"}, status=403)
    if len(request.body or b"") > MAX_BODY:
        return JsonResponse({"ok": False, "error": "too large"}, status=413)
    try:
        data = json.loads(request.body or b"{}")
    except ValueError:
        return JsonResponse({"ok": False, "error": "bad json"}, status=400)
    events = data.get("events") if isinstance(data, dict) else None
    if not isinstance(events, list) or len(events) > MAX_EVENTS:
        return JsonResponse({"ok": False, "error": f"events must be a list of at most {MAX_EVENTS}"}, status=400)
    now = timezone.now()
    stored, refused = 0, []
    for index, item in enumerate(events):
        event, why = clean(item, now)
        if event is None:
            refused.append({"index": index, "why": why})
            continue
        agent, action, outcome = event.pop("agent"), event.pop("action"), event.pop("outcome")
        if record(agent, action, outcome, **event) is not None:
            stored += 1
    return JsonResponse({"ok": True, "stored": stored, "duplicates_or_failed": len(events) - stored - len(refused), "refused": refused[:20]})
