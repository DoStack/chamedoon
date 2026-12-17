"""Start param of a home post: `hp_<city>_<post>_<version>[_post]`. One post, one text version, so every open is exact."""

from __future__ import annotations

import re

from home.content.text import city_slug, link

_HP = re.compile(r"^hp_[a-z][a-z0-9]{1,23}_(?P<post>\d{1,9})_(?P<version>[12])(?:_post)?$")


def param(city: str, post_id: int, version: int, *, demand: bool = False) -> str:
    return f"hp_{city_slug(city)}_{post_id}_{version}" + ("_post" if demand else "")


def url(city: str, post_id: int, version: int, *, demand: bool = False) -> str:
    return link(param(city, post_id, version, demand=demand))


def single_listing_of(value: str) -> int | None:
    """The listing a one-home post opens. A three-home post, a demand post or an unknown id opens the city feed (None)."""
    from home.models import FeedPostKind, HomeFeedPost

    found = _HP.match((value or "").lower())
    if not found or value.lower().endswith("_post"):
        return None
    post = HomeFeedPost.objects.filter(pk=int(found["post"]), kind=FeedPostKind.SINGLE).only("listing_ids").first()
    ids = (post.listing_ids if post else None) or []
    return int(ids[0]) if ids else None
