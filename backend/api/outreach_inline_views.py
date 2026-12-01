"""Worker endpoints of the outreach «glass button» cards (home/inline_buttons.py). Same service secret as the rest."""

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
def outreach_inline_next(request: Request) -> Response:
    from home.inline_buttons import next_card

    return Response({"card": next_card(str(_payload(request).get("account") or ""))})


@api_view(["POST"])
@authentication_classes([])
@permission_classes([IsOutreachService])
def outreach_inline_result(request: Request, pk: int) -> Response:
    from home.inline_buttons import card_result

    data = _payload(request)
    try:
        message_id = int(data.get("telegram_message_id")) if data.get("telegram_message_id") not in {None, ""} else None
    except (TypeError, ValueError):
        message_id = None
    card = card_result(pk, ok=bool(data.get("ok")), telegram_message_id=message_id, error=str(data.get("error") or "")[:64])
    if card is None:
        return Response({"detail": "Unknown card"}, status=status.HTTP_404_NOT_FOUND)
    return Response({"id": card.pk, "status": card.status})
