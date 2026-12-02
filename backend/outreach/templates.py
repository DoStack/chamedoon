"""The first messages and the follow-ups, word for word as the proposal has them.

Each message picks its wording by its token, so a re-render reads the same and the funnel can compare wordings.
No message carries an exit line and none has a button: the agent reads the answer (decisions 2 and 3).
Links are written `[url](url)`: the worker sends with Telethon's markdown, and Telegram Desktop shows the URL.
"""

from __future__ import annotations

import random
import re
from decimal import Decimal

from home.alerts import city_fa

PERSIAN_DIGITS = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")
INTRO = "از تیم چمدون پیام می‌دم خدمتتون."
HELLO_NAMED = ("سلام {name} جان، وقت بخیر.",)
HELLO_PLAIN = ("سلام وقت بخیر.", "سلام علیکم، وقت بخیر.")
CURRENCY_FA = {"CAD": "دلار", "USD": "دلار", "EUR": "یورو"}

# A name is used only when it looks like a person's first name.
_NAME = re.compile(r"^[A-Za-zء-يپچژکگی‌]{2,18}$")
NOT_A_NAME = {
    "admin", "agent", "amlak", "apartment", "bot", "broker", "chamedoon", "group", "home", "homes", "house", "housing",
    "immobilien", "info", "realestate", "realtor", "rent", "room", "sale", "shop", "support", "team", "user", "test",
    "املاک", "مشاور", "مشاوره", "گروه", "کانال", "ادمین", "خانه", "خونه", "اجاره", "فروش", "مسکن", "شرکت", "چمدون", "چمدان", "پشتیبانی", "کاربر",
}


def fa_number(value) -> str:
    if isinstance(value, Decimal):
        value = int(value) if value == value.to_integral_value() else value
    return str(value).translate(PERSIAN_DIGITS)


# Words people use as Telegram names that are not first names (audit 2026-11-08, rule 19).
NOT_A_FIRST_NAME = {
    "legend", "just", "myprofile", "profile", "my", "me", "mr", "mrs", "miss", "king", "queen", "boss", "angel", "star",
    "love", "life", "happy", "lucky", "smile", "dream", "sky", "sun", "moon", "hello", "hi", "official", "real", "the",
    "new", "best", "good", "black", "white", "dark", "light", "unknown", "account", "mac", "mir",
    "green", "blue", "red", "pink", "gold", "silver", "gray", "grey", "orange", "purple", "rose", "ocean", "rain",
    "admin", "user", "guest", "home", "house", "rent", "info", "support", "shop", "store", "hey", "mister", "lady",
}
LATIN_NAME = re.compile(r"^[A-Z][a-z]{2,10}$")  # 12+ letters is usually first and last name joined (audit 2026-11-08, #109)


def valid_name(display_name: str, username: str = "") -> str:
    """The first word of a display name when it reads as a person's first name, else nothing (then «سلام وقت بخیر،»).

    Latin names need three letters or more, a capital first letter and no other capitals, and not a common word:
    «Legend», «Just», «Ma», «Mo», «HJ», «Myprofile» are not names."""
    words = _untitled((display_name or "").strip().split())
    if not words:
        return ""
    first = words[0].strip(".,-_")
    if len(words) == 1 and re.match(r"[A-Za-z]", first):
        return _known_latin(first, username)
    if not _NAME.fullmatch(first) or first.casefold() in NOT_A_NAME or first.casefold() in NOT_A_FIRST_NAME:
        return ""
    if re.match(r"[A-Za-z]", first) and (not LATIN_NAME.fullmatch(first) or first.casefold().startswith("my")):
        return ""
    if re.match(r"[A-Za-z]", first) and not _known_latin(first, username):
        # A Latin first word is a name only when it is a known first name, with a last name after it too («Sahll
        # Karimzada» is not, audit 2026-11-11 #348, rule 54).
        return ""
    if username and first.casefold() == username.strip().lstrip("@").casefold():
        return ""
    if any(word.casefold() in NOT_A_NAME for word in words):
        return ""
    return first


