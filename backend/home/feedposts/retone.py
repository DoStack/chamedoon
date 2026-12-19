"""Rewrite the texts of posts still waiting to go out into the current (news) tone.

Posts drafted before the tone change carry the old discovery wording in `texts`. This rewrites DRAFT, ASKED and
APPROVED posts in place from their own homes (same version, same slot, same photos), and stores the real posting time
in `facts` so «امروز / این هفته» is true. Sent posts are history and are never touched. Idempotent.
"""

from __future__ import annotations

from home.feedposts import copy
from home.models import FeedPostKind, FeedPostStatus, HomeFeedPost, HomeListing

WAITING = (FeedPostStatus.DRAFT, FeedPostStatus.ASKED, FeedPostStatus.APPROVED)


def retone(post: HomeFeedPost) -> bool:
    """True when the post was rewritten. False for a post whose homes are gone (left as it is)."""
    city = post.channel.city
    if post.kind == FeedPostKind.DEMAND:
        count = int((post.facts or {}).get("seekers") or 0)
        if not count:
            return False
        post.texts = copy.demand(city, count)
    else:
        ids = list(post.listing_ids or [])
        found = {item.pk: item for item in HomeListing.objects.filter(pk__in=ids).select_related("post")}
        if not ids or len(found) != len(set(ids)):
            return False
        listings = [found[i] for i in ids]
        if post.kind == FeedPostKind.SINGLE:
            post.texts = copy.single(listings[0], city)
            post.facts = {**(post.facts or {}), **copy.facts_of(listings[0])}
        else:
            post.texts = copy.three(listings, city)
            post.facts = {"listings": [copy.facts_of(item) for item in listings]}
    post.save(update_fields=["texts", "facts"])
    return True


def retone_waiting() -> tuple[list[int], list[int]]:
    done, skipped = [], []
    for post in HomeFeedPost.objects.filter(status__in=WAITING).select_related("channel").order_by("pk"):
        (done if retone(post) else skipped).append(post.pk)
    return done, skipped
