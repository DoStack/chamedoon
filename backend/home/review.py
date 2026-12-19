"""AI review of one housing post: is it a real listing, and what does it say.

One call decides both. The model sees the raw post and the source's defaults and
returns JSON. Everything it returns is checked here before it reaches the
database: enums, dates, money ranges, and the country/currency pair. A value the
checks cannot trust puts the listing in the review queue instead of publishing
it with a guess. Exact reposts are caught first, without a model call.

With `review_gate_on`, reposts and posts with no housing word are settled the same way,
as soon as they are read. Off, the gate code below is never reached.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import NamedTuple

from django.db import transaction
from django.db.models import Max, Min, Q
from django.utils import timezone

from ai.llm import llm_enabled
from home.city_names import clean_city
from home.contact_text import _ANNOUNCED
from home.contact_text import FA_DIGITS as _FA_DIGITS
from home.contact_text import HANDLE as _HANDLE
from home.contact_text import INTL as _INTL
from home.contact_text import LINK as _LINK
from home.contact_text import LOCAL_PHONE as _LOCAL_PHONE
from home.contact_text import NANP as _NANP
from home.contact_text import clean_place, handle_in_text, redact_contact, unglue_postcode
from home.images import same_photo
from home.models import (
    Furnished,
    HomeListing,
    HomeMedia,
    HomePost,
    ListerType,
    ListingKind,
    ListingStatus,
    REVIVED_FLAG,
    MediaStatus,
    PostStatus,
    PriceBasis,
    PricePeriod,
    PropertyType,
    RentalMode,
    RoommateGender,
    Tri,
)

logger = logging.getLogger(__name__)

# A verdict lands only on a post still waiting for one, so a run never overwrites what another run settled.
_WAITING = (PostStatus.NEW, PostStatus.ERROR)
# Reviews written before rental_mode existed put the mode in property_type.
LEGACY_MODES = {"sublet": RentalMode.SUBLET, "lease_transfer": RentalMode.LEASE_TRANSFER, "short_stay": RentalMode.SHORT_TERM}
REJECT_REASONS = {"ad", "noise", "not_housing", "sale", "incomplete", "expired", "abroad", "repost", "other"}
BOOL_FLAGS = (
    "untermiete",
    "wg",
    "wgb",
    "pets_ok",
    "students_only",
    "couples_ok",
    "temporary",
    "first_last",
    "damage_deposit",
    "credit_check",
    "parking",
    "no_smoking",
)
MIN_TEXT_CHARS = 40
# A post shorter than MIN_TEXT_CHARS still reaches the model when it has a housing word («2 bed & 1 bath in Burquitlam»,
# «نیاز به خانه دارم دو اتاق»): the photos usually carry the rest. Below this it is noise whatever it says.
MIN_HOUSING_TEXT_CHARS = 20
TEXT_LIMIT = 4000
REVIEW_CONFIDENCE_MIN = 0.7
REPOST_WINDOW_DAYS = 45
REPEAT_POSTER_TOTAL = 15
REPEAT_POSTER_LISTINGS = 5
SQFT_TO_M2 = Decimal("0.092903")
# Plausible monthly asking prices per currency (offer posts). Outside = review queue.
MONTHLY_RANGE = {
    "EUR": (80, 8000),
    "CAD": (200, 12000),
    "USD": (200, 12000),
}
_JSON_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.I)

COUNTRY_NOTES = {
    "DE": (
        "Germany notes: Warmmiete / گرم / all inclusive = price_basis warm; Kaltmiete / سرد = cold. "
        "کاتسیون / Kaution is the deposit, often 2 or 3 Monatsmieten (deposit_months). "
        "ملد / ملده / Anmeldung possible = registration yes; بدون ملد = no. "
        "Untermiete = rental_mode sublet (flag untermiete); WG / وگ = shared flat, property_type room (flag wg); "
        "WGB = Wohnberechtigungsschein (flag wgb). Nachmieter = rental_mode lease_transfer. "
        "Zwischenmiete / زوییشن‌میته = rental_mode sublet (flag temporary). «1-Zimmer» / «1-Zi» = studio. "
        "A commission (Provision / کمیسیون) is not the deposit. Prices are monthly euro unless stated."
    ),
    "CA": (
        "Canada notes: a bare number or $ means Canadian dollars per month. «همه‌چیز شامل», all inclusive, "
        "utilities included = bills_included yes; «+ utilities» / «بدون قبوض» = no. "
        "بیسمنت / basement = property_type basement. «لیز ترنسفر» / «انتقال لیز» / lease transfer = rental_mode lease_transfer. "
        "«سابلت» / sublet = rental_mode sublet. کاندو / condo = apartment, تاون‌هاوس / townhouse = house. "
        "«۱ خوابه» = one bedroom (rooms 1); «1 Bedroom plus Den» = rooms 1; استودیو / bachelor / studio = studio. "
        "«۴½» style sizes are Quebec room counts: rooms = bedrooms is not guaranteed, leave rooms empty. "
        "A Quebec 1½ or 2½ (also «۲ و نیم», 2 1/2) is property_type studio, rooms empty, and the summaries say «استودیو ۲½» / 2½ studio, never «خوابه» or bedroom; 3½ = 1 bedroom, 4½ = 2. "
        "Area in sqft / فوت مربع: fill size_sqft (never convert yourself). "
        "Deposit wording: «ماه اول و آخر» = first_last true; «ودیعه خسارت» / damage deposit = damage_deposit true; "
        "credit check / رفرنس / «نامه کار» = credit_check true. "
        "«فقط آقا» / «فقط خانم» restricts roommate_gender for a room or shared unit. "
        "Contact is usually a phone number (416, 647, 438, 514, 604 and so on); copy it as written. "
        "Realtors, brokers (مشاور املاک، بروکر) and lenders are lister_type agent or an ad. "
        "Municipality in city: Toronto, North York, Scarborough, Etobicoke, Richmond Hill, Thornhill, Markham, Vaughan, "
        "Mississauga, Montreal, Laval, Brossard. Use the province code in region (ON, QC, BC, AB)."
    ),
}

SYSTEM_PROMPT = """You review Telegram posts for Chamedoon Home, a Persian-language housing board for Iranians living abroad.
Decide if the post is ONE real housing post, then fill every field from the post itself. Posts are Persian, German, English, French or a mix.

Accept only:
- offer: someone offers a room, flat, house or basement for rent, long term, as a sublet, a lease transfer or a short stay.
  A realtor, broker, agency or leasing office offering one specific unit, or a few specific units, with a place (area, intersection,
  street or address) and a price, size or bedroom count IS an offer: accept it with lister_type "agent". It is not an ad.
  Someone who HAS a room and looks for a flatmate to fill it is an offer, not wanted: «جویای هم‌خانه», «هم‌خونه می‌خوام»,
  «دنبال هم‌خونه هستم» with a room described, «اتاق آماده اجاره است», «Nachmieter gesucht», «Mitbewohner gesucht» are offers.
- wanted: someone looks for a place to live, in any form: a request, a question («کسی سراغ داره؟», «WG نمی‌شناسید؟»),
  a short message, or with a reward or commission offered for help. Decide by who has the place: if the poster describes a
  room or home they have, it is an offer even when the first line says they are looking for someone.
Reject (accept=false) and give reject_reason:
- ad: promotion with no specific unit to rent: an agency or realtor advertising its services or "all kinds of rentals in the area",
  mortgage/loan/broker pitches, services, moving, cleaning, renovation, flight tickets, jobs, shops, currency exchange.
- noise: greetings, welcome messages, questions about laws, chatter, rules, join links, pinned posts, news.
- sale: a home, flat, condo, house or land offered for sale or wanted to buy (فروش ملک، خرید خانه, for sale, zu verkaufen, à vendre).
  Not shown to the public for now; it is kept for the admins.
- not_housing: anything else not about renting or sharing a home: business premises (salon, restaurant, shop, office)
  and furniture for sale.
- incomplete: housing is mentioned but nothing usable: the post names no city and no area AND the source has no default city.
  A post that names a city or an area, or comes from a single-city board, is never incomplete.
- expired: the post itself says the place is taken or the date has passed relative to Posted at.
- abroad: an offer for a place outside the source default country: a flat in Dubai, Istanbul, Yerevan or Tehran posted in a
  Canadian or German group. A wanted post from someone abroad who looks for a place in the source country is NOT abroad.
- other: none of the above. Never use other for a post that offers or looks for a place: that is offer or wanted.

Rules:
- Never guess. Use "" or null for anything the post does not say. Do not invent prices, dates, areas, phone numbers.
- country: ISO-2 of the place described. Use the source default when the post names no other country.
- city: English name of the city or municipality. Use the source default city only if the post names no city and the source is a single-city board. Never put the source default city on a place the post names abroad (Dubai Creek Harbour is Dubai, AE, never Vancouver). region: province or state code if known, else the source default.
- area: district, neighbourhood, intersection or street as written, Latin script if the post gives it.
- price_amount: the monthly asking price as a number, no symbol. If the post gives several prices, use the total the tenant pays per month and set price_basis. For wanted posts put the budget ceiling in price_max and leave price_amount null. If the price is per night or per week, keep that number and set price_period. A promotion average («یک ماه رایگان», «با احتساب ماه مجانی میانگین ...», "1 month free, effective") is not the rent: use the stated monthly rent.
- price_basis: "warm" if utilities are included, "cold" if utilities are extra, else "unknown".
- price_currency: ISO-4217. If the post shows a bare number, use the source default currency.
- deposit: deposit_amount in the same currency, or deposit_months if the post gives months. Never fill both from one phrase.
- registration: Anmeldung / address registration possible "yes", explicitly not possible "no", silent "unknown".
- property_type: WHAT the place is: room (a room in a shared home, a WG room), studio, apartment (any self-contained flat or condo, also «۱ خوابه», «۲ خوابه»: the bedroom count goes in rooms), house, basement, other. Never a rental mode.
- rental_mode: HOW it is let, separate from property_type: long_term (a normal lease, or the post says long term / «بلندمدت» / unbefristet), sublet (the tenant re-lets for a while: سابلت, Untermiete, Zwischenmiete), lease_transfer (the tenant hands over the lease: لیز ترنسفر, انتقال لیز, Nachmieter), short_term (nights or weeks: کوتاه‌مدت, اقامت موقت, per night), unknown (the post does not say). A «سابلت اتاق» is property_type room with rental_mode sublet.
- roommate_gender: female / male / couple only when the post restricts it, else "any". Never record nationality, religion or ethnicity.
- lister_type: "agent" for agencies, brokers and catalog posts; "owner" for a tenant or owner posting for themselves; for wanted posts "unknown".
- contact_telegram: a @username or t.me link written in the post's text, without @. Not the channel itself. Empty when the text has none: never guess one, and never use a person's name. contact_phone: a phone number written in the post, as written.
- rooms: the number the post writes, never computed. Bedrooms count as written («۲ خوابه», 2-bed, 2 bedrooms, 2BR = 2; 1 bedroom plus den = 1), in every country; a German «2-Zimmer» / «2 Zi» = 2. Never add a living room to a bedroom count: «سالن و اتاق خواب» / «پذیرایی و اتاق» is rooms 1 (سالن، پذیرایی، هال are never bedrooms). Leave it empty when the post writes no bedroom count (never guess it from the price or the type, and never write «۲ خوابه» or 2-bedroom in a summary then), for a room in a shared home and for Quebec «۴½» sizes.
- size_m2 only when the post says square metres. size_sqft only when it says square feet.
- available_from / available_to: YYYY-MM-DD. Resolve relative dates («از اول ماه بعد», «ab 1.11.») against Posted at. If only a month is given use the 1st. A day and month with no year is the next one on or after Posted at, never a past date («January 1st» posted in November is next January).
- summary_fa: 1 or 2 plain Persian sentences with the facts a seeker needs (type, area, price, key conditions). No @handles, no URLs, no phone numbers, no greetings, no emojis.
- summary_en: the same facts in 1 or 2 plain English sentences, same rules.
- confidence: per field 0..1 for kind, property_type, rental_mode, city, price, available_from; and overall 0..1. Lower it when the post is vague or contradicts itself.
- flags: booleans only for keys you see in the post: untermiete, wg, wgb, pets_ok, students_only, couples_ok, temporary, first_last, damage_deposit, credit_check, parking, no_smoking. kaution_text: the deposit wording as written, max 80 chars.

