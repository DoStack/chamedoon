"""«Glass button» cards: an outreach account sends a card with the housing bot's buttons, through the bot's inline mode.

A Telegram user account cannot attach its own inline keyboard. It can send a result of a bot's inline mode
(messages.sendInlineBotResult), and that message carries the bot's buttons and «via @bot». So:

1. After a person replied, outreach v2's `send_second_message(conversation)` calls `send_second_message_inline`.
   With the feature on, the conversation gets an A/B variant once (`inline` or `plain`, `inline_buttons_share`).
   For `inline` a card row is queued and the caller sends no plain link.
2. The worker claims the card (`next_card`), types `@chamedoon_home_bot c<id>.<signature>` from the conversation's
   account (Telethon inline query) and sends the one result into that chat, then reports back (`card_result`).
3. The bot answers inline queries here. Only our own outreach accounts (OutreachAccount.telegram_user_id) get a
   result, and only for a card signed by the server and queued for that very account. Everyone else gets an empty,
   personal, uncached answer, and only a count is logged.
4. The buttons carry `src-ib-<token>` (Mini App) and `ib<token>` / `..._src-ib-<token>` (bot start). home.entry
   reads them as source `ib` and calls `note_tap`. `inline_report` compares both variants.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import os
import random
import re
import secrets
import string
from datetime import timedelta

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone

logger = logging.getLogger("home")

SEEKER = "seeker"
POSTER = "poster"
INLINE = "inline"
PLAIN = "plain"
VARIANTS = (INLINE, PLAIN)

CARD_LIMIT = 3  # listings named on a seeker card
CARD_TTL = timedelta(hours=6)  # a card not sent by then is never rendered
RECLAIM_AFTER = timedelta(minutes=10)  # a card the worker took and never reported goes back to the queue
MAX_ATTEMPTS = 3
TOKEN_LENGTH = 10
_TOKEN_ALPHABET = string.ascii_lowercase + string.digits
_QUERY = re.compile(r"^c(\d{1,12})\.([A-Za-z0-9_-]{22})$")
_TAP = re.compile(r"(?:^ib|^ib-|_src-ib-|^src-ib-)([a-z0-9]{%d})(?:_|$)" % TOKEN_LENGTH)
_KEY_LABEL = b"chamedoon-inline-buttons-v1"

OPEN_SEEKER = "باز کردن آگهی‌ها"
OPEN_POSTER = "باز کردن آگهی"
NOTIFY = "خبرم کن"
# A poster card with a number to show says so on its button: 0 taps on the last 12 plain ones (2026-12-13).
OPEN_POSTER_VIEWS = "دیدن بازدیدهای آگهی"
OPEN_POSTER_DEMAND = "دیدن آگهی‌تون روی چمدون"

SEEKER_KINDS = {"S1", "S1B", "S2"}
POSTER_KINDS = {"P1", "P1Q", "P1G", "P3", "P5"}


# ---------------------------------------------------------------------------
# Signing.


def _key() -> bytes:
    """OUTREACH_INLINE_SECRET, else derived from the worker's service secret. Never from a public hash: no key, no card."""
    secret = (os.environ.get("OUTREACH_INLINE_SECRET") or getattr(settings, "OUTREACH_INLINE_SECRET", "") or "").strip()
    secret = secret or (getattr(settings, "OUTREACH_SERVICE_SECRET", "") or "").strip()
    if not secret:
        return b""
    return hmac.new(secret.encode(), _KEY_LABEL, hashlib.sha256).digest()


def signature(card) -> str:
    key = _key()
    if not key:
        return ""
    digest = hmac.new(key, f"ib:{card.pk}:{card.token}".encode(), hashlib.sha256).digest()[:16]
    return base64.urlsafe_b64encode(digest).decode().rstrip("=")


def query_for(card) -> str:
    """What the worker types after @bot. Short, and useless without the server's key."""
    sig = signature(card)
    return f"c{card.pk}.{sig}" if sig else ""


def new_token() -> str:
    return "".join(secrets.choice(_TOKEN_ALPHABET) for _ in range(TOKEN_LENGTH))


