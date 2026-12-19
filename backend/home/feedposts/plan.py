"""Weekly plan of home posts and the tick that runs it.

Per week (Mon-Sun, local): Toronto 3 posts, Vancouver 2, Montreal 2, Berlin 2, Hamburg 1, Cologne 1. No good home means no post.
Germany opens with a demand post (people looking for a room), then single homes. Canada mixes single and three-home posts.
A draft is made one at a time per channel; gate.py approves it by itself when every automatic check passes; the post goes out at its slot.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

from django.utils import timezone

from home.content import schedule
from home.content.text import city_slug
from home.feedposts import ab, copy, gate, pick, send, stats
from home.models import FeedPostKind, FeedPostStatus, HomeChannel, HomeFeedPost

log = logging.getLogger(__name__)

QUOTA = {"toronto": 3, "vancouver": 2, "montreal": 2, "berlin": 2, "hamburg": 1, "cologne": 1, "koln": 1}
DEFAULT_QUOTA = 1
# Days of the week (Mon=0) the k-th post of the week aims at, by weekly quota.
DAYS = {1: (2,), 2: (1, 3), 3: (0, 2, 4)}
MIN_SEEKERS = 10
MAX_LATE = timedelta(hours=3)
EXPIRE_AFTER = timedelta(hours=36)
OPEN = (FeedPostStatus.DRAFT, FeedPostStatus.ASKED, FeedPostStatus.APPROVED)
COUNTED = (*OPEN, FeedPostStatus.SENT)


def week_key(now: datetime, channel: HomeChannel) -> str:
    year, week, _ = now.astimezone(schedule.tz_of(channel)).isocalendar()
    return f"{year}W{week:02d}"


def quota_of(channel: HomeChannel) -> int:
    return QUOTA.get(city_slug(channel.city), DEFAULT_QUOTA)


def kind_for(channel: HomeChannel, index: int) -> list[str]:
    """Kinds to try for the index-th post of the week, best first; the next one is the fallback when there is no good home."""
    if channel.country == "DE":
        return [FeedPostKind.DEMAND, FeedPostKind.SINGLE] if index == 0 else [FeedPostKind.SINGLE]
    return [FeedPostKind.THREE, FeedPostKind.SINGLE] if index == 0 else [FeedPostKind.SINGLE, FeedPostKind.THREE]


def slot_for(channel: HomeChannel, now: datetime, index: int, hour: int) -> datetime:
    """The send time: the planned weekday of this post at its hour, or the next such hour when that moment has passed."""
    tz = schedule.tz_of(channel)
    local = now.astimezone(tz)
    quota = min(max(quota_of(channel), 1), 3)
    target = DAYS[quota][min(index, quota - 1)]
    day = (local - timedelta(days=local.weekday())).date() + timedelta(days=target)
    slot = datetime(day.year, day.month, day.day, hour, tzinfo=tz)
    while slot < now + timedelta(hours=1):
        slot += timedelta(days=1)
    return slot


def next_hour(channel: HomeChannel, now: datetime, hour: int) -> datetime:
    tz = schedule.tz_of(channel)
    local = now.astimezone(tz)
    slot = datetime(local.year, local.month, local.day, hour, tzinfo=tz)
    return slot if slot > now else slot + timedelta(days=1)


def create_draft(channel: HomeChannel, now: datetime, kind: str, index: int, key: str, channels: list[HomeChannel]) -> HomeFeedPost | None:
    """One draft of this kind, or None when the channel has no good candidate for it."""
    version, hour = ab.assign(channel, kind)
    base = dict(
        channel=channel, kind=kind, week_key=key, version=version, hour=hour, status=FeedPostStatus.DRAFT,
        send_after=slot_for(channel, now, index, hour),
    )
    if kind == FeedPostKind.SINGLE:
        found = pick.first_clean(channel, now, min_photos=pick.MIN_PHOTOS_SINGLE, channels=channels)
        if found is None:
            return None
        photos = pick_photos(found.listing, 4)
        return HomeFeedPost.objects.create(
            **base, listing_ids=[found.listing.pk], texts=copy.single(found.listing, channel.city), link_label=copy.LINK_LABEL[kind],
            photos=photos, facts=copy.facts_of(found.listing),
        )
    if kind == FeedPostKind.THREE:
        found_three = pick.three_clean(channel, now, channels=channels)
        if not found_three:
            return None
        listings = [p.listing for p in found_three]
        photos = [pick_photos(item, 1)[0] for item in listings]
        return HomeFeedPost.objects.create(
            **base, listing_ids=[item.pk for item in listings], texts=copy.three(listings, channel.city), link_label=copy.LINK_LABEL[kind],
            photos=photos, facts={"listings": [copy.facts_of(item) for item in listings]},
        )
    count = pick.seekers(channel, now, channels)
    if count < MIN_SEEKERS:
        return None
    return HomeFeedPost.objects.create(**base, texts=copy.demand(channel.city, count), button_label=copy.DEMAND_BUTTON, facts={"seekers": count, "days": pick.SEEKER_DAYS})


def pick_photos(listing, limit: int) -> list[str]:
    from home.publish import photo_urls

    return photo_urls(listing)[:limit]


def plan(now: datetime) -> list[HomeFeedPost]:
    """Make at most one new draft per channel when it is behind its weekly quota and has nothing waiting."""
    channels = schedule.city_channels()
    made: list[HomeFeedPost] = []
    if not gate.switch_on():
        return made
    for channel in channels:
        if channel.feed_stopped_at:
            continue
        key = week_key(now, channel)
        posts = HomeFeedPost.objects.filter(channel=channel, week_key=key, status__in=COUNTED)
        have = posts.count()
        if have >= quota_of(channel) or posts.filter(status__in=OPEN).exists():
            continue
        for kind in kind_for(channel, have):
            try:
                draft = create_draft(channel, now, kind, have, key, channels)
            except Exception:  # noqa: BLE001 - one channel's trouble never stops the others
                log.exception("feedposts: draft for %s failed", channel.username)
                draft = None
            if draft is not None:
                made.append(draft)
                break
    return made


def tidy(now: datetime) -> int:
    """Drafts that never passed the checks in time, or approved and missed by too long, are closed. A late approved post moves to the next hour."""
    closed = 0
    for post in HomeFeedPost.objects.filter(status__in=OPEN).select_related("channel"):
        due = post.send_after or post.created_at
        if post.status == FeedPostStatus.APPROVED and now > due + MAX_LATE:
            post.send_after = next_hour(post.channel, now, post.hour)
            post.save(update_fields=["send_after"])
        elif post.status != FeedPostStatus.APPROVED and now > due + EXPIRE_AFTER:
            send.expire(post, post.error or "not_approved_in_time")
            closed += 1
    return closed


def live() -> bool:
    """True once any new home post has gone out: from then on the daily digest stays off."""
    return HomeFeedPost.objects.filter(status=FeedPostStatus.SENT).exists()


def tick(now: datetime | None = None) -> dict:
    now = now or timezone.now()
    report: dict = {"drafts": [], "approved": [], "rejected": [], "sent": [], "closed": 0, "views": 0}
    report["closed"] = tidy(now)
    report.update(approved=gate.approve_pending(now)["approved"])
    for post in HomeFeedPost.objects.filter(status=FeedPostStatus.APPROVED, send_after__lte=now).select_related("channel"):
        if send.deliver(post, now):
            report["sent"].append(post.pk)
    report["drafts"] = [post.pk for post in plan(now)]
    again = gate.approve_pending(now)
    report["approved"] += again["approved"]
    report["rejected"] = again["rejected"]
    report["views"] = stats.fill_views()
    return report