Reply with JSON only, no markdown:
{
  "accept": true,
  "reject_reason": "",
  "kind": "offer",
  "property_type": "room",
  "rental_mode": "long_term",
  "country": "DE",
  "region": "",
  "city": "Berlin",
  "area": "Neukölln",
  "price_amount": 520,
  "price_max": null,
  "price_currency": "EUR",
  "price_period": "month",
  "price_basis": "warm",
  "deposit_amount": null,
  "deposit_months": 1,
  "size_m2": 16,
  "size_sqft": null,
  "rooms": 1,
  "furnished": "yes",
  "registration": "yes",
  "bills_included": "yes",
  "available_from": "2026-11-01",
  "available_to": null,
  "min_term_months": null,
  "roommate_gender": "female",
  "occupants_wanted": 1,
  "lister_type": "owner",
  "contact_telegram": "sara_b",
  "contact_phone": "",
  "summary_fa": "اتاق ۱۶ متری مبله در نویکلن برلین، ۵۲۰ یورو گرم، ملد ممکن است، از اول نوامبر.",
  "summary_en": "Furnished 16 m2 room in Neukolln, Berlin, 520 EUR warm, registration possible, from 1 November.",
  "flags": {"wg": true, "kaution_text": "1 Monatsmiete"},
  "confidence": {"kind": 0.97, "property_type": 0.95, "rental_mode": 0.8, "city": 0.99, "price": 0.9, "available_from": 0.8, "overall": 0.92}
}
For a reject, send only {"accept": false, "reject_reason": "..."}."""


@dataclass
class ReviewOutcome:
    accepted: bool
    listing: HomeListing | None = None
    reject_reason: str = ""
    error: str = ""
    model: str = ""
    raw: dict = field(default_factory=dict)


def text_key(text: str) -> str:
    """Stable fingerprint of a post's wording, for exact and near-exact reposts."""
    cleaned = (text or "").translate(_FA_DIGITS).lower()
    cleaned = re.sub(r"https?://\S+|@\w+", " ", cleaned)
    cleaned = re.sub(r"[^\w\s]", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()[:400]
    return hashlib.sha1(cleaned.encode("utf-8")).hexdigest()


def build_prompt(post: HomePost) -> str:
    source = post.source
    posted = post.posted_at.date().isoformat() if post.posted_at else ""
    notes = COUNTRY_NOTES.get(source.country, "")
    return (
        f"Source: @{source.username} ({source.get_kind_display()})\n"
        f"Source default country: {source.country}\n"
        f"Source default city: {source.default_city or '(general board, no default city)'}\n"
        f"Source default region: {source.default_region or '(none)'}\n"
        f"Source default currency: {source.default_currency}\n"
        f"Source is an agency catalog: {'yes' if source.is_agency else 'no'}\n"
        f"Posted at: {posted}\n"
        f"{notes}\n\n"
        f"Post:\n{post.text[:TEXT_LIMIT]}"
    )


# The review gate. A post with none of these words, in any language the sources use, is not about housing.
GATE_RULE_NO_WORD = "no_housing_word"
# The model's changeable verdicts: replayed on real posts, they made 20 of the 22 cases where a later copy of a rejected post was accepted.
GATE_SECOND_LOOK_REASONS = ("noise", "incomplete", "other")
GATE_COPIES_COMPARED = 200
_COPIES_PAGE = 10
GATE_REQUEUE_LIMIT = 50
_LINK_HANDLE = re.compile(r"(?:(?:t\.me|telegram\.me|telegram\.dog|instagram\.com)/@?|[?&]domain=)([\w+\-]+)", re.I)
_LINK_PHONE = re.compile(r"\d{9,15}")
_GATE_CHARS = str.maketrans(
    {
        **{ord(persian): latin for persian, latin in zip("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")},
        "ي": "ی",
        "ى": "ی",
        "ك": "ک",
        chr(0x200c): " ",
    }
)
_HOUSING_WORD = re.compile(
    r"اجار|کرایه|اطاق|سوییت|جای خواب|جا خواب|خوابگاه|هاستل|واحد|متری|طبقه|رهن|سابلت|ساب لت|لیز|لیس|واگذار|اتاق|سوئیت|سویت|"
    r"استودیو|استدیو|آپارتمان|اپارتمان|بیسمنت|زیرزمین|خوابه|(?:یک|یه|دو|سه|چهار|\d) ?خواب|هم ?خانه|همخونه|هم ?خونه|خانه|خونه|"
    r"منزل|مسکن|ویلا|کاندو|کندو|یونیت|\bوگه?\b|دنبال جا|دنبال یه جا|متراژ|مستاجر|مبله|فرنیش|یوتیلیتی|واشروم|لاندری|دیتچ|تاون ?هاوس|(?:متر|فوت) ?مربع|"
    r"ودیعه|وام|مله|ملد|انملدونگ|انمالدونگ|وی جی|دبلیو جی|موقت|کوتاه مدت|بلند مدت|بلندمدت|جا برای|محل اقامت|اسکان|نخ[وا]ابی|"
    r"تاونهاوس|دوپلکس|پنت هاوس|پارکینگ|"
    r"(?<![a-z])(?:rent|rooms?|bed|br|bd|bdrm|bdrs?|bsmt|bach|wg|unit|apt|flat|loyer|zi|whg|zkb|qm|warm|kalt|sq ?\.? ?ft)(?![a-z])|(?<![a-z])m²|(?<![a-z])m2(?![a-z0-9])|townhome|furnished|utilities|washroom|laundry|rental|basement|apartment|condo|studio|sublet|sublease|lease|bedroom|"
    r"tenant|landlord|roommate|housing|townhouse|"
    r"khune|khane|otagh|ejare|keraye|miete|wohnung|zimmer|wbs|untermiete|nachmieter|kaltmiete|warmmiete|anmeldung|kaution|"
    r"logement|appartement|colocation|chambre|suite|location|louer|meubl[eé]|m[öo]bliert|\d ?1/2|½",
    re.I,
)
# sha1 of nothing: the `text_key` of a post that is only links, handles or emoji. Those posts are not copies of each other.
EMPTY_KEY = hashlib.sha1(b"").hexdigest()


def housing_word(text: str) -> bool:
    return bool(_HOUSING_WORD.search((text or "").translate(_GATE_CHARS)))


def too_short(text: str) -> bool:
    """Too short to be a housing post: under MIN_TEXT_CHARS with no housing word, or under MIN_HOUSING_TEXT_CHARS at all."""
    cleaned = (text or "").strip()
    if len(cleaned) < MIN_HOUSING_TEXT_CHARS:
        return True
    return len(cleaned) < MIN_TEXT_CHARS and not housing_word(cleaned)


def _phone_digits(phone: str) -> str:
    digits = re.sub(r"\D", "", phone)
    return digits[1:] if len(digits) == 11 and digits.startswith("1") else digits


def copy_facts(text: str, source_username: str = "") -> tuple[frozenset, frozenset, frozenset]:
    """Handles, phones and other numbers anywhere in a post, links included.

    `text_key` ignores handles and links and reads 400 characters, so two posts with one key can
    still name a different contact or a later price. A link can hold the contact, as in wa.me/<phone>
    or t.me/<handle>, so those are read before links are dropped. The source's own handle is its
    signature, not a contact, as in `normalize_listing`.
    """
    cleaned = (text or "").translate(_FA_DIGITS)
    handles = {name.lower() for pattern in (_HANDLE, _ANNOUNCED, _LINK_HANDLE) for name in pattern.findall(cleaned)}
    handles.discard(source_username.lower())
    phones = {_phone_digits(number) for link in _LINK.finditer(cleaned) for number in _LINK_PHONE.findall(link.group(0))}
    rest = _HANDLE.sub(" ", _LINK.sub(" ", cleaned))
    for pattern in (_NANP, _INTL, _LOCAL_PHONE):
        phones.update(_phone_digits(match.group(0)) for match in pattern.finditer(rest))
        rest = pattern.sub(" ", rest)
    numbers = {re.sub(r"\D", "", number) for number in re.findall(r"\d(?:[\d,٬.]*\d)?", rest)}
    return frozenset(handles), frozenset(phones), frozenset(numbers)


def _live_copy(pk: int) -> Q:
    """Which posts another post can be settled against.

    A post still waiting counts only if it came first, so of two waiting copies only one ever
    settles, whichever run looks first, and the other reaches the model. A repost is never an
    original, nor a verdict the model may change.
    """
    waiting = Q(status__in=_WAITING, pk__lt=pk)
    decided = Q(status=PostStatus.REJECTED) & ~Q(reject_reason="repost") & (Q(model="rule") | ~Q(reject_reason__in=GATE_SECOND_LOOK_REASONS))
    return waiting | Q(status=PostStatus.ACCEPTED) | decided


def _first_with_facts(copies, facts: tuple):
    """The first of these (pk, text, source username) rows saying the same, reading few of them when, as usual, the first does."""
    for start in range(0, GATE_COPIES_COMPARED, _COPIES_PAGE):
        rows = list(copies[start : start + _COPIES_PAGE])
        for pk, text, username in rows:
            if copy_facts(text, username) == facts:
                return pk
        if len(rows) < _COPIES_PAGE:
            return None
    return None


def find_original(post: HomePost) -> int | None:
    """The post this one repeats, word for word and with the same contact and numbers, if any.

    A listing still being seen comes first, however old its first post: its `last_seen` must move,
    or it expires while the owner keeps reposting it. Otherwise the earliest copy inside the window,
    on either side, because a read walks from newest to oldest.
    """
    if not post.text_key or post.text_key == EMPTY_KEY or len(post.text or "") < MIN_TEXT_CHARS * 2:
        return None
    facts = copy_facts(post.text, post.source.username)
    floor = post.posted_at - timedelta(days=REPOST_WINDOW_DAYS)
    ceiling = post.posted_at + timedelta(days=REPOST_WINDOW_DAYS)
    same = HomePost.objects.filter(text_key=post.text_key, source__country=post.source.country).exclude(pk=post.pk)
    still_seen = same.filter(status=PostStatus.ACCEPTED, listing__last_seen__gte=floor).order_by("-listing__last_seen", "-pk")
    near = same.filter(_live_copy(post.pk), posted_at__gte=floor, posted_at__lte=ceiling).order_by("posted_at", "pk")
    for copies in (still_seen, near):
        original = _first_with_facts(copies.values_list("pk", "text", "source__username"), facts)
        if original is not None:
            return original
    return None


class GateDecision(NamedTuple):
    kind: str
    original_pk: int | None = None


def _send_back(pks: list[int]) -> int:
    """Copies settled by rule return to the queue. Only while they are still settled that way, so nothing else is overwritten."""
    return HomePost.objects.filter(pk__in=pks, status=PostStatus.REJECTED, reject_reason="repost", model="rule").update(
        status=PostStatus.NEW, reject_reason="", model="", review_json=None, error="", reviewed_at=None
    )


def repost_can_return(post: HomePost) -> bool:
    """A copy settled against a post still waiting may come back, so its photos stay."""
    raw = post.review_json if isinstance(post.review_json, dict) else {}
    return HomePost.objects.filter(pk=raw.get("repost_of"), status__in=_WAITING).exists()


def _after_model_verdict(post: HomePost, reject_reason: str = "") -> None:
    """Copies settled while this post waited learn its verdict.

    A changeable verdict sends the newest of them back, so one of them reaches the model, and if it is
    rejected the same way the next does. They do not wait in the queue meanwhile, or an original beyond
    the queue's scan would starve them. A firm verdict stands for them too, and they drop their photos.
    The limit bounds the work and the calls: past that many looks the verdict is safe to keep.
    """
    from home import conf

    if not post.text_key or not conf.review_gate_on():
        return
    copies = HomePost.objects.filter(text_key=post.text_key, status=PostStatus.REJECTED, reject_reason="repost", review_json__repost_of=post.pk)
    pks = list(copies.order_by("-posted_at", "-pk").values_list("pk", flat=True)[:GATE_REQUEUE_LIMIT])
    if not pks:
        return
    if reject_reason in GATE_SECOND_LOOK_REASONS:
        logger.info("review_gate_copies_sent_back post=%s copies=%s", post.pk, _send_back(pks))
    else:
        HomeMedia.objects.filter(post_id__in=pks).delete()


def gate_decision(post: HomePost) -> GateDecision:
    """What the gate would do with a waiting post. Reads only."""
    if too_short(post.text):
        return GateDecision("too_short")
    if post.review_json:
        # Back in the queue after a verdict: someone sent it to the model on purpose, so no rule stops it.
        return GateDecision("sent_back")
    original_pk = find_original(post)
    if original_pk is not None:
        return GateDecision("duplicate", original_pk)
    if not housing_word(post.text):
        return GateDecision("no_housing_word")
    return GateDecision("reach_model")


def apply_gate_decision(post: HomePost, decision: GateDecision) -> ReviewOutcome | None:
    """Store a decision. None means the model must decide."""
    if decision.kind == "duplicate":
        reason = "repost"
        settled = settle_duplicate(post, HomePost.objects.get(pk=decision.original_pk))
    elif decision.kind == "no_housing_word":
        reason = "noise"
        settled = _finish_rejected(post, "noise", model="rule", raw={"rule": GATE_RULE_NO_WORD})
    elif decision.kind == "too_short":
        reason = "noise"
        settled = _finish_rejected(post, "noise", model="rule")
    else:
        return None
    if settled:
        return ReviewOutcome(accepted=False, reject_reason=reason, model="rule")
    post.refresh_from_db()
    return ReviewOutcome(accepted=post.status == PostStatus.ACCEPTED, reject_reason=post.reject_reason, model=post.model)


def settle_duplicate(post: HomePost, original: HomePost) -> bool:
    """Same result as `_finish_repost`, and the listing it was merged into is seen again too. False if another run got there first.

    An original still waiting may yet get a verdict that sends this copy back, so the copy keeps its photos until then.
    """
    if original.status in _WAITING:
        if not _finish_rejected(post, "repost", model="rule", raw={"repost_of": original.pk}):
            return False
        verdict_landed_meanwhile = HomePost.objects.filter(pk=original.pk, status=PostStatus.REJECTED, reject_reason__in=GATE_SECOND_LOOK_REASONS).exclude(model="rule")
        if verdict_landed_meanwhile.exists():
            _send_back([post.pk])
        return True
    if not _finish_repost(post, original):
        return False
    listing = getattr(original, "listing", None)
    canonical = listing.canonical if listing is not None else None
    if canonical is not None:
        _seen_in_repost(canonical, post.posted_at)
    return True


def repost_original(post: HomePost) -> HomePost | None:
    """The earliest earlier post with the same wording in the same country, if any."""
    if not post.text_key or len(post.text or "") < MIN_TEXT_CHARS * 2:
        return None
    earlier = Q(posted_at__lt=post.posted_at) | Q(posted_at=post.posted_at, pk__lt=post.pk)
    return (
        HomePost.objects.filter(
            text_key=post.text_key,
            source__country=post.source.country,
            posted_at__gte=post.posted_at - timedelta(days=REPOST_WINDOW_DAYS),
        )
        .filter(earlier)
        .exclude(pk=post.pk)
        .order_by("posted_at", "pk")
        .first()
    )


def asked_for_removal(post: HomePost) -> bool:
    """This poster told the agent to take their ad down: their new posts are not imported either."""
    from outreach.models import OutreachOptOut

    query = Q(pk__in=[])
    if post.poster_user_id:
        query |= Q(telegram_user_id=post.poster_user_id)
    if post.author_id:
        query |= Q(telegram_user_id=post.author_id)
    if post.poster_username:
        query |= Q(telegram_username__iexact=post.poster_username)
    return OutreachOptOut.objects.filter(query, block_listings=True).exists()


def precheck(post: HomePost, *, gate: bool | None = None) -> ReviewOutcome | None:
    """Rule verdicts that need no model: too short, an exact repost, or with the gate on the gate's rules.

    None means the model must decide. A caller going through many posts passes `gate`, to read the setting once.
    """
    if too_short(post.text):
        _finish_rejected(post, "noise", model="rule")
        return ReviewOutcome(accepted=False, reject_reason="noise", model="rule")
    if asked_for_removal(post):
        _finish_rejected(post, "owner_removed", model="rule")
        return ReviewOutcome(accepted=False, reject_reason="owner_removed", model="rule")
    if gate is None:
        from home import conf

        gate = conf.review_gate_on()
    if gate:
        return apply_gate_decision(post, gate_decision(post))
    original = repost_original(post)
    if original is not None:
        _finish_repost(post, original)
        return ReviewOutcome(accepted=False, reject_reason="repost", model="rule")
    return None


def ask_model(prompt: str, *, model: str = ""):
    """One housing review call. HTTP only, safe to run in a worker thread."""
    from home.llm import review_completion

    return review_completion(prompt, system=SYSTEM_PROMPT, model=model)


def finish_with_result(post: HomePost, result) -> ReviewOutcome:
    """Store what the model said about a post (or why it failed)."""
    if not result.ok:
        _finish_error(post, result.error or "llm_error", result.model)
        return ReviewOutcome(accepted=False, error=result.error or "llm_error", model=result.model)
    data = parse_json(result.text)
    if data is None:
        _finish_error(post, "Invalid model JSON.", result.model)
        return ReviewOutcome(accepted=False, error="Invalid model JSON.", model=result.model)
    return apply_review(post, data, model=result.model)


def review_post(post: HomePost, *, model: str | None = None) -> ReviewOutcome:
    """Review one post and store the verdict. Never raises on model trouble."""
    verdict = precheck(post)
    if verdict is not None:
        return verdict
    if not llm_enabled():
        return ReviewOutcome(accepted=False, error="No LLM is configured.")
    if model is None:
        from home import conf

        model = conf.review_model()
    return finish_with_result(post, ask_model(build_prompt(post), model=model))


def apply_review(post: HomePost, data: dict, *, model: str = "") -> ReviewOutcome:
    if not bool(data.get("accept")):
        reason = str(data.get("reject_reason") or "").strip().lower()
        if reason not in REJECT_REASONS or reason == "repost":
            reason = "other"
        if _finish_rejected(post, reason, model=model, raw=data):
            _after_model_verdict(post, reason)
        return ReviewOutcome(accepted=False, reject_reason=reason, model=model, raw=data)

    fields, notes = normalize_listing(post, data)
    if fields is None:
        if _finish_rejected(post, "incomplete", model=model, raw=data):
            _after_model_verdict(post, "incomplete")
        return ReviewOutcome(accepted=False, reject_reason="incomplete", model=model, raw=data)
    from home.abroad import abroad_reason, foreign_phone

    if fields["kind"] == ListingKind.OFFER:
        if abroad_reason(post.text, post.source.country, fields["country"]):
            # Rule 47: a flat in Dubai posted in a Vancouver group is never a Vancouver listing (#314).
            if _finish_rejected(post, "abroad", model=model, raw=data):
                _after_model_verdict(post, "abroad")
            return ReviewOutcome(accepted=False, reject_reason="abroad", model=model, raw=data)
        code = foreign_phone(post.text, post.source.country, fields["country"])
        if code:
            notes.append(f"only phone is foreign {code}")

    first_seen, last_seen = _seen_window(post)
    now = timezone.now()
    with transaction.atomic():
        claimed = HomePost.objects.filter(pk=post.pk, status__in=_WAITING).update(
            status=PostStatus.ACCEPTED, reject_reason="", review_json=data, model=model[:96], error="", reviewed_at=now
        )
        if not claimed:
            # Settled during the model call. That verdict stands and no listing is made.
            post.refresh_from_db()
            return ReviewOutcome(accepted=False, reject_reason=post.reject_reason, model=post.model, raw=data)
        post.status = PostStatus.ACCEPTED
        post.reject_reason = ""
        post.review_json = data
        post.model = model[:96]
        post.error = ""
        post.reviewed_at = now
        listing, _ = HomeListing.objects.update_or_create(
            post=post,
            defaults={
                **fields,
                "needs_review": bool(notes),
                "review_note": "; ".join(notes)[:255],
                "first_seen": first_seen,
                "last_seen": last_seen,
            },
        )
        # The place may have changed: the link below works it out again, or the next run if that fails.
        HomeListing.objects.filter(pk=listing.pk).update(area_checked_at=None)
        link_duplicate(listing)
        expire_if_old(listing, now)
    from home.areas import link_area

    link_area(listing)
    hold_garbled_area(listing, post.text)
    _after_model_verdict(post)
    return ReviewOutcome(accepted=True, listing=listing, model=model, raw=data)


def place_misread(listing: HomeListing, text: str, *, towns: bool = True) -> str:
    """Why the stored place is not the post's, or "".

    - An area that matched no known place and is not written in the post: «Sinn» for «اسن» (audit 2026-11-15 13:15,
      7606), «Dantan Langli 200» and «intersection of View and Sistine» (audit 2026-11-15 15:20, 7761 and 7720). A
      number («200») is no proof the place is in the post.
    - A town stored when the post names another town of the metro and never the stored one: «Markham» for
      «نیومارکت» (audit 2026-11-15 15:20, 7682 and 7596).
    """
    from home.areas import area_names, fold
    from home.city_names import CITY_FA
    from home.models import HomeArea

    area = (listing.area or "").strip()
    if not area or listing.area_checked_at is None:
        # No area rows for this metro yet (the link did not run): nothing to compare with.
        return ""
    post = f" {fold(text or '')} "
    if listing.home_area_id is None:
        if re.search(r"(?<!\d)\d{5}(?!\d)|[a-z]\d[a-z]\s?\d[a-z]\d", area.casefold()):
            # A postcode («Adalbertstraße10179», «M2N 6K1») is a real place (audit 2026-11-10 #277).
            return ""
        words = [word for word in re.split(r"[\s,/()-]+", fold(area)) if len(word) >= 3 and not word.isdigit()]
        if words and not any(word in post for word in words):
            return f"area «{area[:40]}» not in post and no known place"
        return ""
    if not towns:
        return ""
    stored = listing.home_area
    if fold(stored.canonical) not in CITY_FA or any(f" {name} " in post for name in area_names(stored)):
        return ""
    towns = HomeArea.objects.filter(country=stored.country, city=stored.city).exclude(pk=stored.pk)
    named = sorted(row.canonical for row in towns if fold(row.canonical) in CITY_FA and any(f" {fold(name)} " in post for name in (row.canonical, row.fa) if name))
    if named:
        return f"post names {', '.join(named)[:60]}, stored {stored.canonical}"
    return ""


def hold_garbled_area(listing: HomeListing, text: str) -> None:
    """An unknown place the post never names waits for a person. Another town than the post's holds only the
    outreach row (`outreach.housing.area_unresolved`): the listing stays listed."""
    note = place_misread(listing, text, towns=False)
    if not note:
        return
    HomeListing.objects.filter(pk=listing.pk).update(needs_review=True, review_note=(((listing.review_note + "; ") if listing.review_note else "") + note)[:255])


def expire_if_old(listing: HomeListing, now) -> bool:
    """A listing last seen longer ago than its kind's expiry (a late review, a requeue) is born expired, as the freshness step would make it."""
    from home import conf

    days = conf.expire_wanted_days() if listing.kind == ListingKind.WANTED else conf.expire_offer_days()
    if listing.last_seen is None or listing.last_seen >= now - timedelta(days=days):
        return False
    done = HomeListing.objects.filter(pk=listing.pk, status=ListingStatus.ACTIVE).update(status=ListingStatus.EXPIRED, updated_at=now)
    if done:
        listing.status = ListingStatus.EXPIRED
    return bool(done)


def _seen_window(post: HomePost):
    """First and last time this wording appeared, so a repost extends the listing instead of adding one."""
    if not post.text_key:
        return post.posted_at, post.posted_at
    window = HomePost.objects.filter(text_key=post.text_key, source__country=post.source.country).aggregate(
        first=Min("posted_at"), last=Max("posted_at")
    )
    return min(window["first"] or post.posted_at, post.posted_at), max(window["last"] or post.posted_at, post.posted_at)


# A bedroom count written as a number: «۲ خوابه», «دو اتاق», 2 bed, 3BR, 2-Zimmer.
_ROOM_COUNT = re.compile(
    r"(?<![\w؀-ۿ])(?:\d+|یک|دو|سه|چهار|پنج|one|two|three|four)\s*[-‌]?\s*(?:خواب|اتاق|bed|br(?![a-z])|bd(?![a-z])|room|zi)",
    re.IGNORECASE,
)
_LIVING = re.compile(r"سالن|پذیرایی|هال(?![\w؀-ۿ])")
_ONE_BEDROOM = re.compile(r"اتاق[‌ ]?خواب(?![‌ ]?(?:ها|های)|\s*\d)")


def bedrooms_written(text: str, rooms: Decimal | None) -> Decimal | None:
    """One bedroom when the post lists a living room and «اتاق خواب» with no count, whatever the model read: a
    «سالن و اتاق خواب» is not 2 bedrooms (audit 2026-11-10 #324, rule 50)."""
    text = (text or "").translate(_FA_DIGITS)
    if rooms is None or rooms <= 1 or _ROOM_COUNT.search(text):
        return rooms
    if _LIVING.search(text) and _ONE_BEDROOM.search(text):
        return Decimal("1")
    return rooms


# A Quebec size «4½», «4 1/2», «۴ و نیم» counts every room (kitchen, living room, bath as the half): bedrooms are
# N - 2, and a 1½ or 2½ has no separate bedroom (audit 2026-11-11 13:17 #355, rule 67: «آپارتمان ۲½» was stored as
# rooms 2 and «۲.۵ خوابه»).
_QC_SIZE = re.compile(
    r"(?<![\d.,/])([1-9])\s*(?:½|1/2(?!\d)|و\s*نیم(?!\s*(?:متر|ماه|سال|ساعت|هفته|دلار|هزار|میلیون|کیلو|km|کیلومتر|دقیقه)))"
    # «2.5 apartment» / «آپارتمان ۲.۵» written as a Quebec size (a «2.5 bath» is not one).
    r"|(?<![\d.,/])([1-9])[.٫]5(?!\d)(?=\s*(?:apartment|apt|appartement|logement|unit|آپارتمان|اپارتمان|واحد))"
    r"|(?<=آپارتمان\s)([1-9])[.٫]5(?!\d)|(?<=apartment\s)([1-9])[.٫]5(?!\d)",
    re.IGNORECASE,
)
_HALF_BEDS = re.compile(r"\d+(?:\s*[.٫/]\s*\d+|\s*½)?\s*(?:خوابه|خواب)")


def quebec_size(text: str) -> int | None:
    """N of a Quebec «N½» size the post writes, or None."""
    found = _QC_SIZE.search((text or "").translate(_FA_DIGITS))
    return int(next(group for group in found.groups() if group)) if found else None


_BED_WORD = r"(?:خواب|اتاق|bed|bdrms?|bdrs?|br(?![a-z])|bd(?![a-z])|room|zimmer|zi|raum|zkb)"
_BED_NUMBER = r"(?:\d+(?:\s*(?:½|1/2|[.,]5))?|یک|یه|تک|دو|سه|چهار|پنج|شش|one|two|three|four|five|six|ein|zwei|drei|vier)"
# A bedroom count the post writes: «۲ خوابه», «دوخوابه», 2BR, 2 bedrooms, 2-Zimmer, «خواب: ۲», «bedrooms: 2».
_BEDS_WRITTEN = re.compile(
    rf"(?<![\w؀-ۿ]){_BED_NUMBER}\s*[-‌]?\s*{_BED_WORD}|{_BED_WORD}s?\s*[:：=]\s*\d",
    re.IGNORECASE,
)
_BED_WORD_ONLY = re.compile(r"خواب|[اآ]تاق|اطاق|(?<![a-z])(?:bed|bdrm|br|rooms?|zimmer|zi|den)(?![a-z])|bedroom", re.IGNORECASE)
_FA_BEDS = re.compile(
    r"\s*(?:[\d۰-۹]+(?:\s*[.٫/]\s*[\d۰-۹]+|\s*½)?|یک|یه|تک|دو|سه|چهار|پنج|شش)\s*[-‌]?\s*(?:اتاق[\s‌]*)?خواب(?:ه)?(?![\w؀-ۿ])"
)
_EN_BEDS = re.compile(r"(?<![\w½])(?:\d+(?:\.\d+)?|one|two|three|four|five|six)[\s-]*(?:bed(?:room)?s?|br|bd)(?![a-z])[\s-]*", re.IGNORECASE)
_FA_APARTMENT = re.compile(r"آپارتمان(?:\s*[\d۰-۹]+\s*(?:½|1/2|و\s*نیم))?")
_EN_APARTMENT = re.compile(r"(?:\b\d\s*(?:½|1/2)\s*)?\b(?:apartment|apt|flat|unit)\b", re.IGNORECASE)


def strip_bedrooms(summary: str, *, persian: bool) -> str:
    """Summary without any «N خوابه» / «N-bedroom» phrase."""
    if not summary:
        return summary
    out = (_FA_BEDS if persian else _EN_BEDS).sub(" " if persian else "", summary)
    return re.sub(r"[ \t]{2,}", " ", out).strip()


def quebec_rooms(fields: dict, text: str) -> None:
    """In Canada a «N½» is N - 2 bedrooms, never N; 1½ and 2½ have none: a studio with rooms empty, and the summaries
    say «استودیو ۲½» / "2½ studio", never «خوابه» / bedroom (audit 2026-12-18, listing 12273)."""
    size = quebec_size(text) if fields.get("country") == "CA" else None
    if size is None:
        return
    if _ROOM_COUNT.search(_QC_SIZE.sub(" ", (text or "").translate(_FA_DIGITS))):
        # The post writes its bedrooms too («4½, 2 bedrooms»): that count stands.
        return
    beds = size - 2
    fields["rooms"] = Decimal(beds) if beds >= 1 else None
    if beds >= 1:
        if fields.get("summary_fa"):
            fields["summary_fa"] = _HALF_BEDS.sub(f"{size}½", fields["summary_fa"], count=1)
        return
    if fields.get("property_type") in ("apartment", "studio"):
        fields["property_type"] = "studio"
    fa, en = strip_bedrooms(fields.get("summary_fa") or "", persian=True), strip_bedrooms(fields.get("summary_en") or "", persian=False)
    if fa:
        fa = _FA_APARTMENT.sub(f"استودیو {size}½", fa, count=1) if "استودیو" not in fa else fa
        fields["summary_fa"] = fa if "½" in fa else fa.replace("استودیو", f"استودیو {size}½", 1)
    if en:
        en = _EN_APARTMENT.sub(f"{size}½ studio", en, count=1) if "studio" not in en.lower() else en
        fields["summary_en"] = en if "½" in en else re.sub(r"studio", f"{size}½ studio", en, count=1, flags=re.IGNORECASE)


def unwritten_bedrooms(fields: dict, text: str) -> None:
    """Rooms is a bedroom count the post writes, never one the model guessed: no count in the text means rooms empty
    and no «N خوابه» / N-bedroom in the summaries (audit 2026-12-18, listing 12273)."""
    if fields.get("rooms") is None:
        return
    plain = (text or "").translate(_FA_DIGITS).replace("ي", "ی").replace("ك", "ک")
    if fields.get("country") == "CA":
        size = quebec_size(plain)
        if size is not None and size >= 3:
            return
    counted = _QC_SIZE.sub(" ", plain) if fields.get("country") == "CA" else plain
    if _BEDS_WRITTEN.search(counted) or DEN.search(plain) or _BED_WORD_ONLY.search(plain):
        return
    fields["rooms"] = None
    fields["summary_fa"] = strip_bedrooms(fields.get("summary_fa") or "", persian=True)
    fields["summary_en"] = strip_bedrooms(fields.get("summary_en") or "", persian=False)


# «یک اتاق خواب + یک دن», «1 bed + den», «1+1»: the den is never a bedroom (audit 2026-11-12 15:20 #383, rule 65:
# «یک اتاق خواب اصلی + یک دن» was stored as rooms 2 and «۲ خوابه»).
DEN = re.compile(r"(?:\+|و|با)\s*(?:یک\s*|یه\s*|1\s*|a\s+)?(?:دن|den)(?![a-z؀-ۿ])|(?<![\d.])[1-9]\s*\+\s*1(?![\d.])", re.IGNORECASE)
_DEN_BASE = re.compile(
    r"(?<![\w؀-ۿ])(\d|یک|یه|دو|سه|one|two|three)\s*(?:اتاق[\s‌]*خواب(?:ه)?|خوابه|خواب|bed(?:room)?s?|br|bd)(?![a-z])"
    r"|(?<![\d.])([1-9])\s*\+\s*1(?![\d.])",
    re.IGNORECASE,
)
_DEN_WORDS = {"یک": 1, "یه": 1, "دو": 2, "سه": 3, "one": 1, "two": 2, "three": 3}


def has_den(text: str) -> bool:
    return bool(DEN.search((text or "").translate(_FA_DIGITS)))


def den_rooms(fields: dict, text: str) -> None:
    """A den in the post: bedrooms are the base count written before it, never base + 1."""
    text = (text or "").translate(_FA_DIGITS)
    if not DEN.search(text):
        return
    found = _DEN_BASE.search(text)
    if not found:
        return
    word = (found.group(1) or found.group(2) or "").lower()
    base = int(word) if word.isdigit() else _DEN_WORDS.get(word)
    if not base:
        return
    if fields.get("rooms") is not None and Decimal(fields["rooms"]) != Decimal(base):
        fields["rooms"] = Decimal(base)
        if fields.get("summary_fa"):
            fields["summary_fa"] = _HALF_BEDS.sub(f"{base} خوابه با دن", fields["summary_fa"], count=1)


# A spot in the living room of a shared flat («هم‌خانه سالن یک آپارتمان یک خوابه», «اجاره سالن», living room
# share) is let, not the flat: a room-type listing with no bedroom count (audit 2026-11-12 16:18 #392, post 117423).
# A flat that only lists «سالن» as a feature does not match.
LIVING_SPOT = re.compile(
    r"هم[\s‌]*خ(?:ا|و)نه(?:ی)?\s*(?:در\s*)?(?:سالن|هال|پذیرایی)"
    r"|(?:اجاره|کرایه)(?:ی)?\s*(?:سالن|هال|پذیرایی)(?![\w؀-ۿ]*\s*(?:ورزش|ژیم|اجتماع))"
    r"|(?:سالن|هال|پذیرایی)\s*(?:برای|جهت)\s*(?:اجاره|هم[\s‌]*خ(?:ا|و)نه)"
    r"|living[\s-]*room\s*(?:share|for\s+rent|spot|available)|share\s+(?:the|a|my)?\s*living[\s-]*room"
    # A shared studio is a spot too (audit 2026-11-13 00:18 #403, post 118914).
    r"|shared\s+studio|studio\s+share|not\s+a\s+private\s+room|استودیو(?:ی)?\s*مشترک|استدیو(?:ی)?\s*مشترک"
    # «اجاره لیوینگ‌روم به یک خانم» (audit 2026-11-13 16:50, 3307).
    r"|(?:اجاره|کرایه)(?:ی)?\s*(?:لیوینگ|living)|لیوینگ[\s‌]*(?:روم|رووم)?\s*(?:برای|جهت)\s*(?:اجاره|هم[\s‌]*خ(?:ا|و)نه)",
    re.IGNORECASE,
)


def living_spot(text: str) -> bool:
    return bool(LIVING_SPOT.search(text or ""))


def _arabic_letters(text: str) -> str:
    return (text or "").replace("ي", "ی").replace("ك", "ک")


# «سه اتاق مبله ... در یک بیسمنت سه‌اتاقه» with a shared kitchen or bath lets rooms one by one (audit 2026-11-15
# 16:15 #446, rule 58): a room at the room's price, never a 3-bed basement at 750.
SEVERAL_ROOMS_IN_UNIT = re.compile(
    r"(?:دو|سه|چهار|پنج|[2-5۲-۵])\s*(?:تا\s*)?(?:اتاق|اطاق)(?!\s*خواب)[^\n]{0,40}?(?:در|تو|داخل)\s*(?:یک\s*|یه\s*)?(?:بیسمنت|بیس‌منت|زیرزمین|آپارتمان|اپارتمان|خونه|خانه|واحد)"
    r"|(?:اتاق|اطاق)(?:‌|\s)?های\s+(?:بیسمنت|بیس‌منت|زیرزمین)"
)
SHARED_ROOMS_PART = re.compile(
    r"(?:آشپزخانه|آشپزخونه|حمام|حموم|سرویس|لاندری|kitchen|bath(?:room)?)[^\n]{0,50}(?:مشترک|shared)|(?:shared|مشترک)\s+(?:kitchen|bath|آشپزخانه|حمام)",
    re.IGNORECASE,
)


def rooms_let_in_unit(fields: dict, text: str) -> None:
    from outreach.housing import WHOLE_UNIT_OPTION

    text = _arabic_letters(text)
    if fields.get("property_type") not in ("basement", "apartment", "house"):
        return
    if WHOLE_UNIT_OPTION.search(text):
        return
    if SEVERAL_ROOMS_IN_UNIT.search(text) and SHARED_ROOMS_PART.search(text):
        fields["property_type"] = "room"
        fields["rooms"] = None
    elif fields["property_type"] == "basement" and ROOM_IN_BASEMENT.search(text):
        # «اجاره يك اتاق در بيسمنت»: one room of the basement is let (audit 2026-11-15 21:20 #455, 7877; the post wrote
        # Arabic ي and ك, which the guard never matched).
        fields["property_type"] = "room"
        fields["rooms"] = None


_PARKING = r"(?:پارکین[گک]|پارگین[گک]|parking)"
_AMOUNT = r"\$?\s*(\d{1,2},?\d{3}|\d{3,4})"
NO_PARKING_PRICE = re.compile(rf"(?:بدون|without|no)\s*{_PARKING}\s*[:：\-]?\s*{_AMOUNT}", re.IGNORECASE)
WITH_PARKING_PRICE = re.compile(rf"(?<!بدون)(?<!بدون\s)(?:همراه\s*با|با|with)\s*{_PARKING}\s*[:：\-]?\s*{_AMOUNT}", re.IGNORECASE)


# «اجاره ماهانه: ۱۹۵۰ دلار ... میانگین اجاره شما ... ماهی ۱۵۶۰ دلار درمیاد»: the rent is the stated monthly one; the
# average after a free month is not (audit 2026-11-16 16:15 #472, 7347).
STATED_RENT = re.compile(r"(?:اجاره|رنت|rent)\s*(?:ی\s*)?(?:ماهانه|ماهیانه|ماهی|monthly)\s*[:：]?\s*\$?\s*(\d{1,2},?\d{3}|\d{3,4})", re.IGNORECASE)
EFFECTIVE_RENT = re.compile(r"(?:میانگین|عملاً|عملا|effective|average)[^\n]{0,80}?(\d{1,2},?\d{3}|\d{3,4})", re.IGNORECASE)
FREE_MONTH = re.compile(r"(?:یک|یه|۱|1)\s*ماه\s*(?:اجاره\s*)?رایگان|ماه\s*رایگان|اجاره\s*(?:ی\s*)?ماه\s*\S+\s*رو\s*من\s*(?:پرداخت|میدم|می‌دم)|free\s+(?:first\s+)?month|first\s+month\s+free", re.IGNORECASE)


def stated_rent(fields: dict, text: str) -> None:
    clean = _arabic_letters(text).translate(_FA_DIGITS)
    stated, effective = STATED_RENT.search(clean), EFFECTIVE_RENT.search(clean)
    flags = dict(fields.get("flags") or {})
    if FREE_MONTH.search(clean):
        flags["free_month"] = True
    if stated and effective and fields.get("price_amount") is not None:
        rent, average = int(stated.group(1).replace(",", "")), int(effective.group(1).replace(",", ""))
        if rent != average and int(fields["price_amount"]) == average:
            fields["price_amount"] = rent
            flags["effective_price"] = average
    if flags:
        fields["flags"] = flags


# A price said to be a month, a week or a night: then it is not a total for the stay.
PER_PERIOD = re.compile(
    r"ماهانه|ماهیانه|ماهی\s|در\s*ماه|هر\s*ماه|/\s*ماه|هفته‌ای|هفته\s*ای|هر\s*هفته|شبی|هر\s*شب|monthly|per\s*month|/\s*month|a\s*month|pro\s*monat|monatlich|/\s*monat|weekly|per\s*week|nightly|per\s*night",
    re.IGNORECASE,
)
SHORT_STAY_DAYS = 28


def short_stay_price(fields: dict, text: str) -> None:
    """«۱ تا ۱۵ دسامبر (۲ هفته) / ۳۰۰ یورو» is 300 for the whole stay, never 300 a month (audit 2026-11-17 14:16,
    listing 8109). A fixed stay under four weeks with a «month» price and no per-period word is kept as a week price,
    and the total and the days go in flags so a reply says «۳۰۰ یورو برای دو هفته»."""
    start, end, amount = fields.get("available_from"), fields.get("available_to"), fields.get("price_amount")
    if fields.get("kind") != ListingKind.OFFER or not (start and end and amount) or fields.get("price_period") not in ("", PricePeriod.MONTH):
        return
    days = (end - start).days + 1
    if not 1 <= days < SHORT_STAY_DAYS or PER_PERIOD.search(_arabic_letters(text or "")):
        return
    weeks = Decimal(days) / Decimal(7)
    fields["price_amount"] = (Decimal(amount) / max(weeks, Decimal(1))).quantize(Decimal("1"))
    fields["price_period"] = PricePeriod.WEEK
    fields["flags"] = {**(fields.get("flags") or {}), "stay_total": int(amount), "stay_days": days}


# «اجاره: توافقی», «قابل مذاکره», «VB»: no number was given, and none is made up (audit 2026-11-16 16:15 #473, 7029 at 650).
NEGOTIABLE = re.compile(r"توافقی|قابل\s*(?:مذاکره|توافق)|(?<![a-z])vb(?![a-z])|verhandlungsbasis|negotiable|(?<![a-z])obo(?![a-z])", re.IGNORECASE)


def negotiable_price(fields: dict, text: str) -> None:
    if fields.get("price_amount") is None:
        return
    clean = _arabic_letters(text).translate(_FA_DIGITS)
    if not NEGOTIABLE.search(clean):
        return
    amount = int(fields["price_amount"])
    digits = re.sub(r"(?<=\d)[,.\s](?=\d{3}(?!\d))", "", clean)
    if re.search(rf"(?<!\d){amount}(?!\d)", digits):
        return
    fields["price_amount"] = None
    flags = dict(fields.get("flags") or {})
    flags["price_missing"] = True
    flags["price_negotiable"] = True
    fields["flags"] = flags


def renewable_lease(fields: dict, text: str) -> None:
    """A lease transfer that can be renewed is not temporary (audit 2026-11-17 00:15 #483, listing 8041)."""
    from outreach.housing import LONGER_STAY

    if fields.get("rental_mode") != "lease_transfer" or not LONGER_STAY.search(_arabic_letters(text).casefold()):
        return
    flags = dict(fields.get("flags") or {})
    if flags.get("temporary"):
        flags["temporary"] = False
        fields["flags"] = flags


def parking_price(fields: dict, text: str) -> None:
    """«بدون پارکینگ: ۸۵۰ / همراه با پارکینگ: ۹۰۰»: the rent is the price without parking, parking is an extra kept in
    flags, so a seeker with a cap of 850 still finds it (audit 2026-11-15 21:20 #455, 7877 was stored at 900)."""
    clean = _arabic_letters(text).translate(_FA_DIGITS)
    base, extra = NO_PARKING_PRICE.search(clean), WITH_PARKING_PRICE.search(clean)
    if not base or not extra:
        return
    low, high = int(base.group(1).replace(",", "")), int(extra.group(1).replace(",", ""))
    if not low < high or fields.get("price_amount") is None or int(fields["price_amount"]) != high:
        return
    fields["price_amount"] = low
    flags = dict(fields.get("flags") or {})
    flags["parking"] = True
    flags["parking_extra"] = high - low
    fields["flags"] = flags


# A Jobcenter seeker with no amount («جاب سنتری هستیم», #444); «جواب سنتر» is how some type it.
JOBCENTER_WORD = re.compile(r"جاب\s*‌?سنتر|جابسنتر|جواب\s*‌?سنتر|jobcenter|job\s*center", re.IGNORECASE)
# «تا برج هفت میخوام بیام کلن»: a move month, which is not today (audit 2026-11-15 16:15 #444).
MOVE_MONTH = re.compile(r"برج\s*(?:\d{1,2}|[۰-۹]{1,2}|یک|دو|سه|چهار|پنج|شش|هفت|هشت|نه|ده|یازده|دوازده)(?![آ-ی\d])")


# A seeker who names the place they want is never stored as «other» (audit 2026-11-16 12:20 #461, 7935: «سوئیت یا
# آپارتمان مستقل و مبله» was type other, so a later seeker link dropped the type). The first type in this list that the post names wins.
WANTED_TYPE_WORDS = (
    ("basement", re.compile(r"بیسمنت|بیس‌منت|زیرزمین|(?<![a-z])basement", re.IGNORECASE)),
    ("apartment", re.compile(r"آپارتمان|اپارتمان|آپارتمانی|یک\s*خوابه|یکخوابه|دو\s*خوابه|دوخوابه|(?<![a-z])apartment|wohnung|(?<![a-z])condo|کاندو", re.IGNORECASE)),
    ("studio", re.compile(r"استودیو|استدیو|سوئیت|سوییت|(?<![a-z])studio|(?<![a-z])suite|bachelor|بچلر|einzimmer|1-zimmer", re.IGNORECASE)),
    # «جای خواب», «یه تخت»: a place to sleep is a room to a seeker (audit 2026-11-16 15:16 #464, 7953).
    ("room", re.compile(r"(?<![آ-ی])(?:اتاق|اطاق)(?!\s*خواب)|جای\s*خواب|(?<![آ-ی])تخت(?!\s*(?:خواب|دونفره|دو\s*نفره))|(?<![a-z])bed(?:space)?(?![a-z])|schlafplatz|(?<![a-z])room(?![a-z])|(?<![a-z])wg(?![a-z])|zimmer\s+in", re.IGNORECASE)),
    ("house", re.compile(r"(?<![آ-ی])(?:خانه|خونه)\s*(?:ویلایی|مستقل)|(?<![a-z])house(?![a-z])|townhouse|تاون\s*هاوس", re.IGNORECASE)),
)


def wanted_type(fields: dict, text: str, kind: str) -> None:
    if kind != ListingKind.WANTED or fields.get("property_type") not in (None, "", PropertyType.OTHER):
        return
    clean = _arabic_letters(text)
    found = [(match.start(), name) for name, pattern in WANTED_TYPE_WORDS for match in [pattern.search(clean)] if match]
    if found:
        fields["property_type"] = found[0][1]


# «خانه یا اتاق», «خونه یا یه اتاق»: a whole home or a room (audit 2026-12-02 21:20, conv 117, post of listing 10098).
WHOLE_HOME_WORD = re.compile(r"(?<![آ-ی‌])(?<!در\s)(?<!تو\s)(?<!توی\s)(?:خانه|خونه|واحد)(?!‌?ی?\s*(?:مشترک|اشتراکی))|آپارتمان|اپارتمان|استودیو|استدیو|(?<![a-z])(?:apartment|studio|wohnung)(?![a-z])", re.IGNORECASE)


def wanted_types_both(fields: dict, text: str, kind: str) -> None:
    """A wanted post that names a whole home and a room keeps both types, so the alert is never narrowed to one."""
    if kind != ListingKind.WANTED:
        return
    clean = _arabic_letters(text or "")
    room = dict(WANTED_TYPE_WORDS)["room"].search(clean)
    if not (room and WHOLE_HOME_WORD.search(WANTED_TYPE_WORDS[3][1].sub(" ", clean))):
        return
    flags = dict(fields.get("flags") or {})
    flags["wanted_types"] = sorted(set(flags.get("wanted_types") or []) | {"room", "studio", "apartment"})
    fields["flags"] = flags


def seeker_facts(fields: dict, post: HomePost, kind: str) -> None:
    if kind != ListingKind.WANTED:
        return
    text = _arabic_letters(post.text)
    flags = dict(fields.get("flags") or {})
    if JOBCENTER_WORD.search(text):
        flags["jobcenter"] = True
    month = MOVE_MONTH.search(text)
    if month:
        flags["move_month_text"] = month.group(0)
        if post.posted_at and fields.get("available_from") in (None, post.posted_at.date()):
            # The model put the post's day: the month they wrote is kept as text, never guessed as a date.
            fields["available_from"] = None
    fields["flags"] = flags


def living_room_spot(fields: dict, text: str) -> None:
    if not living_spot(text):
        return
    fields["property_type"] = "room"
    fields["rooms"] = None
    fields["flags"] = {**(fields.get("flags") or {}), "living_room": True}


# «اتاق برای دو هفته ... کسی سراغ داره؟», «کسی اتاق داره؟», «موجود دارید؟»: a housing word, then someone asked if
# anyone has one. A post like that wants, never offers (audit 2026-11-12 20:16 #398, post 118229). A post with a
# price (a number of three digits or more) is left to the model.
_ASK_HOUSING = r"(?:اتاق|خونه|خانه|آپارتمان|سوئیت|سوییت|استودیو|استدیو|واحد|بیسمنت|جا(?:یی)?)"
SEEKS_HOUSING = re.compile(
    _ASK_HOUSING + r"[^\n؟?]{0,80}?(?:(?:کسی|کسیو|کسیرو)\s*)?(?:سراغ\s*دار(?:ه|ید|ین|ن)|کسی\s*دار(?:ه|ید|ین)|موجود\s*دار(?:ید|ین|ه))\s*[؟?]?"
    r"|(?:کسی|کسیو)\s*" + _ASK_HOUSING + r"\s*(?:سراغ\s*)?دار(?:ه|ید|ین)\s*[؟?]"
    # «کسی همخونه خانم نیاز نداره؟» offers herself as a flatmate: she wants a room (audit 2026-11-13 18:20 #422).
    r"|کسی\s*(?:هم[\s‌]*خ(?:و|ا)نه|هم[\s‌]*اتاقی)[^\n؟?]{0,30}?نیاز\s*ندار(?:ه|ید|ین)"
    # «نیازمند اتاق», «دنبال یه خونه هستم», «یه اتاق لازم دارم» (audit 2026-11-15 15:20).
    r"|(?:نیازمند|دنبال)\s*(?:یک\s*|یه\s*)?" + _ASK_HOUSING
    + r"|" + _ASK_HOUSING + r"[^\n؟?]{0,30}?لازم\s*دار(?:م|یم)",
)


_BIG_NUMBER = re.compile(r"\d[\d,.٬]{2,}")


def _numbers(text: str) -> set[str]:
    clean = (text or "").translate(_FA_DIGITS)
    found = set()
    for raw in _BIG_NUMBER.findall(clean):
        digits = re.sub(r"[,.٬]", "", raw)
        if len(digits) >= 3:
            found.add(digits.lstrip("0") or "0")
    return found


def summary_numbers(fields: dict, text: str, notes: list[str]) -> None:
    """Every number of three digits or more in the summary is one the post writes (audit 2026-11-12 20:16, 7459:
    «اجاره 21205 دلار» for a post that says $2,125). One wrong number that should be the rent is replaced by it;
    anything else drops the summary, and the listing gets a fresh one at the next review."""
    summary = fields.get("summary_fa") or ""
    if not summary:
        return
    post = _numbers(text)
    # A number the post writes in words («تا هزار یورو») is the parsed field, so the parsed fields count too.
    for name in ("price_amount", "price_max", "size_m2", "deposit_amount"):
        value = fields.get(name)
        if value:
            post.add(str(int(value)))
    wrong = [number for number in _numbers(summary) if number not in post]
    if not wrong:
        return
    amount = fields.get("price_amount")
    rent = str(int(amount)) if amount else ""
    if len(wrong) == 1 and rent and rent in post:
        fixed = re.sub(r"\d[\d,.٬]*", lambda m: rent if re.sub(r"[,.٬]", "", m.group(0).translate(_FA_DIGITS)) == wrong[0] else m.group(0), summary.translate(_FA_DIGITS))
        if wrong[0] not in _numbers(fixed):
            fields["summary_fa"] = fixed
            notes.append(f"summary number {wrong[0]} not in post: set to {rent}")
            return
    fields["summary_fa"] = ""
    notes.append(f"summary numbers not in post: {', '.join(sorted(wrong))}")


BASEMENT_WORD = re.compile(r"بیسمنت|بیس‌منت|زیرزمین|(?<![a-z])basement(?![a-z])", re.IGNORECASE)
# «یک انباری در زیرزمین», «Keller», «storage in the basement»: an extra, not where the unit is (audit 2026-11-13 18:20,
# 7603: a ground-floor 1-bed was stored as a basement).
BASEMENT_EXTRA = re.compile(
    r"(?:انباری|انبار|کمد|لاکر|locker|storage|keller|parking|پارکینگ|لاندری|laundry)[^\n]{0,20}(?:در|تو|داخل|in\s+the|im)?\s*(?:بیسمنت|بیس‌منت|زیرزمین|basement|keller)"
    r"|(?:بیسمنت|زیرزمین|basement)[^\n]{0,15}(?:انباری|انبار|storage|parking|پارکینگ|لاندری|laundry)",
    re.IGNORECASE,
)
# «اتاق در بیسمنت»: a room in it is let, not the basement.
ROOM_IN_BASEMENT = re.compile(r"اتاق\s*(?:در|تو|داخل)\s*(?:یک\s*|یه\s*)?(?:بیسمنت|بیس‌منت|زیرزمین)|room\s+in\s+(?:a\s+|the\s+)?basement", re.IGNORECASE)


# A sale, not a rental: a price of six figures or more written with a thousands separator («۹۵۰,۰۰۰») next to a sale
# word (audit 2026-11-13 07:20, 6816 post 104129: «قیمت: ۹۵۰,۰۰۰ دلار» by a realtor was stored as 950 a month).
_SALE_PRICE = re.compile(r"(?<![\d,])(?:\d{3},\d{3}|\d{1,2},\d{3},\d{3})(?![\d,])")
_SALE_WORD = re.compile(
    r"realtor|ریلتور|مشاور املاک|برای سرمایه|سرمایه[‌ ]?گذاری|(?<![آ-ی])فروش(?![آ-ی])|for\s+sale|بازدید خصوصی|brokerage|realty|قیمت فروش|zu\s+verkaufen|kaufpreis",
    re.IGNORECASE,
)


def for_sale(text: str) -> bool:
    clean = (text or "").translate(_FA_DIGITS).replace("٬", ",")
    return any(int(m.group(0).replace(",", "")) >= 100000 for m in _SALE_PRICE.finditer(clean)) and bool(_SALE_WORD.search(clean))


# A parking spot or a storage unit with no room or home named (audit 2026-11-15 15:20, post 125384: «نیازمند پارگینک
# برای اجاره کوتاه مدت» was stored as a Montreal offer and queued «آگهی خونه‌تون»).
PARKING_WORD = re.compile(r"پارکینگ|پارگینگ|پارگینک|پارکینک|parking|stellplatz|garage|garaje|tiefgarage|انباری|storage|locker", re.IGNORECASE)
HOME_WORD = re.compile(
    r"اتاق|اطاق|خونه|خانه|آپارتمان|اپارتمان|واحد|سوئیت|سوییت|استودیو|استدیو|بیسمنت|بیس‌منت|زیرزمین|کاندو|تاون|یونیت|بچلر|هم[\s‌]*خ(?:و|ا)نه|"
    r"(?<![a-z])(?:room|rooms|apartment|apt|studio|basement|condo|house|home|unit|suite|bachelor|flat|wohnung|zimmer|wg)(?![a-z])",
    re.IGNORECASE,
)


def parking_only(text: str) -> bool:
    return bool(PARKING_WORD.search(text or "")) and not HOME_WORD.search(text or "")


# Commercial space: an office, a shop, a work hall (audit 2026-11-17 08:15 #489, post 132000: «اجاره دو اتاق در یک آفیس
# ۱۱۰ متری» was stored as a 2-bed apartment). «اتاق کار» and «home office» are features of a home, never this.
COMMERCIAL_WORD = re.compile(
    r"واحد\s*(?:های\s*)?تجاری|ملک\s*تجاری|(?<![آ-ی])(?:آفیس|افیس|مغازه|دفتر(?:\s*کار)?|سالن\s*کار|کارگاه)(?![آ-ی])"
    r"|(?<![a-z])(?:office|offices|commercial|retail|storefront|büro|buero|gewerbe(?:fläche|raum)?|laden(?:fläche|lokal)?)(?![a-z])",
    re.IGNORECASE,
)
HOME_OFFICE = re.compile(r"home\s*office|اتاق\s*کار|homeoffice|arbeitszimmer", re.IGNORECASE)
ROOM_IN_COMMERCIAL = re.compile(
    r"(?:اتاق|اطاق)(?:‌|\s)*(?:ها|های)?[^\n]{0,15}?(?:در|تو|توی|داخل)\s*(?:یک|یه)?\s*(?:آفیس|افیس|دفتر|مغازه|واحد\s*تجاری)"
    r"|(?<![a-z])rooms?\s+in\s+(?:an?\s+|the\s+)?office",
    re.IGNORECASE,
)


def commercial_only(text: str) -> bool:
    """The post lets an office, a shop or rooms in one, and nothing it names is a home."""
    clean = HOME_OFFICE.sub(" ", _arabic_letters(text).casefold())
    if not COMMERCIAL_WORD.search(clean):
        return False
    rest = COMMERCIAL_WORD.sub(" ", ROOM_IN_COMMERCIAL.sub(" ", clean))
    return not HOME_WORD.search(rest)


def seeks_housing(text: str) -> bool:
    text = (text or "").translate(_FA_DIGITS)
    return bool(SEEKS_HOUSING.search(text)) and not re.search(r"\d{3,}", text.replace(",", "").replace(".", ""))


# Shared groups file every post under one city (almankoln, KoelnDuesseldorf: Cologne). A city the post names wins
# over the group's (audit 2026-11-10 #328, rule 52: «استودیو ... دوسلدورف Friedrichstadt» stored as Cologne).
# Latin «essen» is a German verb and Persian «بن» a word, so neither counts.
NAMED_CITIES = {
    "Cologne": {
        "Dusseldorf": ("dusseldorf", "düsseldorf", "duesseldorf", "دوسلدورف", "دوسلدرف", "دوسلدوف"),
        "Bonn": ("bonn", "بون"),
        "Leverkusen": ("leverkusen", "لورکوزن"),
        "Aachen": ("aachen", "آخن"),
        "Essen": ("اسن",),
        "Dortmund": ("dortmund", "دورتموند"),
        "Bochum": ("bochum", "بوخوم"),
        "Wuppertal": ("wuppertal", "ووپرتال", "وپرتال"),
        "Duisburg": ("duisburg", "دویسبورگ", "دوئیسبورگ"),
        "Neuss": ("neuss",),
    },
}
_OWN_NAMES = {"Cologne": ("cologne", "köln", "koeln", "koln", "کلن", "کلون")}
_HASHTAG = re.compile(r"#\S+|^.*🏙.*$", re.MULTILINE)


def _says(text: str, words: tuple[str, ...]) -> bool:
    return any(re.search(rf"(?<!\w){re.escape(word)}(?!\w)", text) for word in words)


def named_city(text: str, city: str, default_city: str, notes: list[str]) -> str:
    """The city an offer's text names when the group's default city was stored: one other city and not the group's
    own wins; more than one, or both, holds for an admin. Hashtags and the group's «🏙 شهر:» footer do not count."""
    others = NAMED_CITIES.get(default_city)
    if not others or city != default_city:
        return city
    body = _HASHTAG.sub(" ", (text or "")).casefold()
    named = sorted(name for name, words in others.items() if _says(body, words))
    if not named:
        return city
    if len(named) == 1 and not _says(body, _OWN_NAMES.get(default_city, ())):
        return named[0]
    notes.append(f"post names {', '.join(named)} but stored {city}")
    return city


def normalize_listing(post: HomePost, data: dict) -> tuple[dict | None, list[str]]:
    """Return clean model fields plus review notes, or (None, []) when unusable."""
    source = post.source
    notes: list[str] = []
    kind = _choice(data.get("kind"), ListingKind)
    if not kind:
        return None, []
    if kind == ListingKind.OFFER and for_sale(post.text):
        # Sold, not let: never a rental listing.
        return None, []
    if parking_only(post.text) or commercial_only(post.text):
        # A parking spot or storage, wanted or offered, is not a home (audit 2026-11-15 15:20, post 125384).
        return None, []
    if kind == ListingKind.OFFER and seeks_housing(post.text):
        # «... کسی سراغ داره؟» asks for a place (audit 2026-11-12 20:16, post 118229).
        kind = ListingKind.WANTED
        notes.append("asks for a place: wanted")
    property_type = _choice(data.get("property_type"), PropertyType) or PropertyType.OTHER
    rental_mode = _choice(data.get("rental_mode"), RentalMode) or LEGACY_MODES.get(str(data.get("property_type") or "")) or RentalMode.UNKNOWN

    country = _country(data.get("country")) or source.country
    city, area, country = clean_city(clean_place(_clean(data.get("city"), 64)), clean_place(unglue_postcode(_clean(data.get("area"), 96))), country, source.default_city)
    if not city and not area:
        return None, []
    region = _region(data.get("region")) or (source.default_region if country == source.country else "")
    if country != source.country:
        notes.append(f"country {country} differs from source {source.country}")
    if kind == ListingKind.OFFER:
        city = named_city(post.text, city, source.default_city, notes)

    period = _choice(data.get("price_period"), PricePeriod) or PricePeriod.MONTH
    amount = _money(data.get("price_amount"))
    price_max = _money(data.get("price_max"))
    currency = _currency(data.get("price_currency")) or source.default_currency
    if currency != source.default_currency:
        notes.append(f"currency {currency} differs from source default {source.default_currency}")
    for value, label in ((amount, "price"), (price_max, "budget")):
        if value is not None and period == PricePeriod.MONTH and currency in MONTHLY_RANGE:
            low, high = MONTHLY_RANGE[currency]
            if not (low <= value <= high):
                notes.append(f"{label} {value} {currency} outside {low}-{high}")

    deposit_amount = _money(data.get("deposit_amount"))
    deposit_months = _decimal(data.get("deposit_months"), maximum=Decimal("12"))
    if deposit_amount is not None and deposit_months is not None:
        deposit_months = None
        notes.append("deposit given as amount and months; kept the amount")

    size_m2 = _decimal(data.get("size_m2"), maximum=Decimal("2000"))
    if size_m2 is None:
        sqft = _decimal(data.get("size_sqft"), maximum=Decimal("20000"))
        if sqft is not None:
            size_m2 = (sqft * SQFT_TO_M2).quantize(Decimal("0.1"))

    available_from = _iso_date(data.get("available_from"))
    available_to = _iso_date(data.get("available_to"))
    if available_from and available_to and available_to < available_from:
        available_to = None
        notes.append("end date before start date")
    available_from, available_to = _next_year(post, available_from, available_to, notes)
    if available_from and post.posted_at and available_from < post.posted_at.date() - timedelta(days=365):
        available_from = None
        notes.append("start date more than a year before the post")

    confidence = _confidence(data.get("confidence"))
    overall = confidence.get("overall")
    if overall is not None and overall < REVIEW_CONFIDENCE_MIN:
        notes.append(f"low confidence {overall:.2f}")

    contact_tg = _clean(str(data.get("contact_telegram") or "").lstrip("@"), 64)
    if contact_tg.lower() == source.username.lower():
        contact_tg = ""
    # A crawled post's contact must be in its text. Who posted it comes from Telegram, on the post, never from here.
    if contact_tg and not source.username.startswith("app_") and not handle_in_text(contact_tg, post.text):
        contact_tg = ""
    if not contact_tg:
        contact_tg = first_handle(post.text, exclude=source.username)
    contact_phone = _phone(data.get("contact_phone"), country) or _first_phone(post.text, country)

    flags = _flags(data.get("flags"))
    if kind == ListingKind.OFFER and amount is None:
        flags["price_missing"] = True  # normal for «پیام بدید» posts: shown as "ask for price", not queued
    warning = _deposit_warning(region, flags, deposit_amount, deposit_months)
    if warning:
        flags["deposit_warning"] = warning

    lister = _choice(data.get("lister_type"), ListerType) or ListerType.UNKNOWN
    if kind == ListingKind.WANTED:
        lister = ListerType.UNKNOWN
    elif source.is_agency:
        lister = ListerType.AGENT
    elif _repeat_poster(post):
        lister = ListerType.AGENT
        flags["repeat_poster"] = True

    gender = _choice(data.get("roommate_gender"), RoommateGender) or RoommateGender.ANY
    if property_type not in {PropertyType.ROOM, PropertyType.BASEMENT} and rental_mode not in {RentalMode.SUBLET, RentalMode.SHORT_TERM}:
        gender = RoommateGender.ANY if gender != RoommateGender.COUPLE else gender

    fields = {
        "kind": kind,
        "property_type": property_type,
        "rental_mode": rental_mode,
        "country": country,
        "region": region,
        "city": city,
        "area": area,
        "price_amount": amount,
        "price_max": price_max,
        "price_currency": currency,
        "price_period": period,
        "price_basis": _choice(data.get("price_basis"), PriceBasis) or PriceBasis.UNKNOWN,
        "deposit_amount": deposit_amount,
        "deposit_months": deposit_months,
        "size_m2": size_m2,
        "rooms": bedrooms_written(post.text, _decimal(data.get("rooms"), maximum=Decimal("20"))),
        "furnished": _choice(data.get("furnished"), Furnished) or Furnished.UNKNOWN,
        "registration": _choice(data.get("registration"), Tri) or Tri.UNKNOWN,
        "bills_included": _choice(data.get("bills_included"), Tri) or Tri.UNKNOWN,
        "available_from": available_from,
        "available_to": available_to,
        "min_term_months": _small_int(data.get("min_term_months"), maximum=60),
        "roommate_gender": gender,
        "occupants_wanted": _small_int(data.get("occupants_wanted"), maximum=10),
        "lister_type": lister,
        "contact_telegram": contact_tg,
        "contact_phone": contact_phone,
        "summary_fa": _summary(data.get("summary_fa")),
        "summary_en": _summary(data.get("summary_en")),
        "flags": flags,
        "confidence": confidence,
        "dedup_key": post.text_key or text_key(post.text),
    }
    quebec_rooms(fields, post.text)
    den_rooms(fields, post.text)
    unwritten_bedrooms(fields, post.text)
    living_room_spot(fields, post.text)
    rooms_let_in_unit(fields, post.text)
    parking_price(fields, post.text)
    renewable_lease(fields, post.text)
    stated_rent(fields, post.text)
    negotiable_price(fields, post.text)
    short_stay_price(fields, post.text)
    seeker_facts(fields, post, kind)
    wanted_type(fields, post.text, kind)
    wanted_types_both(fields, post.text, kind)
    if (
        fields.get("property_type") == "apartment"
        and BASEMENT_WORD.search(BASEMENT_EXTRA.sub(" ", post.text or ""))
        and not ROOM_IN_BASEMENT.search(_arabic_letters(post.text))
    ):
        # «بیسمنت یکخوابه مستقل» is a basement, whatever else it says (audit 2026-11-13 06:16, 7525, rules 43/58).
        fields["property_type"] = "basement"
    summary_numbers(fields, post.text, notes)
    if (
        fields.get("country") == "CA"
        and fields.get("property_type") in ("apartment", "house")
        and (fields.get("rooms") or 0) >= 2
        and fields.get("price_amount")
        and fields["price_amount"] < 1000
        and fields.get("price_period", "month") in ("", "month")
    ):
        # A 2-bed flat under 1000 a month in Canada is a misread price, a sale, or a room: a person looks first.
        notes.append("2+ bed under 1000/month")
    if not fields["summary_fa"]:
        notes.append("no summary")
    return fields, notes


def _deposit_warning(region: str, flags: dict, amount, months) -> str:
    """Rules a seeker should know about. Shown as a label, never used to hide the listing."""
    if region == "ON" and flags.get("damage_deposit"):
        return "Ontario allows only a last-month deposit, not a damage deposit"
    if region == "QC" and (flags.get("damage_deposit") or amount is not None or months is not None):
        return "Quebec landlords cannot ask for a deposit"
    return ""


def _repeat_poster(post: HomePost) -> bool:
    """A sender who keeps posting is almost always an agent or a bumping landlord."""
    if not post.author_id:
        return False
    since = post.posted_at - timedelta(days=30)
    posts = HomePost.objects.filter(
        author_id=post.author_id, source__country=post.source.country, posted_at__gte=since, posted_at__lte=post.posted_at
    )
    if posts.count() >= REPEAT_POSTER_TOTAL:
        return True
    return posts.filter(status=PostStatus.ACCEPTED).count() >= REPEAT_POSTER_LISTINGS


def link_duplicate(listing: HomeListing) -> None:
    """Merge a listing with an earlier one that has the same wording, or the same contact, city and price."""
    base = HomeListing.objects.exclude(pk=listing.pk).exclude(status=ListingStatus.DUPLICATE).filter(country=listing.country)
    match = None
    if listing.dedup_key:
        match = _same_text_listing(listing, base.filter(dedup_key=listing.dedup_key).order_by("first_seen"))
    if match is None and listing.price_amount is not None and (listing.contact_telegram or listing.contact_phone):
        low = listing.price_amount * Decimal("0.95")
        high = listing.price_amount * Decimal("1.05")
        same_person = base.filter(
            kind=listing.kind,
            city=listing.city,
            property_type=listing.property_type,
            price_amount__gte=low,
            price_amount__lte=high,
        )
        if listing.contact_telegram:
            match = same_person.filter(contact_telegram__iexact=listing.contact_telegram).order_by("first_seen").first()
        if match is None and listing.contact_phone:
            match = same_person.filter(contact_phone=listing.contact_phone).order_by("first_seen").first()
    if match is not None:
        merge_listings(listing, match)
        return
    copy = same_poster_copy(listing)
    if copy is not None:
        keep, drop = keeper(listing, copy)
        merge_into(keep, drop)


SAME_POSTER_DAYS = 14
SAME_POSTER_RATIO = 0.85


def _plain_text(text: str) -> str:
    return re.sub(r"[\W_]+", " ", (text or "").casefold()).strip()


def same_poster_copy(listing: HomeListing) -> HomeListing | None:
    """The same person's live offer of the same place, posted again within 14 days with near-identical words: one
    house, not three (audit 2026-11-10 17:15, User030X: 6920, 6923, 7048 all Eichwalde)."""
    import difflib

    from home.contact_text import unglue_postcode

    post = listing.post
    if listing.kind != ListingKind.OFFER or not post.author_id or listing.status != ListingStatus.ACTIVE:
        return None
    area = _plain_text(unglue_postcode(listing.area))
    mine = _plain_text(post.text)
    if len(mine) < 40:
        return None
    since = post.posted_at - timedelta(days=SAME_POSTER_DAYS)
    until = post.posted_at + timedelta(days=SAME_POSTER_DAYS)
    others = (
        HomeListing.objects.exclude(pk=listing.pk)
        .filter(kind=ListingKind.OFFER, status=ListingStatus.ACTIVE, country=listing.country, city=listing.city, post__author_id=post.author_id)
        .filter(post__posted_at__gte=since, post__posted_at__lte=until)
        .select_related("post")
        .order_by("-post__posted_at")[:10]
    )
    for other in others:
        their_area = _plain_text(unglue_postcode(other.area))
        if area and their_area and area != their_area:
            continue
        # An agent's template for two units differs in type, price or rooms: those stay apart.
        if other.property_type != listing.property_type:
            continue
        if any(getattr(other, name) is not None and getattr(listing, name) is not None and getattr(other, name) != getattr(listing, name) for name in ("price_amount", "rooms", "size_m2")):
            continue
        if difflib.SequenceMatcher(None, mine, _plain_text(other.post.text)).ratio() >= SAME_POSTER_RATIO:
            return other
    return None


def keeper(left: HomeListing, right: HomeListing) -> tuple[HomeListing, HomeListing]:
    """The one we wrote to its poster about stays (its link is in their chat), else the newest. (keep, drop)."""
    from outreach.models import OutreachMessage

    messaged = set(OutreachMessage.objects.filter(listing_id__in=(left.pk, right.pk)).values_list("listing_id", flat=True))
    if len(messaged) == 1:
        return (left, right) if left.pk in messaged else (right, left)
    newest = max((left, right), key=lambda item: (item.post.posted_at, item.pk))
    return newest, (right if newest is left else left)


def merge_into(keep: HomeListing, drop: HomeListing) -> HomeListing:
    """Mark `drop` a copy of `keep`, keeping the facts only the copy has (price, deposit, size, rooms)."""
    updates = {}
    for name in ("price_amount", "deposit_amount", "deposit_months", "size_m2", "rooms", "available_from"):
        if getattr(keep, name) in (None, "") and getattr(drop, name) not in (None, ""):
            updates[name] = getattr(drop, name)
    if updates.get("price_amount") is not None:
        updates["price_currency"] = drop.price_currency
        flags = {key: value for key, value in (keep.flags or {}).items() if key != "price_missing"}
        updates["flags"] = flags
    drop.status = ListingStatus.DUPLICATE
    drop.canonical = keep
    drop.flags = {**(drop.flags or {}), "superseded_by": keep.pk}
    drop.save(update_fields=["status", "canonical", "flags", "updated_at"])
    HomeListing.objects.filter(canonical=drop).update(canonical=keep)
    first_seen = min(keep.first_seen, drop.first_seen) if keep.first_seen and drop.first_seen else keep.first_seen
    HomeListing.objects.filter(pk=keep.pk).update(first_seen=first_seen, **updates)
    keep.refresh_from_db()
    return keep


def _same_text_listing(listing: HomeListing, same_text) -> HomeListing | None:
    """With the gate on, a copy with another contact or price went to the model to be its own listing, not to merge back into the old one."""
    from home import conf

    first = same_text.first()
    if first is None or not conf.review_gate_on():
        return first
    facts = copy_facts(listing.post.text, listing.post.source.username)
    for other in same_text.select_related("post__source")[:GATE_COPIES_COMPARED]:
        if copy_facts(other.post.text, other.post.source.username) == facts:
            return other
    return None


def merge_listings(left: HomeListing, right: HomeListing) -> HomeListing:
    """Keep the earlier listing as the original and mark the other as its repost. Returns the original."""
    def order(item: HomeListing):
        return (item.first_seen, item.post.posted_at, item.pk)

    original, repost = (left, right) if order(left) <= order(right) else (right, left)
    if original.status == ListingStatus.EXPIRED and repost.status == ListingStatus.ACTIVE and why_not_revived(original, repost.last_seen) in ("app_listing", "rented"):
        # The old one cannot come back (an app listing, say): the live repost stays the ad.
        original, repost = repost, original
    repost.status = ListingStatus.DUPLICATE
    repost.canonical = original
    repost.save(update_fields=["status", "canonical", "updated_at"])
    HomeListing.objects.filter(canonical=repost).update(canonical=original)
    if original.last_seen is None or repost.last_seen > original.last_seen:
        original.last_seen = repost.last_seen
    if repost.first_seen < original.first_seen:
        original.first_seen = repost.first_seen
    original.save(update_fields=["last_seen", "first_seen", "updated_at"])
    if original.status == ListingStatus.EXPIRED:
        # A repost of an expired ad brings it back (audit 2026-11-15 16:15 #434: 7767 merged into 4475, which stayed
        # expired, so the ad was live nowhere).
        revive_from_repost(original, original.last_seen)
    return original


def link_photo_duplicates(listing: HomeListing) -> HomeListing | None:
    """Merge with a listing in the same city that shows the same photo at a compatible price.

    A shared photo alone is not enough: agents reuse building photos across units. The price
    must be within 10% (or unknown) or the contact must be the same. A shared photo with a
    different price is only noted on the listing.
    """
    if listing.status == ListingStatus.DUPLICATE:
        return None
    mine = list(
        HomeMedia.objects.filter(post_id=listing.post_id, status=MediaStatus.STORED, phash__isnull=False).values_list(
            "phash", flat=True
        )
    )
    if not mine:
        return None
    candidates = (
        HomeListing.objects.exclude(pk=listing.pk)
        .exclude(status=ListingStatus.DUPLICATE)
        .filter(
            country=listing.country,
            city=listing.city,
            kind=listing.kind,
            first_seen__gte=listing.first_seen - timedelta(days=REPOST_WINDOW_DAYS),
            first_seen__lte=listing.last_seen + timedelta(days=REPOST_WINDOW_DAYS),
            post__media__status=MediaStatus.STORED,
        )
        .distinct()
        .order_by("first_seen")
    )
    for other in candidates:
        theirs = HomeMedia.objects.filter(post_id=other.post_id, status=MediaStatus.STORED, phash__isnull=False).values_list(
            "phash", flat=True
        )
        if not any(same_photo(a, b) for a in mine for b in theirs):
            continue
        same_unit = _same_poster(listing, other) and listing.available_from is not None and (listing.available_from, listing.available_to) == (other.available_from, other.available_to)
        if same_unit or _prices_compatible(listing, other) or _same_contact(listing, other):
            kept = merge_listings(listing, other)
            if same_unit and kept.pk != listing.pk and listing.price_amount is not None and kept.price_amount != listing.price_amount:
                # The same person's same unit and dates at a new price: the newest price is the ad's (audit 2026-11-15
                # 16:15 #447: 7797 at 1800 stood next to 4513 at 2200).
                HomeListing.objects.filter(pk=kept.pk).update(price_amount=listing.price_amount, updated_at=timezone.now())
                kept.price_amount = listing.price_amount
            return kept
        flags = dict(listing.flags or {})
        flags["shared_photo_with"] = other.pk
        listing.flags = flags
        listing.save(update_fields=["flags", "updated_at"])
    return None


def _prices_compatible(left: HomeListing, right: HomeListing) -> bool:
    if left.price_amount is None or right.price_amount is None:
        return True
    low, high = sorted((left.price_amount, right.price_amount))
    return high <= low * Decimal("1.10")


def _same_poster(left: HomeListing, right: HomeListing) -> bool:
    mine, theirs = left.post, right.post
    if mine.author_id and mine.author_id == theirs.author_id:
        return True
    return bool(mine.poster_user_id and mine.poster_user_id == theirs.poster_user_id)


def _same_contact(left: HomeListing, right: HomeListing) -> bool:
    if left.contact_telegram and left.contact_telegram.lower() == right.contact_telegram.lower():
        return True
    return bool(left.contact_phone and left.contact_phone == right.contact_phone)


def _finish_rejected(post: HomePost, reason: str, *, model: str = "", raw: dict | None = None) -> bool:
    """Store a rejection. False, with nothing written, if the post no longer waits for a verdict."""
    now = timezone.now()
    stored = HomePost.objects.filter(pk=post.pk, status__in=_WAITING).update(
        status=PostStatus.REJECTED, reject_reason=reason[:64], review_json=raw or None, model=model[:96], error="", reviewed_at=now
    )
    if not stored:
        return False
    post.status = PostStatus.REJECTED
    post.reject_reason = reason[:64]
    post.review_json = raw or None
    post.model = model[:96]
    post.error = ""
    post.reviewed_at = now
    return True


def _finish_repost(post: HomePost, original: HomePost) -> bool:
    if not _finish_rejected(post, "repost", model="rule", raw={"repost_of": original.pk}):
        return False
    post.media.all().delete()
    listing = getattr(original, "listing", None)
    if listing is not None:
        _seen_in_repost(listing, post.posted_at)
    return True


def _seen_in_repost(listing: HomeListing, when) -> None:
    if when > listing.last_seen:
        listing.last_seen = when
        listing.save(update_fields=["last_seen", "updated_at"])
    revive_from_repost(listing.canonical or listing, when)


def why_not_revived(listing: HomeListing, when, now=None) -> str:
    """Why a repost posted at `when` does not bring this listing back. Blank: it does. Reads only.

    An app listing never comes back this way: an owner's close stores the same status as a timeout, so the two look
    alike, and the owner has a renew button. Rented, reported and removed have their own status and stay as they are.
    """
    from home import conf
    from home.freshness import APP_PREFIX

    if listing.status != ListingStatus.EXPIRED:
        return listing.status
    if listing.rented_at is not None:
        return "rented"
    if listing.post.source.username.startswith(APP_PREFIX):
        return "app_listing"
    days = conf.expire_wanted_days() if listing.kind == ListingKind.WANTED else conf.expire_offer_days()
    if when < (now or timezone.now()) - timedelta(days=days):
        return "repost_too_old"
    if listing.post.text_key and HomeListing.objects.filter(status=ListingStatus.ACTIVE, country=listing.country, post__text_key=listing.post.text_key).exists():
        return "live_copy_exists"
    return ""


def revive_from_repost(listing: HomeListing, when) -> bool:
    """A person reposted a live ad: its expired listing is active again, last seen at the repost. No model, no new row.

    The mark keeps it off the channel posting, which would otherwise take a never-posted listing as new, and off the
    photo reading, which calls a model. Its old channel post, which expiry never edited, is what readers still have.
    """
    if why_not_revived(listing, when):
        return False
    flags = {**(listing.flags or {}), REVIVED_FLAG: timezone.now().isoformat()}
    revived = HomeListing.objects.filter(pk=listing.pk, status=ListingStatus.EXPIRED).update(
        status=ListingStatus.ACTIVE, last_seen=max(when, listing.last_seen), flags=flags, updated_at=timezone.now()
    )
    if revived:
        listing.refresh_from_db()
        logger.info("listing_revived_by_repost listing=%s", listing.pk)
    return bool(revived)


def _finish_error(post: HomePost, error: str, model: str) -> None:
    now = timezone.now()
    stored = HomePost.objects.filter(pk=post.pk, status__in=_WAITING).update(
        status=PostStatus.ERROR, error=(error or "")[:255], model=(model or "")[:96], reviewed_at=now
    )
    if stored:
        post.status = PostStatus.ERROR
        post.error = (error or "")[:255]
        post.model = (model or "")[:96]
        post.reviewed_at = now


def parse_json(text: str) -> dict | None:
    cleaned = _JSON_FENCE.sub("", (text or "").strip()).strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        body = json.loads(cleaned[start : end + 1])
    except json.JSONDecodeError:
        return None
    return body if isinstance(body, dict) else None


def _clean(value: object, limit: int) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


def _choice(value: object, enum) -> str:
    raw = str(value or "").strip().lower()
    return raw if raw in {choice.value for choice in enum} else ""


def _country(value: object) -> str:
    raw = str(value or "").strip()
    return raw.upper() if len(raw) == 2 and raw.isalpha() else ""


def _region(value: object) -> str:
    raw = str(value or "").strip()
    return raw.upper() if 2 <= len(raw) <= 3 and raw.isalpha() else ""


def _currency(value: object) -> str:
    raw = str(value or "").strip().upper()
    return raw if len(raw) == 3 and raw.isalpha() else ""


def _decimal(value: object, *, maximum: Decimal) -> Decimal | None:
    if value in (None, ""):
        return None
    try:
        number = Decimal(str(value).translate(_FA_DIGITS).replace(",", "").strip())
    except (InvalidOperation, ValueError):
        return None
    if number <= 0 or number > maximum:
        return None
    return number.quantize(Decimal("0.1"))


def _money(value: object) -> Decimal | None:
    if value in (None, ""):
        return None
    try:
        number = Decimal(str(value).translate(_FA_DIGITS).replace(",", "").strip())
    except (InvalidOperation, ValueError):
        return None
    if number <= 0 or number > Decimal("10000000"):
        return None
    return number.quantize(Decimal("0.01"))


def _small_int(value: object, *, maximum: int) -> int | None:
    try:
        number = int(Decimal(str(value).translate(_FA_DIGITS)))
    except (InvalidOperation, ValueError, TypeError):
        return None
    return number if 0 < number <= maximum else None


def _iso_date(value: object) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    raw = str(value or "").strip()[:10]
    if len(raw) != 10:
        return None
    try:
        return date.fromisoformat(raw)
    except ValueError:
        return None


def _confidence(value: object) -> dict:
    if not isinstance(value, dict):
        return {}
    clean: dict[str, float] = {}
    for key, raw in value.items():
        try:
            number = float(raw)
        except (TypeError, ValueError):
            continue
        if 0 <= number <= 1:
            clean[str(key)[:24]] = round(number, 2)
    return clean


def _flags(value: object) -> dict:
    if not isinstance(value, dict):
        return {}
    clean: dict[str, object] = {}
    for key in BOOL_FLAGS:
        if isinstance(value.get(key), bool):
            clean[key] = value[key]
    text = _clean(value.get("kaution_text"), 80)
    if text:
        clean["kaution_text"] = text
    return clean


def _summary(value: object) -> str:
    text = redact_contact(_clean(value, 500).translate(_FA_DIGITS))
    # A letter of another script (Devanagari in «اسکایت्रेन», audit 2026-11-10 #327, rule 51) drops the summary:
    # the post is then held for an admin («no summary»).
    return "" if any(_foreign_letter(char) for char in text) else text


def _foreign_letter(char: str) -> bool:
    import unicodedata

    if not unicodedata.category(char).startswith(("L", "M")):
        return False
    code = ord(char)
    return not (code < 0x250 or 0x600 <= code <= 0x6FF or 0x750 <= code <= 0x77F or 0xFB50 <= code <= 0xFEFF or 0x1E00 <= code <= 0x1EFF)


_YEAR = re.compile(r"(?<!\d)(?:20\d\d|14\d\d)(?!\d)")


def _next_year(post: HomePost, start: date | None, end: date | None, notes: list[str]) -> tuple[date | None, date | None]:
    """A date the post wrote without a year is the next one, never a past one: «January 1st to January 31st» posted on
    2026-11-10 is 2027 (audit 2026-11-10 #327, rule 51). A start still more than 30 days before the post is held."""
    if not start or not post.posted_at:
        return start, end
    floor = post.posted_at.date() - timedelta(days=30)
    if start >= floor:
        return start, end
    if not _YEAR.search((post.text or "").translate(_FA_DIGITS)):
        try:
            moved = start.replace(year=start.year + 1)
            moved_end = end.replace(year=end.year + 1) if end else None
        except ValueError:  # 29 February
            moved, moved_end = None, end
        if moved and moved >= floor:
            return moved, moved_end
    notes.append(f"start date {start} more than 30 days before the post")
    return start, end


def _phone(value: object, country: str) -> str:
    """Digits in international form. North American numbers become +1 followed by ten digits."""
    raw = str(value or "").translate(_FA_DIGITS)
    digits = re.sub(r"\D", "", raw)
    if country in {"CA", "US"}:
        # A number written with its own country code (+98, 0049) is not North American: keep it whole.
        if raw.strip().startswith(("+", "00")):
            whole = digits[2:] if raw.strip().startswith("00") else digits
            if not whole.startswith("1"):
                return f"+{whole}" if 8 <= len(whole) <= 15 else ""
            digits = whole
        if len(digits) == 11 and digits.startswith("1"):
            digits = digits[1:]
        return f"+1{digits}" if len(digits) == 10 else ""
    if len(digits) < 9:
        return ""
    return f"+{digits}"[:24] if raw.strip().startswith("+") else digits[:24]


def _first_phone(text: str, country: str) -> str:
    cleaned = (text or "").translate(_FA_DIGITS)
    if country in {"CA", "US"}:
        match = _NANP.search(cleaned)
        return f"+1{match.group(1)}{match.group(2)}{match.group(3)}" if match else ""
    match = _INTL.search(cleaned)
    return _phone(match.group(0), country) if match else ""


def first_handle(text: str, *, exclude: str) -> str:
    for match in _HANDLE.finditer(text or ""):
        handle = match.group(1)
        if handle.lower() != exclude.lower() and not handle.lower().endswith("bot") and handle_in_text(handle, text):
            return handle
    return ""