# ---------------------------------------------------------------------------
# Who may ask.


def allowed_ids() -> set[int]:
    """Telegram ids of our enabled outreach accounts, as their workers reported them. Read from the DB on every query."""
    from outreach.models import OutreachAccount

    rows = OutreachAccount.objects.filter(enabled=True, telegram_user_id__isnull=False)
    return {int(value) for value in rows.values_list("telegram_user_id", flat=True)}


def record_account_identity(name, telegram_user_id) -> bool:
    """The worker says which Telegram id an account's session is (get_me). Stored once; a clash is logged, not stored."""
    from outreach.models import OutreachAccount

    try:
        value = int(telegram_user_id or 0)
    except (TypeError, ValueError):
        return False
    name = str(name or "").strip().lower()
    if value <= 0 or not name:
        return False
    if OutreachAccount.objects.filter(telegram_user_id=value).exclude(name=name).exists():
        logger.warning("inline_identity_clash account=%s", name)
        return False
    try:
        return bool(OutreachAccount.objects.filter(name=name).exclude(telegram_user_id=value).update(telegram_user_id=value))
    except IntegrityError:
        return False


def verified_card(from_id, query: str):
    """(card, "") for a valid request, else (None, reason). Reasons are logged as counts, never with an id."""
    from outreach.models import InlineCardStatus, OutreachInlineCard

    try:
        caller = int(from_id or 0)
    except (TypeError, ValueError):
        caller = 0
    if not caller or caller not in allowed_ids():
        return None, "not_allowed"
    found = _QUERY.match((query or "").strip())
    if not found:
        return None, "bad_query"
    card = OutreachInlineCard.objects.select_related("account", "conversation", "conversation__first_message").filter(pk=int(found.group(1))).first()
    expected = signature(card) if card is not None else ""
    if card is None or not expected or not hmac.compare_digest(found.group(2), expected):
        return None, "bad_signature"
    if card.account is None or card.account.telegram_user_id != caller:
        return None, "wrong_account"
    if card.status not in {InlineCardStatus.QUEUED, InlineCardStatus.SENDING} or card.created_at < timezone.now() - CARD_TTL:
        return None, "stale"
    return card, ""


# ---------------------------------------------------------------------------
# The bot side.


def handle_inline_update(update: dict) -> None:
    """inline_query and chosen_inline_result of the housing bot. Never raises."""
    try:
        if isinstance(update.get("inline_query"), dict):
            handle_inline_query(update["inline_query"])
        elif isinstance(update.get("chosen_inline_result"), dict):
            handle_chosen(update["chosen_inline_result"])
    except Exception:  # noqa: BLE001 - one bad update must not block the queue
        logger.exception("inline update failed")


def handle_inline_query(inline_query: dict) -> list[dict]:
    from home import bot

    query_id = str(inline_query.get("id") or "")
    card, reason = verified_card((inline_query.get("from") or {}).get("id"), str(inline_query.get("query") or ""))
    results = []
    if card is None:
        logger.info("inline_refused reason=%s", reason)
    else:
        result = result_for(card)
        results = [result] if result else []
    if query_id:
        bot.call("answerInlineQuery", {"inline_query_id": query_id, "results": results, "cache_time": 0, "is_personal": True})
    return results


def handle_chosen(chosen: dict) -> bool:
    """Telegram's feedback that a result was sent (BotFather /setinlinefeedback). Our accounts only."""
    from outreach.models import OutreachInlineCard

    result_id = str(chosen.get("result_id") or "")
    caller = (chosen.get("from") or {}).get("id")
    if not result_id.startswith("ib") or not result_id[2:].isdigit():
        return False
    try:
        caller = int(caller or 0)
    except (TypeError, ValueError):
        return False
    if caller not in allowed_ids():
        return False
    return bool(
        OutreachInlineCard.objects.filter(pk=int(result_id[2:]), account__telegram_user_id=caller, chosen_at__isnull=True).update(chosen_at=timezone.now())
    )


