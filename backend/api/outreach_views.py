"""Endpoints for the outreach worker (outreach_worker/) that holds the Telegram account."""

from __future__ import annotations

from django.utils import timezone
from rest_framework import status
from rest_framework.decorators import api_view, authentication_classes, permission_classes
from rest_framework.request import Request
from rest_framework.response import Response

from api.permissions import IsOutreachService
from matching.models import Match
from outreach.accounts import claim_for_account, record_account_heartbeat, record_session_invalid
from outreach.messages import posted_at_for
from outreach.models import OutreachAccount, OutreachMessage
from outreach.services import (
    OutreachConflict,
    build_outreach_queue,
    building_enabled,
    candidate_report,
    hold_message,
    preview_messages,
    record_heartbeat,
    record_opt_out,
    record_reply,
    record_result,
    release_message,
    skip_reason,
    status_summary,
    valid_matches,
)


def _payload(request: Request) -> dict:
    return request.data if isinstance(request.data, dict) else {}


def _int_or_none(value) -> int | None:
    try:
        return int(value) if value not in {None, ""} else None
    except (TypeError, ValueError):
        return None


def _message_json(message: OutreachMessage) -> dict:
    from outreach.services import video_for
    from outreach.videos import caption_for

    # The video never rides with a first message: it is a job of its own, after the person answered.
    video_only = bool(getattr(message, "video_only", False))
    return {
        "id": message.pk,
        "username": message.recipient_username,
        "telegram_user_id": message.recipient_telegram_id,
        "text": "" if video_only else message.text,
        "video": video_for(message) if video_only else "",
        "video_only": video_only,
        "caption": caption_for(message) if video_only else "",
    }


@api_view(["POST"])
@authentication_classes([])
@permission_classes([IsOutreachService])
def outreach_claim(request: Request) -> Response:
    account = _payload(request).get("account")
    if not account:
        # Limits and pauses are per account, so a claim that names none gets nothing.
        return Response({"message": None, "reason": "account_required"})
    record_account_heartbeat(account)
    message, reason = claim_for_account(account)
    return Response({"message": _message_json(message) if message else None, "reason": reason})


@api_view(["POST"])
@authentication_classes([])
@permission_classes([IsOutreachService])
def outreach_result(request: Request, pk: int) -> Response:
    message = OutreachMessage.objects.filter(pk=pk).first()
    if message is None:
        return Response({"detail": "Unknown outreach message"}, status=status.HTTP_404_NOT_FOUND)
    data = _payload(request)
    try:
        record_result(
            message,
            outcome=str(data.get("outcome") or ""),
            error_code=str(data.get("error_code") or ""),
            error_detail=str(data.get("error_detail") or ""),
            recipient_telegram_id=_int_or_none(data.get("recipient_telegram_id")),
            telegram_message_id=_int_or_none(data.get("telegram_message_id")),
            retry_after_seconds=_int_or_none(data.get("retry_after_seconds")),
        )
    except OutreachConflict as exc:
        return Response({"detail": str(exc)}, status=status.HTTP_409_CONFLICT)
    except ValueError as exc:
        return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
    return Response({"id": message.pk, "status": message.status})


@api_view(["POST"])
@authentication_classes([])
@permission_classes([IsOutreachService])
def outreach_video_result(request: Request, pk: int) -> Response:
    from outreach.videos import record_video

    data = _payload(request)
    message = record_video(pk, ok=bool(data.get("ok")), error=str(data.get("error") or ""), telegram_message_id=_int_or_none(data.get("telegram_message_id")))
    if message is None:
        return Response({"detail": "Unknown outreach message"}, status=status.HTTP_404_NOT_FOUND)
    return Response({"id": message.pk, "video_sent_at": message.video_sent_at, "video_error": message.video_error})


@api_view(["POST"])
@authentication_classes([])
@permission_classes([IsOutreachService])
def outreach_hold(request: Request, pk: int) -> Response:
    return _change_status(pk, hold_message, reason=str(_payload(request).get("reason") or ""))


