"""Full-text model check of one ad before it may be featured. Runs after the deterministic rules (rules.py).

Fails closed: a model that is down, slow or answers something that is not the JSON asked for means "not checked", and
the listing is skipped until the next run.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from home import llm
from home.models import HomeListing

MODEL = "gpt-5-mini"
PROBLEMS = {"part_price", "fee", "place_differs", "price_differs", "wrong_comparison", "repost", "not_a_rental"}

SYSTEM = """You check one rental ad before a channel features it. Answer with one JSON object and nothing else.

Compare the ad text with the stored fields. List a problem code for each rule the ad breaks. Use only facts written in the ad.

Codes:
- part_price: the price covers only part of the home (per person, per bed, one room of several, "from" or starting price, or an extra cost that is needed to live there).
- fee: the ad asks for a takeover, key money, Abloese, Abstand, finder or furniture-takeover fee, or any one-off payment on top of rent and deposit.
- place_differs: the city or area in the ad is not the stored city or area.
- price_differs: the rent in the ad is not the stored price (same currency and period).
- wrong_comparison: the home is a different kind than the stored type, for example a basement or a living-room corner stored as an apartment, so a price comparison with that type is unfair.
- repost: the ad says it is a repost or a re-listing of an earlier ad.
- not_a_rental: the ad is not an offer of a home to rent.

If you are unsure about a rule, count it as broken. Do not guess facts the ad does not state.

Output shape: {"ok": true or false, "problems": ["code", ...], "note": "one short English sentence"}.
ok is true only when problems is empty."""


@dataclass
class CheckResult:
    ok: bool
    problems: list[str] = field(default_factory=list)
    note: str = ""
    checked: bool = True


def build_prompt(listing: HomeListing) -> str:
    stored = {
        "type": listing.property_type,
        "rental_mode": listing.rental_mode,
        "country": listing.country,
        "city": listing.city,
        "area": listing.area,
        "price": f"{listing.price_amount} {listing.price_currency} per {listing.price_period}",
        "bills": listing.bills_included,
        "size_m2": str(listing.size_m2) if listing.size_m2 is not None else "",
        "rooms": str(listing.rooms) if listing.rooms is not None else "",
    }
    text = (listing.post.text or "")[:3000]
    return f"Stored fields:\n{json.dumps(stored, ensure_ascii=False)}\n\nAd text:\n<ad>\n{text}\n</ad>"


def run(listing: HomeListing) -> CheckResult:
    result = llm.review_completion(build_prompt(listing), system=SYSTEM, model=MODEL)
    if not result.ok:
        return CheckResult(ok=False, problems=["check_unavailable"], note=str(result.error or "")[:200], checked=False)
    try:
        data = json.loads(result.text)
        problems = [str(item) for item in data.get("problems") or []]
        verdict = bool(data.get("ok")) and not problems
        if not isinstance(data, dict) or not all(p in PROBLEMS for p in problems):
            raise ValueError("unknown problem code")
    except (ValueError, TypeError, AttributeError):
        return CheckResult(ok=False, problems=["check_unreadable"], note=str(result.text)[:200], checked=False)
    return CheckResult(ok=verdict, problems=problems, note=str(data.get("note") or "")[:200])
