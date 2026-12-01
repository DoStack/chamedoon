"""Who an outreach DM reached, as PostHog person properties, and what those people did next.

Every person who got a first DM carries the same four tags on their PostHog profile, from their first sent DM:

    outreach_kind      S1 S1B S2 P1 P1Q P6 G1 C1 ...  (the message model)
    outreach_variant   the wording the funnel compares (blank: "-")
    outreach_account   the sending account's slug (monis, sara ...): ours, never the recipient's
    outreach_segment   seeker | poster | courier

They are set when the DM goes out (`outreach_sent`), on every housing-bot /start and Mini App entry (`bot_start`,
`app_entry`, through home.entry) and when the recipient opens their own link (`outreach_opened`), so any funnel in
PostHog can be split by them. A join to one of our city channels by a recipient is `outreach_channel_join`.

Server side only, never a phone number, a username or a name. Nothing here raises into the caller.
"""

from __future__ import annotations

import logging

from django.db.models import Q

from outreach.models import FIRST_CONTACT_KINDS, OutreachKind, OutreachMessage, OutreachStatus

logger = logging.getLogger(__name__)

SEEKER = "seeker"
POSTER = "poster"
COURIER = "courier"

SEEKER_KINDS = {OutreachKind.S1, OutreachKind.S1B, OutreachKind.S2, OutreachKind.G1}
COURIER_KINDS = {OutreachKind.C1, OutreachKind.C2, OutreachKind.C3}

# chat_member statuses (Bot API ChatMember).
JOINED = {"member", "restricted", "administrator", "creator"}


def segment_of(kind: str) -> str:
    """G1 is someone who asked under our repost: a seeker. P6 writes to an agent about their ads: a poster."""
    if kind in SEEKER_KINDS:
        return SEEKER
    if kind in COURIER_KINDS:
        return COURIER
    return POSTER


def side_of(kind: str) -> str:
    return "courier" if kind in COURIER_KINDS else "housing"


def first_sent(telegram_id) -> OutreachMessage | None:
    """The person's first DM that went out: it decides their tags for good."""
    if not telegram_id:
        return None
    return (
        OutreachMessage.objects.filter(recipient_telegram_id=telegram_id, status=OutreachStatus.SENT, kind__in=FIRST_CONTACT_KINDS, sent_at__isnull=False)
        .select_related("account")
        .order_by("sent_at", "pk")
        .first()
    )


def person_props(message: OutreachMessage) -> dict:
    return {
        "outreach_kind": message.kind,
        "outreach_variant": message.variant or "-",
        "outreach_account": message.account.name if message.account_id else "-",
        "outreach_segment": segment_of(message.kind),
    }


def props_for(telegram_id) -> dict:
    """The tags of an outreach recipient, {} for anyone else. Never raises."""
    try:
        message = first_sent(telegram_id)
        return person_props(message) if message is not None else {}
    except Exception:  # noqa: BLE001 - attribution never breaks a sign-in or a bot start
        logger.info("outreach_props_failed", exc_info=True)
        return {}


def note_sent(message: OutreachMessage) -> None:
    """A DM went out. The person gets their tags from their first DM, even when this one is a later follow-up."""
    from telemetry import capture

    try:
        telegram_id = message.recipient_telegram_id
        if not telegram_id:
            return
        first = first_sent(telegram_id)
        capture(
            "outreach_sent",
            telegram_id=telegram_id,
            source="server",
            side=side_of(message.kind),
            properties={
                "message_id": message.pk,
                "kind": message.kind,
                "variant": message.variant or "-",
                "account": message.account.name if message.account_id else "-",
                "segment": segment_of(message.kind),
                "city": message.city,
                "first_contact": first is not None and first.pk == message.pk,
            },
            person=person_props(first) if first is not None else None,
        )
    except Exception:  # noqa: BLE001
        logger.info("outreach_sent_capture_failed", exc_info=True)


def joined(chat_member: dict) -> bool:
    old = (chat_member.get("old_chat_member") or {}).get("status")
    new = (chat_member.get("new_chat_member") or {}).get("status")
    return new in JOINED and old not in JOINED


def note_channel_join(chat_member: dict) -> bool:
    """A chat_member update: an outreach recipient joined one of our channels or groups after their first DM."""
    from django.utils import timezone

    from home.models import HomeChannel
    from telemetry import capture

    try:
        if not isinstance(chat_member, dict) or not joined(chat_member):
            return False
        user = (chat_member.get("new_chat_member") or {}).get("user") or {}
        if user.get("is_bot") or not user.get("id"):
            return False
        first = first_sent(int(user["id"]))
        if first is None or first.sent_at > timezone.now():
            return False
        chat_id = (chat_member.get("chat") or {}).get("id")
        channel = HomeChannel.objects.filter(Q(chat_id=chat_id) | Q(group_chat_id=chat_id)).first() if chat_id else None
        if channel is None:
            return False
        capture(
            "outreach_channel_join",
            telegram_id=int(user["id"]),
            source="bot_housing",
            side=side_of(first.kind),
            properties={
                "message_id": first.pk,
                "chat": "group" if channel.chat_id != chat_id else "channel",
                "channel_city": channel.city or "",
                "channel_country": channel.country,
                "by_invite": bool(chat_member.get("invite_link")),
                "hours_after_dm": round((timezone.now() - first.sent_at).total_seconds() / 3600, 1),
            },
            person=person_props(first),
        )
        return True
    except Exception:  # noqa: BLE001 - counting never stops the bot
        logger.info("outreach_join_capture_failed", exc_info=True)
        return False


def bot_link(conversation) -> str:
    """The housing bot with `o<token>`, so a /start from a chat counts as outreach (home.entry reads it as source `o`).

    A chat whose first DM row is gone still has the person's other DMs; with none at all the payload is a bare `o`.
    """
    from home import conf as home_conf

    message = conversation.first_message if conversation.first_message_id else None
    if message is None:
        theirs = OutreachMessage.objects.filter(Q(conversation=conversation) | Q(recipient_telegram_id=conversation.telegram_user_id)).exclude(token="")
        message = theirs.filter(status=OutreachStatus.SENT).order_by("sent_at", "pk").first() or theirs.order_by("pk").first()
    return home_conf.bot_start_link(f"o{message.token}" if message is not None else "o")
