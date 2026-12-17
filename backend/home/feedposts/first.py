"""The four first posts, approved by the owner on 2026-12-17 (both texts of each). Texts are used word for word.

A post whose home is no longer active is not made: a replacement draft goes to the owner instead (plan.create_draft).
"""

from __future__ import annotations

from datetime import datetime, timedelta

from django.utils import timezone

from home.content import schedule
from home.content.text import city_slug
from home.feedposts import ab, copy, pick, plan
from home.models import FeedPostKind, FeedPostStatus, HomeFeedPost, HomeListing

FIRST = [
    {
        "city": "vancouver", "kind": FeedPostKind.SINGLE, "ids": [12012], "link": "عکس‌های بیشتر و تماس", "photos": 4,
        "texts": {
            "1": "به این آگهی تو لنگلی برخوردیم، به نظرمون ارزش دیدن داره.\n"
                 "آپارتمان نوسازه و اولین ساکنش خودتونید. طبقه‌ی آخره، کولر و بالکن هم داره.\n"
                 "ماهی ۱٬۷۵۰ دلاره. آپارتمان‌های اون اطراف معمولاً حدود ۲٬۲۰۰ دلارن.\n"
                 "سگ کوچیک یا گربه هم می‌تونید بیارید. فقط حداکثر دو نفر، و قرارداد یک‌ساله رو ترجیح می‌دن.",
            "2": "اگه لنگلی براتون دور نیست، این یکی رو ببینید.\n"
                 "نوساز، طبقه‌ی آخر، با کولر و بالکن. ماهی ۱٬۷۵۰ دلار، که برای اون محله قیمت خوبیه.\n"
                 "حداکثر دو نفر. حیوون کوچیک هم اوکیه.",
        },
    },
    {
        "city": "montreal", "kind": FeedPostKind.SINGLE, "ids": [11014], "link": "دیدن آگهی و تماس", "photos": 2,
        "texts": {
            "1": "دانشجوهای مونترال، این یکی برای شماست.\n"
                 "یه واحد تو خیابون Papineau، درست روبه‌روی پارک La Fontaine. ماهی ۸۴۳ دلار و برق و گرمایش و اینترنت هم روشه.\n"
                 "از ۱ ژانویه قراردادش منتقل می‌شه. حتماً باید مدرک دانشجویی داشته باشید.\n"
                 "اگه خودتون لازم ندارید ولی یکی رو می‌شناسید که دنبال خونه‌ست، براش بفرستید.",
            "2": "کسی دانشجو می‌شناسه که برای ژانویه دنبال خونه باشه؟\n"
                 "روبه‌روی پارک La Fontaine، ماهی ۸۴۳ دلار با برق و گرمایش و اینترنت. فقط به دانشجو می‌دن.",
        },
    },
    {
        "city": "toronto", "kind": FeedPostKind.THREE, "ids": [11876, 11044, 10705], "link": "دیدن هر سه تا", "photos": 1,
        "texts": {
            "1": "سه تا واحد مستقل پیدا کردیم، همه زیر ۱٬۵۰۰ دلار.\n"
                 "ریچموندهیل، ۱٬۱۰۰ دلار. بیسمنت بچلر با ورودی جدا و پارکینگ. یک‌چهارم قبض‌ها با شماست.\n"
                 "نیومارکت، ۱٬۱۰۰ دلار. بیسمنت یک‌خوابه‌ی تازه بازسازی‌شده، با پارکینگ. فقط برای یه خانم، با یک‌چهارم قبض‌ها.\n"
                 "تورنهیل، ۱٬۴۰۰ دلار. یک‌خوابه‌ی مبله، به‌اضافه‌ی ۳۰ درصد قبض‌ها.\n"
                 "شما بودید کدوم رو می‌رفتید ببینید؟",
            "2": "با ۱٬۵۰۰ دلار دور و بر تورنتو چی پیدا می‌شه؟ این سه تا الان هست:\n"
                 "ریچموندهیل ۱٬۱۰۰، نیومارکت ۱٬۱۰۰ (فقط خانم)، تورنهیل ۱٬۴۰۰ مبله.\n"
                 "قبض‌ها جداست. جزئیات هر کدوم تو لینکه.",
        },
    },
    {"city": "berlin", "kind": FeedPostKind.DEMAND, "ids": [], "texts": None},
]


def seed(now: datetime | None = None) -> list[HomeFeedPost]:
    """Make the first drafts that do not exist yet. Idempotent per (channel, kind, homes). Returns the new drafts."""
    from home.publish import photo_urls

    now = now or timezone.now()
    channels = schedule.city_channels()
    made: list[HomeFeedPost] = []
    for item in FIRST:
        channel = next((c for c in channels if city_slug(c.city) == item["city"]), None)
        if channel is None:
            continue
        if HomeFeedPost.objects.filter(channel=channel, kind=item["kind"], listing_ids=item["ids"]).exclude(status__in=(FeedPostStatus.REJECTED, FeedPostStatus.EXPIRED, FeedPostStatus.FAILED)).exists():
            continue
        key = plan.week_key(now, channel)
        version, hour = ab.assign(channel, item["kind"])
        base = dict(channel=channel, kind=item["kind"], week_key=key, version=version, hour=hour, status=FeedPostStatus.DRAFT,
                    send_after=plan.next_hour(channel, now + timedelta(hours=1), hour))
        if item["kind"] == FeedPostKind.DEMAND:
            count = pick.seekers(channel, now, channels)
            if count < plan.MIN_SEEKERS:
                continue
            made.append(HomeFeedPost.objects.create(**base, texts=copy.demand(channel.city, count), button_label=copy.DEMAND_BUTTON,
                                                    facts={"seekers": count, "days": pick.SEEKER_DAYS}))
            continue
        listings = {x.pk: x for x in HomeListing.objects.filter(pk__in=item["ids"])}
        if not pick.still_active(item["ids"]) or len(listings) != len(item["ids"]):
            draft = plan.create_draft(channel, now, item["kind"], 0, key, channels)  # replacement, still needs the owner's yes
            if draft is not None:
                made.append(draft)
            continue
        ordered = [listings[i] for i in item["ids"]]
        if item["kind"] == FeedPostKind.SINGLE:
            photos = photo_urls(ordered[0])[: item["photos"]]
            facts = copy.facts_of(ordered[0])
        else:
            photos = [photo_urls(x)[0] for x in ordered if photo_urls(x)]
            facts = {"listings": [copy.facts_of(x) for x in ordered]}
        made.append(HomeFeedPost.objects.create(**base, listing_ids=item["ids"], texts=item["texts"], link_label=item["link"], photos=photos, facts=facts))
    return made
