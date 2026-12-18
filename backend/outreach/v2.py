"""Replies v2 (hub outreach-audit/REVIEW-2026-11-27 §3-§6, approved by Mohammad 2026-12-01).

Switched on with OUTREACH_V2=replies. The model still only names the intent; what we say comes from here:

- R1 no intro paragraph; «چمدون چیه» gets one line.
- R2 one call to action per reply, by stage; at most one URL and one @channel per message.
- R3 the city channel when they ask (U1) or on our second reply.
- R4 the bot only with a reason tied to the person, once per chat.
- R5 their first name in Persian letters, or no name.
- R6 short, line 1 answers their last message. R7 after a closing or a removal: one line, then nothing.
- R8 never an empty text (guard.check refuses it too).

U1-U17 are the reply types seen in real chats that v1 did not handle (§3). Actions on listings (remove, rented,
fields, photos, phone) still run in `agent.act`; v2 only changes what is said around them.

`send_second_message` is the single hook for the value card (the second message of a chat). The inline-bot session
swaps its plain link for an inline-bot result there; nothing else here knows how the card is sent.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal

from home.alerts import city_fa
from home.models import HomeAlert, HomeChannel, HomeListing, ListingKind, ListingStatus
from outreach import agent, answers, conf, guard, templates
from outreach.models import ConversationState, OutreachConversation, OutreachMessage, OutreachTurn, TurnDirection, TurnStatus
from outreach.notify import tell_mohammad

# ---------------------------------------------------------------- what they wrote (U1-U17)

CHANNEL_OR_GROUP = re.compile(
    r"(?:لینک|آدرس|آیدی|ایدی)\s*(?:ی\s*)?(?:گروه|کانال|پیج)"
    r"|(?:کانال|گروه)(?:\s|‌)*(?:تلگرام(?:ی)?\s*)?(?:تون|تان|شما|دارید|دارین|هست|هم\s*دارید)"
    r"|عضو\s*(?:بشم|شم|بشیم|شیم|بشن)|\bjoin\b|channel|group\s*link",
    re.IGNORECASE,
)
HOW_CONTACT = re.compile(
    r"(?:چطور|چطوری|چجوری|چگونه|از\s*کجا)[^.؟?\n]{0,40}(?:تماس|پیام|خبردار|بفهمم|باهام|با\s*من|پیدام|ارتباط)"
    r"|(?:من|ما)\s*(?:چطور|چجوری|چطوری)\s*(?:باید\s*)?(?:بفهمم|بفهمیم|خبردار)"
)
STATS = re.compile(r"بازدید|آمار|ترافیک|گزارش|چند\s*نفر\s*(?:دیدن|دیده|دید|دیدند)|ویو\b")
PERMISSION = re.compile(r"اجازه|بدون\s*هماهنگی|رضایت|کی\s*گفت\s*(?:بذارید|بزارید)")
LATER = re.compile(
    r"(?:اطلاع|خبر)\s*(?:تون\s*)?می[‌ ]?(?:دم|دیم|دهم)|بهتون\s*می[‌ ]?گم|(?:بعدا|بعداً|فردا|شب|عصر)\s*(?:می[‌ ]?گم|میگم|خبر)"
    r"|تا\s*(?:شب|فردا|عصر)\s*(?:اطلاع|خبر|می[‌ ]?گم)"
)
PRICE_DEPENDS = re.compile(r"(?:قیمت|اجاره|کرایه)[^.\n]{0,25}(?:بستگی|بسته\s*به|توافقی)|توافقی|بستگی\s*داره\s*به\s*(?:مدت|زمان)")
ONLY_VIDEO = re.compile(r"(?:فقط|تنها)\s*(?:یه\s*|یک\s*)?(?:فیلم|ویدیو|ویدئو)|عکس\s*ندارم[^.\n]{0,25}(?:فیلم|ویدیو|ویدئو)")
NOBODY_CAME = re.compile(
    r"(?:هیچ\s*کس|هیچکس|هیشکی|کسی|یک\s*نفر|یه\s*نفر)\s*(?:هم\s*)?(?:(?:از\s*(?:این\s*جا|اینجا|شما|چمدون|طرف\s*شما))|ازینجا|ازاینجا)?\s*(?:به\s*من\s*|بهم\s*)?"
    r"(?:پیغام|پیام|زنگ|تماس)\s*(?:هم\s*)?ن(?:داد|گرفت|زد)"
)
# «حتما براتون ارسال میکنم», «الان میفرستم»: they will send something (U5), the verb before or after the noun.
SEND_LATER = re.compile(r"(?:ارسال\s*می[‌ ]?کنم|ارسال\s*میکنم|می[‌ ]?فرستم|میفرستم|بفرستم\s*(?:براتون|خدمتتون))")
DETAIL_NOT = re.compile(r"(?P<what>بیسمنت|زیرزمین|استودیو|استدیو|مبله)\s*(?:نیست|نیس|نمی[‌ ]?باشد)")
NO_LINK = re.compile(r"لینک\s*(?:نه|نمی[‌ ]?خوام|نمیخوام|نخواستم|نفرست|لازم\s*نیست)|بدون\s*لینک|لینک\s*باز\s*نمی[‌ ]?کنم")
BARE_LINK = re.compile(r"(?:فقط|تنها)\s*(?:خود\s*)?لینک|لینک\s*(?:رو|را)?\s*(?:فقط|تنها|خالی)|بدون\s*(?:نوشته|متن)(?:\s*فارسی)?")
JOBCENTER = re.compile(r"جاب\s*‌?\s*سنتر|جابسنتر|jobcent(?:er|re)|job\s*center|آوسبیلدونگ|اوسبیلدونگ|ausbildung", re.IGNORECASE)
EVENT = re.compile(r"عروسی|مراسم|جشن|مهمونی|مهمانی|کل\s*مبلغ|کلش")
LOST = re.compile(r"(?:هیچی|هیچ|اصلا|اصلاً)?\s*(?:نفهمیدم|سر\s*در\s*نیاوردم)|(?:چطور|چطوری|چجوری)\s*(?:کار\s*می[‌ ]?کنه|استفاده\s*کنم|باید\s*استفاده)")
CALL = re.compile(r"زنگ\s*(?:بزنید|بزنین|بزنم|بزن|بزنی)|تماس\s*(?:تلفنی|بگیرید|بگیرین|بگیرم)|شماره\s*(?:تون|تلفن(?:تون)?)\s*(?:رو|را)?\s*(?:بدید|بدین|بده)")
WHO = re.compile(
    r"چمدون\s*(?:چیه|کیه|چی\s*هست|چیست|چی\s*هستش|کجاست)|چمدان\s*(?:چیه|کیه|چی)|(?:شما|تو)\s*کی\s*(?:هستید|هستین|هستی)"
    r"|کی\s*هستید|تیم\s*چمدون\s*[؟?]|چی\s*هست(?:ید|ین)"
    r"|آشنا\s*نیستم|آشنایی\s*ندارم|آشنا\s*نیستیم|نمی\s*‌?\s*شناسم"
)
# «سوالم این هست 👆», «بالا رو ببینید»: they point at a message they already sent (audit 2026-12-02 01:15, conv 111 T704).
POINTER = re.compile(r"سوال(?:م|ام)\s*(?:این|همین|اینه|همینه)|(?:بالا|پیام\s*قبلی|پیام\s*بالا)\s*(?:رو|را)?\s*(?:ببینید|بخونید|بخوانید)|👆|☝")
LISTING_DETAIL_ASK = re.compile(r"(?:اونی|اون|همونی|همون|این)\s*(?:که|یکی)?[^\n؟?]{0,20}?(?P<price>\d{3,5})")
FA_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
CHAT_BUDGET = re.compile(
    r"(?:تا|حداکثر|نهایت|نهایتا|نهایتاً|ماکزیمم|ماکسیمم|max|بودجه(?:م|‌ام|\s*ام)?)\s*:?\s*(\d{3,5})|(\d{3,5})\s*(?:یورو|€|eur|euro|دلار|\$|cad)",
    re.IGNORECASE,
)
# «ونکوور نمی‌خوام، فقط نزدیک متروتان», «و فقط متروتان برنابی»: the chat narrows to one place (audit 2026-12-01 20:15,
# conv 111 T681/T684; rules 29, 32, 207).
AREA_ONLY = re.compile(
    r"نمی\s*‌?\s*خوا(?:م|یم)[\s\S]{0,25}?فقط\s*(?:نزدیک|اطراف|حوالی|تو|توی|در)?\s*(?P<yes>[^\n،,.!؟?]{2,40})"
    r"|^\s*(?:و\s*)?فقط\s*(?:نزدیک|اطراف|حوالی|تو|توی|در)?\s*(?P<only>[^\n،,.!؟?]{2,40})$",
    re.MULTILINE,
)
AREA_TAIL = re.compile(r"\s*(?:چون|که|باشه|باشد|لطفا|لطفاً|هست|است)\b.*$")
# «نوشتم براتون که», «گفتم که»: we asked again for what they had already said (rule 196).
ALREADY_SAID = re.compile(r"(?:نوشتم|گفتم|نوشته\s*(?:کردم|بودم)|گفته\s*بودم)(?:\s*(?:براتون|بهتون|که|قبلا|قبلاً))?")
# «چرا نمی‌بینم», «آگهی من توش نیست»: they cannot find their ad; they get its own link again (#c126, #c170).
CANT_SEE = re.compile(
    r"(?<!مشکلی )(?<!ایرادی )(?<!دلیلی )نمی[\u200c ]?بینم|پیدا(?:ش)?\s*نمی[\u200c ]?(?:کنم|شه)|آگهی(?:م|\s*من)?\s*(?:توش|اونجا|تو\s*اپ)\s*نیست"
)
# «معرفی کن اپ رو», «این اپ رو بمن معرفی کنین»: one real line about Chamedoon, never a media ack (#c119).
INTRO_ASK = re.compile(
    r"(?:اپ|برنامه|چمدون|ربات)[^\n]{0,20}معرفی\s*(?:کن|بکن|می[\u200c ]?کن)|معرفی\s*کن(?:ید|ین)?\s*(?:این\s*)?(?:اپ|برنامه|چمدون)"
)
# «از کجا می‌تونم اپ رو دانلود کنم؟» (#c158): there is nothing to download.
DOWNLOAD_ASK = re.compile(r"(?:دانلود|نصب)\s*(?:کنم|کنیم|کرد)|(?:اپ|برنامه|چمدون)[^\n]{0,20}(?:دانلود|نصب)[^\n]{0,15}(?:کجا|چطور|چجوری)")
NO_DOWNLOAD = "لازم نیست چیزی دانلود کنید؛ چمدون توی خود تلگرامه و با زدن لینک باز می‌شه."
WARM_THANKS = "خواهش می‌کنم، موفق باشید."
THANKS_WORDS = re.compile(r"ممنون|مرسی|سپاس|تشکر|merci|thanks?|thank\s*you", re.IGNORECASE)
# A money figure too big for a monthly rent of one person: ask once whether it is monthly (U13).
BIG_BUDGET = {"EUR": Decimal("2500"), "CAD": Decimal("6000"), "USD": Decimal("6000")}

PERMISSION_ANSWER = (
    "آگهی‌هایی رو جمع می‌کنیم که خودتون تو گروه‌های عمومی گذاشتید، تا بیشتر دیده بشن. "
    "اگه نخواید تو چمدون باشه، همین‌جا بگید همین الان برش می‌دارم."
)
HOW_CONTACT_ANSWER = "هر کی آگهی‌تون رو تو چمدون ببینه، با یه دکمه مستقیم به تلگرام خودتون پیام می‌ده؛ ما وسط نیستیم."
SEEKER_CONTACT_ANSWER = "تو هر آگهی یه دکمه هست که مستقیم به تلگرام صاحب آگهی می‌برتتون و همونجا باهاش حرف می‌زنید؛ ما وسط نیستیم."
START_ASK = re.compile(r"(?:استارت|start|اشتارت)[^\n؟?]{0,25}(?:نکنم|نزنم|نکردم|نکنیم|نشه|نمی[‌ ]?شه|نمیشه|لازمه|لازم)|(?:نکنم|نزنم)[^\n؟?]{0,15}(?:استارت|start)", re.IGNORECASE)
START_ANSWER = "برای دیدن آگهی‌ها لازم نیست؛ از لینک بالا خودش تو تلگرام باز می‌شه. ربات رو فقط برای این start می‌کنید که آگهی‌های تازه رو همونجا برای شما بفرسته."
SEEKER_PHOTO_ANSWER = "عکس رسید، ممنون. آگهی‌ای از شما تو چمدون نداریم که عکس رو بهش اضافه کنم؛ اگه منظور خاصی داشتید همین‌جا بنویسید."
# A question nobody wrote an answer for: say so honestly and say what we can do; never silence, never a guess, and never
# «به تیم می‌دم» (guard.DEFERRAL).
UNKNOWN_SEEKER = (
    "این رو دقیق نمی‌دونم و حدس هم نمی‌زنم. چیزی که از ما برمی‌آد اینه که آگهی‌های تازه‌ی شهر رو جمع کنیم و با بودجه‌تون بفرستیم."
)
UNKNOWN_POSTER = (
    "این رو دقیق نمی‌دونم و حدس هم نمی‌زنم. چیزی که از ما برمی‌آد اینه که آگهی‌تون تو چمدون دیده بشه و هر کی خواست مستقیم به خودتون پیام بده."
)
UNKNOWN_AGAIN = "این یکی رو هم دقیق نمی‌دونم و حدس نمی‌زنم."
FEE_ANSWER = "نه، کاملاً رایگانه."
CALL_ANSWER = "تماس تلفنی نداریم، ولی هر سؤالی دارید همین‌جا بپرسید، همین الان جواب می‌دم."
VIDEO_ANSWER = "ویدیو هم عالیه، همین‌جا بفرستید، خودم اضافه‌ش می‌کنم."
WAITING_MEDIA = "ممنون، منتظرم."
WAITING_NEWS = "ممنون، منتظر خبرتون می‌مونم."
JOBCENTER_LINE = "موقع پیام به صاحبخونه بگید که جابسنتر پرداخت می‌کنه."
STOP_EXTRA = "اگه یه روز خودتون دنبال خونه بودید، همین‌جا بگید."


def on() -> bool:
    return conf.v2("replies")


# ---------------------------------------------------------------- one chat, read once


@dataclass
class Chat:
    conversation: OutreachConversation
    turn: OutreachTurn
    decision: agent.Decision
    listings: list[HomeListing]
    now: datetime
    burst: str = ""
    seeker: bool = False
    name: str = ""
    city: str = ""
    texts: list[str] = field(default_factory=list)
    replies_before: int = 0

    @property
    def first(self) -> OutreachMessage | None:
        return self.conversation.first_message

    @property
    def own(self) -> HomeListing | None:
        return agent._own_offer(self.listings)

    @property
    def wanted(self) -> HomeListing | None:
        return next((item for item in self.listings if item.kind == ListingKind.WANTED and item.status == ListingStatus.ACTIVE), None)

    def jan(self) -> str:
        return f" {self.name} جان" if self.name else ""

    def no_links(self) -> bool:
        return "no_links" in (self.conversation.hooks_done or [])


def read(conversation: OutreachConversation, turn: OutreachTurn, decision: agent.Decision, listings: list[HomeListing], now: datetime) -> Chat:
    first = conversation.first_message
    chat = Chat(conversation, turn, decision, listings, now)
    # Arabic keyboards write ي and ك: every pattern below reads the Persian letters.
    chat.burst = agent.burst_text(conversation, turn).replace("ي", "ی").replace("ك", "ک")
    chat.seeker = agent.vertical_of(conversation) == "seeker"
    chat.name = templates.persian_name(first.recipient_name, first.recipient_username) if first is not None else ""
    chat.city = city_fa(first.city) if first is not None and first.city else ""
    chat.texts = agent._out_texts(conversation)
    chat.replies_before = conversation.turns.filter(direction=TurnDirection.OUT).exclude(action__in=["by_person"]).count()
    if POINTER.search(chat.burst):
        # The question they point at is answered, not the pointer (rule: re-read the pointed message).
        burst_ids = [item.pk for item in agent._burst(conversation, turn)]
        earlier = (
            conversation.turns.filter(direction=TurnDirection.IN, created_at__lte=turn.created_at).exclude(pk__in=burst_ids).order_by("-created_at", "-pk").values_list("text", flat=True)[:3]
        )
        asked = next((text for text in earlier if agent.asks(text or "")), "")
        if asked:
            chat.burst = asked + "\n" + chat.burst
    return chat


# ---------------------------------------------------------------- calls to action (R2-R4)


def channel_of(chat: Chat) -> HomeChannel | None:
    first = chat.first
    if first is None:
        return None
    found = HomeChannel.objects.filter(enabled=True, country=first.country, city=first.city).exclude(username="").first()
    return found or HomeChannel.objects.filter(enabled=True, country=first.country, city="").exclude(username="").first()


def gave_channel(chat: Chat, channel: HomeChannel | None) -> bool:
    return channel is not None and any(f"@{channel.username}".casefold() in (text or "").casefold() for text in chat.texts)


def ad_link(chat: Chat, listing: HomeListing | None = None) -> str:
    from outreach import completion

    listing = listing or chat.own
    return completion.view_link(listing, agent._token_of(chat.conversation)) if listing is not None else ""


def known_budget(chat: Chat) -> Decimal | None:
    first = chat.first
    value = (first.extra or {}).get("budget") if first is not None else None
    if value:
        try:
            return Decimal(str(value))
        except Exception:  # noqa: BLE001 - a bad stored value is the same as none
            return None
    wanted = chat.wanted
    if wanted is not None and wanted.price_max:
        return Decimal(wanted.price_max)
    alert = HomeAlert.objects.filter(wanted_listing=wanted).first() if wanted is not None else None
    if alert is not None and alert.max_price:
        return Decimal(alert.max_price)
    return chat_budget(chat)


def chat_budget(chat: Chat) -> Decimal | None:
    """A budget they already wrote in this chat («نهایت ۸۰۰», «تا ۷۰۰ یورو»): never asked again (rule 9)."""
    texts = chat.conversation.turns.filter(direction=TurnDirection.IN).order_by("-created_at").values_list("text", flat=True)
    for text in [chat.burst, *texts]:
        ranged = agent.budget_range(text or "")
        if ranged:
            return Decimal(ranged[1])
        found = CHAT_BUDGET.search((text or "").translate(FA_DIGITS))
        if found:
            value = Decimal(found.group(1) or found.group(2))
            if Decimal("100") <= value <= Decimal("20000"):
                return value
    return None


def chat_area(chat: Chat) -> str:
    """The one place they narrowed the search to in this chat («ونکوور نمی‌خوام، فقط نزدیک متروتان»)."""
    first = chat.first
    return ((first.extra or {}).get("area") or "") if first is not None else ""


def currency(chat: Chat) -> str:
    first = chat.first
    wanted = chat.wanted
    if wanted is not None and wanted.price_currency:
        return wanted.price_currency
    return {"DE": "EUR", "CA": "CAD"}.get(first.country if first is not None else "", "")


def channel_line(chat: Chat) -> str:
    """R3: the city channel, said the way each side needs it."""
    channel = channel_of(chat)
    if channel is None:
        return ""
    place = city_fa(channel.city) if channel.city else chat.city
    if chat.seeker:
        return f"آگهی‌های تازه‌ی {place} هر روز تو کانال @{channel.username} میاد، عضو بشید که زودتر از بقیه ببینید."
    return f"آگهی‌تون تو کانال چمدون {place} هم میاد: @{channel.username}"


def bot_line(chat: Chat) -> str:
    """R4: the bot once, with a reason tied to this person, and its start link."""
    link = agent._bot_link(chat.conversation)
    if chat.seeker:
        budget = known_budget(chat)
        if budget:
            return f"اگه یه بار ربات رو استارت کنید، هر آگهی تازه‌ی زیر {templates.money(budget, currency(chat))} تو {chat.city} همون لحظه براتون میاد: {link}"
        return f"اگه یه بار ربات رو استارت کنید، هر آگهی تازه‌ی {chat.city} که به کارتون بخوره همون لحظه براتون میاد: {link}"
    return f"اگه ربات رو استارت کنید، هر بار کسی شماره‌تون رو از آگهی گرفت خبرتون می‌کنه: {link}"


def next_cta(chat: Chat) -> str:
    """R2: the one next step this chat has not had yet, by stage. "" when it had them all."""
    channel = channel_of(chat)
    if chat.seeker:
        if not known_budget(chat):
            return ""
        if not chat.no_links() and not any("startapp=" in (text or "") for text in chat.texts):
            return feed_line(chat, known_budget(chat))
        if chat.replies_before >= 1 and channel is not None and not gave_channel(chat, channel):
            return channel_line(chat)
        if not chat.no_links() and not agent.gave_bot(chat.texts):
            return bot_line(chat)
        return ""
    own = chat.own
    if own is not None and not chat.no_links() and not agent.gave_ad(chat.texts, own):
        return f"اینم لینکش که خودتون هم ببینید: {ad_link(chat)}"
    if chat.replies_before >= 1 and channel is not None and not gave_channel(chat, channel):
        return channel_line(chat)
    if not chat.no_links() and not agent.gave_bot(chat.texts):
        return bot_line(chat)
    return ""


def link_line(chat: Chat) -> str:
    """Their one link, only when the chat does not hold it yet: the poster's own ad, the seeker's fits. "" otherwise."""
    if chat.no_links() or chat.conversation.turns.filter(action="value_card").exists():
        return ""
    if chat.seeker:
        budget = known_budget(chat)
        if not budget or any("startapp=" in (text or "") for text in chat.texts):
            return ""
        return feed_line(chat, budget)
    own = chat.own
    if own is None or agent.gave_ad(chat.texts, own):
        return ""
    return f"اینم آگهی‌تون: {ad_link(chat)}"


def started_bot(chat: Chat) -> bool:
    from users.models import BotKind, BotStart

    return BotStart.objects.filter(bot=BotKind.HOUSING, telegram_user_id=chat.conversation.telegram_user_id).exists()


def feed_line(chat: Chat, budget: Decimal | None) -> str:
    kind = agent.wanted_kind(chat.conversation)
    band = (0, int(budget)) if budget else None
    return f"همه‌ی آگهی‌هایی که می‌خوره اینجاست: {agent._feed_link(chat.conversation, band=band, kind=kind)}"


# ---------------------------------------------------------------- seeker matching (task 4)


@dataclass
class Matches:
    alert: HomeAlert | None
    top: list[HomeListing]
    count: int
    link: str


def seeker_matches(chat: Chat, budget: Decimal | None) -> Matches:
    """Their alert from the wanted post (with the budget they gave), the top 3 provable fits, and one link whose count
    matches what it opens. Once they start the bot, the same alert keeps sending new fits."""
    from home.alerts import provable_matches

    alert, _ = agent._seeker_alert(chat.conversation, chat.listings, budget)
    if budget and chat.first is not None:
        first = chat.first
        first.extra = {**(first.extra or {}), "budget": str(budget)}
        OutreachMessage.objects.filter(pk=first.pk).update(extra=first.extra)
    if alert is None:
        return Matches(None, [], 0, "")
    area = chat_area(chat)
    if area and alert.area != area:
        # The place they narrowed the chat to wins over the wanted post's (the alert is rebuilt from the post each time).
        alert.area = area
        HomeAlert.objects.filter(pk=alert.pk).update(area=area)
    # The count is of provable fits only: never a week or night price, a stay total or a bed under 150 (rule 207).
    fits = provable_matches(alert, limit=50) if conf.v2("matching") else []
    kind = (alert.property_types or [""])[0] if len(alert.property_types or []) == 1 else ""
    top_price = int(budget) if budget else None
    # A chat narrowed to one place gets no city-wide link (rules 29, 207): the feed link cannot hold their area.
    link = "" if alert.area else agent._feed_link(chat.conversation, band=(0, top_price) if top_price else None, kind=kind)
    return Matches(alert, fits[:3], len(fits), link)


def match_lines(listings: list[HomeListing]) -> list[str]:
    from outreach.housing import teaser

    lines = []
    for index, item in enumerate(listings, start=1):
        text = teaser(item)
        if item.area and item.area in text:
            # «اتاق تو Moabit» reads «اتاق تو موآبیت» when the place has a Persian name.
            text = text.replace(item.area, place_name(item.area), 1)
        if re.search(r"[A-Za-z]", text):
            # A place with no Persian name is never written in Latin (rules 216/217; audit 2026-12-02 21:20, conv 117
            # T724 «اتاق تو Sherbrooke Street West»): the town or the city in Persian instead.
            from outreach.housing import town_of

            where = town_of(item) or city_fa(item.city) or ""
            text = re.sub(r" تو [^،]*[A-Za-z][^،]*", f" تو {where}" if where else "", text, count=1)
        lines.append(f"{templates.fa_number(index)}) {text}")
    return lines


def state_city_name(area: str) -> str:
    from home.alerts import state_city

    return state_city(area)


def matches_text(chat: Chat, budget: Decimal, found: Matches, *, links: bool = True) -> str:
    what = agent._type_label(agent.wanted_kind(chat.conversation), chat.listings)
    what = "خونه" if what == "آگهی" else what
    money = templates.money(budget, currency(chat))
    area = found.alert.area if found.alert is not None and found.alert.area else ""
    place = place_name(area) if area and not state_city_name(area) else ""
    if not place or not re.search(r"[؀-ۿ]", place):
        # Never a Latin place name in a Persian reply (rule 216): the city's Persian name instead.
        place = city_fa(chat.city) or chat.city
    lines: list[str] = []
    repeat = False
    if found.top:
        if found.count > len(found.top) and found.count >= templates.MIN_COUNT:
            lines.append(f"{templates.fa_number(found.count)} تا {what} الان تو {place} زیر {money} هست؛ اینا تازه‌تریناشونه:")
        else:
            lines.append(f"اینا {what}‌هایی‌ان که الان تو {place} زیر {money} هست:")
        lines.extend(match_lines(found.top))
        # The same list again: no other link instead, so the correction is confirmed in words (`confirm_line`).
        said = "\n".join(text or "" for text in chat.texts)
        repeat = all(line in said for line in lines)
        if links and not agent.gave_bot(chat.texts) and not started_bot(chat):
            link = agent._bot_link(chat.conversation)
            lines.append(f"آگهی‌های تازه‌ی زیر {money} تو {place} همین‌جا براتون میاد، فقط یه بار ربات رو استارت کنید: {link}")
        elif links and found.link and not repeat:
            lines.append(f"آگهی‌های {chat.city} زیر {money} همه اینجاست: {found.link}")
        elif not links:
            lines.append("هر کدوم رو خواستید بگید، بیشتر براتون می‌گم.")
    else:
        lines.append(f"الان {what} زیر {money} تو {place} ندارم؛ تا اومد براتون می‌فرستم.")
        if links and not agent.gave_bot(chat.texts) and not started_bot(chat):
            lines.append(bot_line(chat))
    return "\n".join(lines)


# ---------------------------------------------------------------- the answer


def opening_question(chat: Chat) -> str:
    """U15: the one open question of the first message, asked again («هنوز موجوده؟», the budget, the photos)."""
    text = (chat.first.text if chat.first is not None else "") or ""
    sentences = [part.strip() for part in re.split(r"(?<=[.؟?])\s+", text.replace("\n", " ")) if part.strip()]
    asked = [part for part in sentences if part.endswith(("؟", "?"))]
    if asked:
        last = asked[-1]
        # «من نیلوفرم از چمدون، یه اپ ... . بودجه‌تون چقدره؟» keeps only the question.
        return last.split("، ")[-1] if "از چمدون" in last else last
    photo = next((part for part in sentences if "عکس" in part and "بفرستید" in part), "")
    return photo


def compose(chat: Chat) -> tuple[str, str, dict]:
    """(reply, action, detail). An empty reply sends nothing (R7)."""
    conversation, decision = chat.conversation, chat.decision
    intent = decision.intent
    burst = chat.burst
    hooks = list(conversation.hooks_done or [])

    if intent in ("stop", "remove"):
        return agent.act(conversation, decision, chat.now)
    media = (chat.turn.action_detail or {}).get("media") if chat.turn is not None else ""
    if not (burst or "").strip() and media in VOICE_MEDIA:
        # A voice note or video note we cannot hear: one line asking for text, never «hello» (rule 200), and their link.
        return join(VOICE_ANSWER, link_line(chat)), "voice", {"media": media}
    if not (burst or "").strip() and media in SILENT_MEDIA:
        return "", "none", {"media": media}
    if intent == "rented":
        reply, action, detail = agent.act(conversation, decision, chat.now)
        if action != "rented":
            return reply, action, detail
        if NOBODY_CAME.search(burst):
            return f"ممنون که خبر دادید{chat.jan()}، برش داشتم. ببخشید که این بار از طرف چمدون کسی پیام نداد.", action, detail
        if chat.seeker:
            return "مبارک باشه! دیگه آگهی براتون نمی‌فرستم. اگه باز دنبال خونه بودید، همین‌جا بگید.", action, detail
        return f"مبارک باشه! برش داشتم. {STOP_EXTRA}", action, detail
    if intent == "wrong_kind" and DETAIL_NOT.search(burst):
        return detail_fix(chat)
    if PERMISSION.search(burst) and not chat.seeker:
        return PERMISSION_ANSWER, "permission", {"u": "U4"}
    if intent == "fee" or agent.fee_asked(burst):
        cta = next_cta(chat) if not chat.seeker or known_budget(chat) else budget_question(chat)
        return join(FEE_ANSWER, cta), "fee", {"u": "U16"}
    if intent == "call" or CALL.search(burst):
        return CALL_ANSWER, "call", {"u": "U17"}
    if CHANNEL_OR_GROUP.search(burst) or agent.CHANNEL_ASK.search(burst):
        return channel_answer(chat)
    if not chat.seeker and HOW_CONTACT.search(burst):
        own = chat.own
        add = f"اینم آگهی‌تون: {ad_link(chat)}" if own is not None and not agent.gave_ad(chat.texts, own) and not chat.no_links() else ""
        return join(HOW_CONTACT_ANSWER, add), "how_contact", {"u": "U2"}
    if chat.seeker and HOW_CONTACT.search(burst):
        return SEEKER_CONTACT_ANSWER, "how_contact", {"u": "U2"}
    if START_ASK.search(burst):
        return START_ANSWER, "start_ask", {"u": "U21"}
    if not chat.seeker and STATS.search(burst) and chat.own is not None:
        return stats_answer(chat)
    if CANT_SEE.search(burst):
        found = cant_see_answer(chat)
        if found is not None:
            return found
    if DOWNLOAD_ASK.search(burst):
        url = ad_link(chat) if not chat.seeker and chat.own is not None else agent._feed_link(conversation, band=(0, int(known_budget(chat))) if known_budget(chat) else None)
        return join(NO_DOWNLOAD, "" if chat.no_links() else url and f"از اینجا بازش کنید: {url}"), "download", {"u": "U18", "bare": True}
    if LOST.search(burst):
        return lost_answer(chat)
    if INTRO_ASK.search(burst):
        return who_answer(chat)
    if intent in ("who", "hello") and WHO.search(burst) or intent == "who":
        return who_answer(chat)
    if NO_LINK.search(burst):
        conversation.hooks_done = [*hooks, "no_links"] if "no_links" not in hooks else hooks
        return no_link_answer(chat)
    if BARE_LINK.search(burst):
        url = ad_link(chat) if not chat.seeker and chat.own is not None else agent._feed_link(conversation, band=(0, int(known_budget(chat))) if known_budget(chat) else None)
        return url, "bare_link", {"u": "U11", "bare": True}
    named = named_listing(chat)
    if named is not None:
        return listing_answer(chat, named)
    if chat.seeker and AREA_ONLY.search(burst):
        return area_answer(chat)
    if chat.seeker and ALREADY_SAID.search(burst) and known_budget(chat):
        # «نوشتم براتون»: we asked for what they had given; the fix uses it, no sorry, no question (rule 196).
        return budget_answer(chat)
    if chat.seeker and (intent == "budget" or (intent in ("available", "alert_yes", "other") and decision.budget)):
        return budget_answer(chat)
    if chat.seeker and JOBCENTER.search(burst) and not known_budget(chat):
        conversation.awaiting = {"budget": True}
        return "جابسنتر تا چه اجاره‌ای رو قبول می‌کنه تا اونایی که می‌خوره رو براتون جدا کنم؟", "ask_budget", {"u": "U12"}
    if intent == "photo" or agent._burst_media(conversation, chat.turn):
        return media_answer(chat)
    if ONLY_VIDEO.search(burst):
        return VIDEO_ANSWER, "only_video", {"u": "U7"}
    if agent.MEDIA_PROMISED.search(burst) or agent.send_promise(burst) or SEND_LATER.search(burst) or intent == "gap_yes":
        return WAITING_MEDIA, "wait_media", {"u": "U5"}
    if LATER.search(burst):
        return WAITING_NEWS, "wait_news", {"u": "U5"}
    if not chat.seeker and PRICE_DEPENDS.search(burst):
        return price_depends(chat)
    if intent == "available":
        if chat.seeker:
            return budget_answer(chat) if known_budget(chat) else (budget_question(chat), "ask_budget", {})
        reply, action, detail = agent.act(conversation, decision, chat.now)
        if action != "extend":
            return reply, action, detail
        return join(f"ممنون{chat.jan()}، آگهی‌تون فعال می‌مونه.", next_cta(chat)), "extend", detail
    if intent == "alert_yes" and chat.seeker:
        agent._seeker_alert(conversation, chat.listings, None)
        return join("حتماً، آگهی مناسب که بیاد خبرتون می‌کنم.", "" if agent.gave_bot(chat.texts) or chat.no_links() else bot_line(chat)), "set_alert", {}
    if intent in ("wrong_kind", "field", "phone", "phone_yes", "which", "where_ad", "link_broken", "is_bot"):
        return agent.act(conversation, decision, chat.now)
    if BARE_NO.match(burst or ""):
        answered = bare_no_answer(chat)
        if answered is not None:
            return answered
    if (intent == "thanks" or THANKS_WORDS.search(burst)) and not agent.asks(burst) and intent in ("thanks", "hello", "other"):
        # A thank-you gets one short warm line, never an intro or a bot line (R7: nothing after «rented» or a removal).
        # On a later thank-you their link goes with it only if the chat does not hold it yet (2026-12-13).
        # Once we have said «خواهش می‌کنم», the next thank-you gets nothing.
        if closed(chat) or any("خواهش می‌کنم" in (text or "") for text in chat.texts):
            return "", "none", {}
        if chat.replies_before:
            return join(WARM_THANKS, link_line(chat)), "thanks", {}
        return "خواهش می‌کنم.", "thanks", {}
    if intent == "hello" or (intent == "other" and agent.GREETING_IN.search(burst) and not agent.asks(burst)):
        return greeting_answer(chat)
    if agent.asks(burst):
        # A question v2 has no answer for: an honest short line and what we can do, and the team hears of it. A question
        # never gets silence (chats 199 and 203 waited a day).
        return unknown_answer(chat), "unknown_question", {"u": "U20", "question": burst[:200]}
    cta = next_cta(chat)
    if cta:
        return cta, "cta", {}
    return agent.act(conversation, decision, chat.now)


def unknown_answer(chat: Chat) -> str:
    """The honest line for a question we hold no answer for; a second one in the chat is shorter and different."""
    first = UNKNOWN_SEEKER if chat.seeker else UNKNOWN_POSTER
    key = re.sub(r"\s+", "", first)
    return UNKNOWN_AGAIN if any(key in re.sub(r"\s+", "", text or "") for text in chat.texts) else first


def cant_see_answer(chat: Chat) -> tuple[str, str, dict] | None:
    """Their own ad's direct link again (it opens in the Mini App); a fill in the same message is still saved."""
    if chat.no_links():
        return None
    if chat.seeker:
        budget = known_budget(chat)
        url = agent._feed_link(chat.conversation, band=(0, int(budget)) if budget else None)
        head = "آگهی‌ها اینجاست"
    else:
        if chat.own is None:
            return None
        url, head = ad_link(chat), "آگهی خودتون اینجاست"
    line = f"{head}، روی لینک بزنید تا توی خود تلگرام باز بشه: {url}"
    if any(line in (text or "") or url == (text or "").strip() for text in chat.texts):
        line = url  # asked again: the guard never repeats a sentence, the link alone may go again
    if chat.decision.intent == "field":
        text, action, detail = agent.act(chat.conversation, chat.decision, chat.now)
        if text and action != "help":
            return join(text, line), action, {**detail, "bare": True}
    return line, "cant_see", {"u": "U19", "bare": True}