def _listings(card) -> list:
    from home.models import HomeListing

    by_id = {item.pk: item for item in HomeListing.objects.select_related("post").filter(pk__in=card.listing_ids or [])}
    return [by_id[pk] for pk in card.listing_ids or [] if pk in by_id]


def _place(card) -> tuple[str, str]:
    message = card.conversation.first_message
    if message is not None and message.country:
        return message.country, message.city
    listing = card.listing
    return (listing.country, listing.city) if listing is not None else ("", "")


def _budget(card) -> int | None:
    message = card.conversation.first_message
    raw = ((message.extra or {}) if message is not None else {}).get("budget")
    try:
        return int(float(raw)) if raw else None
    except (TypeError, ValueError):
        return None


def links_for(card) -> dict:
    """The two button URLs. Every link carries the card token, and only the recipient's tap counts (note_tap)."""
    from home import conf, deeplink

    country, city = _place(card)
    source = f"ib-{card.token}"
    budget = _budget(card)
    if card.kind == POSTER and card.listing_id:
        start = deeplink.build(country, city, listing=card.listing_id, source=source) if country else f"home_{card.listing_id}_src-{source}"
    else:
        start = deeplink.build(country, city, band=(0, budget) if budget else None, source=source) if country else f"home_src-{source}"
    notify = f"ib{card.token}"
    if card.kind == SEEKER and country:
        # «خبرم کن» opens the bot's alert setup for their city and budget; the src tag still counts the tap.
        parts = ["alert", "home", country.lower()]
        if deeplink.slug(city):
            parts.append(deeplink.slug(city))
        if budget:
            parts.append(f"m{budget}")
        alert = "_".join(parts) + f"_src-{source}"
        notify = alert if len(alert) <= deeplink.START_LIMIT else notify
    return {"open": conf.mini_app_link(start=start), "notify": conf.bot_start_link(notify)}


def keyboard_for(card) -> dict:
    links = links_for(card)
    label = OPEN_SEEKER
    if card.kind == POSTER:
        views, seekers = poster_reason(card)
        label = OPEN_POSTER_VIEWS if views else OPEN_POSTER_DEMAND if seekers else OPEN_POSTER
    return {"inline_keyboard": [[{"text": label, "url": links["open"]}], [{"text": NOTIFY, "url": links["notify"]}]]}


def poster_reason(card) -> tuple[int, int]:
    """Why a poster would tap: (views of their ad by others, people in their city who posted a wanted ad this week).
    A number under three is 0 here, so it is never written; views win over seekers."""
    from home.stats import counts
    from outreach.housing import week_seekers
    from outreach.templates import MIN_COUNT

    listing = card.listing
    if listing is None:
        return 0, 0
    skip = (card.account.telegram_user_id if card.account else None, card.conversation.telegram_user_id)
    views = counts(listing, outside=True, exclude=skip)["views"]
    if views >= MIN_COUNT:
        return views, 0
    country, city = _place(card)
    seekers = week_seekers(country, city, timezone.now()) if country and city and listing.kind != "wanted" else 0
    return 0, seekers if seekers >= MIN_COUNT else 0


def caption_for(card, listings: list) -> str:
    """Short Persian text, Telegram HTML. A count under three is never written."""
    from home.channel_format import head_lines
    from home.publish import metro_of
    from outreach.templates import city_fa, fa_number

    if card.kind == POSTER:
        listing = listings[0] if listings else card.listing
        lines = ["<b>آگهی‌تون روی چمدون منتشر شده</b>"]
        if listing is not None:
            lines += head_lines(listing, metro_of(listing))
        views, seekers = poster_reason(card)
        if views:
            lines.append(f"<b>تا الان {fa_number(views)} بار دیده شده.</b>")
        elif seekers:
            city = city_fa(_place(card)[1])
            lines.append(f"<b>این هفته {fa_number(seekers)} نفر تو {city} دنبال خونه پست گذاشتن.</b>")
        lines.append("آگهی، بازدیدها و تغییرش از دکمه‌ی پایین.")
        return "\n".join(lines)
    count = len(listings)
    title = f"<b>{fa_number(count)} آگهی تازه که به بودجه‌تون می‌خوره</b>" if count >= 3 else "<b>آگهی‌های تازه که به بودجه‌تون می‌خوره</b>"
    lines = [title, ""]
    for listing in listings[:CARD_LIMIT]:
        head = head_lines(listing, metro_of(listing))
        lines.append(" · ".join(head))
    lines += ["", "همه‌ی آگهی‌ها و تماس با صاحبشون از دکمه‌ی پایین. با «خبرم کن» آگهی‌های تازه رو خودمون می‌فرستیم."]
    return "\n".join(lines)


