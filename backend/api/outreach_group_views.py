"""Worker endpoints of the group agent (outreach/groupagent). Same service secret as the rest.

The worker asks for work and reports facts; every limit and decision lives in `outreach.groupagent`.
"""

from __future__ import annotations

from rest_framework import status
from rest_framework.decorators import api_view, authentication_classes, permission_classes
from rest_framework.request import Request
from rest_framework.response import Response

from api.permissions import IsOutreachService


def _payload(request: Request) -> dict:
    return request.data if isinstance(request.data, dict) else {}


@api_view(["POST"])
@authentication_classes([])
@permission_classes([IsOutreachService])
def outreach_group_next(request: Request) -> Response:
    from outreach.groupagent import planner
    from outreach.models import OutreachAccount

    account = OutreachAccount.objects.filter(name=str(_payload(request).get("account") or "")).first()
    if account is None:
        return Response({"task": None})
    # the source scout first: its readers need not have the group job on; it has its own caps and switch
    from outreach.scout import planner as scout_planner

    action = scout_planner.next_task(account) or planner.next_task(account)
    if action is None:
        return Response({"task": None})
    group = action.group
    task = {
        "id": action.pk,
        "kind": action.kind,
        "text": action.text,
        "reply_to_id": action.reply_to_id,
        "reread": action.text == "reread_after_delete",
        "parent_message_id": action.parent.tg_message_id if action.parent_id else None,
        "group": None
        if group is None
        else {"id": group.pk, "username": group.username, "tg_id": group.tg_id, "title": group.title, "admin_username": group.admin_username, "admin_user_id": group.admin_user_id},
    }
    if action.kind == "ask_admin":
        # the open message for the group's admin; the ask text comes from `action.text`
        task["text"] = action.text
    return Response({"task": task})


@api_view(["POST"])
@authentication_classes([])
@permission_classes([IsOutreachService])
def outreach_group_result(request: Request, pk: int) -> Response:
    from outreach.groupagent import results
    from outreach.models import OutreachGroupAction

    data = _payload(request)
    action = OutreachGroupAction.objects.select_related("group", "account", "parent").filter(pk=pk).first()
    if action is None:
        return Response({"detail": "Unknown task"}, status=status.HTTP_404_NOT_FOUND)
    body = data.get("data") if isinstance(data.get("data"), dict) else {}
    if data.get("error") and "error" not in body:
        body = {**body, "error": str(data["error"])[:200]}
    outcome = results.apply(action, bool(data.get("ok")), body)
    return Response({"id": action.pk, "outcome": outcome})
