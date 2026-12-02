"""Housing outreach: who gets which first message, and what it says now.

Everything about a person comes from Telegram's poster fields, read through `home.ownership` and `poster_contact`.
A person has no User here until they sign in. One message per person, on their newest ad in a launch city.
"""

from __future__ import annotations

import difflib
import random
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from django.db.models import Q
from django.utils import timezone

from home import alert_store, conf as home_conf, deeplink
from home.alerts import alert_from_wanted, search
from home.models import HomeAlert, HomeChannel, HomeListing, HomePost, ListingKind, ListingStatus, ListerType, PostStatus, PropertyType, RentalMode
from home.ownership import APP_PREFIX, owner_telegram_id
from market.poster import poster_contact
from outreach import cities, conf, templates
from outreach.models import OutreachAccount, OutreachKind, OutreachMessage, OutreachStatus
from outreach.services import AWAITING_YES, already_contacted, is_opted_out, new_message_status, new_token
from telemetry import capture_user
from users.models import User

SOURCE_PREFIX = "o-"
REPOSTER_POSTS = 5
REPOSTER_DAYS = 14
# One cross-post burst is one post: the same text in many groups within this long counts once, and the posts must span
# two days or more than REPOSTER_SPREAD (audit 2026-11-11 16:15 #362, rule 68: five posts in 62 seconds were «repost»).
REPOSTER_BURST = timedelta(hours=1)
REPOSTER_SPREAD = timedelta(hours=6)
SEEKER_KINDS = (OutreachKind.S1, OutreachKind.S1B, OutreachKind.S2)
HOUSING_KINDS = (*SEEKER_KINDS, OutreachKind.P1, OutreachKind.P1Q, OutreachKind.P6)
# «چند مدل همزمان»: the first one that fits.
PRIORITY = (OutreachKind.S1, OutreachKind.S1B, OutreachKind.P1, OutreachKind.S2, OutreachKind.P6)


@dataclass
class Person:
    telegram_id: int
    username: str
    name: str = ""
    # Newest first, launch cities only.
    listings: list[tuple[HomeListing, HomeChannel]] = field(default_factory=list)


@dataclass
class Plan:
    kind: str
    listing: HomeListing
    channel: HomeChannel
    extra: dict


def fresh_listings(now: datetime):
    """Live crawled ads and requests from the last days. Newest first."""
    return (
        HomeListing.objects.filter(
            status=ListingStatus.ACTIVE,
            needs_review=False,
            canonical__isnull=True,
            post__status=PostStatus.ACCEPTED,
            post__posted_at__gte=now - conf.max_post_age(),
            post__poster_read_at__isnull=False,
        )
        .exclude(post__source__username__startswith=APP_PREFIX)
        .select_related("post", "post__source")
        .order_by("-post__posted_at", "-pk")
    )


def people(now: datetime, result=None) -> list[Person]:
    channels = cities.launch_channels()
    found: dict[int, Person] = {}

    def skip(reason: str) -> None:
        if result is not None:
            result.skip(reason)

    for listing in fresh_listings(now):
        post = listing.post
        telegram_id = owner_telegram_id(post)
        if telegram_id is None:
            skip("not_a_person")
            continue
        username = poster_contact(post, source_username=post.source.username)
        if not username:
            skip("no_username")
            continue
        channel = cities.metro_of_listing(listing, channels)
        if channel is None:
            skip("outside_cities")
            continue
        person = found.setdefault(telegram_id, Person(telegram_id, username, post.poster_name))
        person.listings.append((listing, channel))
    return list(found.values())


def is_member(telegram_id: int, username: str = "") -> bool:
    """Signed in to the Mini App or opened the bot. The bot talks to them, by their own settings; the accounts do not."""
    if User.objects.filter(telegram_user_id=telegram_id).exists() or alert_store.bot_open(telegram_id):
        return True
    return bool(username) and User.objects.filter(telegram_username__iexact=username).exists()


def _is_agent(listing: HomeListing) -> bool:
    return listing.lister_type == ListerType.AGENT or listing.post.source.is_agency


def budget_of(wanted: HomeListing):
    return wanted.price_max or wanted.price_amount


# «نزدیک مترو مثل بروسارد، داون‌تاون، مک‌گیل یا کونکوردیا»: the places are examples, not a limit (audit 2026-11-13
# 16:20 #419, post 120997). The matcher then looks across the metro and the text never names one of them.
EXAMPLE_PLACES = re.compile(r"(?:مثل|مانند|مثلا|مثلاً|such\s+as|e\.g\.|like)\s+[^\n.!؟?]{2,120}", re.IGNORECASE)


def example_places(wanted: HomeListing | None) -> bool:
    if wanted is None or not wanted.post_id:
        return False
    text = (wanted.post.text or "").replace("‌", " ")
    found = EXAMPLE_PLACES.search(text)
    return bool(found and ("،" in found.group(0) or "," in found.group(0) or " یا " in found.group(0) or " or " in found.group(0)))


SEEKER_FRESH_DAYS = 7


def matches_for(wanted: HomeListing, channel: HomeChannel) -> list[HomeListing]:
    """The real matcher, the one alerts use, on an alert that is not saved."""
    data = alert_from_wanted(wanted, channel.city, telegram_id=0)
    if example_places(wanted):
        data["area"] = ""
    # Only offers seen in the last week are counted or named to a seeker (audit 2026-11-13 16:50: 3307, last seen
    # 12 days earlier, was in the count).
    found = search(HomeAlert(**data), days=SEEKER_FRESH_DAYS)
    from home.review import living_spot

    if not living_spot((wanted.post.text if wanted.post_id else "") or "") and not re.search(r"سالن|هال|living\s*room", (wanted.post.text if wanted.post_id else "") or "", re.I):
        # A room seeker is never offered a spot in someone's living room (audit 2026-11-13 16:20 #419: 7414, 7491,
        # 3307 were counted, and 7414 was the teaser, for «اتاق مبله خصوصی»).
        found = [item for item in found if not ((item.flags or {}).get("living_room") or (item.flags or {}).get("shared_spot") or living_spot(item.post.text if item.post_id else ""))]
    return found


def fit_count(message: OutreachMessage) -> int:
    """How many priced listings fit this seeker's needs and budget now, as the S1 count would say."""
    channel = HomeChannel.objects.filter(country=message.country, city=message.city).first()
    if channel is None or message.listing is None:
        return 0
    return len(priced_fits(matches_for(message.listing, channel), str(budget_of(message.listing) or "") or None))


def priced_fits(found: list[HomeListing], budget) -> list[HomeListing]:
    """Matches we may count and name to them: a known rent at or under their budget (audit 2026-11-08, #138: an ad
    with no price was named as fitting a 500 EUR budget)."""
    if not budget:
        return []
    top = float(budget)
    return [item for item in found if item.price_amount and float(item.price_amount) <= top]


def teaser_pick(fits: list[HomeListing]) -> HomeListing | None:
    """The ad named in S1: priced, and in a known neighbourhood of the city (a town outside it has no area row)."""
    return next((item for item in fits if item.home_area_id), None)


def city_has_offers(channel: HomeChannel) -> bool:
    probe = HomeAlert(country=channel.country, city=channel.city, answered=["budget", "type", "gender", "rooms", "registration", "term", "area"], complete=True)
    return _any_match(probe)


def matches_any(wanted: HomeListing, channel: HomeChannel | None) -> bool:
    """Any live offer for their area and type, whatever the price: S2's «nothing fits» is checked against this."""
    if channel is None:
        return False
    data = alert_from_wanted(wanted, channel.city, telegram_id=0)
    data["max_price"] = None
    # What their post never said (budget, gender, rooms, registration) does not rule an offer out here: S2 says
    # «nothing fits», so anything in their area and type counts (#309: male-only and priceless rooms were excluded).
    data["answered"] = sorted(set(data.get("answered", [])) | {"budget", "type", "gender", "rooms", "registration", "term"})
    if example_places(wanted):
        data["area"] = ""
    return _any_match(HomeAlert(**data))


def _any_match(alert: HomeAlert) -> bool:
    """Any shown offer matches, looking through all of them: `search(limit=1)` looked at the country's newest offer only
    (audit 2026-11-09, #309: S2 «nothing fits» in Hellersdorf while seven offers there were live)."""
    from home.alerts import SEARCH_DAYS, matches, metro_channel, shown_offers

    channel = metro_channel(alert.country, alert.city)
    rows = shown_offers().filter(country=alert.country, last_seen__gte=timezone.now() - timedelta(days=SEARCH_DAYS)).order_by("-last_seen", "-id")
    return any(matches(alert, listing, channel) for listing in rows.iterator(chunk_size=200))


# A wanted post for one to a few nights is a stay, not a home: no S1, S1B or S2 (audit 2026-11-11 17:15 #364, rule 69).
ONE_NIGHT = re.compile(
    r"(?:یه|یک|۱|1|دو|۲|2|سه|۳|3|چند)\s*شب(?![آ-ی])(?!\s*(?:در|تو)\s*هفته)|یشب(?![آ-ی])|فردا\s*شب(?![آ-ی])|امشب(?![آ-ی])|for\s+(?:one|a|two|three|1|2|3)\s+nights?|f(?:ü|ue)r\s+(?:eine|zwei|drei)\s+n(?:a|ä)cht",
    re.IGNORECASE,
)


# «اتاق برای دو هفته», «برای چند روز», «für eine Woche»: a stay of days or weeks, not a home (audit 2026-11-12 20:16 #398).
FEW_WEEKS = re.compile(
    r"برای\s*(?:یک|یه|دو|۲|2|سه|۳|3|چند|یکی\s*دو)\s*(?:هفته|روز)(?![آ-ی])|برای\s*(?:چند|یکی\s*دو|یک|یه)\s*روز(?![آ-ی])"
    r"|for\s+(?:a|one|two|three|1|2|3|a\s+few)\s+(?:weeks?|days)|f(?:ü|ue)r\s+(?:eine|zwei|drei|ein\s+paar)\s+(?:wochen?|tage)",
    re.IGNORECASE,
)


def few_nights(listing: HomeListing | None) -> bool:
    """The wanted post asks for one to a few nights, days or weeks."""
    if listing is None or listing.kind != ListingKind.WANTED:
        return False
    text = (listing.post.text if listing.post_id else "") or ""
    return bool(ONE_NIGHT.search(text) or FEW_WEEKS.search(text))


