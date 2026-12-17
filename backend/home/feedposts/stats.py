"""Result of the A/B test: opens per 100 views for each text, from what really happened.

Views: the last `PostViewSnapshot` of the channel post (an album counts its first message). Opens: `HomeEntry` rows whose start
param is this post's, so one tap is one row and one post carries one version. First opens and contacts (a contact reveal of one
of the post's homes by someone who opened that post) come from the same people.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from django.db.models import Count, Q
from django.utils import timezone

from home.feedposts import start
from home.models import ContactReveal, FeedPostStatus, HomeEntry, HomeFeedPost

MIN_VIEWS = 600
ALPHA = 0.05
UNKNOWN = "هنوز معلوم نیست"


@dataclass
class VersionStats:
    version: int
    posts: int = 0
    views: int = 0
    opens: int = 0
    first_opens: int = 0
    contacts: int = 0
    forwards: int = 0

    @property
    def per100(self) -> float:
        return round(100 * self.opens / self.views, 2) if self.views else 0.0


def latest_views(post: HomeFeedPost) -> tuple[int | None, int]:
    """(views, forwards) of the post's first channel message at the newest snapshot, or (None, 0)."""
    from adminyar.models import PostViewSnapshot

    if not post.message_id:
        return None, 0
    row = PostViewSnapshot.objects.filter(channel=post.channel, message_id=post.message_id).order_by("-at").first()
    return (row.views, row.forwards) if row else (None, 0)


def fill_views() -> int:
    """Copy the newest view count into every sent post. Returns how many posts changed."""
    changed = 0
    for post in HomeFeedPost.objects.filter(status=FeedPostStatus.SENT).select_related("channel"):
        views, _ = latest_views(post)
        if views is not None and views != post.views:
            post.views, post.views_at = views, timezone.now()
            post.save(update_fields=["views", "views_at"])
            changed += 1
    return changed


def params_of(post: HomeFeedPost) -> list[str]:
    version = post.shown_version
    return [start.param(post.channel.city, post.pk, version), start.param(post.channel.city, post.pk, version, demand=True)]


def forwards_of(post: HomeFeedPost) -> int:
    from adminyar.models import ForwardLog

    if not post.message_id:
        return 0
    return ForwardLog.objects.filter(channel=post.channel, channel_message_id__in=post.message_ids or [post.message_id]).count()


def post_numbers(post: HomeFeedPost) -> dict:
    entries = HomeEntry.objects.filter(start_param__in=params_of(post))
    people = list(entries.exclude(telegram_user_id=None).values_list("telegram_user_id", flat=True))
    counted = entries.aggregate(opens=Count("id"), first=Count("id", filter=Q(first_open=True)))
    contacts = 0
    if people and post.listing_ids:
        contacts = ContactReveal.objects.filter(listing_id__in=post.listing_ids, user__telegram_user_id__in=people).values("user").distinct().count()
    return {"opens": counted["opens"], "first": counted["first"], "contacts": contacts, "forwards": forwards_of(post)}


def by_version(posts=None) -> dict[int, VersionStats]:
    """Numbers per text version over the sent posts given (default: all sent)."""
    posts = posts if posts is not None else HomeFeedPost.objects.filter(status=FeedPostStatus.SENT).select_related("channel")
    out = {1: VersionStats(1), 2: VersionStats(2)}
    for post in posts:
        item = out[post.shown_version]
        numbers = post_numbers(post)
        item.posts += 1
        item.views += post.views or 0
        item.opens += numbers["opens"]
        item.first_opens += numbers["first"]
        item.contacts += numbers["contacts"]
        item.forwards += numbers["forwards"]
    return out


def p_value(x1: int, n1: int, x2: int, n2: int) -> float:
    """Two-sided two-proportion z-test; 1.0 when it cannot be computed."""
    if min(n1, n2) <= 0:
        return 1.0
    pooled = (x1 + x2) / (n1 + n2)
    spread = math.sqrt(pooled * (1 - pooled) * (1 / n1 + 1 / n2))
    if spread == 0:
        return 1.0
    z = abs(x1 / n1 - x2 / n2) / spread
    return math.erfc(z / math.sqrt(2))


def verdict(stats: dict[int, VersionStats]) -> str:
    """«متن ۱» or «متن ۲» only when both texts have 600+ views and p < 0.05; otherwise «هنوز معلوم نیست»."""
    one, two = stats[1], stats[2]
    if one.views < MIN_VIEWS or two.views < MIN_VIEWS:
        return UNKNOWN
    if p_value(one.opens, one.views, two.opens, two.views) >= ALPHA:
        return UNKNOWN
    return "متن ۱" if one.per100 > two.per100 else "متن ۲"
