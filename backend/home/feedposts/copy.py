"""The two Persian texts of a home post, in the approved colloquial tone (drafts/homes-posts-v1).

Every fact comes from the listing's own fields (read from the ad). Nothing is invented: no emoji, no slogans, no «شکار»,
no claim that we visited the home. A price is compared only when the comparison is fair, worded «معمولاً حدود X».
"""

from __future__ import annotations

from home.content.text import city_fa as metro_fa
from home.content.text import fa, money
from home.feedposts import start
from home.models import FeedPostKind, HomeFeedPost, HomeListing
from home.publish import MONTHS, esc, place_fa, title

FOOTER_BOT = "@chamedoon_home_bot"
MIN_COMPARE_N = 8
CURRENCY_WORD = {"CAD": "دلار", "USD": "دلار", "EUR": "یورو", "GBP": "پوند"}
PLURAL = {
    "apartment": "آپارتمان‌های", "studio": "استودیوهای", "house": "خونه‌های", "basement": "بیسمنت‌های", "room": "اتاق‌های",
}
LINK_LABEL = {FeedPostKind.SINGLE: "عکس‌های بیشتر و تماس", FeedPostKind.THREE: "دیدن هر سه تا"}
DEMAND_BUTTON = "گذاشتن آگهی"
GENDER = {"female": "فقط برای خانم", "male": "فقط برای آقا", "couple": "مناسب زوج"}
TERM_LINE = {
    "sublet": "ساب‌لته",
    "lease_transfer": "قراردادش منتقل می‌شه",
    "short_term": "کوتاه‌مدته",
}


def price_text(listing: HomeListing) -> str:
    return f"{money(float(listing.price_amount))} {CURRENCY_WORD.get(listing.price_currency, listing.price_currency)}"


def where(listing: HomeListing) -> str:
    return place_fa(listing.area or listing.city) if (listing.area or "").strip() else metro_fa(listing.city)


def fair_typical(listing: HomeListing) -> float | None:
    """The usual price for the same kind of home nearby, only when the sample is big enough and the label says cheaper."""
    check = listing.price_eval or {}
    typical = check.get("typical")
    if not typical or int(check.get("n") or 0) < MIN_COMPARE_N or check.get("label") not in {"low", "very_low"}:
        return None
    if listing.property_type not in PLURAL or float(typical) <= float(listing.price_amount or 0):
        return None
    return float(typical)


def date_text(day) -> str:
    return f"{fa(day.day)} {MONTHS[day.month - 1]}"


def catch(listing: HomeListing) -> list[str]:
    """Who it is for, the bills, the term: each only when the ad says so."""
    parts: list[str] = []
    if GENDER.get(listing.roommate_gender):
        parts.append(GENDER[listing.roommate_gender])
    if listing.occupants_wanted and listing.roommate_gender != "couple":
        parts.append(f"حداکثر {fa(listing.occupants_wanted)} نفر")
    if listing.bills_included == "yes":
        parts.append("قبض‌ها تو قیمته")
    elif listing.bills_included == "no":
        parts.append("قبض‌ها جداست")
    mode = TERM_LINE.get(listing.rental_mode)
    if mode:
        parts.append(mode)
    if listing.min_term_months and listing.min_term_months >= 6:
        parts.append(f"حداقل {fa(listing.min_term_months)} ماه قرارداد")
    if listing.available_from:
        parts.append(f"از {date_text(listing.available_from)}")
    return parts


def facts_of(listing: HomeListing) -> dict:
    return {
        "listing": listing.pk, "place": where(listing), "title": title(listing), "price": price_text(listing),
        "typical": fair_typical(listing), "catch": catch(listing),
    }


