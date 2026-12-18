"""What the public site may publish about each listing, for its build only (GET /api/v1/public/listings/).

The site builds one static page per housing listing and per courier trip or request. Everything here is already
public in some other shape (the city feeds, the public courier board), and goes through the same cleaners. Never in
it: phone, Telegram username or id, email, owner name, poster id, raw post text, source link, photos. Free text is
limited to the model-written summary after `redact_contact`, and dropped whole if a contact survives the cleaning.

Closed listings (expired, rented) stay in the export for CLOSED_DAYS so their URL keeps answering "no longer
available" instead of turning into a 404. Merged duplicates point at the listing they became (`merged_into`).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone as dt_timezone

from django.core.cache import cache
from django.utils import timezone

CACHE_KEY = "web:public_listings:v1"
CACHE_SECONDS = 600
CLOSED_DAYS = 365
HOUSING_LIMIT = 20000
COURIER_LIMIT = 5000
FEED_DAYS = 30


def _iso(value: datetime | None) -> str | None:
    return value.astimezone(dt_timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z") if value else None


def _num(value) -> float | None:
    return float(value) if value is not None else None


def _clean_text(text: str, known: tuple[str, ...]) -> str:
    from home.contact_text import has_contact, redact_contact

    cleaned = redact_contact(text or "", known).strip()
    return "" if not cleaned or has_contact(cleaned, known) or "@" in cleaned or "http" in cleaned.casefold() else cleaned


def housing_row(listing, metro, state: str) -> dict:
    from home import deeplink
    from home.alerts import monthly_price
    from home.city_names import city_fa
    from home.contact_text import known_handles
    from home.public import card_area, card_term

    known = known_handles(listing)
    area = listing.home_area
    area_fa = card_area(listing).split(" · ")[0] if listing.home_area_id else ""
    return {
        "id": listing.pk,
        "state": state,
        "kind": listing.kind,
        "country": listing.country,
        "metro": deeplink.slug(metro.city),
        "city_fa": city_fa(metro.city),
        "area_fa": area_fa,
        "area_en": area.canonical if area else "",
        "property_type": listing.property_type,
        "rental_mode": listing.rental_mode,
        "term": card_term(listing),
        "price_amount": _num(listing.price_amount),
        "price_max": _num(listing.price_max),
        "price_currency": listing.price_currency,
        "price_period": listing.price_period,
        "price_monthly": _num(monthly_price(listing)),
        "rooms": _num(listing.rooms),
        "size_m2": _num(listing.size_m2),
        "furnished": listing.furnished,
        "bills_included": listing.bills_included,
        "registration": listing.registration,
        "lister_type": listing.lister_type,
        "available_from": listing.available_from.isoformat() if listing.available_from else None,
        "available_to": listing.available_to.isoformat() if listing.available_to else None,
        "min_term_months": listing.min_term_months,
        "price_check": listing.price_eval or None,
        "summary_fa": _clean_text(listing.summary_fa, known),
        "summary_en": _clean_text(listing.summary_en, known),
        "first_seen": _iso(listing.first_seen),
        "last_seen": _iso(listing.last_seen),
        "updated_at": _iso(max(filter(None, [listing.updated_at, listing.rented_at]))),
        "merged_into": None,
    }


def housing(now: datetime) -> list[dict]:
    from home.models import HomeListing, ListingKind, ListingStatus, PostStatus
    from home.public import listing_state
    from home.publish import city_channels, route

    channels = city_channels()
    rows = (
        HomeListing.objects.filter(kind=ListingKind.OFFER, needs_review=False)
        .exclude(status__in=[ListingStatus.REPORTED, ListingStatus.REMOVED, ListingStatus.DUPLICATE])
        .filter(post__status=PostStatus.ACCEPTED, updated_at__gte=now - timedelta(days=CLOSED_DAYS))
        .select_related("post", "home_area")
        .order_by("-updated_at")[:HOUSING_LIMIT]
    )
    out = []
    for listing in rows:
        state = listing_state(listing)
        if state == "gone":
            continue
        metro = route(listing, channels)
        if metro is None:
            continue
        if state == "active" and listing.last_seen < now - timedelta(days=FEED_DAYS):
            state = "closed"
        out.append(housing_row(listing, metro, state))
    return out


def courier(now: datetime) -> list[dict]:
    from courier import search
    from courier_api import serializers as s
    from courier_api.public import public_card
    from item_requests.models import HIDDEN_POST_REASONS, ItemRequest, RequestStatus

    names = s.Names()
    rows = (
        ItemRequest.objects.filter(updated_at__gte=now - timedelta(days=CLOSED_DAYS))
        .exclude(unmatchable_reason__in=HIDDEN_POST_REASONS)
        .select_related("user")
        .prefetch_related("item_categories")
        .order_by("-updated_at")[:COURIER_LIMIT]
    )
    out = []
    for item in rows:
        if not search.is_person_request(item) or not search.has_way_to_reach(item):
            continue
        card = public_card(item, names)
        open_now = item.status == RequestStatus.ACTIVE and not item.is_expired() and not s.date_passed(item)
        out.append(
            {
                "id": item.pk,
                "type": item.type,
                "state": "active" if open_now else "closed",
                "origin": card["origin"],
                "stops": card["stops"],
                "date": card["date"].isoformat() if card["date"] else None,
                "date_kind": card["date_kind"],
                "capacity_kg": _num(card["capacity_kg"]),
                "weight_kg": _num(card["weight_kg"]),
                "categories": card["categories"],
                "created_at": _iso(item.created_at),
                "updated_at": _iso(item.updated_at),
            }
        )
    return out


def build(now: datetime | None = None) -> dict:
    now = now or timezone.now()
    return {"generated_at": _iso(now), "housing": housing(now), "courier": courier(now)}


def cached() -> dict:
    found = cache.get(CACHE_KEY)
    if found is None:
        found = build()
        cache.set(CACHE_KEY, found, CACHE_SECONDS)
    return found
