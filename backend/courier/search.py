"""Who is on my route: the existing matcher for a saved request, a route search for the Mini App.

Results come nearest date first. The trust line («✅ N ارسال موفق در چمدون») is shown only when
the person really has completed shipments (a COMPLETED match, confirmed by both sides).
"""

from __future__ import annotations

import re
from collections import Counter
from datetime import date, timedelta
from decimal import Decimal

from django.db.models import Count, Q
from django.utils import timezone

from courier import conf, texts
from home.contact_text import redact_contact
from item_requests.models import Category, ItemRequest, RequestStatus, RequestType
from matching.contact import SYNTHETIC_TELEGRAM_USER_ID, clean_telegram_username
from matching.models import Match, MatchStatus
from matching.rules import is_matchable, is_person_request

DEFAULT_ROUTES = [
    ("CA", "toronto", "IR", "tehran"),
    ("IR", "tehran", "CA", "toronto"),
    ("IR", "tehran", "CA", "montreal"),
]
FREQUENT_DAYS = 90
SEARCH_LIMIT = 40
# Persian announcing words home.contact_text does not list. It does all the rest.
_ANNOUNCED_FA = re.compile(r"(واتس(?:\s*اپ)?|اینستا(?:گرام)?|اسنپ(?:\s*چت)?)\s*[:：\-]?\s*[A-Za-z][A-Za-z0-9_.]{4,31}(?![\w])")


def opposite(role: str) -> str:
    return RequestType.SUPPLY if role == RequestType.DEMAND else RequestType.DEMAND


def frequent_routes(limit: int = 3) -> list[tuple[str, str, str, str]]:
    """The busiest routes of the last 90 days, then the defaults."""
    since = timezone.now() - timedelta(days=FREQUENT_DAYS)
    counts: Counter = Counter(
        ItemRequest.objects.filter(created_at__gte=since)
        .values_list("origin_country", "origin_city", "destination_country", "destination_city")
        .iterator()
    )
    routes = [route for route, _count in counts.most_common(limit)]
    for route in DEFAULT_ROUTES:
        if len(routes) >= limit:
            break
        if route not in routes:
            routes.append(route)
    return routes[:limit]


def request_date(item: ItemRequest) -> date | None:
    """The date people see: the flight, or the date the package must arrive by."""
    if item.type == RequestType.SUPPLY:
        return item.flight_date or item.date_to
    return item.desired_date or item.date_to


def completed_count(user) -> int:
    return (
        Match.objects.filter(status=MatchStatus.COMPLETED)
        .filter(Q(demand_request__user=user) | Q(supply_request__user=user))
        .count()
    )


def completed_counts(user_ids) -> dict[int, int]:
    """`completed_count` for many people in two queries, for lists."""
    found: Counter = Counter()
    for field in ("demand_request__user_id", "supply_request__user_id"):
        rows = (
            Match.objects.filter(status=MatchStatus.COMPLETED, **{f"{field}__in": user_ids})
            .values(field)
            .annotate(total=Count("id"))
        )
        for row in rows:
            found[row[field]] += row["total"]
    return dict(found)


def public_text(text: str, known: tuple[str, ...] = ()) -> str:
    """Free text as strangers may read it: no handle, link or phone before the other side accepts."""
    return redact_contact(_ANNOUNCED_FA.sub(r"\1", text or ""), known)


def shown_text(text: str) -> str:
    """Free text on a request's own page: contact shows at once (2026-12-03), so nothing is redacted."""
    return text or ""


def has_way_to_reach(item: ItemRequest) -> bool:
    """An imported post whose author never joined and published nothing cannot be reached, so it is not listed."""
    if 0 < int(item.user.telegram_user_id or 0) < SYNTHETIC_TELEGRAM_USER_ID:
        return True
    from courier.email_notices import email_target

    if email_target(item.user):
        return True  # email-only account with email login on: the intro ask goes by email
    return bool(item.source_url or (item.imported and clean_telegram_username(item.user.telegram_username)))


def trust_line(user) -> str:
    count = completed_count(user)
    return f"✅ {texts.fa(count)} ارسال موفق در چمدون" if count else ""


def _within_window(demand: ItemRequest, supply: ItemRequest) -> bool:
    """A package wanted «by December» does not ride a January flight."""
    flight = supply.flight_date or supply.date_to
    if demand.desired_date is None and demand.date_to and flight:
        return flight <= demand.date_to
    return True


def _sort_key(item: ItemRequest, reference: date) -> tuple:
    day = request_date(item)
    distance = abs((day - reference).days) if day else 10_000
    return (distance, -(item.created_at.timestamp() if item.created_at else 0))


def counterparts(item_request: ItemRequest, *, expire: bool = True) -> list[ItemRequest]:
    """The other side for a saved request, from the existing matcher, nearest date first.

    expire=False is for read paths: it writes nothing and skips rows that are due to expire.
    """
    from matching.services import find_match_candidates

    candidates = find_match_candidates(item_request, expire=expire)
    found = []
    for candidate in candidates:
        other = candidate.supply if item_request.type == RequestType.DEMAND else candidate.demand
        if not _within_window(candidate.demand, candidate.supply):
            continue
        found.append(other)
    reference = item_request.desired_date or item_request.flight_date or timezone.localdate()
    return sorted(found, key=lambda other: _sort_key(other, reference))