@api_view(["POST"])
@authentication_classes([])
@permission_classes([IsOutreachService])
def outreach_release(_request: Request, pk: int) -> Response:
    return _change_status(pk, release_message)


def _change_status(pk: int, change, **kwargs) -> Response:
    message = OutreachMessage.objects.filter(pk=pk).first()
    if message is None:
        return Response({"detail": "Unknown outreach message"}, status=status.HTTP_404_NOT_FOUND)
    try:
        change(message, **kwargs)
    except OutreachConflict as exc:
        return Response({"detail": str(exc)}, status=status.HTTP_409_CONFLICT)
    return Response({"id": message.pk, "status": message.status})


@api_view(["POST"])
@authentication_classes([])
@permission_classes([IsOutreachService])
def outreach_opt_out(request: Request) -> Response:
    data = _payload(request)
    opt_out = record_opt_out(
        username=str(data.get("username") or ""),
        telegram_user_id=_int_or_none(data.get("telegram_user_id")),
    )
    if opt_out is None:
        return Response({"detail": "username or telegram_user_id is required"}, status=status.HTTP_400_BAD_REQUEST)
    return Response({"ok": True})


@api_view(["POST"])
@authentication_classes([])
@permission_classes([IsOutreachService])
def outreach_reply(request: Request) -> Response:
    data = _payload(request)
    message = record_reply(
        username=str(data.get("username") or ""),
        telegram_user_id=_int_or_none(data.get("telegram_user_id")),
    )
    return Response({"ok": True, "message_id": message.pk if message else None})


@api_view(["GET"])
@authentication_classes([])
@permission_classes([IsOutreachService])
def outreach_groups(request: Request) -> Response:
    """The discussion groups of our city channels: the worker listens there for questions under our reposts."""
    from home.models import HomeChannel

    groups = HomeChannel.objects.exclude(group_chat_id__isnull=True).values_list("group_chat_id", flat=True)
    return Response({"groups": sorted(set(groups))})


def _group_live(data: dict) -> Response:
    """A reply to one of our messages, or an @mention of our account, in a group the group agent works in (Group Scout)."""
    from outreach.groupagent import feedback

    chat, message, user = _int_or_none(data.get("chat_tg_id")), _int_or_none(data.get("message_id")), _int_or_none(data.get("user_id"))
    if not chat or not message or not user:
        return Response({"detail": "chat_tg_id, message_id and user_id are required"}, status=status.HTTP_400_BAD_REQUEST)
    reason = feedback.live(
        account_name=str(data.get("account") or ""),
        chat_tg_id=chat,
        message_id=message,
        user_id=user,
        username=str(data.get("username") or "")[:64],
        text=str(data.get("text") or "")[:1000],
        reply_to_id=_int_or_none(data.get("reply_to_id")),
        mention=bool(data.get("mention")),
        is_bot=bool(data.get("is_bot")),
    )
    return Response({"queued": reason == "", "reason": reason})


@api_view(["POST"])
@authentication_classes([])
@permission_classes([IsOutreachService])
def outreach_group_question(request: Request) -> Response:
    """A reply under one of our reposts in a discussion group. Queues at most one guide DM for the asker."""
    from outreach.guide import record_question

    data = _payload(request)
    if data.get("live"):
        return _group_live(data)
    group_chat_id = _int_or_none(data.get("group_chat_id"))
    group_message_id = _int_or_none(data.get("group_message_id"))
    channel_post_id = _int_or_none(data.get("channel_post_id"))
    asker_id = _int_or_none(data.get("asker_id"))
    if not group_chat_id or not group_message_id or not channel_post_id or not asker_id:
        return Response({"detail": "group_chat_id, group_message_id, channel_post_id and asker_id are required"}, status=status.HTTP_400_BAD_REQUEST)
    reason = record_question(
        account_name=str(data.get("account") or ""),
        group_chat_id=group_chat_id,
        group_message_id=group_message_id,
        channel_post_id=channel_post_id,
        asker_id=asker_id,
        asker_username=str(data.get("asker_username") or "")[:64],
        asker_name=str(data.get("asker_name") or "")[:128],
        is_bot=bool(data.get("is_bot")),
        text=str(data.get("text") or ""),
    )
    return Response({"queued": reason == "", "reason": reason})


