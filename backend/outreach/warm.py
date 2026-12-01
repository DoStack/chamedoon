"""One warm follow-up after a reply (review 2026-12-01 §7.7, approved by Mohammad; OUTREACH_V2=warm).

70 people answered our first message but never opened their link or started the bot. 24 hours after their last
message, one short message with a real reason to come in:

- a seeker: how many new ads under their budget came in since (only when at least one real new fit exists);
- a poster: how many people outside our team viewed their ad (only when 3 or more).

Never more than one per chat, never into a chat where a proactive message of ours is still unanswered (rule 18: our
replies to their last message are answers, not proactive), only in the person's 10:00-20:00, never to someone who
stopped us. The text is queued as an agent turn of the chat's own account; if they write before it goes, it is dropped.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from django.utils import timezone

from home.alerts import city_fa
from home.models import HomeAlert, ListingKind, ListingStatus
from outreach import agent, cities, conf, templates
from outreach.models import (
    ConversationState,
    OutreachConversation,
    OutreachKind,
    OutreachMessage,
    OutreachStatus,
    OutreachTurn,
    TurnDirection,
    TurnStatus,
)

AFTER = timedelta(hours=24)
# Older than this, the chat is cold: a message then is a cold follow-up, which we do not send.
UNTIL = timedelta(hours=72)
ACTION = "warm_followup"
MIN_VIEWS = templates.MIN_COUNT


def on() -> bool:
    return conf.v2("warm") and conf.agent_enabled()


def due(conversation: OutreachConversation, now: datetime) -> bool:
    """The chat may get its one warm follow-up now."""
    from outreach.services import is_opted_out

    first = conversation.first_message
    if conversation.state != ConversationState.OPEN or first is None:
        return False
    if first.opened_at or first.bot_started_at or first.member_at or first.stopped_at:
        return False
    turns = conversation.turns
    if turns.filter(action=ACTION).exists():
        return False
    last_in = turns.filter(direction=TurnDirection.IN).order_by("-created_at").first()
    if last_in is None or not (now - UNTIL <= last_in.created_at <= now - AFTER):
        return False
    if turns.filter(direction=TurnDirection.OUT, status__in=[TurnStatus.PENDING, TurnStatus.ANSWERING]).exists():
        return False
    proactive = OutreachMessage.objects.filter(
        conversation=conversation, kind__in=[OutreachKind.P3, OutreachKind.P5, OutreachKind.P1G], created_at__gt=last_in.created_at
    ).exclude(status=OutreachStatus.SKIPPED)
    if proactive.exists():
        # Rule 18: a proactive message of ours is already waiting for an answer.
        return False
    if is_opted_out(username=conversation.username, telegram_user_id=conversation.telegram_user_id):
        return False
    return cities.in_send_window(first.country or "CA", first.city, now) if first.city else False


def text_for(conversation: OutreachConversation, now: datetime) -> str:
    """The follow-up text, or "" when there is no real number to tell."""
    first = conversation.first_message
    name = templates.persian_name(first.recipient_name, first.recipient_username)
    hello = f"سلام {name} جان،" if name else "سلام،"
    listings = agent._listings(conversation)
    last_in = conversation.turns.filter(direction=TurnDirection.IN).order_by("-created_at").values_list("created_at", flat=True).first()
    if agent.vertical_of(conversation) == "seeker":
        from home.alerts import provable_matches
        from outreach.housing import teaser

        wanted = next((item for item in listings if item.kind == ListingKind.WANTED and item.status == ListingStatus.ACTIVE), None)
        alert = HomeAlert.objects.filter(wanted_listing=wanted, active=True).first() if wanted is not None else None
        if alert is None or not alert.max_price:
            return ""
        fresh = [item for item in provable_matches(alert, limit=50) if item.first_seen and item.first_seen >= last_in]
        if not fresh:
            return ""
        money = templates.money(alert.max_price, alert.currency)
        place = city_fa(alert.city) or alert.city
        kind = (alert.property_types or [""])[0] if len(alert.property_types or []) == 1 else ""
        link = agent._feed_link(conversation, band=(0, int(alert.max_price)), kind=kind)
        if len(fresh) >= templates.MIN_COUNT:
            return f"{hello} از دیروز {templates.fa_number(len(fresh))} تا آگهی تازه زیر {money} تو {place} اومده: {link}"
        return f"{hello} از دیروز آگهی تازه زیر {money} تو {place} اومده؛ مثلاً {teaser(fresh[0])}.\n{link}"
    own = agent._own_offer(listings)
    if own is None:
        return ""
    from home.stats import counts

    from outreach import completion

    views = counts(own, outside=True, exclude=(conversation.telegram_user_id,))["views"]
    if views < MIN_VIEWS:
        return ""
    return f"{hello} تا الان {templates.fa_number(views)} نفر آگهی‌تون رو تو چمدون دیدن: {completion.view_link(own, first.token)}"


def build(result=None, *, now: datetime | None = None, dry_run: bool = False) -> list[OutreachTurn]:
    """Queue the due follow-ups. Returns the turns (unsaved on a dry run)."""
    from outreach import guard

    if not on():
        return []
    now = now or timezone.now()
    made: list[OutreachTurn] = []
    chats = OutreachConversation.objects.filter(state=ConversationState.OPEN, last_inbound_at__gte=now - UNTIL, last_inbound_at__lte=now - AFTER)
    for conversation in chats.select_related("first_message", "account"):
        if not due(conversation, now):
            continue
        text = text_for(conversation, now)
        if not text:
            continue
        try:
            text = guard.check(text, earlier=agent._sent_texts(conversation))
        except guard.Blocked:
            continue
        turn = OutreachTurn(conversation=conversation, direction=TurnDirection.OUT, text=text, status=TurnStatus.PENDING, action=ACTION)
        if not dry_run:
            turn.save()
        made.append(turn)
    return made
