"""Home posts (home.feedposts) send themselves. This bot only tells the owner once when sending stops for a channel:
a channel that refuses a post, or fails to send twice in a row (home/feedposts/gate.py). One message, however many channels.
"""

from __future__ import annotations

import logging

from django.utils import timezone

from adminyar import conf
from home.bot import BotError
from home.models import HomeChannel

logger = logging.getLogger("adminyar")

T_STOP = "ارسال پست‌های خونه برای این کانال‌ها متوقف شد:\n{rows}\nبعد از رفع مشکل، توی ادمین (کانال‌ها) تاریخ توقف رو پاک کنید تا دوباره شروع بشه."


def tell_stops(bot) -> int:
    """One message to every owner for the channels stopped since the last message. Returns the number of channels told."""
    channels = list(HomeChannel.objects.filter(feed_stopped_at__isnull=False, feed_stop_told_at__isnull=True).order_by("id"))
    if not channels:
        return 0
    text = T_STOP.format(rows="\n".join(f"@{c.username}: {c.feed_stop_reason}" for c in channels))
    delivered = False
    for owner in sorted(conf.owner_ids()):
        try:
            bot.send(owner, text)
            delivered = True
        except BotError as exc:
            logger.warning("home post stop notice to owner failed: %s", exc.description)
    if delivered:
        HomeChannel.objects.filter(pk__in=[c.pk for c in channels]).update(feed_stop_told_at=timezone.now())
        return len(channels)
    return 0