def _plan_seeker(person: Person) -> dict[str, Plan]:
    """S1 when their budget has matches; S1B (asks the budget) when anything fits their area and type; S2 only when
    nothing does (audit 2026-11-08: S2 told someone «nothing fits» while rooms in his areas were live)."""
    plans: dict[str, Plan] = {}
    for listing, channel in person.listings:
        if listing.kind != ListingKind.WANTED or few_nights(listing):
            continue
        budget = budget_of(listing)
        if budget:
            found = priced_fits(matches_for(listing, channel), budget)
            if found and teaser_pick(found) is not None:
                plans.setdefault(OutreachKind.S1, Plan(OutreachKind.S1, listing, channel, {"budget": str(budget), "currency": listing.price_currency, "count": len(found)}))
                continue
        if budget:
            # Their post says the budget: never ask it (audit 2026-11-12 15:20 #381, «حداکثر بودجه: ۱۱۰۰ دلار»).
            plans.setdefault(OutreachKind.S2, Plan(OutreachKind.S2, listing, channel, {}))
            continue
        if matches_any(listing, channel) or city_has_offers(channel):
            plans.setdefault(OutreachKind.S1B, Plan(OutreachKind.S1B, listing, channel, {}))
            continue
        plans.setdefault(OutreachKind.S2, Plan(OutreachKind.S2, listing, channel, {}))
    return plans


def _reposter(telegram_id: int, now: datetime, listing: HomeListing | None = None) -> bool:
    """5 or more posts of THIS ad in 14 days (OUTREACH-HOOKS.md): the same text, or a listing merged into this one.
    Other ads of the same person do not count (audit 2026-11-08)."""
    if listing is None:
        return False
    same_ad = Q(listing__canonical=listing) | Q(listing=listing)
    if listing.post.text_key:
        same_ad |= Q(text_key=listing.post.text_key)
    recent = HomePost.objects.filter(poster_user_id=telegram_id, posted_at__gte=now - timedelta(days=REPOSTER_DAYS))
    posts = list(recent.filter(same_ad).distinct().order_by("posted_at").values_list("pk", "text_key", "posted_at"))
    return reposted(posts)


def reposted(posts: list[tuple[int, str | None, datetime]]) -> bool:
    """`posts` are (pk, text_key, posted_at) in time order. The same text again within REPOSTER_BURST is the same
    cross-post burst and counts once; the posts that count must be on two days or more than REPOSTER_SPREAD apart."""
    last_of: dict[str, datetime] = {}
    counted: list[datetime] = []
    for pk, key, at in posts:
        key = key or f"pk{pk}"
        if key in last_of and at - last_of[key] <= REPOSTER_BURST:
            last_of[key] = at
            continue
        last_of[key] = at
        counted.append(at)
    if len(counted) < REPOSTER_POSTS:
        return False
    return len({at.date() for at in counted}) >= 2 or counted[-1] - counted[0] > REPOSTER_SPREAD


def reposter_now(message: OutreachMessage, now: datetime) -> bool:
    """Checked again at send time: a row planned under the old rule is not trusted."""
    listing = message.listing
    return bool(listing is not None and message.recipient_telegram_id and _reposter(message.recipient_telegram_id, now, listing))


def _plan_poster(person: Person, now: datetime) -> dict[str, Plan]:
    plans: dict[str, Plan] = {}
    offers = [(listing, channel) for listing, channel in person.listings if listing.kind == ListingKind.OFFER]
    owner = next(((listing, channel) for listing, channel in offers if not _is_agent(listing)), None)
    if owner is not None:
        plans[OutreachKind.P1] = Plan(OutreachKind.P1, *owner, {"reposter": _reposter(person.telegram_id, now, owner[0])})
    agency = [(listing, channel) for listing, channel in offers if _is_agent(listing)]
    if agency:
        counts: dict[int, int] = {}
        for _listing, channel in agency:
            counts[channel.pk] = counts.get(channel.pk, 0) + 1
        best = max(counts, key=counts.get)
        listing, channel = next(pair for pair in agency if pair[1].pk == best)
        plans[OutreachKind.P6] = Plan(OutreachKind.P6, listing, channel, {"count": counts[best]})
    return plans


def plans_for(person: Person, now: datetime) -> dict[str, Plan]:
    return {**_plan_poster(person, now), **_plan_seeker(person)}


def choose(person: Person, now: datetime, kinds: set[str]) -> Plan | None:
    plans = plans_for(person, now)
    for kind in PRIORITY:
        if kind not in plans:
            continue
        if kind == OutreachKind.P1 and not ({OutreachKind.P1, OutreachKind.P1Q} & kinds):
            continue
        if kind != OutreachKind.P1 and kind not in kinds:
            continue
        return plans[kind]
    return None


# Separate municipalities posted under a metro channel: named by the town, not the metro (audit 2026-11-09, rule 39).
TOWNS = (
    ("north vancouver", "نورث ونکوور"),
    ("west vancouver", "وست ونکوور"),
    ("new westminster", "نیو وستمینستر"),
    ("port moody", "پورت مودی"),
    # Before «coquitlam»: «در پورت کوکیتلام» is Port Coquitlam, never Coquitlam (audit 2026-12-02 05:10 #762, rule 213).
    ("port coquitlam", "پورت کوکیتلام"),
    ("burnaby", "برنابی"),
    ("coquitlam", "کوکیتلام"),
    ("surrey", "ساری"),
    ("richmond hill", "ریچموند هیل"),
    ("richmond", "ریچموند"),
    ("mississauga", "میسیساگا"),
    ("markham", "مارکام"),
    ("vaughan", "وان"),
    ("thornhill", "تورنهیل"),
    ("aurora", "آرورا"),
    ("newmarket", "نیومارکت"),
    ("keswick", "کزیک"),  # conv 113 T694 wrote «کزویک» (outreach.v2.TOWN_WORDS folds it)
    ("oakville", "اوکویل"),
    ("brampton", "برامپتون"),
    ("laval", "لاوال"),
    # Montreal's south and north shores (audit 2026-11-10 #324, rule 50): a borough of Longueuil by its own name.
    ("saint-hubert", "سنت هوبرت"),
    ("saint hubert", "سنت هوبرت"),
    ("st-hubert", "سنت هوبرت"),
    ("st hubert", "سنت هوبرت"),
    ("greenfield park", "گرینفیلد پارک"),
    ("vieux-longueuil", "لانگوی"),
    ("vieux longueuil", "لانگوی"),
    ("saint-lambert", "سنت لمبرت"),
    ("saint lambert", "سنت لمبرت"),
    ("st-lambert", "سنت لمبرت"),
    ("boucherville", "بوشرویل"),
    ("terrebonne", "تربن"),
    ("longueuil", "لانگوی"),
    ("brossard", "بروسارد"),
    ("potsdam", "پوتسدام"),
)


# A neighbourhood is named by its municipality, only inside its own metro: Brentwood is also in Calgary
# (audit 2026-11-10 #327, rule 51: «Burquitlam» is Coquitlam).
NEIGHBOURHOODS = {
    "Vancouver": (
        ("burquitlam", "کوکیتلام"),
        ("austin heights", "کوکیتلام"),
        ("maillardville", "کوکیتلام"),
        ("lonsdale", "نورث ونکوور"),
        ("lynn valley", "نورث ونکوور"),
        # Audit 2026-11-13 00:18 #404: «Canyon Blvd» is North Vancouver.
        ("canyon", "نورث ونکوور"),
        ("capilano", "نورث ونکوور"),
        ("edgemont", "نورث ونکوور"),
        ("north van", "نورث ونکوور"),
        ("n. vancouver", "نورث ونکوور"),
        ("west van", "وست ونکوور"),
        ("w. vancouver", "وست ونکوور"),
        ("metrotown", "برنابی"),
        ("brentwood", "برنابی"),
        ("edmonds", "برنابی"),
        ("steveston", "ریچموند"),
        ("guildford", "ساری"),
        ("whalley", "ساری"),
        ("fleetwood", "ساری"),
    ),
    # Brandenburg towns on Berlin's edge are their own places (audit 2026-11-10 #331, rule 53: Eichwalde).
    "Berlin": (
        ("eichwalde", "آیشوالده"),
        ("schönefeld", "شونفلد"),
        ("schoenefeld", "شونفلد"),
        ("zeuthen", "تسویتن"),
        ("falkensee", "فالکنزه"),
        ("teltow", "تلتو"),
        ("kleinmachnow", "کلاین‌ماخنو"),
        ("stahnsdorf", "اشتانسدورف"),
        ("bernau", "برناو"),
        ("hennigsdorf", "هنیگزدورف"),
        ("oranienburg", "اورانینبورگ"),
        ("königs wusterhausen", "کونیگس ووسترهاوزن"),
        ("koenigs wusterhausen", "کونیگس ووسترهاوزن"),
        ("blankenfelde", "بلانکنفلده"),
        ("ludwigsfelde", "لودویگسفلده"),
        ("erkner", "ارکنر"),
        ("hoppegarten", "هوپه‌گارتن"),
        ("wildau", "ویلداو"),
        ("panketal", "پانکه‌تال"),
        ("neuenhagen", "نوین‌هاگن"),
    ),
}


def town_of(listing: HomeListing | None) -> str:
    """The Persian name of a separate town the ad's area starts with, or "": a metro town (TOWNS), or a known city
    outside the metro the group filed it under («Offenbach Bieber» in the Cologne group, audit 2026-11-09 #310)."""
    from home.contact_text import unglue_postcode

    area = _spelled(unglue_postcode((listing.area if listing is not None else "") or "").strip().casefold())
    found = next((fa for latin, fa in TOWNS if area.startswith(latin)), "")
    if not found and listing is not None:
        hoods = NEIGHBOURHOODS.get(listing.city or "", ())
        # The whole word: «Teltower Damm» is a street in Zehlendorf, not Teltow.
        found = next((fa for latin, fa in hoods if re.match(rf"{re.escape(latin)}(?![a-zäöüß])", area)), "")
    if found or listing is None:
        return found
    from home.areas import other_town
    from home.city_names import city_fa

    channel = cities.metro_of_listing(listing)
    town = other_town(area, channel) if channel is not None else ""
    return city_fa(town) if town else (post_town(listing) or home_area_town(listing))


# Spellings of a metro town the post may use, folded to the TOWNS name before matching.
TOWN_SPELLINGS = (
    ("نورت ونکوور", "نورث ونکوور"),
    ("نورت ونکور", "نورث ونکوور"),
    ("نورث ونکور", "نورث ونکوور"),
    ("نورث ونکوِر", "نورث ونکوور"),
    ("north van", "north vancouver"),
    ("n. vancouver", "north vancouver"),
    ("n vancouver", "north vancouver"),
    ("وست ونکور", "وست ونکوور"),
    ("west van", "west vancouver"),
    ("w. vancouver", "west vancouver"),
)


