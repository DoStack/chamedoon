"""Worker endpoints of the ad-groups lane (adminyar.adgroups). Same service secret as the rest of outreach.

The worker asks for one task (forward a post, or look at a forward sent earlier) and reports facts; every rule lives in
adminyar.adgroups. The lane account (monis) and the fallback accounts (sara, saeid) get tasks; each only for forwards planned for it.
"""

from __future__ import annotations

from django.utils import timezone
from rest_framework.decorators import api_view, authentication_classes, permission_classes
from rest_framework.request import Request
from rest_framework.response import Response

from api.permissions import IsOutreachService


def _payload(request: Request) -> dict:
    return request.data if isinstance(request.data, dict) else {}


def _int(value) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


@api_view(["POST"])
@authentication_classes([])
@permission_classes([IsOutreachService])
def adgroup_next(request: Request) -> Response:
    from adminyar.adgroups import ACCOUNTS, plan, results
    from adminyar.models import AdLaneState

    account = str(_payload(request).get("account") or "")
    state = AdLaneState.load()
    now = timezone.now()
    if account not in ACCOUNTS or not state.enabled or plan.can_work(account, state, now):
        return Response({"task": None})
    results.watch()
    plan.plan_day()
    row = plan.claim_next(account)
    if row is not None:
        group, channel = row.group, row.channel
        return Response({"task": {
            "type": "forward",
            "id": row.pk,
            "group": {"username": group.username, "tg_id": group.chat_id},
            "channel": {"username": channel.username, "tg_id": channel.chat_id},
            "message_ids": row.message_ids,
        }})
    if account == state.account and plan.lane_open(state, timezone.now()):
        return Response({"task": None})
    checks = results.due_checks(now, account)
    if checks:
        log, when = checks[0]
        return Response({"task": {
            "type": "check",
            "id": log.pk,
            "when": when,
            "group": {"username": log.group.username, "tg_id": log.group.chat_id},
            "group_message_id": log.group_message_id,
        }})
    from adminyar.adgroups import joins

    member = joins.next_join(account, now)
    if member is not None:
        return Response({"task": {"type": "join", "id": member.pk, "group": {"username": member.group.username, "tg_id": member.group.chat_id}}})
    return Response({"task": None})


@api_view(["POST"])
@authentication_classes([])
@permission_classes([IsOutreachService])
def adgroup_join_result(request: Request, pk: int) -> Response:
    from adminyar.adgroups import joins
    from adminyar.models import AdMember

    row = AdMember.objects.select_related("group").filter(pk=pk).first()
    if row is None:
        return Response({"ok": False}, status=404)
    row = joins.report_join(row, str(_payload(request).get("result") or "error")[:120])
    return Response({"ok": True, "state": row.state})


@api_view(["POST"])
@authentication_classes([])
@permission_classes([IsOutreachService])
def adgroup_forward_result(request: Request, pk: int) -> Response:
    from adminyar.adgroups import results
    from adminyar.models import AdForward

    data = _payload(request)
    row = AdForward.objects.select_related("group", "channel").filter(pk=pk).first()
    if row is None:
        return Response({"ok": False}, status=404)
    row = results.report_forward(row, ok=bool(data.get("ok")), message_id=_int(data.get("message_id")), error=str(data.get("error") or "")[:160])
    before = _int(data.get("views_before"))
    if before is not None and row.status == "sent":
        from adminyar.adgroups import yieldviews

        yieldviews.record(row, "before", views=before, forwards=_int(data.get("forwards_before")))
    return Response({"ok": True, "status": row.status})


@api_view(["POST"])
@authentication_classes([])
@permission_classes([IsOutreachService])
def adgroup_check_result(request: Request, pk: int) -> Response:
    from adminyar.adgroups import results
    from adminyar.models import ForwardLog

    data = _payload(request)
    log = ForwardLog.objects.select_related("group").filter(pk=pk, source="ad").first()
    if log is None or data.get("when") not in ("1h", "24h", "72h"):
        return Response({"ok": False}, status=404)
    if data.get("error"):
        results.report_check_error(log, str(data["error"]))
        return Response({"ok": True})
    results.report_check(log, data["when"], alive=bool(data.get("alive")), views=_int(data.get("views")), reactions=_int(data.get("reactions")), replies=_int(data.get("replies")))
    return Response({"ok": True})


@api_view(["POST"])
@authentication_classes([])
@permission_classes([IsOutreachService])
def yield_next(request: Request) -> Response:
    """The next reading of a forwarded post's view counter for this account (before / after a forward). Read only for the lane."""
    from adminyar.adgroups import ACCOUNTS, yieldviews

    account = str(_payload(request).get("account") or "")
    task = yieldviews.next_task(account) if account in ACCOUNTS else None
    return Response({"task": task})


@api_view(["POST"])
@authentication_classes([])
@permission_classes([IsOutreachService])
def yield_result(request: Request, pk: int) -> Response:
    from adminyar.adgroups import yieldviews
    from adminyar.models import AdForward

    data = _payload(request)
    row = AdForward.objects.filter(pk=pk, status="sent").first()
    stage = str(data.get("stage") or "")
    if row is None or (stage not in yieldviews.STAGES and stage != yieldviews.NOW):
        return Response({"ok": False}, status=404)
    yieldviews.record(row, stage, views=_int(data.get("views")), forwards=_int(data.get("forwards")), error=str(data.get("error") or ""))
    return Response({"ok": True})


@api_view(["POST"])
@authentication_classes([])
@permission_classes([IsOutreachService])
def folders_plan(request: Request) -> Response:
    """The chat folders every agent account should have (city and country). The worker builds them from chats the account is already in."""
    from adminyar.adgroups import folders

    return Response({"folders": folders.plan()})