# Spellings people write for a town, folded to the name in outreach.housing.TOWNS.
TOWN_WORDS = (("کزویک", "کزیک"),)


# «خیر», «نه», «نخیر», «نه دیگه», «no»: a bare no (rule 215).
BARE_NO = re.compile(r"^\s*(?:خیر|نخیر|نه(?:\s*دیگه)?|no|nope)[\s.!،,]*$", re.IGNORECASE)
STILL_THERE = "هنوز موجوده؟"


def last_question(chat: Chat) -> tuple[str, OutreachMessage | None]:
    """Our last words to them: the newest outbound turn or proactive message (P3, P5, any kind) sent into this chat,
    whichever is later. A P5 is an OutreachMessage, not a turn (audit 2026-12-02 11:15, conv 46 T708)."""
    conversation = chat.conversation
    turn = conversation.turns.filter(direction=TurnDirection.OUT).order_by("-created_at").first()
    proactive = (
        OutreachMessage.objects.filter(conversation=conversation, status="SENT", sent_at__isnull=False)
        .exclude(pk=conversation.first_message_id)
        .order_by("-sent_at")
        .first()
    )
    if proactive is not None and (turn is None or proactive.sent_at > turn.created_at):
        return proactive.text or "", proactive
    return (turn.text if turn else "") or "", None