def seeker_towns(listing: HomeListing | None) -> str:
    """The one or two metro towns a wanted post asks for («نورث ونکوور و وست ونکوور»), in the post's order, or ""."""
    if listing is None or listing.kind != ListingKind.WANTED or not listing.post_id or example_places(listing):
        return ""
    text = (listing.post.text or "").replace("ي", "ی").replace("ك", "ک").replace("‌", " ").casefold()
    text = re.sub(r"[_#]", " ", text)
    for variant, canonical in TOWN_SPELLINGS:
        text = re.sub(rf"(?<![\w]){re.escape(variant)}(?![\w])", canonical, text)
    found: list[tuple[int, str]] = []
    for latin, fa in sorted(TOWNS, key=lambda item: -len(item[0])):
        for word in (latin, fa):
            hit = re.search(rf"(?<![\w]){re.escape(word)}(?![\w])", text)
            if hit:
                if fa not in [name for _, name in found]:
                    found.append((hit.start(), fa))
                text = re.sub(rf"(?<![\w]){re.escape(word)}(?![\w])", " ", text)
    names = [fa for _, fa in sorted(found)]
    return " و ".join(names) if 1 <= len(names) <= 2 else ""


def _squeezed(text: str) -> str:
    return re.sub(r"[\s\u200c]+", "", (text or "").casefold())


def both_towns(listing: HomeListing | None) -> str:
    """«ریچموند هیل و مارکام» when the stored area lists two metro towns and the post names both, else "" (audit
    2026-11-11 16:15 #362: area «Richmond Hill, Markham», the text named only Richmond Hill)."""
    if listing is None:
        return ""
    parts = [_spelled(part.strip().casefold()) for part in re.split(r",|/|\s+(?:and|und|&)\s+", listing.area or "") if part.strip()]
    names: list[tuple[str, str]] = []
    for part in parts:
        found = next(((latin, fa) for latin, fa in TOWNS if part.startswith(latin)), None)
        if found and found[1] not in [fa for _, fa in names]:
            names.append(found)
    if len(names) != 2:
        return ""
    text = _squeezed(listing.post.text if listing.post_id else "")
    if not all(_squeezed(fa) in text or _squeezed(latin) in text for latin, fa in names):
        return ""
    return " و ".join(fa for _, fa in names)


# «کابین دوش و وان», «وان حمام»: a bathtub, which is also how Vaughan is written in Persian.
BATHTUB = re.compile(r"(?:دوش|حمام|حموم|کابین|جکوزی|توالت|سرویس)\s*(?:و\s*)?وان(?![\w])|(?<![\w])وان\s*(?:حمام|حموم|و\s*دوش)")


def other_metro_towns(listing: HomeListing | None) -> set[str]:
    """Latin names of the areas of every launch metro except the listing's own; empty when its metro is unknown."""
    from home.area_catalog import CATALOG

    channel = cities.metro_of_listing(listing) if listing is not None else None
    if channel is None:
        return set()
    own = (channel.country or "", (channel.city or "").casefold())
    return {canonical for (country, metro), rows in CATALOG.items() if (country, metro.casefold()) != own for canonical, *_rest in rows}


def post_town(listing: HomeListing | None) -> str:
    """The one metro town the post itself names, when the resolved home area is another place the post never names:
    the post's word beats an alias match (audit 2026-11-11 #216: «هایلند نورث ونکوور» was stored as «Highland North»,
    an alias of Burnaby). "" when the post names no town, several, or the home area's own name too."""
    if listing is None or not listing.post_id:
        return ""
    text = (listing.post.text or "").replace("ي", "ی").replace("ك", "ک").replace("‌", " ").casefold()
    text = re.sub(r"[_#]", " ", text)
    for variant, canonical in TOWN_SPELLINGS:
        # «نورت ونکوور», «نورث ونکور», «North Van»: the same town (audit 2026-11-13 00:18 #404, rules 42/63).
        text = re.sub(rf"(?<![\w]){re.escape(variant)}(?![\w])", canonical, text)
    text = BATHTUB.sub(" ", text)
    elsewhere = other_metro_towns(listing)
    named = []
    for latin, fa in sorted(TOWNS, key=lambda item: -len(item[0])):
        if latin in elsewhere:
            # A town of another metro is never this ad's town: «کابین دوش و وان» in a Montreal ad is a bathtub, not
            # Vaughan (audit 2026-11-16 18:15 #476).
            continue
        for word in (latin, fa):
            if re.search(rf"(?<![\w]){re.escape(word)}(?![\w])", text):
                named.append((latin, fa))
                text = re.sub(rf"(?<![\w]){re.escape(word)}(?![\w])", " ", text)
    towns = {fa for _latin, fa in named}
    if len(towns) != 1:
        return ""
    town = towns.pop()
    area = getattr(listing, "home_area", None) if listing.home_area_id else None
    if area is None or area.fa == town:
        return ""
    own = [(area.fa or "").casefold(), (area.canonical or "").casefold()]
    if any(name and re.search(rf"(?<![\w]){re.escape(name)}(?![\w])", text) for name in own):
        return ""
    return town


# Boroughs of the metro's own city: a home area by these names is a part of the city, not a separate town.
CITY_DISTRICTS = {"north york", "etobicoke", "scarborough", "east york", "york", "downtown", "midtown", "old toronto"}


def home_area_town(listing: HomeListing | None) -> str:
    """The Persian name of the listing's resolved home area when that area is a separate municipality («upper canada mall»
    resolves to Newmarket, «King City» to King City; audit 2026-11-10 20:15 #338/#339), else ""."""
    area = getattr(listing, "home_area", None) if listing is not None and listing.home_area_id else None
    if area is None or not area.fa:
        return ""
    from home.areas import fold
    from home.city_names import _NAMES

    slug = fold(area.canonical or "")
    if not slug or slug in CITY_DISTRICTS or slug == fold(listing.city or ""):
        return ""
    towns = {latin for latin, _fa in TOWNS} | {fold(name) for name in _NAMES}
    return area.fa if slug in towns else ""


def _spelled(area: str) -> str:
    """The area with a misspelled town at its start corrected: «kezwick» is Keswick, «mississuaga» Mississauga
    (audit 2026-11-10 #319). Only words of 6 letters or more, and only a close match."""
    from home.areas import fold
    from home.city_names import _NAMES

    vocabulary = {latin for latin, _fa in TOWNS} | {fold(name) for name in _NAMES}
    words = area.split()
    for size in range(min(3, len(words)), 0, -1):
        head = " ".join(words[:size])
        if len(head) < 6 or head in vocabulary:
            continue
        match = difflib.get_close_matches(head, vocabulary, n=1, cutoff=0.85)
        if match:
            return " ".join([match[0], *words[size:]])
    return area


# An area that names a street, an address, an intersection or a station: inside the city, «تو {city}» is right.
STREET_LIKE = re.compile(
    r"\d|&|(?<![a-z])(?:and|st|street|ave|avenue|blvd|boulevard|rd|road|dr|drive|cres|crescent|way|lane|ln|ct|court|pl|place|"
    r"str|allee|weg|ring|damm|platz|ufer|station|bahnhof|hbf|metro|uqam|mall|plaza|square|park)(?![a-z])|strasse|straße",
)


def unknown_place(listing: HomeListing) -> bool:
    """The area matched no known place of the metro and is not a street or station: the town is not known."""
    area = (listing.area or "").strip()
    if not area or listing.home_area_id is not None or listing.area_checked_at is None or town_of(listing):
        return False
    from home.places import fold

    return not STREET_LIKE.search(fold(area))


def area_unresolved(message: OutreachMessage) -> bool:
    """A Berlin first message whose ad names an area that is neither a Berlin district nor a known town around it
    («Adalbertstraße10179»): held for a person, never sent as «تو برلین» (audit 2026-11-10 #331, rule 53)."""
    listing = message.listing
    if message.kind not in (OutreachKind.P1, OutreachKind.P1Q) or listing is None:
        return False
    from home.review import place_misread

    misread = listing.post_id and place_misread(listing, listing.post.text)
    if misread and (listing.home_area_id is not None or not ((message.extra or {}).get("town") or town_of(listing))):
        # Any city: a place the post never names, or another town than the post's, holds the row until a person
        # fixes the ad (rule 120, audit 2026-11-15 15:20 #435, #439, #440).
        return True
    if unknown_place(listing) and not (message.extra or {}).get("town"):
        # A clean name that is no known place («Johnson Beach, Kempenfelt Village», Barrie): never «تو تورنتو» (audit
        # 2026-11-15 17:20 #452). A street, an address or a station is inside the city and goes as before.
        return True
    if (listing.country, listing.city) != ("DE", "Berlin") or not (listing.area or "").strip():
        return False
    if any(10115 <= int(code) <= 14199 for code in re.findall(r"(?<!\d)\d{5}(?!\d)", listing.area)):
        # A Berlin postcode («Adalbertstraße10179») is Berlin proper: «تو برلین» is right (audit 2026-11-10 #277).
        return False
    return listing.home_area_id is None and not (message.extra or {}).get("town") and not town_of(listing)


# Final for the person and the ad: a rebuild never queues them again (rule 41). «not_target_city» too (audit
# 2026-11-15 13:15: #427 requeued Essen after #426 was skipped for it).
UNCLEAR_SKIPS = ("unclear_post", "not_housing", "area_mismatch", "kind_mismatch", "not_target_city")


def person_skip_reason(person: Person) -> str:
    if is_member(person.telegram_id, person.username):
        return "member"
    listing_ids = [listing.pk for listing, _channel in person.listings]
    if listing_ids and OutreachMessage.objects.filter(listing_id__in=listing_ids, status=OutreachStatus.SKIPPED, error_code__in=UNCLEAR_SKIPS).exists():
        # Read once as unclear or not housing: never queued again for the same ad (rule 41).
        return "unclear_before"
    if is_opted_out(username=person.username, telegram_user_id=person.telegram_id):
        return "opted_out"
    if already_contacted(username=person.username, telegram_user_id=person.telegram_id):
        return "contacted"
    return ""


def _p1_or_question(token: str, kinds: set[str]) -> str:
    """Half and half, by token, while both are on. They are compared on the same first people."""
    return OutreachKind.P1 if OutreachKind.P1 in kinds else OutreachKind.P1Q


def new_message(person: Person, plan: Plan, *, kind: str | None = None, account: OutreachAccount | None = None, batch: str = "", now: datetime | None = None) -> OutreachMessage:
    token = new_token()
    status = new_message_status()
    message = OutreachMessage(
        kind=kind or plan.kind,
        recipient_username=person.username,
        recipient_name=person.name,
        recipient_telegram_id=person.telegram_id,
        listing=plan.listing,
        country=plan.channel.country,
        city=plan.channel.city,
        source_at=plan.listing.post.posted_at,
        extra=plan.extra,
        token=token,
        text="",
        status=status,
        error_code=AWAITING_YES if status == OutreachStatus.HELD else "",
        account=account,
        batch=batch,
    )
    message.text = render(message, now or timezone.now(), first=True)
    return message