def result_for(card) -> dict | None:
    """One InlineQueryResultPhoto (the first photo of the card's listings), else an Article with the same text."""
    from home.feed import photos_for

    listings = _listings(card)
    if not listings and card.listing is None:
        return None
    caption = caption_for(card, listings)
    markup = keyboard_for(card)
    photo = next((items[0] for items in (photos_for(listing) for listing in listings) if items), None)
    result_id = f"ib{card.pk}"
    if photo:
        return {
            "type": "photo",
            "id": result_id,
            "photo_url": photo["full"],
            "thumbnail_url": photo["thumb"],
            "caption": caption[:1024],
            "parse_mode": "HTML",
            "reply_markup": markup,
        }
    return {
        "type": "article",
        "id": result_id,
        "title": "چمدون",
        "description": "آگهی‌ها",
        "input_message_content": {"message_text": caption, "parse_mode": "HTML", "link_preview_options": {"is_disabled": True}},
        "reply_markup": markup,
    }


# ---------------------------------------------------------------------------
# The A/B and the queue (called by outreach v2's send_second_message).


def enabled() -> bool:
    from outreach.models import OutreachSettings

    return bool(OutreachSettings.load().inline_buttons_enabled)


def share() -> int:
    from outreach.models import OutreachSettings

    return max(0, min(100, int(OutreachSettings.load().inline_buttons_share)))


def card_plan(conversation) -> tuple[str, object, list[int]] | None:
    """(kind, listing, listing ids) of the card this conversation would get, or None when there is nothing to show."""
    from home.models import HomeChannel, ListingStatus
    from outreach.housing import matches_for, priced_fits

    message = conversation.first_message
    if message is None or message.listing is None:
        return None
    if message.kind in POSTER_KINDS:
        if message.listing.status != ListingStatus.ACTIVE:
            return None
        return POSTER, message.listing, [message.listing.pk]
    if message.kind in SEEKER_KINDS:
        channel = HomeChannel.objects.filter(country=message.country, city=message.city).first()
        if channel is None:
            return None
        found = matches_for(message.listing, channel)
        budget = (message.extra or {}).get("budget")
        if budget:
            found = priced_fits(found, budget)
        picked = [item.pk for item in found[:CARD_LIMIT]]
        return (SEEKER, message.listing, picked) if picked else None
    return None


def assign_variant(conversation, *, roll=random.random) -> str:
    """inline or plain, decided once per conversation and stored; a second call returns the stored one."""
    from outreach.models import OutreachConversation

    if conversation.inline_variant in VARIANTS:
        return conversation.inline_variant
    variant = INLINE if roll() * 100 < share() else PLAIN
    now = timezone.now()
    OutreachConversation.objects.filter(pk=conversation.pk, inline_variant="").update(inline_variant=variant, inline_variant_at=now)
    conversation.refresh_from_db(fields=["inline_variant", "inline_variant_at"])
    return conversation.inline_variant


def eligible(conversation) -> bool:
    """Only inside a chat where the person already replied; never a cold first message; our account must be known."""
    from outreach.models import ConversationState, TurnDirection

    if conversation.state != ConversationState.OPEN:
        return False
    if conversation.account_id is None or conversation.account.telegram_user_id is None:
        return False
    return conversation.turns.filter(direction=TurnDirection.IN).exists()


