"""Reasons a listing must not be featured in a home post. Deterministic, so the same ad always gives the same answer.

`reasons(listing)` returns codes; empty means nothing found. The model check (check.py) runs after these and is never
a replacement. Known bad ads these rules are tested against: 10976, 10795, 10390, 10083, 10359, 10867 (home post proposal
2026-12-17); 11879 and 9964 are the same home.
"""

from __future__ import annotations

import re
from difflib import SequenceMatcher

from home.models import HomeListing
from home.places import fold

FEE = "fee"
PART_PRICE = "part_price"
PRICE_NOT_IN_AD = "price_not_in_ad"
PLACE_MISMATCH = "place_mismatch"
WRONG_TYPE = "wrong_type"
ROOM_OF_HOME = "room_of_home"
NO_TEXT = "no_text"

_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")

# Takeover, key money and similar one-off fees. A fee word alone is enough for Ablöse and Abstand; «Übernahme» and
# «takeover» only count with an amount next to them (a furniture takeover for 0 or a lease takeover without a fee is fine).
_FEE_HARD = re.compile(
    r"abl(?:ö|oe|o)se|abstand|key\s*money|key\s*fee|keymoney|finder'?s?\s*fee|سرقفلی|پول\s*پیش\s*ملک|ودیعه\s*کلید|حق\s*کلید|پول\s*کلید|"
    r"مبلغ\s*درخواستی|بابت\s*(?:بازسازی|وسایل|لوازم|کلید|تحویل|انتقال|آشپزخانه)|هزینه\s*(?:انتقال|تحویل)\s*(?:وسایل|واحد|خانه)?",
    re.I,
)
_FEE_SOFT = re.compile(r"[üu]bernahme|uebernahme|take\s*-?\s*over|buy\s*-?\s*out|transfer\s*fee|assignment\s*fee|furniture\s*fee|möbel\w*|moebel\w*", re.I)
_AMOUNT = re.compile(r"\d[\d.,' ]{2,}\s*(?:€|eur|euro|\$|cad|usd|ca\$)|(?:€|\$)\s*\d[\d.,' ]{2,}", re.I)

# The price is for one person, one bed or a starting rate, not the whole home.
_PART = re.compile(
    r"per\s+person|each\s+person|per\s+head|per\s+bed|\bp\.?p\.?\b|/\s*person|pro\s+person|pro\s+bett|je\s+person|"
    r"starting\s+(?:from|at)|starts?\s+(?:from|at)|from\s+(?:\$|€)\s*\d|\bab\s+\d|ab\s*€|"
    r"هر\s*نفر|نفری|به\s*ازای\s*هر|از\s*[\d۰-۹][\d۰-۹,٬ ]*\s*(?:دلار|یورو)?\s*شروع",
    re.I,
)

# A rented room that is the living or dining room of an apartment, priced against one-bedroom homes.
_ROOM_OF_HOME = re.compile(
    r"(?:rent|renting|available|offering|offer|sublet)\w*\s+(?:is\s+|my\s+|our\s+|a\s+|the\s+)?(?:\w+\s+)?(?:dining|living)\s*room|"
    r"(?:dining|living)\s*room\s+(?:for\s+rent|is\s+available|available|to\s+rent|as\s+(?:a\s+)?(?:bed)?room)|"
    r"(?:bed)?room\s+(?:is|in)\s+(?:the\s+)?(?:dining|living)\s*room|"
    r"داینینگ\s*روم|دایننگ\s*روم|لیوینگ\s*روم|اتاق\s*(?:پذیرایی|نشیمن)|پذیرایی\s*(?:برای\s*)?(?:اجاره|خالی)|هال\s*(?:برای\s*)?اجاره|wohnzimmer\s+(?:zu\s+vermieten|frei)",
    re.I,
)
_BASEMENT = re.compile(r"basement|bsmt|lower\s+level|garden\s+suite|walk\s*-?\s*out|زیرزمین|بیسمنت|بیسمینت|kellerwohnung|souterrain", re.I)

# Places inside a metro area: a listing stored in one place whose ad names another is a mismatch (10390: Newmarket stored as North York).
_PLACES = {
    "CA": [
        "north york", "scarborough", "etobicoke", "mississauga", "brampton", "markham", "richmond hill", "vaughan", "newmarket",
        "thornhill", "oakville", "pickering", "ajax", "whitby", "oshawa", "aurora", "milton", "burlington", "hamilton",
        "downtown", "willowdale", "east york", "york", "guelph", "waterloo", "kitchener", "london", "ottawa", "barrie",
        "burnaby", "surrey", "richmond", "langley", "coquitlam", "port coquitlam", "abbotsford", "north vancouver", "west vancouver",
        "delta", "new westminster", "maple ridge", "victoria", "kelowna", "laval", "longueuil", "brossard", "westmount", "verdun",
        "outremont", "plateau", "gatineau", "quebec",
    ],
    "DE": ["berlin", "hamburg", "koln", "cologne", "munchen", "munich", "frankfurt", "stuttgart", "dusseldorf", "leipzig", "dresden", "potsdam", "bonn", "essen", "dortmund", "hannover", "bremen", "nurnberg"],
}
_METROS = {"toronto", "montreal", "vancouver", "berlin", "hamburg", "koln", "cologne", "gta", "downtown", "greater vancouver"}
_MAX_AREA_PARTS = 6