def route_search(
    *,
    role: str,
    origin: tuple[str, str] | None,
    destination: tuple[str, str] | None,
    month: str = "",
    size: str = "",
    category: str = "",
    exclude_user=None,
    limit: int = SEARCH_LIMIT,
    only_reachable: bool = False,
) -> list[ItemRequest]:
    """Mini App: open requests of the other side on a route, nearest date first.

    role is the searcher's side (DEMAND has a package and sees travelers).
    """
    only_reachable = only_reachable or conf.intro_everywhere_on()
    today = timezone.localdate()
    wanted = opposite(role)
    rows = ItemRequest.objects.filter(type=wanted, status=RequestStatus.ACTIVE, expires_at__gt=timezone.now())
    if origin:
        rows = rows.filter(origin_country=origin[0], origin_city=origin[1])
    if exclude_user is not None:
        rows = rows.exclude(user=exclude_user)
    rows = rows.select_related("user").prefetch_related("item_categories", "excluded_categories").order_by("-created_at")
    window = _month_window(month, today)
    found = []
    for item in rows[:400]:
        if destination and destination not in item.destination_stop_pairs():
            continue
        if not is_matchable(item) or not is_person_request(item):
            continue
        if only_reachable and not has_way_to_reach(item):
            continue
        day = request_date(item)
        if day is not None and day < today:
            continue
        if window and (day is None or not window[0] <= day <= window[1]):
            continue
        if size and not _size_fits(item, size):
            continue
        if category and not category_fits(item, category):
            continue
        found.append(item)
        if len(found) >= limit:
            break
    reference = window[0] if window else today
    return sorted(found, key=lambda item: _sort_key(item, reference))


def route_facets(
    *,
    role: str,
    origin: tuple[str, str] | None,
    destination: tuple[str, str] | None,
    month: str = "",
    size: str = "",
    category: str = "",
    exclude_user=None,
    limit: int = SEARCH_LIMIT,
    only_reachable: bool = False,
) -> dict:
    """Live counts for the filter sheet: each section counted from the other section's choice."""
    today = timezone.localdate()
    rows = route_search(role=role, origin=origin, destination=destination, exclude_user=exclude_user, limit=limit, only_reachable=only_reachable)

    def in_month(item: ItemRequest, window: tuple[date, date] | None) -> bool:
        if window is None:
            return True
        day = request_date(item)
        return day is not None and window[0] <= day <= window[1]

    chosen = _month_window(month, today)

    def fits(item: ItemRequest, window, size_code: str, category_code: str) -> bool:
        return (
            in_month(item, window)
            and (not size_code or _size_fits(item, size_code))
            and (not category_code or category_fits(item, category_code))
        )

    return {
        "total": sum(1 for item in rows if fits(item, chosen, size, category)),
        "months": [
            {"key": key, "count": sum(1 for item in rows if fits(item, (start, end), size, category))}
            for key, start, end in texts.upcoming_months(today)
        ],
        "sizes": [{"code": code, "count": sum(1 for item in rows if fits(item, chosen, code, category))} for code in texts.SIZES],
        "categories": [
            {"code": code, "count": sum(1 for item in rows if fits(item, chosen, size, code))}
            for code in Category.objects.filter(is_active=True).values_list("code", flat=True)
        ],
    }


def category_fits(item: ItemRequest, code: str) -> bool:
    """A package holds this category; a traveler carries it (named it, or named nothing and does not refuse it)."""
    codes = {category.code for category in item.item_categories.all()}
    if item.type == RequestType.SUPPLY:
        if codes:
            return code in codes
        return code not in {category.code for category in item.excluded_categories.all()}
    return code in codes


def _month_window(month: str, today: date) -> tuple[date, date] | None:
    for key, start, end in texts.upcoming_months(today, count=12):
        if key == month:
            return start, end
    return None


def _size_fits(item: ItemRequest, size: str) -> bool:
    if size not in texts.SIZES:
        return True
    _label, package_kg, _space_kg, documents = texts.SIZES[size]
    codes = {category.code for category in item.item_categories.all()}
    if item.type == RequestType.SUPPLY:
        # A traveler fits a package of this size: enough space and, for documents, not refusing them.
        excluded = {category.code for category in item.excluded_categories.all()}
        if documents:
            return "DOCUMENTS" not in excluded
        return item.capacity_kg is not None and item.capacity_kg >= package_kg
    # A package fits a traveler's free space of this size.
    if documents:
        return codes == {"DOCUMENTS"}
    _label, _package, space_kg, _docs = texts.SIZES[size]
    return item.weight_kg is not None and item.weight_kg <= Decimal(space_kg)


def card_lines(item: ItemRequest) -> list[str]:
    """Two or three lines about the other person's request for the bot's result list."""
    day = request_date(item)
    lines = []
    if item.type == RequestType.SUPPLY:
        lines.append(f"✈️ {texts.day_month(day)}" if day else "✈️ تاریخ پرواز را ننوشته")
        space = f"🧳 جا: {texts.kg_text(item.capacity_kg)}" if item.capacity_kg else "🧳 جا: نامشخص"
        lines.append(f"{space} · {texts.COST}")
        excluded = [category.name_fa for category in item.excluded_categories.all()]
        if excluded:
            lines.append(f"🚫 قبول نمی‌کند: {texts.esc('، '.join(excluded))}")
    else:
        if item.desired_date:
            lines.append(f"📅 {texts.day_month(item.desired_date)}")
        elif item.date_to:
            lines.append(f"📅 تا {texts.day_month(item.date_to)}")
        what = "، ".join(category.name_fa for category in item.item_categories.all())
        weight = texts.kg_text(item.weight_kg) or "وزن نامشخص"
        lines.append(f"⚖️ {weight}{' · ' + texts.esc(what) if what else ''} · {texts.COST}")
    stops = item.destination_stop_pairs()
    if len(stops) > 1:
        lines.append(f"🗺 {texts.esc(texts.request_route(item))}")
    footer = " · ".join(part for part in (f"🕒 {texts.relative_day(item.created_at)}", trust_line(item.user)) if part)
    lines.append(footer)
    return lines