def bare_no_answer(chat: Chat) -> tuple[str, str, dict] | None:
    """A bare no answers our last yes/no question, never a thanks. After «هنوز موجوده؟» the flat is gone: every copy is
    closed and one short line goes, no link, no intro, no video (rule 215)."""
    text, proactive = last_question(chat)
    if not text.rstrip().endswith(("؟", "?")):
        return None
    if STILL_THERE not in text:
        return "", "uncovered", {"u": "bare_no"}
    from outreach import actions

    listing = proactive.listing if proactive is not None and proactive.listing_id else agent.completion_chat_listing(chat.conversation, chat.listings)
    closed_ids = []
    if listing is not None:
        root = listing.canonical if listing.canonical_id else listing
        copies = HomeListing.objects.filter(pk__in=[listing.pk, root.pk]) | HomeListing.objects.filter(canonical_id__in=[listing.pk, root.pk])
        for copy in copies.distinct():
            if copy.status in (ListingStatus.ACTIVE, ListingStatus.EXPIRED):
                actions.mark_rented(copy)
            closed_ids.append(copy.pk)
    return f"ممنون که خبر دادید{chat.jan()}؛ آگهی‌تون دیگه تو چمدون نشون داده نمی‌شه.", "rented", {"u": "bare_no", "listings": closed_ids}


