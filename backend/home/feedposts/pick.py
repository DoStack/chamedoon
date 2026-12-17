"""Which homes may go into a post: active, fresh, cheap for their kind, with real photos, and clean of the known traps.

Order of checks: base filter (data.rows_for) -> price label -> photos -> already shown -> deterministic rules -> model check.
The model check is the last and only runs on the few that survive, so it stays cheap.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta

from home.content import data
from home.feedposts import check, rules
from home.models import FeedPostStatus, HomeChannel, HomeFeedPost, HomeListing, ListingKind, ListingStatus

log = logging.getLogger(__name__)

WINDOW_DAYS = 14
CHEAP = {"low", "very_low"}
MIN_PHOTOS_SINGLE = 2
MIN_PHOTOS_THREE = 1
SEEKER_DAYS = 7
SHOWN_STATUSES = (FeedPostStatus.DRAFT, FeedPostStatus.ASKED, FeedPostStatus.APPROVED, FeedPostStatus.SENT)


@dataclass
class Pick:
    listing: HomeListing
    photos: int


def shown_ids() -> set[int]:
    """Listings already in a live or sent feed post (a rejected one may come back, a shown one may not)."""
    out: set[int] = set()
    for ids in HomeFeedPost.objects.filter(status__in=SHOWN_STATUSES).values_list("listing_ids", flat=True):
        out.update(int(i) for i in ids or [])
    return out


def base(channel: HomeChannel, now: datetime, channels: list[HomeChannel] | None = None) -> list[data.Row]:
    rows = data.rows_for(channel, now - timedelta(days=WINDOW_DAYS), now, channels)
    rows = data.dedupe([r for r in rows if r.kind == ListingKind.OFFER and r.status == ListingStatus.ACTIVE and r.monthly_priced], similar=True)
    return [r for r in rows if (r.listing.price_eval or {}).get("label") in CHEAP and not r.listing.needs_review]


def shortlist(channel: HomeChannel, now: datetime, *, min_photos: int, channels: list[HomeChannel] | None = None, taken: set[int] | None = None) -> list[Pick]:
    """Cheapest-for-its-kind first, ties by newest. Nothing here has gone through the model check yet."""
    taken = shown_ids() if taken is None else taken
    shown = list(HomeListing.objects.filter(pk__in=taken).select_related("post")) if taken else []
    out: list[Pick] = []
    for row in base(channel, now, channels):
        item = row.listing
        if row.photos < min_photos or item.pk in taken or any(rules.same_home(item, other) for other in shown):
            continue
        if rules.reasons(item):
            continue
        out.append(Pick(item, row.photos))
    out.sort(key=lambda pick: ((pick.listing.price_eval or {}).get("pct") or 0, -pick.listing.post.posted_at.timestamp()))
    return out


def clean(pick: Pick) -> bool:
    """The full-text model check; False (and logged) for anything it cannot clear."""
    result = check.run(pick.listing)
    if not result.ok:
        log.info("feedposts: listing %s rejected: %s %s", pick.listing.pk, result.problems, result.note)
    return result.ok


def first_clean(channel: HomeChannel, now: datetime, *, min_photos: int, channels: list[HomeChannel] | None = None, exclude: set[int] | None = None, limit: int = 6) -> Pick | None:
    taken = shown_ids() | (exclude or set())
    for pick in shortlist(channel, now, min_photos=min_photos, channels=channels, taken=taken)[:limit]:
        if clean(pick):
            return pick
    return None


def three_clean(channel: HomeChannel, now: datetime, *, channels: list[HomeChannel] | None = None, limit: int = 12) -> list[Pick]:
    """Three clean homes of different areas under one budget, or none: no good set means no post."""
    chosen: list[Pick] = []
    for pick in shortlist(channel, now, min_photos=MIN_PHOTOS_THREE, channels=channels)[:limit]:
        area = (pick.listing.area or pick.listing.city).strip().casefold()
        if any((p.listing.area or p.listing.city).strip().casefold() == area for p in chosen):
            continue
        if any(rules.same_home(pick.listing, p.listing) for p in chosen):
            continue
        if clean(pick):
            chosen.append(pick)
        if len(chosen) == 3:
            break
    return chosen if len(chosen) == 3 else []


def seekers(channel: HomeChannel, now: datetime, channels: list[HomeChannel] | None = None) -> int:
    """People looking for a home in the channel's metro in the last 7 days, one per repost."""
    rows = data.rows_for(channel, now - timedelta(days=SEEKER_DAYS), now, channels)
    return len(data.dedupe([r for r in rows if r.kind == ListingKind.WANTED], similar=True))


def still_active(listing_ids: list[int]) -> bool:
    """Right before sending: every home of the post is still an active, unreviewed, non-duplicate listing."""
    found = HomeListing.objects.filter(pk__in=listing_ids, status=ListingStatus.ACTIVE, needs_review=False, canonical__isnull=True).count()
    return found == len(set(listing_ids))