def _known_latin(word: str, username: str = "") -> str:
    """One Latin word alone is often a handle («Amix», audit 2026-11-10 #331): only a known first name, in any case and
    with emoji around it («amir», «MahsA», «Elham✨» are Amir, Mahsa, Elham). Initials and handles fall back."""
    from outreach.first_names import KNOWN

    if re.search(r"[^A-Za-z\W]|[@.\-_]", word.strip(".,-_")) or re.search(r"\d", word):
        return ""
    letters = re.sub(r"[^A-Za-z]", "", word)
    if len(letters) < 3 or letters.casefold() not in KNOWN:
        return ""
    if username and letters.casefold() == username.strip().lstrip("@").casefold():
        return ""
    return letters.capitalize()


# A title before the name, also glued to it: «دکترناهید فرخ یار» is Nahid (audit 2026-11-10 #324, rule 50).
_TITLES = ("دکتر", "مهندس", "dr.", "dr", "eng.", "eng")


def _untitled(words: list[str]) -> list[str]:
    if not words:
        return words
    first = words[0]
    for title in _TITLES:
        if first.casefold() == title:
            return words[1:]
        if title[0] in "دم" and first.startswith(title) and len(first) > len(title):
            return [first[len(title) :].lstrip("‌"), *words[1:]]
    return words


# No emoji in anything sent to a person (Mohammad, 2026-11-06).
_EMOJI = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\uFE0F\u200D]")


def no_emoji(text: str) -> str:
    cleaned = re.sub(r"[ \t]{2,}", " ", _EMOJI.sub("", text or ""))
    return re.sub(r"[ \t]+(\n|$)", r"\1", cleaned).strip()


def greeting(name: str, rng: random.Random) -> str:
    return rng.choice(HELLO_NAMED).format(name=name) if name else rng.choice(HELLO_PLAIN)


def opening(name: str, rng: random.Random) -> str:
    return f"{greeting(name, rng)} {INTRO}"


def link_line(url: str) -> str:
    """A link is its URL, written once (Mohammad, 2026-11-06): no markdown label, nothing doubled."""
    return url


def money(amount, currency: str) -> str:
    return f"{fa_number(amount)} {CURRENCY_FA.get((currency or '').upper(), '')}".strip()


REPOSTER_LINE = "دیدیم چند بار آگهی‌تون رو گذاشتید. اینجا لازم نیست هی بالا بیاریدش."


# ---------------------------------------------------------------- first messages: the hooks (Mohammad, 2026-11-06)
# Line 1 carries the value (the notification preview shows only the start); line 2 starts «از تیم چمدونم».
# No emoji, no link, no @mention, no video. Every number is real; a number under MIN_COUNT drops its line.
# Word for word as projects/chamedoon/OUTREACH-HOOKS.md has them.

MIN_COUNT = 3
TEAM = "از تیم چمدونم."
NO_SEARCHING = "نیازی نیست همه‌ی گروه‌های خونه رو دونه دونه بگردید؛ توی چمدونِ خانه می‌تونید آگهی‌ها رو بر اساس نیازتون فیلتر کنید"


def hello(name: str) -> str:
    """«سلام امیر جان،». A Latin name is spelled in Persian when we know it, else the plain greeting: no Latin letter
    ever goes into a first message (rule 217; audit 2026-12-02 17:20, #771-#773 «سلام Mary/Paria/Amir جان»)."""
    if name and re.search(r"[A-Za-z]", name):
        from outreach.first_names import FA

        name = FA.get(name.casefold(), "")
    return f"سلام {name} جان،" if name else "سلام وقت بخیر،"