VOICE_MEDIA = {"voice", "video_note", "audio"}
SILENT_MEDIA = {"sticker", "gif", "document"}
VOICE_ANSWER = "ببخشید، پیام صوتی رو نمی‌تونم گوش بدم. اگه ممکنه همین رو کوتاه بنویسید."


def town_fix(chat: Chat, text: str) -> str:
    """They say the ad is in another town than our first message said («این یونیت تو تورنتو نیست، کزویک هست»): line 1
    owns our mistake and says where it is now (rules 6, 32, 42); the «محله‌ی X» save line goes, a town is no محله."""
    from outreach import completion
    from outreach.housing import town_of

    own, first = chat.own, chat.first
    if own is None or first is None:
        return text
    burst = chat.burst
    for written, town in TOWN_WORDS:
        burst = burst.replace(written, town)
    named = agent._towns_in(burst, own.city)
    if len(named) != 1:
        return text
    latin, fa = named[0]
    said = agent._towns_in(first.text, own.city)
    metro = city_fa(first.city) if first.city else ""
    if (said and said[0][1] == fa) or (not said and not (metro and f"تو {metro}" in (first.text or ""))):
        return text
    if any(f"به اسم {fa}" in item for item in chat.texts):
        return text
    if town_of(own) != fa:
        completion.apply_values(chat.conversation, own.pk, {"area": latin.title()}, by="agent")
        own.refresh_from_db()
        if town_of(own) != fa:
            tell_mohammad(f"FYI #c{chat.conversation.pk}: گفتن آگهی تو {fa}ه؛ نتونستم شهرش رو درست کنم.")
            return text
    kept = [line for line in text.split("\n") if line.strip() and "محله‌ی" not in line and "ممنون" not in line]
    return join(f"حق با شماست{chat.jan()}، ببخشید؛ آگهی‌تون رو به اسم {fa} ثبت کردم.", *kept)