def _text(listing: HomeListing) -> str:
    post = getattr(listing, "post", None)
    return ((post.text if post is not None else "") or "").strip()


def numbers_in(text: str) -> set[int]:
    """Every amount a text could mean: «1,900», «1 900», «1.900», «1900», «1.9k», «۱۹۰۰»."""
    value = (text or "").translate(_DIGITS)
    found: set[int] = set()
    for match in re.finditer(r"(\d+(?:[.,]\d+)?)\s*k\b", value, re.I):
        found.add(round(float(match[1].replace(",", ".")) * 1000))
    for match in re.finditer(r"\d[\d.,'’ ]*\d|\d", value):
        raw = match[0]
        groups = re.split(r"[.,'’ ]", raw)
        if len(groups) > 1 and all(len(group) == 3 for group in groups[1:]) and len(groups[0]) <= 3:
            found.add(int("".join(groups)))
        for group in groups:
            if group.isdigit():
                found.add(int(group))
        if len(groups) == 2 and groups[1].isdigit() and len(groups[1]) <= 2:
            found.add(int(groups[0]))
    return found


def fee_hit(text: str) -> bool:
    if _FEE_HARD.search(text):
        return True
    for match in _FEE_SOFT.finditer(text):
        window = text[max(0, match.start() - 60): match.end() + 60]
        if _AMOUNT.search(window):
            return True
    return False


def places_in(text: str, country: str) -> set[str]:
    folded = f" {fold(text)} "
    return {name for name in _PLACES.get(country, _PLACES["CA"]) if re.search(rf"(?<![a-z]){re.escape(name)}(?![a-z])", folded)}


def stored_places(listing: HomeListing) -> set[str]:
    from home.places import split_areas

    names: set[str] = set()
    for value in (listing.city or "", listing.area or ""):
        for part in split_areas(value)[:_MAX_AREA_PARTS]:
            names.add(fold(part))
        names.add(fold(value))
    return {name for name in names if name}


def reasons(listing: HomeListing) -> list[str]:
    """Why this listing must not be featured. Empty: no rule fired."""
    text = _text(listing)
    if len(text) < 30:
        return [NO_TEXT]
    found: list[str] = []
    if fee_hit(text):
        found.append(FEE)
    if _PART.search(text):
        found.append(PART_PRICE)
    amount = int(listing.price_amount) if listing.price_amount is not None else None
    if amount is None or amount not in numbers_in(text):
        found.append(PRICE_NOT_IN_AD)
    named = places_in(text, listing.country) - _METROS
    if named and not (named & stored_places(listing)):
        found.append(PLACE_MISMATCH)
    if _BASEMENT.search(text) and listing.property_type != "basement":
        found.append(WRONG_TYPE)
    if listing.property_type in {"apartment", "studio", "house"} and _ROOM_OF_HOME.search(text):
        found.append(ROOM_OF_HOME)
    return found


def _norm(text: str) -> str:
    return re.sub(r"[\W_]+", " ", fold(text))[:600]


def same_home(a: HomeListing, b: HomeListing) -> bool:
    """The same home posted twice (11879 and 9964): same text key, same contact and price and place, or near-identical text."""
    if a.pk == b.pk:
        return True
    if a.dedup_key and a.dedup_key == b.dedup_key:
        return True
    contacts = {c for c in (a.contact_telegram, a.contact_phone) if c} & {c for c in (b.contact_telegram, b.contact_phone) if c}
    same_price = a.price_amount is not None and a.price_amount == b.price_amount
    same_place = fold(a.area or a.city) == fold(b.area or b.city)
    if contacts and same_price and same_place and a.property_type == b.property_type:
        return True
    ta, tb = _norm(_text(a)), _norm(_text(b))
    if ta and tb and same_price and SequenceMatcher(None, ta, tb).ratio() >= 0.85:
        return True
    # The same ad posted in two languages or two channels (11879 / 9964): no text match, but the same price, place, type, size and contact (also none).
    same_facts = (a.property_type == b.property_type and a.price_currency == b.price_currency and a.rooms == b.rooms and a.size_m2 == b.size_m2
                  and (a.contact_telegram, a.contact_phone) == (b.contact_telegram, b.contact_phone))
    return bool(same_price and same_place and same_facts)