@api_view(["POST"])
@authentication_classes([])
@permission_classes([IsOutreachService])
def outreach_inbound(request: Request) -> Response:
    """One private message to a sending account. The worker fetches the photo only when asked."""
    from outreach.agent import record_inbound

    data = _payload(request)
    telegram_id = _int_or_none(data.get("telegram_user_id"))
    message_id = _int_or_none(data.get("message_id"))
    if not telegram_id or message_id is None:
        return Response({"detail": "telegram_user_id and message_id are required"}, status=status.HTTP_400_BAD_REQUEST)
    found = record_inbound(
        str(data.get("account") or ""),
        telegram_id,
        str(data.get("username") or "")[:32],
        message_id,
        str(data.get("text") or ""),
        bool(data.get("has_photo")),
        has_video=bool(data.get("has_video")),
        sent_at=str(data.get("sent_at") or ""),
        media=str(data.get("media") or "")[:16],
    )
    return Response({"known": found.known, "turn_id": found.turn.pk if found.turn else None, "want_photo": found.want_photo})


@api_view(["POST"])
@authentication_classes([])
@permission_classes([IsOutreachService])
def outreach_outbound(request: Request) -> Response:
    """A message the account sent by hand. It keeps the agent from answering what a person already answered."""
    from outreach.agent import record_outbound

    data = _payload(request)
    telegram_id = _int_or_none(data.get("telegram_user_id"))
    message_id = _int_or_none(data.get("message_id"))
    if not telegram_id or message_id is None:
        return Response({"detail": "telegram_user_id and message_id are required"}, status=status.HTTP_400_BAD_REQUEST)
    turn = record_outbound(str(data.get("account") or ""), telegram_id, message_id, str(data.get("text") or ""), sent_at=str(data.get("sent_at") or ""), via_bot=bool(data.get("via_bot")))
    return Response({"turn_id": turn.pk if turn else None})


@api_view(["GET"])
@authentication_classes([])
@permission_classes([IsOutreachService])
def outreach_chats(request: Request) -> Response:
    """The people this account is chatting with, so the worker can catch up on what it missed while down, and the
    people it sent a first message to, so the dialog scan reads only outreach chats (2026-12-01: fateme's personal
    chats were scanned and posted as «از کسی که بهش پیام نداده بودیم» every 10 minutes)."""
    from outreach.models import FIRST_CONTACT_KINDS, OutreachConversation, OutreachMessage, OutreachStatus

    name = str(request.query_params.get("account") or "").lower()
    ids = list(OutreachConversation.objects.filter(account__name=name).values_list("telegram_user_id", flat=True)[:500])
    sent = OutreachMessage.objects.filter(account__name=name, status=OutreachStatus.SENT, kind__in=FIRST_CONTACT_KINDS)
    recipient_ids = sorted({value for value in sent.values_list("recipient_telegram_id", flat=True) if value})
    usernames = sorted({value.lower() for value in sent.values_list("recipient_username", flat=True) if value})
    return Response({"telegram_user_ids": ids, "recipient_ids": recipient_ids, "recipient_usernames": usernames})


@api_view(["POST"])
@authentication_classes([])
@permission_classes([IsOutreachService])
def outreach_turn_photo(request: Request, pk: int) -> Response:
    from outreach.photos import attach_chat_photo

    result = attach_chat_photo(pk, str(_payload(request).get("data") or ""))
    return Response(result, status=status.HTTP_200_OK if result.get("ok") else status.HTTP_400_BAD_REQUEST)