def one_thanks(text: str) -> str:
    """One «ممنون» per message (rule 103): later lines lose their leading thanks."""
    lines, seen = [], False
    for line in text.split("\n"):
        if seen:
            line = agent.THANKS_LEAD.sub("", line, count=1)
        if "ممنون" in line:
            seen = True
        if line.strip():
            lines.append(line)
    return "\n".join(lines)


def unsaid(chat: Chat, text: str, *, bare: bool = False) -> str:
    """The lines not said in this chat yet; a link line may come again when they asked for it (bare) or something new
    goes with it. "" when nothing new is left."""
    said = {re.sub(r"\s+", "", line) for before in agent._sent_texts(chat.conversation) for line in (before or "").split("\n") if line.strip()}
    lines = [line for line in text.split("\n") if line.strip()]
    new = [line for line in lines if re.sub(r"\s+", "", line) not in said]
    if not new and not bare:
        return ""
    return "\n".join(line for line in lines if line in new or guard.URL.search(line)).strip()


def closed(chat: Chat) -> bool:
    """R7: after «rented» or a removal we said our one line; a thanks after it gets nothing."""
    last = chat.conversation.turns.filter(direction=TurnDirection.OUT).exclude(action="by_person").order_by("-created_at", "-pk").values_list("action", flat=True).first()
    return last in {"rented", "remove", "stop"}