def s1(name: str, city: str, *, budget, currency: str, count: int, teaser: str, what: str = "خونه") -> tuple[str, str]:
    budget_fa = f"{fa_number(budget)} {CURRENCY_FA.get((currency or '').upper(), '')}".strip()
    if count >= MIN_COUNT:
        head = f"{hello(name)} {fa_number(count)} تا {what} تو {city_fa(city)} پیدا کردیم که به بودجه‌ی {budget_fa}ی‌تون می‌خوره"
    else:
        # One or two fits: a number under three is never written, and «nothing fits» would be false.
        one = f"{what}‌ای" if what.endswith("ه") else f"{what}ی"
        head = f"{hello(name)} تو {city_fa(city)} {one} پیدا کردیم که به بودجه‌ی {budget_fa}ی‌تون می‌خوره"
    if teaser:
        # «یکیش» is «one of them»: with one or two fits the teaser is said plainly (audit 2026-11-13 07:20 #414).
        head += f"؛ یکیش {teaser}." if count >= MIN_COUNT else f"؛ {teaser}."
    else:
        head += "."
    return f"{head}\n{TEAM} {NO_SEARCHING} و راحت‌تر دنبال چیزی که لازم دارید بگردید. بفرستم ببینید؟", "h"


PEOPLE_WORDS = {2: "دو", 3: "سه", 4: "چهار", 5: "پنج", 6: "شش", 7: "هفت", 8: "هشت"}


def s1b(name: str, city: str, *, week_count: int, jobcenter: bool = False, people: int | None = None, budget_flexible: bool = False) -> tuple[str, str]:
    ask = "بودجه‌تون حدوداً چقدره"
    if budget_flexible:
        # «قیمت در اولویت آخر»: the budget is answered, the place is not (audit 2026-11-16 02:20 #459).
        ask = f"دنبال کدوم محله‌ی {city_fa(city)} هستید"
    elif jobcenter:
        # They said Jobcenter pays and gave no amount: ask the cap for their household (audit 2026-11-15 16:15 #444).
        whom = f" برای {PEOPLE_WORDS.get(people, fa_number(people))} نفر" if people else ""
        ask = f"جابسنتر{whom} تا چه اجاره‌ای رو قبول می‌کنه"
    tail = f"{TEAM} {NO_SEARCHING}. {ask} تا اونایی که می‌خوره رو براتون جدا کنم؟"
    if week_count >= MIN_COUNT:
        return f"سلام وقت بخیر، این هفته {fa_number(week_count)} تا آگهی خونه‌ی {city_fa(city)} رو از گروه‌های ایرانی یه‌جا جمع کردیم.\n{tail}", "h"
    return f"سلام وقت بخیر، دیدم تو {city_fa(city)} دنبال خونه‌اید.\n{tail}", "h0"


def s2(name: str, city: str) -> tuple[str, str]:
    place = city_fa(city)
    return (
        f"سلام وقت بخیر، دیدم تو {place} دنبال خونه‌اید؛ ما هر روز گروه‌های ایرانی {place} رو می‌گردیم.\n"
        f"{TEAM} نیازی نیست همه‌ی گروه‌های خونه رو دونه دونه بگردید. الان چیزی که بخوره نیست؛ می‌خواید اولین آگهی مناسب که اومد همون لحظه براتون بفرستم؟",
        "h",
    )


def p1_demand(name: str, city: str, *, ad_desc: str, seekers_week: int) -> tuple[str, str]:
    place = city_fa(city)
    return (
        f"{hello(name)} آگهی {ad_desc} تو {place} رو رایگان تو چمدون هم گذاشتیم؛ این هفته {fa_number(seekers_week)} نفر تو {place} دنبال خونه پست گذاشتن.\n"
        f"{TEAM} هنوز موجوده؟ اگه آره لینکش رو بفرستم که خودتون هم ببینید.",
        "demand",
    )