# How well people from a source group came in (review 2026-12-01 §2): BerlinerHilfe1 and the Köln/NRW group up,
# Toronto groups down. Small samples: only the strong difference is used.
SOURCE_UP = ("berlinerhilfe1",)
SOURCE_UP_TITLE = re.compile(r"کلن|köln|koeln|cologne|nrw", re.IGNORECASE)
DOWN_CITIES = ("Toronto",)


def source_weight(listing: HomeListing, channel: HomeChannel | None) -> float:
    source = listing.post.source if listing.post_id else None
    username = ((source.username if source else "") or "").casefold()
    title = (getattr(source, "title", "") or "") if source else ""
    if username in SOURCE_UP or SOURCE_UP_TITLE.search(title) or SOURCE_UP_TITLE.search(username):
        return 2.0
    if channel is not None and channel.city in DOWN_CITIES:
        return -1.0
    return 0.0


def person_rank(person: Person, now: datetime) -> float:
    """Higher goes first: source conversion, seekers (they come back 5x more, §1.3), then freshness (a day = 1)."""
    best = None
    for listing, channel in person.listings:
        posted = listing.post.posted_at if listing.post_id and listing.post.posted_at else now
        score = source_weight(listing, channel) + (1.0 if listing.kind == ListingKind.WANTED else 0.0) - (now - posted).total_seconds() / 86400
        best = score if best is None else max(best, score)
    return best if best is not None else float("-inf")


def build_room(now: datetime) -> int:
    """Build v2: at most twice the sum of today's first-message caps of the accounts that can send, minus the first
    messages already queued. Stale rows were 53% of all built (review §1.1)."""
    from outreach.models import FIRST_CONTACT_KINDS

    accounts = list(OutreachAccount.objects.filter(enabled=True, session_ok=True).exclude(paused_until__gt=now))
    caps = sum(account.first_daily_cap if account.first_daily_cap is not None else conf.account_daily_limit(account) for account in accounts)
    return max(0, 2 * caps - sendable_queued(now, accounts))


BUILD_HORIZON = timedelta(hours=48)


def sendable_queued(now: datetime, accounts: list[OutreachAccount]) -> int:
    """QUEUED first messages that will really be sent: a kind that is on, and a post from the last BUILD_HORIZON (the
    two days of sending the 2x cap plans for), never older than the most lenient account allows. Claims take the
    newest first, so older rows only go out when nothing newer is left and must not keep fresh seekers out."""
    from datetime import timedelta as _delta

    from outreach.models import FIRST_CONTACT_KINDS

    limit = conf.max_post_age()
    windows = [_delta(hours=account.fresh_hours) if account.fresh_hours else limit for account in accounts] or [limit]
    window = min(max(windows), limit, BUILD_HORIZON)
    kinds = [kind for kind in FIRST_CONTACT_KINDS if kind in conf.enabled_kinds()]
    rows = OutreachMessage.objects.filter(status=OutreachStatus.QUEUED, kind__in=kinds)
    return rows.filter(Q(source_at__isnull=True) | Q(source_at__gte=now - window)).count()


def build_housing_queue(result, seen: set[str], *, now: datetime, dry_run: bool, limit: int | None = None) -> None:
    kinds = conf.enabled_kinds() & {str(kind) for kind in (*HOUSING_KINDS,)}
    if not kinds:
        return
    built = 0
    found = people(now, result)
    if conf.v2("build_cap"):
        room = build_room(now)
        limit = room if limit is None else min(limit, room)
        found.sort(key=lambda person: person_rank(person, now), reverse=True)
    for person in found:
        if limit is not None and built >= limit:
            break
        reason = person_skip_reason(person)
        if not reason and person.username.lower() in seen:
            reason = "duplicate_person"
        if reason:
            result.skip(reason)
            continue
        plan = choose(person, now, kinds)
        if plan is None:
            result.skip("kind_off")
            continue
        seen.add(person.username.lower())
        message = new_message(person, plan, now=now)
        if plan.kind == OutreachKind.P1:
            message.kind = _p1_or_question(message.token, kinds)
            message.text = render(message, now, first=True)
        if not dry_run:
            message.save()
        result.created.append(message)
        built += 1


# ---------------------------------------------------------------- what the message says now


def listing_live(listing: HomeListing | None) -> bool:
    return listing is not None and listing.status == ListingStatus.ACTIVE and not listing.needs_review and listing.canonical_id is None


# «قیمت در اولویت آخر», «قیمت مهم نیست»: the seeker already said the budget is flexible (audit 2026-11-16 02:20 #459).
BUDGET_FLEXIBLE = re.compile(
    r"(?:قیمت|بودجه|اجاره)\s*(?:در\s*|تو\s*)?اولویت\s*آخر|(?:قیمت|بودجه)\s*(?:زیاد\s*)?(?:مهم\s*نیست|اهمیت\s*نداره|اهمیتی\s*نداره)|price\s+(?:is\s+)?(?:not\s+(?:an?\s+)?(?:issue|important|a\s+priority)|last\s+priority)",
    re.IGNORECASE,
)


def s1b_ask(listing: HomeListing | None) -> dict:
    found = jobcenter_ask(listing)
    if listing is not None and not budget_of(listing) and listing.post_id:
        text = (listing.post.text or "").replace("ي", "ی").replace("ك", "ک")
        if BUDGET_FLEXIBLE.search(text):
            found = {"budget_flexible": True}
    return found


def jobcenter_ask(listing: HomeListing | None) -> dict:
    """A Jobcenter seeker with no amount is asked the Jobcenter's cap, not a budget (audit 2026-11-15 16:15 #444)."""
    if listing is None or budget_of(listing):
        return {}
    from home.review import JOBCENTER_WORD

    text = (listing.post.text if listing.post_id else "") or ""
    if not ((listing.flags or {}).get("jobcenter") or JOBCENTER_WORD.search(text.replace("ي", "ی").replace("ك", "ک"))):
        return {}
    return {"jobcenter": True, "people": listing.occupants_wanted if listing.occupants_wanted and listing.occupants_wanted > 1 else None}


def owner_ad_moved(message: OutreachMessage) -> bool | None:
    """An owner message whose ad is a copy or expired: True when it now points at the live copy, False when no copy is
    live (the row is held, never sent as «تو چمدون گذاشتیم»), None when the ad is live or closed for good (audit
    2026-11-15 16:15 #434: 7767 was a copy of 4475, which had expired)."""
    listing = message.listing
    if message.kind not in (OutreachKind.P1, OutreachKind.P1Q) or listing is None or listing_live(listing):
        return None
    if listing.status not in (ListingStatus.DUPLICATE, ListingStatus.EXPIRED):
        return None
    root = listing.canonical or listing
    for candidate in [root, *HomeListing.objects.filter(canonical=root).exclude(pk=listing.pk)]:
        if listing_live(candidate):
            message.listing = candidate
            message.save(update_fields=["listing", "updated_at"])
            return True
    return False


def link_for(message: OutreachMessage) -> str:
    """Always with the city, and the listing's own city wins. `src` carries the token, which the sign-in reads."""
    source = f"{SOURCE_PREFIX}{message.token}"
    if message.kind == OutreachKind.S1:
        budget = message.extra.get("budget")
        band = (0, int(float(budget))) if budget else None
        return home_conf.mini_app_link(start=deeplink.build(message.country, message.city, band=band, source=source))
    if message.kind == OutreachKind.P6:
        return home_conf.mini_app_link(start=deeplink.build(message.country, message.city, source=source))
    return home_conf.mini_app_link(start=deeplink.build(message.country, message.city, listing=message.listing_id, source=source))


def _refreshed_s1(message: OutreachMessage) -> list[HomeListing]:
    """Today's real matches. Fewer than three turn S1 into S1b: a number under three is never written."""
    channel = HomeChannel.objects.filter(country=message.country, city=message.city).first()
    found = matches_for(message.listing, channel) if channel is not None and message.listing is not None else []
    # The count and the named ad are priced fits only; the named ad sits in a known area of the city.
    found = priced_fits(found, message.extra.get("budget"))
    pick = teaser_pick(found)
    if pick is not None:
        found = [pick, *[item for item in found if item.pk != pick.pk]]
    if found and pick is not None:
        message.extra = {**message.extra, "count": len(found)}
    else:
        # A known budget is never asked again: too few fits is S2 (audit 2026-11-12 15:20 #381).
        message.kind = OutreachKind.S2 if message.listing is not None and budget_of(message.listing) else OutreachKind.S1B
        message.extra = {}
    return found


def _place_q(country: str, city: str):
    from home.feed import city_q

    return city_q({"country": country, "city": city})


def week_offers(country: str, city: str, now: datetime) -> int:
    """Live offers in this city first seen in the last 7 days."""
    return (
        HomeListing.objects.filter(
            kind=ListingKind.OFFER, status=ListingStatus.ACTIVE, needs_review=False, canonical__isnull=True, country=country, first_seen__gte=now - timedelta(days=7)
        )
        .filter(_place_q(country, city))
        .count()
    )


def week_seekers(country: str, city: str, now: datetime) -> int:
    """Distinct people who posted a wanted ad in this city in the last 7 days."""
    return (
        HomeListing.objects.filter(kind=ListingKind.WANTED, country=country, first_seen__gte=now - timedelta(days=7), post__poster_user_id__isnull=False)
        .filter(_place_q(country, city))
        .exclude(flags__has_key="not_housing")
        .values("post__poster_user_id")
        .distinct()
        .count()
    )


SHARED_UNIT = ("هم‌اتاقی", "هم اتاقی", "هم‌اطاقی", "هم اطاقی", "هم‌خونه", "هم خونه", "هم‌خانه", "تقسیم می‌شود", "تقسیم میشه", "تقسیم میشود")
# «shared» is a shared unit only next to a unit or room word; a shared backyard, laundry or entrance is not (audit
# 2026-11-12 23:19 #401: «backyard (shared with the lower-level suite)» made a whole 3-bed house «اتاق‌تون»).
SHARED_EN = re.compile(
    r"(?<![a-z])shared\s+(?:room|rooms|bedroom|apartment|apt|house|home|flat|accommodation|unit|condo|townhouse|basement|living|suite|studio)(?![a-z])"
    r"|(?<![a-z])(?:room|bedroom)\s+in\s+(?:a\s+)?shared(?![a-z])"
)