def join(*parts: str) -> str:
    return "\n".join(part for part in parts if part and part.strip())


def budget_question(chat: Chat) -> str:
    chat.conversation.awaiting = {"budget": True}
    return "بودجه‌ی ماهانه‌تون حدوداً چقدره تا اونایی که می‌خوره رو براتون جدا کنم؟"


def greeting_answer(chat: Chat) -> tuple[str, str, dict]:
    hooks = list(chat.conversation.hooks_done or [])
    if "asked_again" not in hooks:
        question = opening_question(chat)
        first_text = re.sub(r"\s+", "", (chat.first.text if chat.first is not None else "") or "")
        if question and len(question.split()) > 4 and re.sub(r"\s+", "", question) in first_text:
            # The first message already asked it in full: a reply never repeats that sentence (rule 4; conv 118 T727).
            # A short open question («هنوز موجوده؟», U15) may be asked again.
            question = ""
        if question:
            chat.conversation.hooks_done = [*hooks, "asked_again"]
            return f"سلام{chat.jan()}، وقت بخیر. {question}", "hello", {"u": "U15"}
    cta = next_cta(chat)
    return (f"سلام{chat.jan()}، وقت بخیر." + (f"\n{cta}" if cta else "")), "hello", {"u": "U15"}


def who_answer(chat: Chat) -> tuple[str, str, dict]:
    place = f" {chat.city}" if chat.city else ""
    line = f"چمدون یه اپ رایگان توی تلگرامه که آگهی‌های خونه‌ی همه‌ی گروه‌های ایرانی{place} رو یه‌جا جمع می‌کنه."
    if THANKS_WORDS.search(chat.burst) and not chat.replies_before:
        # They thanked us first: one thanks back, then the line (audit 2026-12-02 01:15, conv 114 T697/T698).
        line = f"خواهش می‌کنم{chat.jan()}. {line}"
    if chat.seeker:
        cta = next_cta(chat) if known_budget(chat) else budget_question(chat)
    else:
        own = chat.own
        cta = f"آگهی شما هم اونجاست: {ad_link(chat)}" if own is not None and not chat.no_links() and not agent.gave_ad(chat.texts, own) else next_cta(chat)
    return join(line, cta), "who", {"u": "R1"}


def channel_answer(chat: Chat) -> tuple[str, str, dict]:
    channel = channel_of(chat)
    if channel is None:
        return join("کانال جدا برای این شهر هنوز نداریم.", next_cta(chat)), "channel", {"u": "U1"}
    place = city_fa(channel.city) if channel.city else chat.city
    head = f"آره{chat.jan()}، کانال چمدون {place} اینه: @{channel.username}."
    if chat.seeker:
        return join(head, "آگهی‌های تازه هر روز اونجا میاد."), "channel", {"u": "U1"}
    own = chat.own
    tail = "آگهی‌تون هم اونجا میاد."
    if own is not None and not chat.no_links() and not agent.gave_ad(chat.texts, own):
        tail += f" اینم آگهی‌تون تو اپ: {ad_link(chat)}"
    return join(head, tail), "channel", {"u": "U1"}


def stats_answer(chat: Chat) -> tuple[str, str, dict]:
    """U3: real numbers of their own ad from the database, honest when they are small."""
    from home.stats import counts

    own = chat.own
    numbers = counts(own, outside=True, exclude=(chat.conversation.telegram_user_id,))
    views, reveals = numbers["views"], numbers["contacts"]
    if views >= templates.MIN_COUNT:
        line = f"تا الان {templates.fa_number(views)} نفر آگهی‌تون رو دیدن"
        line += f" و {templates.fa_number(reveals)} نفر تماس‌تون رو گرفتن." if reveals >= templates.MIN_COUNT else "."
        if reveals < templates.MIN_COUNT:
            line += " با قیمت و عکس بیشتر دیده می‌شه."
    else:
        line = "هنوز کسی تماس نگرفته؛ با قیمت و عکس بیشتر دیده می‌شه."
    return line, "stats", {"u": "U3", "views": views, "reveals": reveals}


def lost_answer(chat: Chat) -> tuple[str, str, dict]:
    """U14: three short steps in plain words."""
    if chat.seeker:
        budget = known_budget(chat)
        what = f"آگهی‌های {chat.city}" + (f" زیر {templates.money(budget, currency(chat))}" if budget else "")
        link = "" if chat.no_links() else agent._feed_link(chat.conversation, band=(0, int(budget)) if budget else None)
        steps = f"۱) روی لینک بزنید ۲) چمدون تو خود تلگرام باز می‌شه ۳) {what} رو می‌بینید و با یه دکمه به صاحبش پیام می‌دید."
    else:
        link = "" if chat.no_links() or chat.own is None else ad_link(chat)
        steps = "۱) روی لینک بزنید ۲) چمدون تو خود تلگرام باز می‌شه ۳) آگهی خودتون رو می‌بینید و هر چی خواستید عوض می‌کنید."
    return join(f"ببخشید{chat.jan()}، ساده بگم: {steps}", link), "lost", {"u": "U14"}


def no_link_answer(chat: Chat) -> tuple[str, str, dict]:
    """U10: no link from now on in this chat; a seeker gets three fits as plain text."""
    if chat.seeker:
        budget = known_budget(chat)
        if not budget:
            return join("باشه، بدون لینک.", budget_question(chat)), "no_link", {"u": "U10"}
        found = seeker_matches(chat, budget)
        return join("باشه، بدون لینک:", matches_text(chat, budget, found, links=False)), "no_link", {"u": "U10"}
    return f"باشه، بدون لینک. آگهی‌تون فعاله و هر کی دنبال خونه تو {chat.city} باشه می‌بینتش.", "no_link", {"u": "U10"}


def area_answer(chat: Chat) -> tuple[str, str, dict]:
    """«X نمی‌خوام، فقط Y»: the chat and its alert keep only Y; line 1 says so, then only what is in Y (no city-wide
    link or count)."""
    found = AREA_ONLY.search(chat.burst)
    area = AREA_TAIL.sub("", (found.group("yes") or found.group("only") or "")).strip()
    first = chat.first
    if not area or first is None:
        return budget_answer(chat)
    first.extra = {**(first.extra or {}), "area": area}
    OutreachMessage.objects.filter(pk=first.pk).update(extra=first.extra)
    head = f"باشه{chat.jan()}، فقط {area}."
    budget = chat.decision.budget or known_budget(chat)
    if not budget:
        return join(head, budget_question(chat)), "area", {"area": area}
    text, action, detail = budget_answer(chat)
    return join(head, text), "area", {**detail, "area": area}


def confirm_line(chat: Chat) -> str:
    """A new line that confirms what the alert now holds, for a correction whose answer was already said."""
    wanted = chat.wanted
    alert = HomeAlert.objects.filter(wanted_listing=wanted).first() if wanted is not None else None
    budget = (Decimal(alert.max_price) if alert is not None and alert.max_price else None) or known_budget(chat)
    if not budget:
        return ""
    # The alert row says what is saved: its area in Persian, its price and type, never the chat city (T705).
    place = place_name(alert.area if alert is not None and alert.area else chat_area(chat)) or chat.city
    what = type_word(alert)
    money = templates.money(budget, (alert.currency if alert is not None and alert.currency else currency(chat)))
    return f"ثبت شد؛ از این به بعد فقط آگهی‌های {what}{place} زیر {money} براتون میاد."