def choose_inline(conversation, *, roll=random.random, plan: tuple | None = None) -> tuple | None:
    """Decide, queue nothing: the card plan when this conversation's second message is a glass-button card, else None.

    The variant is drawn (once, stored) only for a conversation that could get a card, so both arms hold the same
    kind of people. `plan` is v2's own pick, (kind, listing, listing ids), so both arms show the same listings.
    The caller queues the card with `queue_card` only once its reply is on its way (a blocked reply sends no card).
    """
    from outreach.models import InlineCardStatus, OutreachInlineCard

    if not enabled() or not _key() or not eligible(conversation):
        return None
    if conversation.inline_variant == PLAIN:
        return None
    plan = plan if plan is not None and plan[2] else card_plan(conversation)
    if plan is None:
        return None
    if OutreachInlineCard.objects.filter(conversation=conversation).exclude(status=InlineCardStatus.FAILED).exists():
        return plan  # already queued or sent: no plain card either; queue_card adds nothing
    if assign_variant(conversation, roll=roll) != INLINE:
        return None
    return plan


def queue_card(conversation, plan: tuple) -> bool:
    """Queue the card of `choose_inline` (one per conversation). True when one is queued or already went."""
    from outreach.models import InlineCardStatus, OutreachInlineCard

    if OutreachInlineCard.objects.filter(conversation=conversation).exclude(status=InlineCardStatus.FAILED).exists():
        return True
    kind, listing, listing_ids = plan
    for _ in range(3):
        try:
            OutreachInlineCard.objects.create(
                conversation=conversation, account=conversation.account, kind=kind, listing=listing, listing_ids=listing_ids, token=new_token()
            )
            return True
        except IntegrityError:  # a token clash: draw again
            continue
    return False


def send_second_message_inline(conversation, *, roll=random.random, plan: tuple | None = None) -> bool:
    """Decide and queue in one call. True: a card is queued (or already is), send no plain link. False: plain as before."""
    chosen = choose_inline(conversation, roll=roll, plan=plan)
    return bool(chosen) and queue_card(conversation, chosen)


# ---------------------------------------------------------------------------
# The worker side.


def next_card(account_name: str) -> dict | None:
    """The next card this account should send, handed over once. Rechecks the switch and the chat first."""
    from home import conf
    from outreach.models import ConversationState, InlineCardStatus, OutreachInlineCard

    now = timezone.now()
    name = (account_name or "").strip().lower()
    with transaction.atomic():
        card = (
            OutreachInlineCard.objects.select_for_update(skip_locked=True, of=("self",))
            .select_related("conversation", "account")
            .filter(account__name=name, created_at__gte=now - CARD_TTL, attempts__lt=MAX_ATTEMPTS)
            .filter(
                Q(status=InlineCardStatus.QUEUED) | Q(status=InlineCardStatus.SENDING, claimed_at__lt=now - RECLAIM_AFTER)
            )
            .order_by("created_at")
            .first()
        )
        if card is None:
            return None
        if not enabled() or card.conversation.state != ConversationState.OPEN:
            card.status = InlineCardStatus.FAILED
            card.error = "disabled" if not enabled() else "chat_not_open"
            card.save(update_fields=["status", "error"])
            return None
        query = query_for(card)
        if not query:
            return None
        card.status = InlineCardStatus.SENDING
        card.claimed_at = now
        card.attempts += 1
        card.save(update_fields=["status", "claimed_at", "attempts"])
    return {"card_id": card.pk, "telegram_user_id": card.conversation.telegram_user_id, "bot": conf.bot_username(), "query": query}