def p1_repost(name: str, city: str) -> tuple[str, str]:
    return (
        f"{hello(name)} دیدم آگهی خونه‌تون تو {city_fa(city)} رو چند بار تو گروه‌ها گذاشتید. تو چمدون هم گذاشتیمش و همون‌جا می‌مونه؛ لازم نیست هر روز دوباره بذاریدش.\n"
        f"{TEAM} هنوز موجوده؟",
        "repost",
    )


def p1_gap(name: str, city: str, *, gap: str) -> tuple[str, str]:
    place = city_fa(city)
    if gap == "photo":
        return (
            f"{hello(name)} آگهی خونه‌تون تو {place} رو تو چمدون گذاشتیم، فقط عکس نداره؛ آگهی‌های عکس‌دار معمولاً خیلی بیشتر پیام می‌گیرن.\n"
            f"{TEAM} اگه چند تا عکس همین‌جا بفرستید، خودم اضافه می‌کنم.",
            "photo",
        )
    return (
        f"{hello(name)} آگهی خونه‌تون تو {place} رو تو چمدون گذاشتیم، فقط قیمت نداره؛ آگهی بی‌قیمت به کسایی که با بودجه‌ی مشخص دنبال خونه‌ان نشون داده نمی‌شه.\n"
        f"{TEAM} قیمتش چنده؟ خودم ثبتش می‌کنم.",
        "price",
    )


def p1(rng, name: str, city: str, *, url: str, reposter: bool = False) -> tuple[str, str]:
    """The old P1 with its link. Kept for reference; new sends use the hooks above."""
    bodies = (
        ("a", "آگهی خونه‌تون تو {city} رو دیدیم و رایگان تو چمدون هم گذاشتیمش:"),
        ("b", "آگهی خونه‌تون تو {city} رو دیدیم و رایگان تو چمدون هم گذاشتیم:"),
    )
    variant, body = rng.choice(bodies)
    lines = [f"{opening(name, rng)} {body.format(city=city_fa(city))}", link_line(url), "با ورود، آگهی تو لیست خودتون میاد، می‌تونید ویرایشش کنید و ببینید چند نفر دیدنش."]
    if reposter:
        lines.append(REPOSTER_LINE)
    return "\n".join(lines), variant


def p1q(rng, name: str, city: str, *, reposter: bool = False) -> tuple[str, str]:
    bodies = (
        ("a", "آگهی خونه‌تون تو {city} رو تو چمدون هم گذاشتیم و می‌خوایم مطمئن بشیم به‌روزه. هنوز موجوده؟"),
        ("b", "آگهی خونه‌تون تو {city} رو رایگان تو چمدون هم گذاشتیم و می‌خوایم مطمئن بشیم به‌روزه. هنوز موجوده؟"),
    )
    variant, body = rng.choice(bodies)
    text = f"{opening(name, rng)} {body.format(city=city_fa(city))}"
    return (f"{text}\n{REPOSTER_LINE}" if reposter else text), variant


def p5(rng, name: str, city: str, word: str = "") -> tuple[str, str]:
    """In a chat we already have: a greeting, never «از تیم چمدون پیام می‌دم» again (rule 18). The ad by its type,
    as in P1: «اتاق‌تون» for a room (rule 43)."""
    body = "آگهی {word}‌تون تو {city} رو تو چمدون داریم و تا چند روز دیگه منقضی می‌شه. هنوز موجوده؟"
    return f"{hello(name)} {body.format(word=word or 'خونه', city=city_fa(city))}", "b"


def p3(views: int, saves: int, contacts: int, url: str) -> tuple[str, str]:
    """Only the numbers that exist. The caller has checked the threshold; the words say «got the contact», never «called»."""
    parts = []
    if views:
        parts.append(f"{fa_number(views)} بازدید")
    if saves:
        parts.append(f"{fa_number(saves)} نشان‌کردن")
    head = " و ".join(parts)
    line = f"آگهی‌تون این هفته {head} داشت" if head else "آگهی‌تون این هفته"
    if contacts:
        line += f"{' و ' if head else ' '}{fa_number(contacts)} نفر اطلاعات تماستون رو گرفتن"
    return f"{line}: {link_line(url)}", "a"