@api_view(["POST"])
@authentication_classes([])
@permission_classes([IsOutreachService])
def outreach_agent_next(request: Request) -> Response:
    from outreach.agent import next_reply

    return Response({"reply": next_reply(str(_payload(request).get("account") or ""))})


@api_view(["POST"])
@authentication_classes([])
@permission_classes([IsOutreachService])
def outreach_turn_sent(request: Request, pk: int) -> Response:
    from outreach.agent import reply_sent

    data = _payload(request)
    turn = reply_sent(pk, ok=bool(data.get("ok")), telegram_message_id=_int_or_none(data.get("telegram_message_id")), error=str(data.get("error") or ""))
    if turn is None:
        return Response({"detail": "Unknown turn"}, status=status.HTTP_404_NOT_FOUND)
    return Response({"id": turn.pk, "status": turn.status})


@api_view(["POST"])
@authentication_classes([])
@permission_classes([IsOutreachService])
def outreach_heartbeat(request: Request) -> Response:
    record_heartbeat()
    data = _payload(request)
    record_account_heartbeat(data.get("account"))
    if data.get("telegram_user_id"):
        from home.inline_buttons import record_account_identity

        record_account_identity(data.get("account"), data.get("telegram_user_id"))
    from outreach.health import self_check

    self_check()
    if data.get("session_invalid"):
        account = OutreachAccount.objects.filter(name=str(data.get("account") or "")).first()
        if account is not None:
            record_session_invalid(account, str(data.get("error") or "")[:64])
    from outreach.accounts import record_spambot, spambot_due

    if data.get("spambot"):
        record_spambot(data.get("account"), str(data.get("spambot")))
    return Response({**status_summary(), "spambot_check": spambot_due(data.get("account"))})


@api_view(["POST"])
@authentication_classes([])
@permission_classes([IsOutreachService])
def outreach_build(_request: Request) -> Response:
    """Same as the daily cron, for when the worker should not wait for it."""
    if not building_enabled():
        return Response({"ok": False, "error": "outreach disabled"}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
    return Response({"ok": True, **build_outreach_queue().as_dict()})


@api_view(["GET"])
@authentication_classes([])
@permission_classes([IsOutreachService])
def outreach_candidates(_request: Request) -> Response:
    """Read-only: every imported demand with a live match and why it would or would not get a DM."""
    return Response({"candidates": candidate_report()})


@api_view(["GET"])
@authentication_classes([])
@permission_classes([IsOutreachService])
def outreach_preview(request: Request) -> Response:
    limit = _int_or_none(request.query_params.get("limit")) or 5
    now = timezone.now()
    return Response(
        {
            **status_summary(now),
            "messages": [_preview_json(message, now) for message in preview_messages(limit, now)],
        }
    )


def _preview_json(message: OutreachMessage, now) -> dict:
    """The message plus what an operator needs to judge it: travelers, source post, skip reason."""
    demand = message.demand_request
    row = {
        **_message_json(message),
        "kind": message.kind,
        "city": message.city,
        "skip": skip_reason(message, now),
    }
    if demand is None:
        return {**row, "source_url": message.listing.post.source_url if message.listing else "", "travelers": []}
    return {
        **row,
        "source_url": demand.source_url,
        "posted_at": posted_at_for(demand).isoformat(),
        "travelers": [_traveler_json(match) for match in valid_matches(demand, now)],
    }


def _traveler_json(match: Match) -> dict:
    supply = match.supply_request
    return {
        "request_id": supply.pk,
        "username": supply.user.telegram_username or "",
        "flight_date": supply.flight_date.isoformat() if supply.flight_date else None,
        "date_from": supply.date_from.isoformat(),
        "date_to": supply.date_to.isoformat(),
        "capacity_kg": str(supply.capacity_kg) if supply.capacity_kg is not None else None,
        "score": str(match.score),
        "imported": supply.imported,
    }