# A shared flat is a room to whoever rents in it: WG, Wohngemeinschaft, «خانه مشترک» (audit 2026-11-11 #348, rule 39).
SHARED_FLAT = re.compile(r"(?<![a-z])wg(?![a-z])|wohngemeinschaft|(?:خانه|خونه|آپارتمان|اپارتمان)(?:‌|\s)*مشترک")

COUNT_WORDS = {1: "یک", 2: "دو", 3: "سه", 4: "چهار", 5: "پنج", 6: "شش"}
# A room let inside a unit: «اجاره اتاق مستر در بیسمنت», «یه اتاق تو آپارتمان». Never «۳ اتاق خواب» (bedrooms).
# The whole unit, or its rooms one by one («اجاره واحد دوخوابه یا اجاره اتاق بصورت مجزا», #320): the unit is the ad.
UNIT_OR_ROOMS = re.compile(r"یا\s+(?:اجاره\s+)?(?:اتاق|اطاق)|(?:اتاق|اطاق)(?:‌|\s)?ها\s+(?:هم\s+)?(?:جدا|جداگانه|بصورت|به\s*صورت)")
# «یک اتاق نشیمن» is the living room of a flat, not a room let (audit 2026-11-13 18:20 #424).
ROOM_IN_UNIT = re.compile(r"(?:اجاره|یک|یه)\s+(?:اتاق|اطاق)(?!\s*(?:خواب|خوابه|نشیمن|پذیرایی|کار))|(?:اتاق|اطاق)\s+(?:مستر|master)|(?:اتاق|اطاق)\s+(?:در|تو|توی)\s")


# A bed let on its own (audit 2026-11-10 #332: «#اجاره تخت جهت اقامت یک یا ۲ شب»), not a bed as furniture.
BED_LET = re.compile(r"(?:اجاره|یک|یه)\s*_?\s*تخت(?!\s*(?:خواب|دونفره|دو نفره|یک نفره|یکنفره))|تخت\s+خالی")


# Rooms let one by one (audit 2026-11-10 19:15 #335): «اتاق‌های بیسمنت», «اجاره هر اتاق» / «هراتاق».
# The post also offers the whole unit («امکان اجاره کل واحد دوخوابه», «کل بیسمنت: ماهانه ۱۸۰۰»): it is named by the unit,
# never «اتاق» (audit 2026-11-11 18:20 #365, rule 49: «اتاق‌تون (۱۸۰۰ دلار)» paired a room with the whole unit's price).
WHOLE_UNIT_OPTION = re.compile(r"(?<![آ-ی])کل\s*(?:واحد|بیسمنت|زیرزمین|خونه|خانه|آپارتمان|یونیت|طبقه)|(?:whole|entire)\s+(?:unit|basement|place|apartment|house)", re.IGNORECASE)
# «دوخوابه هر اتاق با حمام و دستشویی مستقل» describes the unit's rooms, it lets none (audit 2026-11-15 15:20 #439).
ROOMS_LET = re.compile(r"هر\s*(?:اتاق|اطاق)(?!\s*خواب)(?!\s*(?:با|دارای|یک)\s*(?:حمام|حموم|سرویس|دستشویی|دستشوئی))|(?:اتاق|اطاق)(?:‌|\s)?های\s+(?:بیسمنت|زیرزمین|basement)")
# Rooms of a flat let one by one, said so: «اجاره هر اتاق», «هر اتاق ۸۰۰ دلار».
LET_EACH_ROOM = re.compile(r"اجاره\s*(?:ی\s*)?هر\s*(?:اتاق|اطاق)|هر\s*(?:اتاق|اطاق)\s*(?:ماهی|ماهانه|ماهیانه)?\s*[:：]?\s*\$?\s*[\d۰-۹]")
# A basement whose kitchen or bath is shared is let by the room.
SHARED_PART = re.compile(r"(?:آشپزخانه|آشپزخونه|حمام|حموم|سرویس|kitchen|bath(?:room)?)(?:\s+\S+){0,2}?\s+(?:مشترک|shared)|(?:مشترک|shared)\s+(?:kitchen|bath)")
# A bedroom count the post writes itself: «۲ اتاق خواب», «دو خوابه», «2 Schlafzimmer» (audit 2026-11-10 19:15 #336).
_NUM = r"(?P<n>\d|[۰-۹]|یک|دو|سه|چهار|پنج)"
BEDROOMS_WRITTEN = re.compile(rf"{_NUM}\s*(?:-\s*)?(?:اتاق\s*خواب|خوابه|schlafzimmer|bedrooms?)")
_NUM_WORDS = {"یک": 1, "دو": 2, "سه": 3, "چهار": 4, "پنج": 5}