def place_name(area: str) -> str:
    """An area as people read it: «متروتان», never «Metrotown»."""
    if not area:
        return ""
    from home.area_catalog import CATALOG
    from home.publish import place_fa

    named = place_fa(area) or area
    if re.search(r"[؀-ۿ]", named):
        return named
    key = area.strip().casefold()
    if key in PLACE_WORDS:
        return PLACE_WORDS[key]
    for rows in CATALOG.values():
        for row in rows:
            if row[0] == key:
                return row[1]
    return named


# Places people name that the catalog keeps only as an alias of a larger area («Metrotown» is in Burnaby).
PLACE_WORDS = {"metrotown": "متروتان", "metrotown burnaby": "متروتان برنابی", "brentwood": "برنت‌وود", "lougheed": "لاهید"}


def type_word(alert: HomeAlert | None) -> str:
    kinds = list(alert.property_types or []) if alert is not None else []
    word = {"room": "اتاق", "studio": "استودیو", "apartment": "آپارتمان", "basement": "بیسمنت", "house": "خونه"}.get(kinds[0], "") if len(kinds) == 1 else ""
    return f"{word} تو " if word else ""


def named_listing(chat: Chat) -> HomeListing | None:
    """They ask about a listing we named in our last messages by its price («اونی که ۱۰۰۰ دلار هست، ...؟»)."""
    if not agent.asks(chat.burst):
        return None
    found = LISTING_DETAIL_ASK.search(chat.burst.translate(FA_DIGITS))
    if not found:
        return None
    price = int(found.group("price"))
    recent = list(chat.conversation.turns.filter(direction=TurnDirection.OUT, created_at__lt=chat.turn.created_at).order_by("-created_at").values_list("text", "action_detail")[:3])
    said = [text or "" for text, _ in recent]
    if not any(re.search(rf"(?<!\d){price}(?!\d)", text.translate(FA_DIGITS)) for text in said):
        return None
    ids = [pk for _, detail in recent for pk in ((detail or {}).get("matches") or [])]
    first = chat.first
    pool = HomeListing.objects.filter(kind=ListingKind.OFFER, status=ListingStatus.ACTIVE, price_amount=price)
    if ids:
        hit = pool.filter(pk__in=ids).first()
        if hit is not None:
            return hit
    if first is None:
        return None
    candidates = [item for item in pool.filter(country=first.country).select_related("home_area")[:20] if any(_named_in(item, text) for text in said)]
    return candidates[0] if len(candidates) == 1 else None


def _named_in(listing: HomeListing, text: str) -> bool:
    names = {listing.area or "", place_name(listing.area or "")}
    if listing.home_area_id:
        names |= {listing.home_area.fa or "", listing.home_area.canonical or ""}
    return any(name and name.strip() and name.strip() in text for name in names)


IRANIAN = re.compile(r"ایرانی|فارسی\s*زبان|هم\s*وطن|هموطن")


def listing_answer(chat: Chat, listing: HomeListing) -> tuple[str, str, dict]:
    """Line 1 answers their question about that one listing from its row and post, then its link."""
    from home.publish import place_fa

    post = (listing.post.text if listing.post_id else "") or ""
    money = templates.money(listing.price_amount, listing.price_currency)
    place = place_fa(listing.area) if listing.area else chat.city
    head = f"اون {money}ی تو {place}"
    facts = []
    if IRANIAN.search(chat.burst):
        facts.append("تو متن آگهیش به ایرانی بودن اشاره شده" if IRANIAN.search(post) else "تو متن آگهیش چیزی درباره‌ی ایرانی بودن نیومده، ولی از یه گروه ایرانی اومده")
    gender = {"female": "فقط برای خانم‌هاست", "male": "فقط برای آقایونه", "couple": "برای زوجه"}.get(listing.roommate_gender or "")
    if gender:
        facts.append(gender)
    line = f"{head}: {'؛ '.join(facts)}." if facts else f"{head} الان فعاله."
    link = "" if chat.no_links() else f"جزئیات کاملش و دکمه‌ی پیام به صاحبش اینجاست: {ad_link(chat, listing)}"
    return join(line, link), "listing_answer", {"listing": listing.pk}


def budget_answer(chat: Chat) -> tuple[str, str, dict]:
    """A seeker's budget: U13 asks once when it reads like a total, else the matches (task 4), with the Jobcenter line
    when Jobcenter pays (U12)."""
    conversation, decision = chat.conversation, chat.decision
    budget = decision.budget or known_budget(chat)
    if not budget:
        return budget_question(chat), "ask_budget", {}
    awaiting = conversation.awaiting or {}
    big = BIG_BUDGET.get(currency(chat), Decimal("6000"))
    if not awaiting.get("u13") and (budget > big or EVENT.search(chat.burst)) and decision.budget:
        conversation.awaiting = {"u13": True, "budget": str(budget)}
        money = templates.money(budget, currency(chat))
        return f"{money} اجاره‌ی ماهانه‌ست یا کل مبلغ؟ چند تا اتاق لازم دارید؟", "ask_budget", {"u": "U13"}
    conversation.awaiting = {}
    found = seeker_matches(chat, Decimal(budget))
    text = matches_text(chat, Decimal(budget), found, links=not chat.no_links())
    jobcenter = JOBCENTER.search(chat.burst) or ((chat.wanted.flags or {}).get("jobcenter") if chat.wanted is not None else False)
    if jobcenter:
        text = join(text, JOBCENTER_LINE)
    detail = {"alert": found.alert.pk if found.alert else None, "matches": [item.pk for item in found.top], "count": found.count}
    return text, "set_alert", detail


def media_answer(chat: Chat) -> tuple[str, str, dict]:
    if chat.seeker and chat.own is None:
        # A photo or a screenshot from someone who looks for a home is not a photo for an ad of theirs: we have none
        # (chats 202 and 117 were told «اضافه‌ش می‌کنم»). The photo is kept for the team to look at.
        agent.transcript(f"📷 #c{chat.conversation.pk} عکس از جوینده‌ی خونه؛ به آگهی اضافه نشد.")
        return SEEKER_PHOTO_ANSWER, "media_ack", {"seeker_photo": True}
    reply, action, detail = agent._photo_reply(chat.conversation, chat.turn)
    if action == "add_photo" and chat.own is not None:
        what = "عکس‌ها" if agent.media_ack(chat.conversation, chat.turn).startswith(("عکس‌ها", "این عکس‌ها")) else "عکس"
        link = "" if chat.no_links() else f"، اینجا ببینید: {ad_link(chat)}"
        return f"{what} رسید، ممنون{chat.jan()}. اضافه‌شون کردم{link}", action, detail
    return reply, action, detail


def price_depends(chat: Chat) -> tuple[str, str, dict]:
    """U6. We keep their words on the ad's flags; the feed has no field for it, so we say only what is true."""
    own = chat.own
    if own is not None:
        flags = {**(own.flags or {}), "price_note": "توافقی، بسته به مدت"}
        HomeListing.objects.filter(pk=own.pk).update(flags=flags)
    return (
        f"حتماً{chat.jan()}، متوجه شدم که قیمت بسته به مدته. اگه یه عدد حدودی برای یه ماه بگید، ثبتش می‌کنم که دنبال‌خونه‌ها با بودجه هم پیداش کنن.",
        "price_note",
        {"u": "U6"},
    )


def detail_fix(chat: Chat) -> tuple[str, str, dict]:
    """U9: «بیسمنت نیست» fixes that one field and keeps the kind (conv 62 was flipped into a seeker)."""
    own = next((item for item in chat.listings if item.status == ListingStatus.ACTIVE), None)
    found = DETAIL_NOT.search(chat.burst)
    if own is None or found is None:
        return "ممنون که گفتید.", "detail_fix", {"u": "U9"}
    what = found.group("what")
    if what in ("بیسمنت", "زیرزمین") and own.property_type == "basement":
        HomeListing.objects.filter(pk=own.pk).update(property_type="apartment")
        return f"حق با شماست{chat.jan()}، درستش کردم؛ دیگه بیسمنت نوشته نمی‌شه.", "detail_fix", {"u": "U9", "listing": own.pk, "field": "property_type"}
    tell_mohammad(f"FYI #c{chat.conversation.pk}: گفتن «{found.group(0)}»؛ آگهی #{own.pk} دستی چک بشه.")
    return "ممنون که گفتید؛ همین الان چکش می‌کنم.", "detail_fix", {"u": "U9", "listing": own.pk}