def single(listing: HomeListing) -> dict[str, str]:
    place, head, price, typical, tail = where(listing), title(listing), price_text(listing), fair_typical(listing), catch(listing)
    line_price = f"ماهی {price}."
    if typical:
        line_price += f" {PLURAL[listing.property_type]} اون اطراف معمولاً حدود {money(typical)} {CURRENCY_WORD.get(listing.price_currency, '')} درمیاد."
    one = [f"به این آگهی تو {place} برخوردیم، به نظرمون ارزش دیدن داره.", f"{head}.", line_price]
    if tail:
        one.append("، ".join(tail) + ".")
    price_two = f"ماهی {price}" + ("، که برای اون محله قیمت خوبیه." if typical else ".")
    two = [f"اگه {place} براتون دور نیست، این یکی رو ببینید.", f"{head}. {price_two}"]
    if tail:
        two.append("، ".join(tail[:2]) + ".")
    return {"1": "\n".join(one), "2": "\n".join(two)}


def budget_of(listings: list[HomeListing]) -> int:
    top = max(float(item.price_amount) for item in listings)
    bands = (700, 800, 1000, 1200, 1500, 1800, 2000, 2500, 3000) if listings[0].price_currency != "EUR" else (500, 600, 700, 800, 1000, 1200, 1500, 2000)
    return next((band for band in bands if top <= band), int(top))


def three(listings: list[HomeListing]) -> dict[str, str]:
    budget = budget_of(listings)
    unit = CURRENCY_WORD.get(listings[0].price_currency, "")
    metro = metro_fa(listings[0].city)
    rows_one, rows_two = [], []
    for item in listings:
        tail = catch(item)
        rows_one.append(f"{where(item)}، {money(float(item.price_amount))} {unit}. {title(item)}" + (f"، {'، '.join(tail[:2])}" if tail else "") + ".")
        flag = f" ({GENDER[item.roommate_gender].replace('برای ', '')})" if GENDER.get(item.roommate_gender) else ""
        rows_two.append(f"{where(item)} {money(float(item.price_amount))}{flag}")
    all_bills_extra = all(item.bills_included == "no" for item in listings)
    one = [f"سه تا واحد پیدا کردیم، همه زیر {money(budget)} {unit}.", *rows_one, "شما بودید کدوم رو می‌رفتید ببینید؟"]
    two = [f"با {money(budget)} {unit} دور و بر {metro} چی پیدا می‌شه؟ این سه تا الان هست:", "، ".join(rows_two) + ".",
           ("قبض‌ها جداست. " if all_bills_extra else "") + "جزئیات هر کدوم تو لینکه."]
    return {"1": "\n".join(one), "2": "\n".join(two)}


def demand(city: str, count: int) -> dict[str, str]:
    name = metro_fa(city)
    n = fa(count)
    one = [
        f"این هفته تو گروه‌های ایرانی، {n} تا آگهی دیدیم از کسایی که تو {name} دنبال خونه‌ان.",
        "اگه اتاق خالی دارید، یا دارید از خونه‌تون بلند می‌شید، آگهیش رو این‌جا بذارید. رایگانه و لای پیام‌های گروه گم نمی‌شه.",
        "اگه هم کسی رو می‌شناسید که داره اسباب‌کشی می‌کنه، این رو براش بفرستید.",
    ]
    two = [f"تو {name} اتاق خالی دارید؟", f"فقط همین هفته {n} تا آگهی «دنبال خونه‌ام» دیدیم. مال خودتون رو بذارید، رایگانه."]
    return {"1": "\n".join(one), "2": "\n".join(two)}


def footer(post: HomeFeedPost) -> str:
    return f"@{post.channel.username} · {FOOTER_BOT}"


def render(post: HomeFeedPost, version: int | None = None) -> str:
    """The full caption or message of a post: the chosen text, the link line of an album, the last line."""
    version = version or post.shown_version
    body = esc(post.texts.get(str(version), ""))
    parts = [body]
    if len(post.photos) >= 2 and post.link_label:
        url = start.url(post.channel.city, post.pk, version)
        parts.append(f'<a href="{url}">{esc(post.link_label)}</a>')
    parts.append(footer(post))
    return "\n\n".join(parts)