def p6(rng, name: str, city: str, *, count: int, url: str) -> tuple[str, str]:
    bodies = (
        ("a", "{count} تا آگهی شما تو {city} رو رایگان تو چمدون گذاشتیم. با ورود همه‌شون رو یه‌جا می‌بینید و ویرایش می‌کنید:"),
        ("b", "{count} تا از آگهی‌هاتون تو {city} رو رایگان تو چمدون گذاشتیم. با ورود همه‌شون رو یه‌جا می‌بینید و ویرایش می‌کنید:"),
    )
    variant, body = rng.choice(bodies)
    return f"{opening(name, rng)} {body.format(count=fa_number(count), city=city_fa(city))} {link_line(url)}", variant


def c2(rng, name: str, origin: str, destination: str, url: str) -> tuple[str, str]:
    bodies = (
        ("a", "سفرتون از {origin} به {destination} رو تو چمدون هم گذاشتیم. اینجا آگهی بار رایگانه:"),
        ("b", "سفرتون از {origin} به {destination} رو رایگان تو چمدون هم گذاشتیم. آگهی بار اینجا رایگانه:"),
    )
    variant, body = rng.choice(bodies)
    return f"{opening(name, rng)} {body.format(origin=origin, destination=destination)} {link_line(url)}", variant


def c3(rng, name: str, origin: str, destination: str, url: str) -> tuple[str, str]:
    bodies = (
        ("a", "نوروز نزدیکه و خیلی‌ها بار می‌فرستن. دیدم مسیر {origin} به {destination} رو دارید. تو چمدون مسافر و فرستنده این مسیر رو رایگان پیدا می‌کنن:"),
        ("b", "نزدیک نوروز خیلی‌ها دنبال مسافرن. مسیر {origin} به {destination} رو تو چمدون رایگان می‌تونید ببینید:"),
    )
    variant, body = rng.choice(bodies)
    return f"{opening(name, rng)} {body.format(origin=origin, destination=destination)} {link_line(url)}", variant


# ---------------------------------------------------------------- v2 (REVIEW-2026-11-27 §4-§5, approved 2026-12-01)

# The sender's own persona name, in «من {me} از چمدون». A new account with no name here says «من از تیم چمدونم».
PERSONA = {"monis": "مونسم", "fateme": "فاطمه‌ام", "niloofar": "نیلوفرم", "sara": "سارام", "saeid": "سعیدم", "mahtab": "مهتابم"}
WHAT_WE_ARE = "یه اپ رایگان توی تلگرام که آگهی‌های خونه‌ی همه‌ی گروه‌های ایرانی رو یه‌جا جمع می‌کنه"
WHAT_WE_ARE_SHORT = "یه اپ رایگان توی تلگرام برای آگهی‌های خونه‌ی ایرانی‌ها"


def persian_name(display_name: str, username: str = "") -> str:
    """R5: the first name in Persian letters. A Latin name is spelled in Persian when we know it, else nothing."""
    from outreach.first_names import FA

    name = valid_name(display_name, username)
    if not name:
        return ""
    if re.match(r"[A-Za-z]", name):
        return FA.get(name.casefold(), "")
    return name


def hello_v2(name: str) -> str:
    return f"سلام {name} جان، وقت بخیر" if name else "سلام وقت بخیر"


def me_line(account_name: str, *, short: bool = False) -> str:
    """«من فاطمه‌ام از چمدون، یه اپ رایگان توی تلگرام که ...»."""
    who = PERSONA.get((account_name or "").lower())
    what = WHAT_WE_ARE_SHORT if short else WHAT_WE_ARE
    return f"من {who} از چمدون، {what}." if who else f"از تیم چمدونم، {what}."