# ---------------------------------------------------------------- the turn


def reply(conversation: OutreachConversation, turn: OutreachTurn, decision: agent.Decision, listings: list[HomeListing], now: datetime, correction: str = "") -> dict | None:
    """The v2 answer for this turn, stored and handed to the worker, or None. Replaces the v1 composer in
    `agent._next_reply` after the intent is known; the turn lock and the human takeover stay there."""
    chat = read(conversation, turn, decision, listings, now)
    written = None
    if correction and not correction.startswith((agent.APPEND, agent.PREFIX)):
        text, action, detail = correction, "correction", {}
    else:
        text, action, detail = compose(chat)
        written = answers.rewrite(chat, text, action)
        if written is not None:
            text, detail = written.text, {**{k: v for k, v in detail.items() if k != "bare"}, "opus": True, "covered": written.covered}
        if correction.startswith(agent.PREFIX):
            text = join(correction.removeprefix(agent.PREFIX), text)
        if correction.startswith(agent.APPEND) and text:
            text = join(text, correction.removeprefix(agent.APPEND))
    turn.status = TurnStatus.DONE
    turn.action = action
    turn.action_detail = {"intent": decision.intent, "v2": True, **detail}
    turn.save(update_fields=["status", "action", "action_detail"])
    conversation.save()
    if (action == "unknown_question" and written is None) or (written is not None and not written.covered):
        tell_mohammad(f"FYI #c{conversation.pk}: سؤال «{chat.burst[:80]}» جواب آماده نداشت؛ جواب صادقانه‌ی کوتاه رفت. اگه جواب دقیق داری بنویس.")
    text = (text or "").strip()
    if not text:
        # R8: nothing is sent rather than an empty text.
        agent.transcript(f"🤖 #c{conversation.pk} {decision.intent}: بدون جواب (v2)")
        return None
    if chat.no_links() and not detail.get("bare"):
        text = "\n".join(line for line in text.split("\n") if not guard.URL.search(line)).strip() or text
    if not chat.seeker and action not in {"stop", "remove", "rented", "bare_link"}:
        text = town_fix(chat, text)
    text = one_thanks(text)
    said_before = text
    text = unsaid(chat, text, bare=bool(detail.get("bare")))
    if not text and (action in {"set_alert", "area"} or agent.asks(chat.burst)):
        # Their correction or question has an answer we already sent: confirm what changed in new words, or hand it to
        # a person now; never a silent chat (rule 100, conv 111 T684 waited 55 min).
        text = unsaid(chat, confirm_line(chat)) if action in {"set_alert", "area"} else unsaid(chat, UNKNOWN_AGAIN)
        if not text:
            OutreachTurn.objects.filter(pk=turn.pk).update(action_detail={**turn.action_detail, "blocked": "uncovered_question", "said": said_before[:200]})
            tell_mohammad(f"⚠️ #c{conversation.pk}: جواب «{chat.burst[:80]}» قبلاً رفته بود و تکراری نرفت؛ جواب دستی لازمه.")
            return None
    if not text:
        agent.transcript(f"🤖 #c{conversation.pk} {decision.intent}: همه‌اش قبلاً گفته شده بود (v2)")
        return None
    if now - turn.created_at > agent.LATE_REPLY:
        text = agent.LATE_APOLOGY + "\n" + text
    card = None
    if conf.v2("value_card") and chat.replies_before == 0 and action not in {"stop", "remove", "rented", "uncovered"}:
        card = send_second_message(conversation, listings=listings)
        moved = [line for line in text.split("\n") if guard.URL.search(line) and "?start=" not in line]
        if card is not None and moved and len(text.split("\n")) > 1:
            # One call to action: the link moves to the card that follows (R2).
            text = "\n".join(line for line in text.split("\n") if line not in moved)
            # A lead-in that pointed at the link now ends the sentence (rule 128: never a dangling colon).
            text = re.sub(r"[:：]\s*$", ".", text.strip())
    try:
        text = guard.check(text, earlier=agent._sent_texts(conversation), bare_url=bool(detail.get("bare")))
    except guard.Blocked as exc:
        text = agent._said_again(conversation, turn, text, exc)
        if text is None:
            return None
    out = OutreachTurn.objects.create(
        conversation=conversation, direction=TurnDirection.OUT, text=text, status=TurnStatus.ANSWERING, claimed_at=now, action=action, action_detail={"v2": True}
    )
    if card is not None and card.get("inline") and conversation.state == ConversationState.OPEN:
        _queue_inline(conversation, card["plan"])  # only now: a reply the guard blocked never gets a card behind it
    elif card is not None and conversation.state == ConversationState.OPEN:
        OutreachTurn.objects.create(
            conversation=conversation,
            direction=TurnDirection.OUT,
            text=card["text"],
            status=TurnStatus.PENDING,
            action="value_card",
            action_detail={key: value for key, value in card.items() if key != "text"},
        )
    return {"turn_id": out.pk, "telegram_user_id": conversation.telegram_user_id, "text": text}


# ---------------------------------------------------------------- the value card (task 8)


def send_second_message(conversation: OutreachConversation, *, listings: list[HomeListing] | None = None) -> dict | None:
    """The second message of a chat, after our first reply: one image and one link, the link's preview on top.

    Returns {"text", "photo_url"} (an image with the link in its caption) or {"text", "preview": True,
    "invert_media": True} (a text whose link preview shows above it), or None when there is nothing worth sending.
    The worker sends exactly this. The inline-bot session replaces the plain link here with an inline-bot result of
    @chamedoon_home_bot; keep this the only place that decides the card.
    """
    from home.publish import photo_urls

    listings = listings if listings is not None else agent._listings(conversation)
    seeker = agent.vertical_of(conversation) == "seeker"
    first = conversation.first_message
    if first is None:
        return None
    if not seeker:
        own = agent._own_offer(listings)
        if own is None:
            return None
        from outreach import completion

        plan = _inline_card(conversation, "poster", own, [own.pk])
        if plan is not None:
            return {"text": "", "inline": True, "plan": plan}
        link = completion.view_link(own, first.token)
        urls = photo_urls(own)
        text = f"آگهی‌تون تو چمدون این شکلی دیده می‌شه: {link}"
        return {"text": text, "photo_url": urls[0]} if urls else {"text": text, "preview": True, "invert_media": True}
    wanted = next((item for item in listings if item.kind == ListingKind.WANTED and item.status == ListingStatus.ACTIVE), None)
    alert = HomeAlert.objects.filter(wanted_listing=wanted).first() if wanted is not None else None
    if alert is None or not alert.max_price:
        return None
    from home.alerts import provable_matches
    from outreach.housing import teaser

    top = provable_matches(alert, limit=3)
    if not top:
        return None
    plan = _inline_card(conversation, "seeker", wanted, [item.pk for item in top])
    if plan is not None:
        return {"text": "", "inline": True, "plan": plan}
    budget = int(alert.max_price)
    kind = (alert.property_types or [""])[0] if len(alert.property_types or []) == 1 else ""
    link = agent._feed_link(conversation, band=(0, budget), kind=kind)
    text = f"یکی از آگهی‌هایی که به بودجه‌تون می‌خوره: {teaser(top[0])}\n{link}"
    urls = next((photo_urls(item) for item in top if photo_urls(item)), [])
    return {"text": text, "photo_url": urls[0]} if urls else {"text": text, "preview": True, "invert_media": True}


def _inline_card(conversation: OutreachConversation, kind: str, listing: HomeListing, listing_ids: list[int]) -> tuple | None:
    """The A/B of the card (home/inline_buttons.py): the card plan when a «glass button» card replaces this plain one.

    Nothing is queued here: reply() queues it after its own reply turn exists. Off (`inline_buttons_enabled`), the
    plain arm, or any error: None, and the plain card goes as before.
    """
    try:
        from home.inline_buttons import choose_inline

        return choose_inline(conversation, plan=(kind, listing, listing_ids))
    except Exception:  # noqa: BLE001 - the plain card is the fallback, never no card
        import logging

        logging.getLogger(__name__).exception("inline card not chosen")
        return None


def _queue_inline(conversation: OutreachConversation, plan: tuple) -> None:
    try:
        from home.inline_buttons import queue_card

        queue_card(conversation, plan)
    except Exception:  # noqa: BLE001 - a lost card never breaks the reply
        import logging

        logging.getLogger(__name__).exception("inline card not queued")
