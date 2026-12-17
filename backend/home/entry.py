"""Where each person came from: one row per housing-bot /start (users.BotStart) and per Mini App open (HomeEntry).

`source_of` reads a start parameter (bot `start=` or Mini App `startapp=`) into a short source tag:

    direct          no start parameter (menu button, typed @bot, old bookmark)
    dg wk mo deal cc hp   content-runner posts and home posts (home.content.links)
    ch<xxx>         a city or country channel post (`..._src-chtor`, home.deeplink.source_tag)
    a-<code>        an admin's link (adminyar), bot `a_<code>` or Mini App `src-a-<code>`
    o               an outreach DM (bot `o<token>` or `o_<token>`, Mini App `src-o-<token>`): the token never leaves this module
    ib              a button of an outreach «glass button» card (`ib<token>`, `src-ib-<token>`, home.inline_buttons)
    share           a listing a user shared from the Mini App (`src-share`)
    site site-<page>   the website: bot `site` / `site_<page>`, Mini App and city links `..._src-site[-<page>]`
    alert           the «گوش به زنگ» link of a channel post (`alert_home_<cc>_<city>`)
    bot             a button the bot itself sent (home_alerts, home_q<id> without src, ...)
    board courier   courier channel boards / courier links
    nosrc           a housing link without a source tag (old posts)
    other           anything else

The PostHog person gets `initial_src` / `initial_city` / `initial_via` once (set_once) and `last_src` / `is_team` on every
entry, so insights can break down by first source and leave the team out. Nothing here raises into the bot or sign-in.
"""

from __future__ import annotations

import logging
import re
from datetime import timedelta
from urllib.parse import parse_qsl

from django.utils import timezone

logger = logging.getLogger(__name__)

REPEAT_WINDOW = timedelta(minutes=30)
_SRC = re.compile(r"^[a-z0-9-]{1,32}$")
# The outreach chats' bot link: `o<token>` (outreach.attribution.bot_link), tokens are 16 hex; a bare `o` has no row.
OUTREACH_START = re.compile(r"^o(?:[0-9a-f]{16})?$")
_COURIER = re.compile(r"^(?:request|match|explore|ticket)_\d+$|^(?:demand|supply|requests|matches|explore|support|courier|courier_alerts)$")


def _tag(src: str) -> str:
    """A `src-` tag as a source: outreach tokens collapse to `o`, the rest stays (chtor, a-mahtab, share)."""
    src = (src or "").strip().lower()
    if src.startswith("o-") or src == "o":
        return "o"
    if src.startswith("ib-"):
        return "ib"
    if src.startswith(("dg-", "wk-", "mo-", "deal-", "cc-", "hp-")):
        return src.split("-", 1)[0]
    return src if _SRC.match(src) else "other"


def source_of(value: str | None, src: str = "") -> tuple[str, str]:
    """(source, city slug) of a start parameter. `src` is the tag the Mini App client read from the link, if any."""
    from home import deeplink
    from home.content import links as content_links

    lower = (value or "").strip().lower()
    if not lower:
        return (_tag(src), "") if src else ("direct", "")
    content = content_links.parse(lower)
    if content is not None:
        return content.source, content.city
    if lower.startswith("o_") or OUTREACH_START.match(lower):
        return "o", ""
    if re.fullmatch(r"ib[a-z0-9]{10}", lower):
        return "ib", ""
    if lower.startswith("a_") and len(lower) > 2:
        return _tag(f"a-{lower[2:]}"), ""
    parts = lower.split("_")
    tagged = next((part[4:] for part in parts if part.startswith("src-") and len(part) > 4), "")
    start = deeplink.parse(lower)
    city = start.city if start is not None else ""
    if lower.startswith("alert_home"):
        plain = [part for part in parts if not part.startswith("src-")]
        city = plain[3] if len(plain) > 3 else ""
    if tagged:
        return _tag(tagged), city
    if lower.startswith("alert_home"):
        return "alert", city
    if deeplink.SEARCH.match(lower) or lower in deeplink.PAGES or lower in {"home_support", "home_alerts"}:
        return "bot", ""
    if start is not None or lower == "home" or re.fullmatch(r"home_\d+", lower):
        return (_tag(src) if src else "nosrc"), city
    if lower == "site":
        return "site", ""
    if lower.startswith("site_"):
        # The website's bare bot links: `site_<page>` (site/src/scripts/sitelinks.ts), counted per page.
        return _tag(f"site-{lower[5:].replace('_', '-')}"), ""
    if lower.startswith("board_"):
        return "board", ""
    if _COURIER.match(lower):
        return "courier", ""
    return "other", ""