def p1_photo_v2(name: str, city: str, account: str, *, ad_word: str, seekers_week: int) -> tuple[str, str]:
    seekers = f"؛ این هفته {fa_number(seekers_week)} نفر تو {city_fa(city)} دنبال خونه پست گذاشتن" if seekers_week >= MIN_COUNT else ""
    return (
        f"{hello_v2(name)}\nآگهی {ad_word} تو {city_fa(city)} رو رایگان گذاشتیم تو چمدون{seekers}.\n"
        f"{me_line(account)} اگه چند تا عکس همین‌جا بفرستید، خودم به آگهی‌تون اضافه می‌کنم که بیشتر دیده بشه.",
        "v2photo",
    )


def p1_price_v2(name: str, city: str, account: str, *, ad_word: str) -> tuple[str, str]:
    return (
        f"{hello_v2(name)}\nآگهی {ad_word} تو {city_fa(city)} رو رایگان گذاشتیم تو چمدون، فقط قیمت نداره؛ آگهی بی‌قیمت به کسایی که با بودجه دنبال خونه‌ان نشون داده نمی‌شه.\n"
        f"{me_line(account, short=True)} قیمتش حدوداً چنده؟ اگه بسته به مدته، همینو بگید.",
        "v2price",
    )


def p1_demand_v2(name: str, city: str, account: str, *, ad_desc: str, seekers_week: int) -> tuple[str, str]:
    return (
        f"{hello_v2(name)}\nآگهی {ad_desc} تو {city_fa(city)} رو رایگان گذاشتیم تو چمدون؛ این هفته {fa_number(seekers_week)} نفر تو {city_fa(city)} دنبال خونه پست گذاشتن.\n"
        f"{me_line(account)} هنوز موجوده؟",
        "v2demand",
    )


def p1q_v2(name: str, city: str, account: str, *, ad_word: str) -> tuple[str, str]:
    return (
        f"{hello_v2(name)}\nآگهی {ad_word} تو {city_fa(city)} رو رایگان گذاشتیم تو چمدون.\n{me_line(account)} هنوز موجوده؟",
        "v2q",
    )


def s1b_v2(name: str, city: str, account: str, *, week_count: int, ask: str = "") -> tuple[str, str]:
    head = (
        f"دیدم تو {city_fa(city)} دنبال خونه‌اید؛ این هفته {fa_number(week_count)} تا آگهی خونه‌ی {city_fa(city)} رو از گروه‌های ایرانی یه‌جا جمع کردیم."
        if week_count >= MIN_COUNT
        else f"دیدم تو {city_fa(city)} دنبال خونه‌اید."
    )
    ask = ask or "بودجه‌ی ماهانه‌تون حدوداً چقدره تا اونایی که می‌خوره رو براتون جدا کنم؟"
    who = PERSONA.get((account or "").lower())
    me = f"من {who} از چمدون، یه اپ رایگان توی تلگرام." if who else "از تیم چمدونم، یه اپ رایگان توی تلگرام."
    return f"{hello_v2(name)}\n{head}\n{me} {ask}", "v2h"


def s1_v2(name: str, city: str, account: str, *, budget, currency: str, count: int, teaser: str, what: str = "خونه") -> tuple[str, str]:
    budget_fa = money(budget, currency)
    if count >= MIN_COUNT:
        head = f"{fa_number(count)} تا {what} تو {city_fa(city)} پیدا کردیم که به بودجه‌ی {budget_fa}ی‌تون می‌خوره"
        head += f"؛ یکیش {teaser}." if teaser else "."
    else:
        one = f"{what}‌ای" if what.endswith("ه") else f"{what}ی"
        head = f"تو {city_fa(city)} {one} پیدا کردیم که به بودجه‌ی {budget_fa}ی‌تون می‌خوره" + (f"؛ {teaser}." if teaser else ".")
    return f"{hello_v2(name)}\n{head}\n{me_line(account)} بفرستم ببینید؟", "v2h"
