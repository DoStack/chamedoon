"""Send one approved post to its channel, at its slot, after checking that the homes are still there."""

from __future__ import annotations

import logging
from datetime import datetime

from django.utils import timezone

from home import bot
from home.feedposts import copy, pick, start
from home.models import FeedPostKind, FeedPostStatus, HomeFeedPost

log = logging.getLogger(__name__)

RETRYABLE = {401, 403, 429, 500, 502, 503, 504}


def button(post: HomeFeedPost) -> dict | None:
    """The inline button of a post without an album: the same start param as the album link."""
    label = post.button_label or post.link_label
    if not label:
        return None
    return {"text": label, "url": start.url(post.channel.city, post.pk, post.shown_version, demand=post.kind == FeedPostKind.DEMAND)}


def send_to(post: HomeFeedPost, target) -> list[int]:
    """Send the post to any chat (the real channel, or a private test chat). Raises bot.BotError."""
    text = copy.render(post)
    photos = list(post.photos or [])
    if len(photos) >= 2:
        return bot.send_album(target, photos, text)
    if len(photos) == 1:
        return bot.send_photo(target, photos[0], text, buttons=button(post))
    return bot.send_message(target, text, buttons=button(post))


def expire(post: HomeFeedPost, why: str) -> None:
    post.status, post.error = FeedPostStatus.EXPIRED, why[:500]
    post.save(update_fields=["status", "error"])


def deliver(post: HomeFeedPost, now: datetime | None = None) -> bool:
    """Send an approved post. False when it did not go out (not yet due, listing gone, Telegram refused)."""
    now = now or timezone.now()
    if post.status != FeedPostStatus.APPROVED or (post.send_after and post.send_after > now):
        return False
    from home.guard import is_courier_channel

    channel = post.channel
    if not channel.enabled or is_courier_channel(channel.username, channel.chat_id):
        expire(post, "channel_not_usable")
        return False
    if post.kind != FeedPostKind.DEMAND and not pick.still_active(post.listing_ids):
        expire(post, "listing_gone")
        return False
    try:
        ids = send_to(post, channel.target())
    except bot.BotError as exc:
        post.error = f"{exc.code}: {exc.description}"[:500]
        post.status = post.status if exc.code in RETRYABLE or exc.retry_after else FeedPostStatus.FAILED
        post.save(update_fields=["error", "status"])
        log.warning("feedposts: post %s not sent: %s", post.pk, post.error)
        return False
    post.status, post.sent_at, post.error = FeedPostStatus.SENT, now, ""
    post.message_id, post.message_ids, post.chat_id = ids[0], ids, channel.chat_id or None
    post.save(update_fields=["status", "sent_at", "error", "message_id", "message_ids", "chat_id"])
    return True