def _send(event: str, telegram_user_id: int, *, source: str, city: str, via: str, new: bool, team: bool) -> None:
    from outreach.attribution import props_for
    from telemetry import capture

    capture(
        event,
        telegram_id=telegram_user_id,
        source="bot_housing" if via == "bot" else "api",
        side="housing",
        properties={"entry_src": source, "entry_city": city, "new_user": new},
        # An outreach recipient keeps their DM's tags (kind, variant, account, segment) on every entry.
        person={"last_src": source, "is_team": team, **props_for(telegram_user_id)},
        person_once={"initial_src": source, "initial_city": city, "initial_via": via},
    )


def _inline_tap(param: str, src: str, telegram_user_id: int, *, via: str) -> None:
    from home.inline_buttons import note_tap, token_in

    try:
        note_tap(token_in(param, f"src-{src}" if src else ""), telegram_user_id, via=via)
    except Exception:  # noqa: BLE001 - counting never stops the bot or the sign-in
        logger.exception("inline tap not counted")


def record_bot_start(sender: dict, text: str) -> bool:
    """A /start in a private chat with the housing bot: a users.BotStart row (bot=housing) with its payload."""
    from users.models import BotKind, User
    from users.services import is_blocked, record_bot_start as write_start
    from users.team import is_team
    from users.telegram import TelegramIdentity

    try:
        if not sender.get("id") or sender.get("is_bot"):
            return False
        head, _sep, rest = (text or "").strip().partition(" ")
        if head.split("@", 1)[0] != "/start":
            return False
        payload = rest.strip()[:64]
        identity = TelegramIdentity(
            telegram_user_id=int(sender["id"]),
            telegram_username=(str(sender.get("username")).strip() or None) if sender.get("username") else None,
            first_name=(str(sender.get("first_name") or "").strip() or "Telegram")[:64],
            last_name=str(sender.get("last_name")).strip()[:64] if sender.get("last_name") else None,
        )
        if is_blocked(identity):
            return False
        new = not User.objects.filter(telegram_user_id=identity.telegram_user_id, first_started_at__isnull=False).exists()
        source, city = source_of(payload)
        write_start(identity, payload=payload, bot=BotKind.HOUSING, source=source)
        if source == "ib":
            _inline_tap(payload, "", identity.telegram_user_id, via="bot")
        _send("bot_start", identity.telegram_user_id, source=source, city=city, via="bot", new=new, team=is_team(identity.telegram_user_id, identity.telegram_username))
        return True
    except Exception:  # noqa: BLE001 - bookkeeping never stops the bot
        logger.exception("housing bot start not recorded")
        return False


def start_param_of(init_data: str) -> str:
    try:
        return dict(parse_qsl(init_data or "", keep_blank_values=True)).get("start_param", "").strip()[:64]
    except Exception:  # noqa: BLE001
        return ""


def record_open(telegram_user_id: int | None, start_param: str, *, src: str = "", username: str | None = None) -> bool:
    """One HomeEntry per Mini App open; a retry of the same open within 30 minutes is not a second open.

    Call before the sign-in upserts the user, so `first_open` means: this person was not in our users table yet.
    """
    from home.models import HomeEntry
    from users.models import User
    from users.team import is_team

    try:
        param = (start_param or "").strip()[:64]
        source, city = source_of(param, src)
        content = None
        if param:
            from home.content import links as content_links

            content = content_links.parse(param.lower())
        since = timezone.now() - REPEAT_WINDOW
        if telegram_user_id and HomeEntry.objects.filter(telegram_user_id=telegram_user_id, start_param=param, created_at__gte=since).exists():
            return False
        first = not User.objects.filter(telegram_user_id=telegram_user_id).exists() if telegram_user_id else False
        HomeEntry.objects.create(
            telegram_user_id=telegram_user_id,
            start_param=param,
            source=source[:32],
            city=city[:24],
            action=(content.action if content else "")[:8],
            first_open=first,
        )
        if telegram_user_id and source == "ib":
            _inline_tap(param, src, telegram_user_id, via="app")
        if telegram_user_id:
            _send("app_entry", telegram_user_id, source=source, city=city, via="app", new=first, team=is_team(telegram_user_id, username))
        return True
    except Exception:  # noqa: BLE001 - never blocks sign-in
        logger.exception("home_entry not written")
        return False
