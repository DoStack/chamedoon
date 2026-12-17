"""Home posts waiting for the owner's yes (home.feedposts). The drafts come to the owner's chat in this bot with a
preview and four buttons: تأیید / رد / متن ۱ / متن ۲. Nothing goes to a channel without a tap on تأیید.
"""

from __future__ import annotations

import logging

from django.utils import timezone

from adminyar import conf
from home.bot import BotError
from home.content.schedule import tz_of
from home.feedposts import copy, send
from home.models import FeedPostKind, FeedPostStatus, HomeFeedPost

logger = logging.getLogger("adminyar")

PENDING = (FeedPostStatus.DRAFT, FeedPostStatus.ASKED)
KIND_FA = {FeedPostKind.SINGLE: "یک خونه", FeedPostKind.THREE: "سه خونه", FeedPostKind.DEMAND: "تقاضا"}
T_STALE = "این پست دیگه باز نیست."
T_NOT_OWNER = "فقط مالک می‌تونه پست‌های خونه رو تأیید کنه."


def header(post: HomeFeedPost) -> str:
    when = timezone.localtime(post.send_after, tz_of(post.channel)) if post.send_after else None
    slot = f"{when:%Y-%m-%d %H:%M}" if when else "-"
    forced = " (انتخاب دستی)" if post.version_override else ""
    return (f"پیش‌نویس پست خونه #{post.pk}\n@{post.channel.username} · {KIND_FA.get(post.kind, post.kind)}\n"
            f"متن {post.shown_version}{forced} · ارسال {slot}")


def controls(post: HomeFeedPost) -> dict:
    row = lambda *pairs: [{"text": text, "callback_data": f"hp:{post.pk}:{code}"} for text, code in pairs]  # noqa: E731
    return {"inline_keyboard": [row(("تأیید", "ok"), ("رد", "no")), row(("متن ۱", "v1"), ("متن ۲", "v2"))]}


def preview(bot, chat: int, post: HomeFeedPost) -> None:
    """The post as the channel will see it, then the control message."""
    text = copy.render(post)
    photos = list(post.photos or [])
    button = send.button(post)
    markup = {"inline_keyboard": [[button]]} if button else None
    if len(photos) >= 2:
        media = [{"type": "photo", "media": url} for url in photos]
        media[0].update({"caption": text, "parse_mode": "HTML"})
        bot.api("sendMediaGroup", {"chat_id": chat, "media": media})
    elif photos:
        bot.api("sendPhoto", {"chat_id": chat, "photo": photos[0], "caption": text, "parse_mode": "HTML", **({"reply_markup": markup} if markup else {})})
    else:
        bot.api("sendMessage", {"chat_id": chat, "text": text, "parse_mode": "HTML", "disable_web_page_preview": True, **({"reply_markup": markup} if markup else {})})
    other = 2 if post.shown_version == 1 else 1
    body = f"{header(post)}\n\nمتن {other}:\n{post.texts.get(str(other), '')}"
    bot.api("sendMessage", {"chat_id": chat, "text": body, "disable_web_page_preview": True, "reply_markup": controls(post)})


def ask(bot) -> int:
    """Send each new draft to every owner. Run by the bot loop every few minutes."""
    count = 0
    owners = sorted(conf.owner_ids())
    for post in HomeFeedPost.objects.filter(status=FeedPostStatus.DRAFT).select_related("channel").order_by("id"):
        delivered = False
        for owner in owners:
            try:
                preview(bot, owner, post)
                delivered = True
            except BotError as exc:
                logger.warning("home post %s: preview to owner failed: %s", post.pk, exc.description)
        if delivered:
            post.status = FeedPostStatus.ASKED
            post.asked_at = timezone.now()
            post.save(update_fields=["status", "asked_at"])
            count += 1
    return count


def on_callback(bot, admin, chat: int, data: str) -> None:
    """hp:<id>:<ok|no|v1|v2>. Owner only. A text choice replaces the test's assignment for this post."""
    if admin.telegram_user_id not in conf.owner_ids():
        bot.send(chat, T_NOT_OWNER)
        return
    parts = data.split(":")
    if len(parts) != 3 or not parts[1].isdigit():
        return
    post = HomeFeedPost.objects.filter(pk=int(parts[1])).select_related("channel").first()
    action = parts[2]
    if post is None or post.status not in PENDING:
        bot.send(chat, T_STALE)
        return
    if action == "ok":
        post.status = FeedPostStatus.APPROVED
        post.approved_by = admin.telegram_user_id
        post.approved_at = timezone.now()
        post.save(update_fields=["status", "approved_by", "approved_at"])
        bot.log(admin, "homepost_approve", {"post": post.pk, "version": post.shown_version})
        bot.send(chat, f"تأیید شد. #{post.pk} با متن {post.shown_version} سر ساعتش می‌ره.")
    elif action == "no":
        post.status = FeedPostStatus.REJECTED
        post.save(update_fields=["status"])
        bot.log(admin, "homepost_reject", {"post": post.pk})
        bot.send(chat, f"رد شد. #{post.pk} نمی‌ره.")
    elif action in ("v1", "v2"):
        post.version_override = int(action[1])
        post.save(update_fields=["version_override"])
        bot.log(admin, "homepost_text", {"post": post.pk, "version": post.version_override})
        preview(bot, chat, post)