def written_bedrooms(text: str) -> int | None:
    """The bedroom count the post states, or None."""
    found = BEDROOMS_WRITTEN.search(text or "")
    if not found:
        return None
    raw = found.group("n")
    return _NUM_WORDS.get(raw) or int(raw.translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹", "0123456789")))


# A room count the post writes itself: «۲ اتاق», «دوخوابه», «2-Zimmer», «3 Zi.», «2 bedrooms», «1BR». Never «۳۵ متری»
# (audit 2026-11-11 08:20 #353, rule 65: review guessed rooms=1 from 35 m2 and the message said «یک اتاقه»).
ROOMS_WRITTEN = re.compile(
    r"(?<![\d۰-۹.,])(?:\d+(?:[.,]5)?|[۰-۹]+(?:[.,٫][۵5])?|یک|یه|دو|سه|چهار|پنج|one|two|three|four|five|ein|eine|zwei|drei|vier|fünf)"
    r"\s*[-‌]?\s*(?:اتاق|اطاق|خواب|zimmer|zi\b|schlafzimmer|bedrooms?|beds?\b|br\b|bd\b|rooms?\b|raum|räume)",
    re.IGNORECASE,
)


def rooms_stated(listing: HomeListing) -> bool:
    """The ad's room count is a fact we may say: the post writes a count, or the person told it in the chat."""
    if (listing.flags or {}).get("rooms_told"):
        return True
    text = ((listing.post.text if listing.post_id else "") or "").casefold().replace("ي", "ی").replace("ك", "ک")
    return bool(ROOMS_WRITTEN.search(text))


# Nights or weeks (rule 55) as opposed to a monthly or renewable let (audit 2026-11-10 19:15 #336).
NIGHTLY = re.compile(r"شب(?:ی|انه)?\b|\bشب\s|هفتگی|هفته(?:‌|\s)?ای|nightly|per night|/night|weekly|per week|pro nacht|pro woche")
# «سالانه و یا کوتاه مدت» offers a year too (audit 2026-11-16 16:15 #465).
MONTHLY = re.compile(r"ماهانه|ماهیانه|بلند\s*مدت|بلندمدت|تمدید|سالانه|سالیانه|یک\s*ساله|یکساله|monthly|per month|/month|long[- ]?term|yearly|annual|langfristig|monatlich|jährlich|verlängerung")
# «Short-term rentals only», «کوتاه‌مدت»: short stays, unless the post also offers longer (audit 2026-11-12 23:19 #401).
SHORT_TERM = re.compile(r"short[- ]?term|کوتاه(?:‌|\s)*مدت|kurzzeit|kurzfristig|(?<![آ-ی])موقت(?![آ-ی])|یک(?:‌|\s)?ماهه|یه(?:‌|\s)?ماهه")
# A stay with fixed dates this short is short (audit 2026-11-13 02:15 #407: «۵ دسامبر تا ۵ ژانویه»).
SHORT_STAY_DAYS = 62


# The post offers a longer stay too: a lease, a year, an extension.
# «is renewable», «option to renew» (audit 2026-11-17 00:15 #483: a renewable lease transfer was called a short stay).
LONGER_STAY = re.compile(r"بلند\s*مدت|بلندمدت|سالانه|سالیانه|یک\s*ساله|یکساله|تمدید|long[- ]?term|yearly|annual|renewab|renew(?:ed|al)?(?![a-z])|langfristig|unbefristet|verlängerung|verlängerbar")
SUBLET_SHORT_DAYS = 183


def short_stay(listing: HomeListing) -> bool:
    """«برای اقامت کوتاه»: a short-term ad that offers nothing longer, or a sublet or temporary ad of up to six months
    that offers no lease or extension (audit 2026-11-16 19:15 #477: «کوتاه‌مدت سابلت» Dec to Feb went without it)."""
    if listing.rental_mode == RentalMode.SHORT_TERM and only_short_stays(listing):
        return True
    if listing.rental_mode != RentalMode.SUBLET and not (listing.flags or {}).get("temporary"):
        return False
    text = ((listing.post.text if listing.post_id else "") or "").casefold().replace("ي", "ی").replace("ك", "ک")
    if LONGER_STAY.search(text):
        return False
    if listing.available_from and listing.available_to and (listing.available_to - listing.available_from).days > SUBLET_SHORT_DAYS:
        return False
    return True


def only_short_stays(listing: HomeListing) -> bool:
    """«برای اقامت کوتاه» only for an ad that offers nights or weeks and nothing longer. A weekly or nightly price counts
    as such an offer («1175$ هفتگي», #342); Arabic ي and ك are read as Persian ی and ک."""
    text = ((listing.post.text if listing.post_id else "") or "").casefold().replace("ي", "ی").replace("ك", "ک")
    if MONTHLY.search(text):
        return False
    if listing.rental_mode == "short_term" or (listing.flags or {}).get("temporary"):
        # The ad itself is stored as a short or temporary stay (rule 55, audit 2026-11-13 02:15 #407).
        return True
    if listing.available_from and listing.available_to and (listing.available_to - listing.available_from).days <= SHORT_STAY_DAYS:
        return True
    return listing.price_period in ("week", "night") or bool(NIGHTLY.search(text)) or bool(SHORT_TERM.search(text))


# A place named only as part of a campus, station or landmark («پردیس برنابی», «SFU Burnaby») is not where the ad is
# (audit 2026-11-10 19:15 #335, rules 24/51).
LANDMARK = re.compile(
    r"(?:پردیس|ایستگاه|دانشگاه|کالج|فرودگاه|بیمارستان|مرکز\s*خرید|campus|station|university|college|airport|hospital|mall|bcit|sfu|ubc)"
)


def town_only_landmark(listing: HomeListing | None) -> bool:
    """True when the ad's area or town shows up in the post, and every time only next to a landmark word."""
    if listing is None or not listing.post_id or not listing.area:
        return False
    from home.city_names import city_fa

    text = (listing.post.text or "").casefold()
    names = {name for name in (listing.area.strip().casefold(), town_of(listing), city_fa(listing.area.strip())) if name and len(name) >= 3}
    spans = [match.span() for name in names for match in re.finditer(re.escape(name.casefold()), text)]
    if not spans:
        return False
    return all(LANDMARK.search(text[max(0, start - 25) : start]) or LANDMARK.match(text[end : end + 12].strip()) for start, end in spans)


BASEMENT_STUDIO = re.compile(
    r"(?:بیسمنت|بیس‌منت|زیرزمین|basement)\s*(?:بچلر|bachelor|استودیو|استدیو|studio)|(?:bachelor|studio)\s+basement", re.IGNORECASE
)


# The post's own headline (its first lines) names the whole unit, and no room let.
UNIT_HEADLINE = re.compile(r"آپارتمان|اپارتمان|کاندو|کاندومینیوم|خونه‌ی\s*\S+\s*خوابه|خانه‌ی\s*\S+\s*خوابه|condo|apartment|wohnung", re.IGNORECASE)
# Anywhere in the post: a room let, a shared flat or each room let means it is not a whole unit.
ROOM_HEADLINE = re.compile(
    r"(?:اجاره|واگذاری)\s*(?:یک|یه)?\s*(?:اتاق|اطاق)(?!\s*‌?خواب)|اتاق\s*(?:مبله\s*)?(?:برای|جهت)\s*اجاره|هم‌?خونه|هم‌?خانه|مشترک"
    r"|(?:یک|یه)\s*(?:اتاق|اطاق)\s*(?:در|تو|توی)|هر\s*(?:اتاق|اطاق)|\bwg\b|wohngemeinschaft|\broom\b|zimmer\s+in",
    re.IGNORECASE,
)


def own_unit_headline(text: str) -> bool:
    lines = [line for line in (text or "").replace("ي", "ی").replace("ك", "ک").splitlines() if line.strip()][:3]
    head = " ".join(line for line in lines if not line.strip().startswith("#") or len(line.split()) > 3)
    whole = (text or "").replace("ي", "ی").replace("ك", "ک")
    return bool(UNIT_HEADLINE.search(head)) and not ROOM_HEADLINE.search(whole)


def _type_word(listing: HomeListing) -> str:
    """A shared unit, or a room let inside one, is a room to the person who rents it (audit 2026-11-09, rules 39/43)."""
    text = ((listing.post.text if listing.post_id else "") or "").casefold()
    if listing.property_type == PropertyType.ROOM and BED_LET.search(text):
        return "تخت"
    from home.review import SEVERAL_ROOMS_IN_UNIT

    if listing.property_type == PropertyType.ROOM and re.search(r"بیسمنت|بیس‌منت|زیرزمین", text) and SEVERAL_ROOMS_IN_UNIT.search(text.replace("ي", "ی").replace("ك", "ک")):
        # «سه اتاق ... در یک بیسمنت سه‌اتاقه» (audit 2026-11-15 16:15 #446).
        return "اتاق‌های بیسمنت"
    from home.review import living_spot

    if (listing.flags or {}).get("living_room") or (listing.flags or {}).get("shared_spot") or living_spot(text):
        # A spot in the living room of a shared flat: never «اتاق» or the flat (audit 2026-11-12 16:18 #392).
        return "هم‌خونه"
    whole_unit = (listing.property_type in {PropertyType.APARTMENT, PropertyType.HOUSE} and bool(UNIT_OR_ROOMS.search(text))) or (
        listing.property_type in {PropertyType.APARTMENT, PropertyType.HOUSE, PropertyType.BASEMENT} and bool(WHOLE_UNIT_OPTION.search(text))
    )
    rooms_let = bool(ROOMS_LET.search(text))
    if rooms_let and listing.property_type in {PropertyType.APARTMENT, PropertyType.HOUSE} and (listing.rooms or 0) >= 2 and not LET_EACH_ROOM.search(text):
        # «دمای هر اتاق رو جداگانه تنظیم کنید» is the heating of a 3-bed flat, not rooms let (audit 2026-11-16 16:15 #472).
        rooms_let = False
    if listing.property_type in {PropertyType.APARTMENT, PropertyType.HOUSE} and own_unit_headline(text):
        # «واگذاری لیز یک آپارتمان یک‌خوابه»: the owner's headline names the whole unit, so «یک اتاق‌خواب بزرگ مجزا»
        # further down is a feature, never a room let (audit 2026-12-01 15:15 #747, listing 10010, rules 39/205).
        whole_unit = True
    if not whole_unit and (
        any(word in text for word in SHARED_UNIT) or SHARED_EN.search(text) or SHARED_FLAT.search(text) or ROOM_IN_UNIT.search(text) or rooms_let
    ):
        return "اتاق"
    if listing.property_type == PropertyType.BASEMENT and SHARED_PART.search(text) and not whole_unit:
        return "اتاق"
    kind = listing.property_type
    studio_below = BASEMENT_STUDIO.search(text)
    if kind in {PropertyType.STUDIO, PropertyType.BASEMENT} and studio_below:
        # «بیسمنت بچلر واقع در نیومارکت» is a basement bachelor, not a studio flat (audit 2026-11-15 15:20 #435).
        return "بیسمنت بچلر" if re.search(r"بچلر|bachelor", studio_below.group(0)) else "بیسمنت استودیو"
    if kind in {PropertyType.APARTMENT, PropertyType.HOUSE} and listing.rooms and rooms_stated(listing):
        rooms = listing.rooms
        number = int(rooms) if rooms == int(rooms) else rooms
        bedrooms = written_bedrooms(text) if listing.country == "DE" else None
        if bedrooms:
            # The post counts bedrooms itself: «آپارتمان ۲ خوابه», not «دو اتاقه» (2 Zimmer is one bedroom).
            unit = "آپارتمان" if kind == PropertyType.APARTMENT else "خونه‌ی"
            return f"{unit} {templates.fa_number(bedrooms)} خوابه"
        if listing.country == "DE":
            # In Germany rooms are Zimmer (bedrooms and the living room): «آپارتمان دو اتاقه», never «۲ خوابه» (rule 46).
            unit = "آپارتمان" if kind == PropertyType.APARTMENT else "خونه‌ی"
            return f"{unit} {COUNT_WORDS.get(number, templates.fa_number(number))} اتاقه"
        from home.review import has_den

        den = " با دن" if has_den(text) else ""
        if kind == PropertyType.HOUSE:
            # A house says so: «خونه‌ی ۳ خوابه», not a bare «۳ خوابه» (audit 2026-11-11 16:15 #362).
            return f"خونه‌ی {templates.fa_number(number)} خوابه{den}"
        return f"{templates.fa_number(number)} خوابه{den}"
    if kind == PropertyType.BASEMENT and listing.rooms and listing.country != "DE" and rooms_stated(listing):
        # «بیسمنت ۱ خوابه» (audit 2026-11-10 #319): the bedroom count is what a basement seeker filters by.
        rooms = listing.rooms
        return f"بیسمنت {templates.fa_number(int(rooms) if rooms == int(rooms) else rooms)} خوابه"
    return {PropertyType.ROOM: "اتاق", PropertyType.STUDIO: "استودیو", PropertyType.BASEMENT: "بیسمنت", PropertyType.HOUSE: "خونه", PropertyType.APARTMENT: "آپارتمان"}.get(kind, "")


PERIOD_WORDS = {"month": "", "week": "هفته‌ای ", "night": "شبی "}


def stay_words(days: int) -> str:
    """«دو هفته» for 14 or 15 days, else the days: «۱۰ روز»."""
    weeks = {7: "یک هفته", 8: "یک هفته", 14: "دو هفته", 15: "دو هفته", 21: "سه هفته", 22: "سه هفته"}
    return weeks.get(days) or f"{templates.fa_number(days)} روز"


def listing_price(listing: HomeListing) -> str:
    """The listing's price with its period: «۲۴۰۰ دلار» a month, «هفته‌ای ۱۱۷۵ دلار», «شبی ۸۰ دلار». A price whose period
    is not known is left out: a weekly amount must never read as monthly (audit 2026-11-10 22:15 #342, rule 60)."""
    flags = listing.flags or {}
    if flags.get("stay_total") and flags.get("stay_days"):
        # A price for the whole short stay: «۳۰۰ یورو برای دو هفته» (audit 2026-11-17 14:16, listing 8109).
        return f"{templates.money(flags['stay_total'], listing.price_currency)} برای {stay_words(int(flags['stay_days']))}"
    if not listing.price_amount or (listing.price_period or "") not in PERIOD_WORDS:
        return ""
    return PERIOD_WORDS[listing.price_period] + templates.money(_number(listing.price_amount), listing.price_currency)


def _price(listing: HomeListing) -> str:
    return listing_price(listing)


def teaser(listing: HomeListing) -> str:
    """«۳ خوابه تو پلاتو، ۱۱۵۰ دلار، از ۱ دسامبر خالیه»: only the fields the ad has."""
    from home.publish import place_fa, short_date

    head = " ".join(part for part in (_type_word(listing), f"تو {place_fa(listing.area)}" if listing.area else "") if part)
    upcoming = listing.available_from and listing.available_from > timezone.localdate()
    parts = [head, _price(listing), f"از {short_date(listing.available_from)} خالیه" if upcoming else ""]
    return "، ".join(part for part in parts if part)


def lease_word(listing: HomeListing, word: str) -> str:
    """«انتقال لیز آپارتمان ۳ خوابه»: a lease transfer is named so, and a bare «۳ خوابه» says it is a flat (audit
    2026-11-16 16:15 #472)."""
    if listing.rental_mode != RentalMode.LEASE_TRANSFER or not word:
        return word
    if listing.property_type == PropertyType.APARTMENT and not word.startswith(("آپارتمان", "اتاق", "بیسمنت", "استودیو")):
        word = f"آپارتمان {word}"
    return f"انتقال لیز {word}"


def ad_desc(listing: HomeListing) -> str:
    """«۲ خوابه‌تون (۲۴۰۰ دلار)»; «خونه‌تون» when the type is unknown."""
    word = lease_word(listing, _type_word(listing))
    desc = f"{word}‌تون" if word else "خونه‌تون"
    if short_stay(listing):
        # «آگهی ۲ خوابه‌تون برای اقامت کوتاه (هفته‌ای ۱۱۷۵ دلار)» (#342): the demand text names a short stay too.
        desc = f"{desc} برای اقامت کوتاه"
    price = _price(listing)
    return f"{desc} ({price})" if price else desc


def p1_variant(message: OutreachMessage, now: datetime) -> tuple[str, int]:
    """Repost, then one gap (photo first, then price), then demand when 3 or more looked this week; else P1q."""
    listing = message.listing
    if listing is None:
        return "", 0
    if reposter_now(message, now):
        return "repost", 0
    if not (listing.post.has_photo or listing.post.photo_count):
        return "photo", 0
    if not listing.price_amount:
        return "price", 0
    seekers = week_seekers(message.country, message.city, now)
    return ("demand", seekers) if seekers >= templates.MIN_COUNT else ("", 0)


# «Bayview & 16 th», «Yonge and Elgin Mills», «Highway 7 / Jane»: two streets, no town word.
INTERSECTION = re.compile(r"\S\s*(?:&|/|\band\b|\bو\b|تقاطع)\s*\S", re.IGNORECASE)


def _intersection_key(area: str) -> str:
    from home.places import fold

    text = re.sub(r"(\d)\s*(?:st|nd|rd|th)\b", r"\1", fold(area or ""))
    return re.sub(r"[\s&/]+|\band\b", "", re.sub(r"\b(?:ave|avenue|street|st|rd|road|dr|drive)\b", "", text))


def intersection_only(listing: HomeListing | None) -> bool:
    """The area is a street intersection that resolved to no area or town of its own."""
    area = ((listing.area if listing is not None else "") or "").strip()
    return bool(area) and bool(INTERSECTION.search(area)) and not getattr(listing, "home_area_id", None)


def poster_town(listing: HomeListing | None) -> str:
    """The town the same poster's earlier listing at the same intersection was filed under, when it is not the group
    city (audit 2026-12-02 03:15 #757: «Bayview & 16 th» is Richmond Hill, as the same poster's 6540 says)."""
    if listing is None or not listing.post_id or not intersection_only(listing):
        return ""
    author = getattr(listing.post, "author_id", None)
    if not author:
        return ""
    from home.city_names import city_fa as known_city_fa

    key = _intersection_key(listing.area)
    earlier = HomeListing.objects.filter(post__author_id=author).exclude(pk=listing.pk).exclude(city__iexact=listing.city or "")
    for other in earlier.only("area", "city").order_by("-pk")[:50]:
        if other.city and _intersection_key(other.area) == key:
            named = known_city_fa(other.city)
            return named if named and named != other.city else ""
    return ""


def town_unresolved(message: OutreachMessage) -> bool:
    """An intersection with no area, no town and no earlier listing to tell its town: the group city may be wrong, so a
    person checks it before anything says «تو <city>» (rules 42, 49)."""
    listing = message.listing
    if listing is None or message.kind not in (OutreachKind.P1, OutreachKind.P1Q) or not intersection_only(listing):
        return False
    if (message.extra or {}).get("town") or town_of(listing) or poster_town(listing):
        return False
    return True


# Landmarks of a separate municipality, for a post that names no town (audit 2026-12-02 06:10 #763: «لوهيدمال ٦
# دقيقه پياده» is Burnaby, the text said «تو ونکوور»). Spellings are matched with spaces and ZWNJ removed.
LANDMARKS = (
    (("lougheed", "لوهید", "لاهید"), "لوهید مال", "برنابی"),
    (("metrotown", "متروتان", "متروتاون"), "متروتان", "برنابی"),
    (("lonsdale", "لانزدیل", "لونزدیل"), "لانزدیل", "نورث ونکوور"),
    (("coquitlamcentre", "coquitlamcenter", "کوکیتلامسنتر"), "کوکیتلام سنتر", "کوکیتلام"),
)


def post_landmark(listing: HomeListing | None) -> str:
    """«لوهید مال» when the post names a landmark of another municipality and the ad has no area of its own."""
    if listing is None or not listing.post_id or (listing.area or "").strip() or getattr(listing, "home_area_id", None):
        return ""
    text = re.sub(r"[\s‌_#-]+", "", (listing.post.text or "").replace("ي", "ی").replace("ك", "ک").casefold())
    found = {fa for words, fa, _town in LANDMARKS if any(word in text for word in words)}
    return found.pop() if len(found) == 1 else ""


def named_town(message: OutreachMessage, text: str, city: str) -> str:
    """«تو تورنتو» becomes the ad's own town when it is a separate one (rules 39/42/59)."""
    town = (message.extra or {}).get("town") or ("" if town_only_landmark(message.listing) else (town_of(message.listing) or poster_town(message.listing)))
    two = "" if (message.extra or {}).get("town") else both_towns(message.listing)
    if two and (not town or town in two.split(" و ")):
        town = two
    own_city = message.listing.city or ""
    if not town and own_city and own_city != city:
        # The listing's own city wins over the group's (7137: Richmond Hill, not Toronto; audit 20:15 #339).
        from home.city_names import city_fa as known_city_fa

        named = known_city_fa(own_city)
        town = named if named and named != own_city else ""
    if town:
        # A town outside the stored city is named by the town (rule 39).
        text = text.replace(f"تو {templates.city_fa(city)}", f"تو {town}", 1)
        return text
    landmark = post_landmark(message.listing)
    if landmark:
        # No area, no town, but a landmark of another municipality: named by the landmark, never the group city.
        text = text.replace(f"تو {templates.city_fa(city)}", f"نزدیک {landmark}", 1)
    return text


V2_KINDS = (OutreachKind.P1, OutreachKind.P1Q, OutreachKind.S1, OutreachKind.S1B)


def _s1b_ask_v2(city: str, *, jobcenter: bool = False, people: int | None = None, budget_flexible: bool = False) -> str:
    if budget_flexible:
        return f"دنبال کدوم محله‌ی {templates.city_fa(city)} هستید؟"
    if jobcenter:
        whom = f" برای {templates.PEOPLE_WORDS.get(people, templates.fa_number(people))} نفر" if people else ""
        return f"جابسنتر{whom} تا چه اجاره‌ای رو قبول می‌کنه تا اونایی که می‌خوره رو براتون جدا کنم؟"
    return ""


def render_v2(message: OutreachMessage, now: datetime) -> str | None:
    """First messages v2 (REVIEW-2026-11-27 §5): still no link, no emoji, no media; Persian name, the sender's own
    persona name and one phrase that says what Chamedoon is. None: this row keeps the v1 text (a repost, S2, P6)."""
    if message.kind not in V2_KINDS:
        return None
    account = message.account.name if message.account_id and message.account is not None else ""
    name = templates.persian_name(message.recipient_name, message.recipient_username)
    city = message.city
    listing = message.listing
    if message.kind in (OutreachKind.P1, OutreachKind.P1Q):
        if listing is None:
            return None
        variant, seekers = p1_variant(message, now)
        if variant == "repost":
            return None
        word = lease_word(listing, _type_word(listing))
        ad_word = f"{word}‌تون" if word else "خونه‌تون"
        if word and short_stay(listing):
            ad_word += " برای اقامت کوتاه"
        if variant == "photo":
            text, code = templates.p1_photo_v2(name, city, account, ad_word=ad_word, seekers_week=week_seekers(message.country, city, now))
        elif variant == "price":
            text, code = templates.p1_price_v2(name, city, account, ad_word=ad_word)
        elif variant == "demand":
            text, code = templates.p1_demand_v2(name, city, account, ad_desc=ad_desc(listing), seekers_week=seekers)
        else:
            text, code = templates.p1q_v2(name, city, account, ad_word=ad_word)
            message.kind = OutreachKind.P1Q
        if code != "v2q":
            message.kind = OutreachKind.P1
        message.variant = code
        return templates.no_emoji(named_town(message, text, city))
    found: list[HomeListing] = []
    if message.kind == OutreachKind.S1B and listing is not None and budget_of(listing):
        message.kind = OutreachKind.S1
        message.extra = {**(message.extra or {}), "budget": str(budget_of(listing)), "currency": listing.price_currency}
    if message.kind == OutreachKind.S1:
        found = _refreshed_s1(message)
        if message.kind == OutreachKind.S2:
            return None
    if message.kind == OutreachKind.S1:
        text, code = templates.s1_v2(
            name,
            city,
            account,
            budget=_number((message.extra or {}).get("budget")),
            currency=(message.extra or {}).get("currency") or "",
            count=len(found),
            teaser=teaser(found[0]) if found else "",
            what="اتاق" if listing is not None and listing.property_type == "room" else "خونه",
        )
    else:
        text, code = templates.s1b_v2(name, city, account, week_count=week_offers(message.country, city, now), ask=_s1b_ask_v2(city, **s1b_ask(listing)))
    wanted_in = seeker_towns(listing)
    if wanted_in:
        text = text.replace(f"تو {templates.city_fa(city)}", f"تو {wanted_in}", 1)
    message.variant = code
    return templates.no_emoji(text)


def render(message: OutreachMessage, now: datetime, *, first: bool = False) -> str:
    """The text as it goes out, with today's numbers. Changes kind and variant on the row when the facts changed."""
    if conf.v2("first"):
        text = render_v2(message, now)
        if text is not None:
            return text
    found: list[HomeListing] = []
    if message.kind == OutreachKind.S1:
        found = _refreshed_s1(message)
    name = templates.valid_name(message.recipient_name, message.recipient_username)
    city = message.city
    if message.kind == OutreachKind.P1:
        variant, seekers = p1_variant(message, now)
        if variant == "repost":
            text, code = templates.p1_repost(name, city)
        elif variant in {"photo", "price"}:
            text, code = templates.p1_gap(name, city, gap=variant)
        elif variant == "demand":
            text, code = templates.p1_demand(name, city, ad_desc=ad_desc(message.listing), seekers_week=seekers)
        else:
            message.kind = OutreachKind.P1Q
        if message.kind == OutreachKind.P1:
            message.variant = code
            if variant in {"repost", "photo", "price"}:
                # The gap and repost texts name the ad by its type, like P1-demand (rule 39): «اتاق‌تون», «۲ خوابه‌تون».
                word = lease_word(message.listing, _type_word(message.listing))
                if word:
                    text = text.replace("آگهی خونه‌تون", f"آگهی {word}‌تون", 1)
                if word and short_stay(message.listing):
                    text = text.replace(f"آگهی {word}‌تون", f"آگهی {word}‌تون برای اقامت کوتاه", 1)
            return templates.no_emoji(named_town(message, text, city))
    rng = random.Random(message.token)
    if message.kind in (OutreachKind.S1B, OutreachKind.S2) and message.listing is not None and budget_of(message.listing):
        # S1 when anything fits their budget now, else S2; S1B never asks a known budget, and S2 never says «nothing
        # fits» while something does (audit 2026-11-13 07:20 #414, rule 25).
        message.kind = OutreachKind.S1
        message.extra = {**(message.extra or {}), "budget": str(budget_of(message.listing)), "currency": message.listing.price_currency}
        found = _refreshed_s1(message)
    if message.kind == OutreachKind.S1:
        text, variant = templates.s1(
            name,
            city,
            budget=_number(message.extra.get("budget")),
            currency=message.extra.get("currency") or "",
            count=len(found),
            teaser=teaser(found[0]),
            what="اتاق" if message.listing is not None and message.listing.property_type == "room" else "خونه",
        )
    elif message.kind == OutreachKind.S1B:
        text, variant = templates.s1b(name, city, week_count=week_offers(message.country, city, now), **s1b_ask(message.listing))
    elif message.kind == OutreachKind.S2 and message.listing is not None and not budget_of(message.listing) and matches_any(
        message.listing, HomeChannel.objects.filter(country=message.country, city=message.city).first()
    ):
        # «Nothing fits» is checked at send time: something does now, so ask the budget instead.
        message.kind = OutreachKind.S1B
        text, variant = templates.s1b(name, city, week_count=week_offers(message.country, city, now), **s1b_ask(message.listing))
    elif message.kind == OutreachKind.S2:
        text, variant = templates.s2(name, city)
    if message.kind in SEEKER_KINDS:
        wanted_in = seeker_towns(message.listing)
        if wanted_in:
            # «#نورث_ونکوور #وست_ونکوور»: the towns they asked for, not the metro (audit 2026-11-13 07:20 #414, rules 42/63).
            text = text.replace(f"تو {templates.city_fa(city)}", f"تو {wanted_in}", 1)
    elif message.kind == OutreachKind.P1Q:
        text, variant = templates.p1q(rng, name, city, reposter=reposter_now(message, now))
        if message.listing is not None:
            # The same town as P1: a Newmarket basement is «تو نیومارکت», never «تو تورنتو» (audit 2026-11-17 01:20 #484).
            text = named_town(message, text, city)
    elif message.kind == OutreachKind.P6:
        text, variant = templates.p6(rng, name, city, count=message.extra.get("count") or 1, url=link_for(message))
    else:
        return message.text
    message.variant = variant
    return templates.no_emoji(text)


def _number(value):
    if value in (None, ""):
        return 0
    number = float(value)
    return int(number) if number.is_integer() else number


def skip_reason(message: OutreachMessage, now: datetime) -> str:
    telegram_id = message.recipient_telegram_id
    if message.listing is None or not listing_live(message.listing):
        return "listing_closed"
    if message.kind in {OutreachKind.S1, OutreachKind.S1B, OutreachKind.S2} and few_nights(message.listing):
        return "short_stay"
    if message.source_at and message.source_at < now - conf.max_post_age():
        return "stale"
    if is_opted_out(username=message.recipient_username, telegram_user_id=telegram_id):
        return "opted_out"
    if telegram_id and is_member(telegram_id, message.recipient_username):
        return "member"
    if already_contacted(username=message.recipient_username, telegram_user_id=telegram_id, exclude_pk=message.pk):
        return "contacted"
    if cities.metro_of_listing(message.listing) is None:
        return "outside_cities"
    from home.abroad import listing_abroad

    if listing_abroad(message.listing) or outside_town(message.listing):
        return "not_target_city"
    return ""


# Ruhr towns filed under Cologne by the NRW groups: not our city (audit 2026-11-12 16:18 #391, rules 45/106: a room
# «اطراف Gelsenkirchen، یا Bottrop» got «۴۸ تا آگهی خونه‌ی کلن»). Latin «essen» is a German verb and Köln-Mülheim is a
# district of Cologne, so neither counts alone.
OUTSIDE_TOWNS = {
    ("DE", "Cologne"): {
        "Gelsenkirchen": ("gelsenkirchen", "گلسنکیرشن", "گلزنکیرشن", "گلسنکیِرشن", "گلزن کیرشن"),
        "Bottrop": ("bottrop", "بوتروپ", "باتروپ"),
        "Essen": ("اسن", "essen-", "in essen", "essen stadt", "essen hbf"),
        "Bochum": ("bochum", "بوخوم", "بوخم"),
        "Dortmund": ("dortmund", "دورتموند"),
        "Duisburg": ("duisburg", "دویسبورگ", "دوئیسبورگ"),
        "Oberhausen": ("oberhausen", "اوبرهاوزن", "اوبرهاسن"),
        "Gladbeck": ("gladbeck", "گلادبک"),
        "Recklinghausen": ("recklinghausen", "رکلینگهاوزن", "رکلینگ هاوزن"),
        "Herne": ("herne", "هرنه"),
        "Mülheim an der Ruhr": ("mülheim an der ruhr", "muelheim an der ruhr", "mülheim/ruhr", "mülheim a.d. ruhr", "مولهایم آن در رور"),
    }
}
_COLOGNE_WORDS = ("köln", "koeln", "koln", "cologne", "کلن", "کلون")


def outside_town(listing: HomeListing | None) -> str:
    """The non-target town the post or its area names, when it never names the city itself, else ""."""
    if listing is None:
        return ""
    towns = OUTSIDE_TOWNS.get((listing.country, listing.city))
    if not towns:
        return ""
    text = " ".join([(listing.post.text if listing.post_id else "") or "", listing.area or ""]).casefold()
    if any(word in text for word in _COLOGNE_WORDS):
        return ""
    return next((town for town, words in towns.items() if any(word in text for word in words)), "")


# ---------------------------------------------------------------- the link was opened


def token_of(src: str) -> str:
    return src[len(SOURCE_PREFIX):] if (src or "").startswith(SOURCE_PREFIX) else ""


def same_person(message: OutreachMessage, user) -> bool:
    if message.recipient_telegram_id and message.recipient_telegram_id == user.telegram_user_id:
        return True
    username = (user.telegram_username or "").strip().lower()
    return bool(username) and username == message.recipient_username.lower()


def note_open(src: str, user, now: datetime | None = None) -> OutreachMessage | None:
    """Called when a person signs in through a link. Someone else's click on a forwarded link counts for nothing."""
    from home.models import HomeUserPrefs

    token = token_of(src)
    if not token:
        return None
    now = now or timezone.now()
    message = OutreachMessage.objects.filter(token=token).first()
    if message is None or not same_person(message, user):
        return None
    if message.opened_at is None:
        message.opened_at = now
        message.opened_by = user
        message.member_at = message.member_at or now
        message.save(update_fields=["opened_at", "opened_by", "member_at", "updated_at"])
        from outreach.attribution import props_for

        capture_user(
            "outreach_opened",
            user,
            source="server",
            side="housing",
            properties={"message_id": message.pk, "kind": message.kind, "variant": message.variant, "city": message.city, "account": message.account.name if message.account else ""},
            person=props_for(user.telegram_user_id) or None,
        )
    if message.city:
        # A city chosen earlier stays: the link wins this visit only.
        prefs, _created = HomeUserPrefs.objects.get_or_create(user=user)
        if not prefs.city:
            prefs.country = message.country
            prefs.city = message.city
            prefs.save(update_fields=["country", "city", "updated_at"])
    return message


def mark_bot_start(telegram_id: int, now: datetime | None = None) -> int:
    """They started the housing bot: from now on the bot can write to them for free."""
    now = now or timezone.now()
    rows = OutreachMessage.objects.filter(recipient_telegram_id=telegram_id, status=OutreachStatus.SENT, bot_started_at__isnull=True)
    count = rows.update(bot_started_at=now, updated_at=now)
    OutreachMessage.objects.filter(recipient_telegram_id=telegram_id, status=OutreachStatus.SENT, member_at__isnull=True).update(member_at=now, updated_at=now)
    return count


def mark_active(telegram_id: int, now: datetime | None = None) -> None:
    now = now or timezone.now()
    OutreachMessage.objects.filter(Q(recipient_telegram_id=telegram_id), status=OutreachStatus.SENT, active_at__isnull=True).update(active_at=now, updated_at=now)


def owner_opened(listing: HomeListing, user, now: datetime | None = None) -> None:
    """The owner opened their own ad in the Mini App: it is claimed («تأیید صاحب آگهی») and they count as active."""
    now = now or timezone.now()
    if listing.owner_claimed_at is None:
        HomeListing.objects.filter(pk=listing.pk, owner_claimed_at__isnull=True).update(owner_claimed_at=now)
        listing.owner_claimed_at = now
    mark_active(user.telegram_user_id, now)


def landing(src: str, user) -> dict:
    """What the Mini App shows after an outreach link: for a seeker, their ready alert, off until one tap."""
    from home import alert_store
    from home.alerts import alert_from_wanted

    empty = {"is_recipient": False, "kind": "", "listing_id": None, "country": "", "city": "", "alert": None, "bot_url": home_conf.bot_start_link(""), "ask_write_access": False}
    token = token_of(src)
    message = OutreachMessage.objects.select_related("listing", "listing__post").filter(token=token).first() if token else None
    if message is None:
        return empty
    if not same_person(message, user):
        # A forwarded outreach link: still an outreach start (source `o`), but it marks nobody's DM.
        return {**empty, "bot_url": home_conf.bot_start_link(f"o{message.token}")}
    out = {
        **empty,
        "is_recipient": True,
        "kind": message.kind,
        "listing_id": message.listing_id,
        "country": message.country,
        "city": message.city,
        "bot_url": home_conf.bot_start_link(f"o{message.token}"),
        "ask_write_access": message.bot_started_at is None and not alert_store.bot_open(user.telegram_user_id),
    }
    wanted = message.listing if message.listing is not None and message.listing.kind == ListingKind.WANTED else None
    if wanted is not None and message.kind in SEEKER_KINDS:
        alert = HomeAlert.objects.filter(wanted_listing=wanted).first()
        if alert is None:
            fields = alert_from_wanted(wanted, message.city or wanted.city, telegram_id=user.telegram_user_id)
            alert = HomeAlert.objects.create(**fields, user=user, active=False)
        out["alert"] = {
            "id": alert.pk,
            "active": alert.active,
            "city": alert.city,
            "max_price": float(alert.max_price) if alert.max_price is not None else None,
            "currency": alert.currency,
            "match_count": len(search(alert)),
        }
    return out


def confirm_alert(alert_id: int, user) -> HomeAlert | None:
    """The one tap: the alert made from their own request goes on."""
    alert = HomeAlert.objects.filter(pk=alert_id, telegram_user_id=user.telegram_user_id).first()
    if alert is None:
        return None
    if not alert.active or alert.user_id != user.pk:
        alert.active = True
        alert.user = user
        alert.save(update_fields=["active", "user"])
    mark_active(user.telegram_user_id)
    return alert


def write_access_given(user) -> int:
    """requestWriteAccess said yes: the bot may write to them now, free, like a bot start."""
    return mark_bot_start(user.telegram_user_id)