def card_result(card_id: int, *, ok: bool, telegram_message_id: int | None = None, error: str = ""):
    """The worker's report. Sent: PostHog outreach_inline_sent. Failed: Mohammad hears it, the chat stays as it is."""
    from outreach.models import InlineCardStatus, OutreachInlineCard
    from outreach.notify import tell_mohammad
    from telemetry import capture

    card = OutreachInlineCard.objects.select_related("conversation").filter(pk=card_id).first()
    if card is None:
        return None
    now = timezone.now()
    if ok:
        card.status = InlineCardStatus.SENT
        card.sent_at = now
        card.telegram_message_id = telegram_message_id
        card.error = ""
        card.save(update_fields=["status", "sent_at", "telegram_message_id", "error"])
        if telegram_message_id:
            # The worker's outgoing event can reach us first and store the card as a hand-written line, which wrongly
            # hands the chat to a person (chat 203, 2026-12-16): it is ours.
            from outreach.models import OutreachTurn, TurnDirection

            OutreachTurn.objects.filter(
                conversation_id=card.conversation_id, direction=TurnDirection.OUT, telegram_message_id=telegram_message_id, action="by_person"
            ).update(action="inline_card")
        capture(
            "outreach_inline_sent",
            telegram_id=card.conversation.telegram_user_id,
            source="outreach",
            side="housing",
            properties={"card_kind": card.kind, "variant": INLINE, "listings": len(card.listing_ids or [])},
        )
        return card
    card.status = InlineCardStatus.FAILED if card.attempts >= MAX_ATTEMPTS or error not in {"FLOOD_WAIT", "NO_RESULT"} else InlineCardStatus.QUEUED
    card.error = (error or "unknown")[:64]
    card.save(update_fields=["status", "error"])
    if card.status == InlineCardStatus.FAILED:
        tell_mohammad(f"FYI #c{card.conversation_id}: کارت دکمه‌دار نرفت ({card.error}). پیام ساده هم نرفته.")
    return card


# ---------------------------------------------------------------------------
# Taps.


def token_in(*values: str) -> str:
    for value in values:
        found = _TAP.search((value or "").strip().lower())
        if found:
            return found.group(1)
    return ""


def note_tap(token: str, telegram_user_id, *, via: str) -> bool:
    """A Mini App open (via=app) or bot start (via=bot) from a card's button. Only the recipient's own tap counts."""
    from outreach.models import OutreachInlineCard
    from telemetry import capture

    if not token or not telegram_user_id:
        return False
    card = OutreachInlineCard.objects.select_related("conversation").filter(token=token).first()
    if card is None or card.conversation.telegram_user_id != int(telegram_user_id):
        return False
    first = bool(OutreachInlineCard.objects.filter(pk=card.pk, tapped_at__isnull=True).update(tapped_at=timezone.now()))
    capture(
        "outreach_inline_tap",
        telegram_id=int(telegram_user_id),
        source="outreach",
        side="housing",
        properties={"card_kind": card.kind, "via": via, "first_tap": first},
    )
    return True


# ---------------------------------------------------------------------------
# Report.


def inline_report(days: int, now=None) -> dict[str, dict[str, int]]:
    """Per variant, conversations assigned in the last `days` days, and what each person did after the assignment.

    sent: inline = the card went out; plain = assigned (outreach v2 sends its plain link right after the draw).
    opened = a Mini App open, bot_start = a housing-bot /start, active = an alert confirmed or their ad opened.
    tapped: a tap on the card's own buttons (inline only).
    """
    from home.models import HomeEntry
    from outreach.models import InlineCardStatus, OutreachConversation, OutreachMessage
    from users.models import BotKind, BotStart

    now = now or timezone.now()
    since = now - timedelta(days=max(1, int(days)))
    rows = {variant: {"conversations": 0, "sent": 0, "tapped": 0, "opened": 0, "bot_start": 0, "active": 0} for variant in VARIANTS}
    conversations = OutreachConversation.objects.filter(inline_variant__in=VARIANTS, inline_variant_at__gte=since).prefetch_related("inline_cards")
    for conversation in conversations:
        row = rows[conversation.inline_variant]
        at = conversation.inline_variant_at
        person = conversation.telegram_user_id
        cards = list(conversation.inline_cards.all())
        row["conversations"] += 1
        if conversation.inline_variant == PLAIN or any(card.status == InlineCardStatus.SENT for card in cards):
            row["sent"] += 1
        if any(card.tapped_at for card in cards):
            row["tapped"] += 1
        if HomeEntry.objects.filter(telegram_user_id=person, created_at__gte=at).exists():
            row["opened"] += 1
        if BotStart.objects.filter(telegram_user_id=person, bot=BotKind.HOUSING, started_at__gte=at).exists():
            row["bot_start"] += 1
        if OutreachMessage.objects.filter(recipient_telegram_id=person, active_at__gte=at).exists():
            row["active"] += 1
    return rows
