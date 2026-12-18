"""Outreach v2 (hub REVIEW-2026-11-27 §3-§6 and OUTREACH-REVIEW-2026-12-01 §7, approved by Mohammad 2026-12-01).

Replies R1-R8 and U1-U17, first messages v2, seeker-first order, seeker matching, the builder cap, the warm
follow-up and the value card hook. Everything is behind OUTREACH_V2; with it empty nothing changes.
"""

from __future__ import annotations

import re
from datetime import timedelta
from decimal import Decimal

from django.test import override_settings
from django.utils import timezone

from home.alerts import provable_matches
from home.models import HomeAlert, HomeChannel, HomeListing, ListingStatus
from outreach import conf, guard, housing, templates, v2, warm
from outreach.models import (
    OutreachAccount,
    OutreachConversation,
    OutreachKind,
    OutreachMessage,
    OutreachStatus,
    OutreachTurn,
    TurnDirection,
    TurnStatus,
)
from outreach.services import seeker_first
from tests.test_outreach_agent import AgentTestCase, model_says
from tests.test_outreach_housing import POSTER_ID, HousingOutreachTestCase, person_post_fields

URL = re.compile(r"https?://\S+")


def words(text: str) -> int:
    return len(URL.sub("", text).split())


@override_settings(OUTREACH_V2="replies")
class V2Case(AgentTestCase):
    """An owner chat (P1Q, Berlin, listing self.ad) answered by the v2 composer."""

    def setUp(self) -> None:
        super().setUp()
        HomeChannel.objects.update_or_create(country="DE", city="Berlin", defaults={"username": "chamedoon_berlin_khane", "enabled": True})
        self.counter = 0

    def reply(self, text: str, **intent) -> str | None:
        self.counter += 1
        self.say(text, self.counter)
        with model_says(**({"intent": "other"} | intent)):
            handed = self.answer(with_intro=True)
        if handed is None:
            return None
        agent_sent(handed)
        return handed["text"]

    def seeker_chat(self, *, budget=None, name: str = "") -> HomeListing:
        """Turn this test's chat into a seeker chat with a wanted post in Berlin."""
        wanted = self.listing(kind="wanted", price_amount=None, price_max=budget, area="Berlin", property_type="room")
        self.message.kind = OutreachKind.S1B
        self.message.listing = wanted
        self.message.recipient_name = name
        self.message.text = "سلام وقت بخیر\nدیدم تو برلین دنبال خونه‌اید.\nمن نیلوفرم از چمدون، یه اپ رایگان توی تلگرام. بودجه‌ی ماهانه‌تون حدوداً چقدره تا اونایی که می‌خوره رو براتون جدا کنم؟"
        self.message.save()
        return wanted

    def offers(self, prices: list[int]) -> list[HomeListing]:
        """Rooms in different areas and sizes (review merges two near-identical rooms as one ad)."""
        areas = ["Neukölln", "Kreuzberg", "Mitte", "Pankow", "Wedding", "Moabit"]
        made = []
        for index, price in enumerate(prices):
            made.append(
                self.listing(poster=person_post_fields(user_id=900 + self.message_id, username=f"owner_{self.message_id}", name="Owner"), price_amount=price, area=areas[index % 6], property_type="room", size_m2=12 + 7 * index)
            )
        # The test posts read alike and review folds them into one ad; here each is its own room.
        HomeListing.objects.filter(pk__in=[item.pk for item in made]).update(status=ListingStatus.ACTIVE, canonical=None)
        return made


def agent_sent(handed: dict) -> None:
    from outreach import agent

    agent.reply_sent(handed["turn_id"], ok=True, telegram_message_id=handed["turn_id"] + 50_000)


class RepliesRulesTests(V2Case):
    def test_r1_no_intro_paragraph_and_what_is_chamedoon_is_one_line(self) -> None:
        text = self.reply("سلام، چمدون چیه؟", intent="who")
        self.assertFalse(OutreachTurn.objects.filter(action="about").exists())
        first_line = text.split("\n")[0]
        self.assertIn("چمدون یه اپ رایگان توی تلگرامه که آگهی‌های خونه‌ی همه‌ی گروه‌های ایرانی برلین رو یه‌جا جمع می‌کنه.", first_line)
        for intro in ("معرفی کوتاه", "شاید چمدون رو نشناسید", "توضیح کوتاه"):
            self.assertNotIn(intro, text)

    def test_r2_one_call_to_action_and_one_url(self) -> None:
        text = self.reply("بله موجوده", intent="available")
        self.assertEqual(len(URL.findall(text)), 1)
        self.assertNotIn("@chamedoon_berlin_khane", text)
        self.assertNotIn("ربات", text)

    def test_r3_city_channel_on_the_second_reply(self) -> None:
        self.reply("بله موجوده", intent="available")
        second = self.reply("مرسی، میشه ویرایشش کرد؟", intent="other")
        self.assertIn(v2.UNKNOWN_POSTER, second)  # an unknown question gets an honest short line, never silence (2026-12-17)
        third = self.reply("باشه", intent="available")
        self.assertIn("@chamedoon_berlin_khane", third)
        self.assertEqual(len(URL.findall(third)), 0)

    def test_r4_bot_only_with_a_reason_and_once(self) -> None:
        self.reply("بله موجوده", intent="available")
        self.reply("اوکی", intent="available")
        third = self.reply("باشه ممنون", intent="available")
        self.assertIn("هر بار کسی شماره‌تون رو از آگهی گرفت خبرتون می‌کنه", third)
        self.assertNotIn("آگهی‌های تازه‌ی مناسب‌تون رو همونجا براتون می‌فرسته", third)
        # 2026-12-13: a thank-you gets one warm line (never held, no second bot line or link), then nothing.
        self.assertEqual(self.reply("ممنون", intent="thanks"), v2.WARM_THANKS)
        self.assertIsNone(self.reply("مرسی", intent="thanks"))

    def test_r5_persian_name_never_latin(self) -> None:
        self.message.recipient_name = "Pooya"
        self.message.save()
        text = self.reply("بله موجوده", intent="available")
        self.assertIn("پویا جان", text)
        self.assertNotIn("Pooya", text)
        self.assertEqual(templates.persian_name("Xqzt"), "")
        self.assertEqual(templates.persian_name("رویا رضایی"), "رویا")

    def test_r6_replies_are_short(self) -> None:
        for text, intent in (("بله موجوده", "available"), ("چمدون چیه؟", "who"), ("هزینه داره؟", "fee"), ("لینک کانال‌تون رو بدید", "other")):
            answer = self.reply(text, intent=intent)
            self.assertLess(words(answer), 40, answer)

    def test_r7_close_politely_then_stop(self) -> None:
        text = self.reply("اجاره رفت", intent="rented", listing="L1")
        self.assertEqual(text, "مبارک باشه! برش داشتم. اگه یه روز خودتون دنبال خونه بودید، همین‌جا بگید.")
        self.assertNotIn("http", text)
        self.assertIsNone(self.reply("ممنون", intent="thanks"))

    def test_r8_never_an_empty_text(self) -> None:
        with self.assertRaises(guard.Blocked):
            guard.check("   \n ")
        self.reply("بله موجوده", intent="available")
        self.reply("باشه", intent="available")
        self.reply("اوکی", intent="available")
        self.assertEqual(self.reply("ممنون", intent="thanks"), v2.WARM_THANKS)
        self.assertIsNone(self.reply("ممنون", intent="thanks"))
        self.assertFalse(OutreachTurn.objects.filter(direction=TurnDirection.OUT, text="").exists())


class OwnerReplyTypeTests(V2Case):
    def test_u1_group_or_channel_link(self) -> None:
        text = self.reply("لینک گروهتون رو میفرستید؟")
        self.assertTrue(text.startswith("آره، کانال چمدون برلین اینه: @chamedoon_berlin_khane."))
        self.assertIn("آگهی‌تون هم اونجا میاد", text)
        self.assertNotIn("گروه نیست", text)

    def test_u2_how_tenants_reach_me(self) -> None:
        text = self.reply("اگه کسی متقاضی بود من چجوری باید بفهمم؟")
        self.assertIn(v2.HOW_CONTACT_ANSWER, text)

    def test_u3_views_report_is_real_and_honest_when_small(self) -> None:
        text = self.reply("گزارش از بازدید داره؟")
        self.assertEqual(text, "هنوز کسی تماس نگرفته؛ با قیمت و عکس بیشتر دیده می‌شه.")

    def test_u4_permission(self) -> None:
        text = self.reply("از صاحب آگهی اجازه می‌گیرید؟")
        self.assertEqual(text, v2.PERMISSION_ANSWER)

    def test_u5_promise_to_send_media(self) -> None:
        self.assertEqual(self.reply("حتما براتون ارسال میکنم عکسارو"), v2.WAITING_MEDIA)

    def test_u5_promise_to_answer_later(self) -> None:
        self.assertEqual(self.reply("بهتون تا شب اطلاع میدم"), v2.WAITING_NEWS)

    def test_u6_price_depends_on_the_term(self) -> None:
        text = self.reply("قیمت بستگی داره به زمانی که بخوان")
        self.assertIn("قیمت بسته به مدته", text)
        self.ad.refresh_from_db()
        self.assertEqual(self.ad.flags.get("price_note"), "توافقی، بسته به مدت")

    def test_u7_only_video(self) -> None:
        self.assertEqual(self.reply("متاسفانه فقط فیلم دارم"), v2.VIDEO_ANSWER)

    def test_u8_rented_and_nobody_came(self) -> None:
        text = self.reply("اجاره رفت ولی یک نفر هم ازینجا بهم پیغام نداد", intent="rented", listing="L1")
        self.assertIn("ببخشید که این بار از طرف چمدون کسی پیام نداد", text)
        self.assertNotIn("مبارک", text)

    def test_u9_detail_correction_keeps_the_kind(self) -> None:
        HomeListing.objects.filter(pk=self.ad.pk).update(property_type="basement")
        text = self.reply("بیسمنت نیست", intent="wrong_kind")
        self.ad.refresh_from_db()
        self.assertEqual((self.ad.kind, self.ad.property_type), ("offer", "apartment"))
        self.assertIn("درستش کردم", text)

    def test_u10_no_links_from_then_on(self) -> None:
        text = self.reply("لینک نه، خاطره خوشی ندارم")
        self.assertNotIn("http", text)
        later = self.reply("باشه", intent="available")
        self.assertNotIn("http", later or "")

    def test_u11_bare_link(self) -> None:
        text = self.reply("لینک رو فقط بفرستین بدون نوشته فارسی")
        self.assertRegex(text, r"^https?://\S+$")

    def test_u14_did_not_understand_the_app(self) -> None:
        text = self.reply("من هیچ نفهمیدم درباره اپ چمدان")
        self.assertIn("۱) روی لینک بزنید ۲) چمدون تو خود تلگرام باز می‌شه ۳)", text)

    def test_u15_greeting_only_asks_the_open_question_again(self) -> None:
        self.message.text = "سلام وقت بخیر\nآگهی اتاق‌تون تو برلین رو رایگان گذاشتیم تو چمدون.\nمن نیلوفرم از چمدون، یه اپ رایگان توی تلگرام. هنوز موجوده؟"
        self.message.save()
        text = self.reply("سلام", intent="hello")
        self.assertEqual(text, "سلام، وقت بخیر. هنوز موجوده؟")

    def test_thanks_after_the_first_message_is_a_short_reply_only(self) -> None:
        """Audit 2026-12-01 20:15, conv 112 T686-T688: «سلام ممنون» after P1-photo got the about paragraph, the bot line
        and a separate link message."""
        text = self.reply("سلام ممنون", intent="thanks")
        self.assertEqual(text, "سلام، خواهش می‌کنم.")
        self.assertFalse(OutreachTurn.objects.filter(action__in=["about", "bot"]).exists())
        self.assertFalse(OutreachTurn.objects.filter(direction=TurnDirection.OUT, status=TurnStatus.PENDING).exists())
        self.assertIsNone(self.reply("مرسی", intent="thanks"))

    def test_u16_is_it_paid(self) -> None:
        text = self.reply("هزینه داره؟", intent="fee")
        self.assertTrue(text.startswith("نه، کاملاً رایگانه."))

    def test_u17_phone_call(self) -> None:
        self.assertEqual(self.reply("میشه زنگ بزنید؟", intent="call"), v2.CALL_ANSWER)


@override_settings(OUTREACH_V2="replies,matching")
class SeekerReplyTypeTests(V2Case):
    def test_u12_jobcenter_and_matching(self) -> None:
        self.seeker_chat()
        self.offers([500, 600, 640, 900])
        text = self.reply("جابسنتر تا ۶۵۰ یورو میده", intent="budget", budget=650)
        self.assertIn("موقع پیام به صاحبخونه بگید که جابسنتر پرداخت می‌کنه.", text)
        listed = re.findall(r"^[۱۲۳]\) ", text, re.MULTILINE)
        self.assertEqual(len(listed), 3)
        self.assertNotIn("۹۰۰", text)
        self.assertEqual(len(URL.findall(text)), 1)

    def test_u13_a_total_is_asked_once(self) -> None:
        self.seeker_chat()
        text = self.reply("۵۰۰۰ یورو، نزدیک عروسیمه", intent="budget", budget=5000)
        self.assertEqual(text, "۵۰۰۰ یورو اجاره‌ی ماهانه‌ست یا کل مبلغ؟ چند تا اتاق لازم دارید؟")
        second = self.reply("ماهانه ۵۰۰۰", intent="budget", budget=5000)
        self.assertNotIn("کل مبلغ", second)

    def test_u10_seeker_gets_three_matches_as_plain_text(self) -> None:
        self.seeker_chat(budget=700)
        self.offers([500, 550, 600])
        text = self.reply("لینک نه، خاطره خوشی ندارم")
        self.assertNotIn("http", text)
        self.assertEqual(len(re.findall(r"^[۱۲۳]\) ", text, re.MULTILINE)), 3)

    def test_seeker_with_no_fit_hears_so_and_gets_the_bot_reason(self) -> None:
        self.seeker_chat()
        text = self.reply("تا ۲۰۰ یورو", intent="budget", budget=200)
        self.assertRegex(text, r"^الان .+ زیر ۲۰۰ یورو تو برلین ندارم")
        self.assertIn("هر آگهی تازه‌ی زیر ۲۰۰ یورو تو برلین همون لحظه براتون میاد", text)

    def test_seeker_budget_is_saved_and_the_alert_made(self) -> None:
        wanted = self.seeker_chat()
        self.reply("تا ۷۰۰", intent="budget", budget=700)
        alert = HomeAlert.objects.get(wanted_listing=wanted)
        self.assertEqual(alert.max_price, Decimal("700"))
        self.message.refresh_from_db()
        self.assertEqual(self.message.extra["budget"], "700")


@override_settings(OUTREACH_V2="matching")
class MatchingFitTests(HousingOutreachTestCase):
    def alert(self, **fields) -> HomeAlert:
        values = {"telegram_user_id": 1, "chat_id": 1, "country": "DE", "city": "Berlin", "max_price": Decimal("600"), "currency": "EUR", "property_types": ["room"], "answered": ["budget", "type", "area", "gender", "term"], "complete": True}
        return HomeAlert.objects.create(**(values | fields))

    def offer(self, **data) -> HomeListing:
        listing = self.listing(poster=person_post_fields(user_id=800 + self.message_id, username=f"o_{self.message_id}", name="Owner"), **data)
        # The test posts read alike and review folds them into one ad; here each is its own room.
        HomeListing.objects.filter(pk=listing.pk).update(status=ListingStatus.ACTIVE, canonical=None)
        listing.refresh_from_db()
        return listing

    def test_only_listings_that_provably_fit(self) -> None:
        fits = self.offer(price_amount=550, area="Neukölln", property_type="room")
        self.offer(price_amount=650, area="Neukölln", property_type="room")  # over budget
        self.offer(price_amount=None, area="Neukölln", property_type="room")  # price unknown
        self.offer(price_amount=500, area="Neukölln", property_type="apartment")  # wrong type
        self.offer(price_amount=100, area="Neukölln", property_type="room")  # too low to be a monthly rent
        self.offer(price_amount=120, price_period="week", area="Neukölln", property_type="room")  # weekly
        self.assertEqual(provable_matches(self.alert()), [fits])

    def test_their_area_only(self) -> None:
        inside = self.offer(price_amount=500, area="Neukölln", property_type="room")
        self.offer(price_amount=500, area="Spandau", property_type="room")
        self.assertEqual(provable_matches(self.alert(area="Neukölln")), [inside])

    def test_three_at_most(self) -> None:
        for index, (price, area) in enumerate(((400, "Mitte"), (420, "Pankow"), (440, "Wedding"), (460, "Moabit"))):
            self.offer(price_amount=price, area=area, property_type="room", size_m2=11 + 9 * index)
        self.assertEqual(len(provable_matches(self.alert())), 3)


class FirstMessageV2Tests(HousingOutreachTestCase):
    @override_settings(OUTREACH_V2="first")
    def test_owner_first_message_names_the_sender_and_what_we_are(self) -> None:
        account = OutreachAccount.objects.create(name="fateme")
        listing = self.listing(poster=person_post_fields(name="Pooya"))
        message = OutreachMessage(kind=OutreachKind.P1, recipient_username="sara_b", recipient_name="Pooya", listing=listing, country="DE", city="Berlin", token="t1", account=account)
        text = housing.render(message, timezone.now())
        self.assertTrue(text.startswith("سلام پویا جان، وقت بخیر\n"), text)
        self.assertIn("من فاطمه‌ام از چمدون، یه اپ رایگان توی تلگرام", text)
        self.assertNotIn("http", text)
        self.assertNotIn("@", text)
        self.assertEqual(text, templates.no_emoji(text))
        self.assertTrue(message.variant.startswith("v2"))

    @override_settings(OUTREACH_V2="first")
    def test_seeker_first_message(self) -> None:
        account = OutreachAccount.objects.create(name="monis")
        wanted = self.listing(kind="wanted", price_amount=None, price_max=None, area="Berlin")
        message = OutreachMessage(kind=OutreachKind.S1B, recipient_username="sara_b", recipient_name="سمیرا", listing=wanted, country="DE", city="Berlin", token="t2", account=account)
        text = housing.render(message, timezone.now())
        self.assertTrue(text.startswith("سلام سمیرا جان، وقت بخیر\n"), text)
        self.assertIn("من مونسم از چمدون، یه اپ رایگان توی تلگرام.", text)
        self.assertIn("بودجه‌ی ماهانه‌تون حدوداً چقدره", text)

    def test_v1_unchanged_without_the_switch(self) -> None:
        listing = self.listing()
        message = OutreachMessage(kind=OutreachKind.P1, recipient_username="sara_b", recipient_name="سارا", listing=listing, country="DE", city="Berlin", token="t3")
        text = housing.render(message, timezone.now())
        self.assertIn("از تیم چمدونم.", text)


class KindsTests(HousingOutreachTestCase):
    def test_p5_and_s2_are_off_by_default(self) -> None:
        self.assertNotIn("S2", conf.DEFAULT_KINDS.split(","))
        self.assertNotIn("P5", conf.DEFAULT_KINDS.split(","))
        from config import settings as raw

        if "OUTREACH_ENABLED_KINDS" not in __import__("os").environ:
            self.assertNotIn("S2", raw.OUTREACH_ENABLED_KINDS.split(","))


class SeekerFirstTests(HousingOutreachTestCase):
    def row(self, kind: str, city: str, country: str = "DE", minutes: int = 0) -> OutreachMessage:
        return OutreachMessage.objects.create(
            kind=kind, recipient_username=f"u{OutreachMessage.objects.count()}", country=country, city=city, token=f"sf{OutreachMessage.objects.count()}",
            source_at=timezone.now() - timedelta(minutes=minutes), status=OutreachStatus.QUEUED, text="x",
        )

    def test_seekers_first_germany_first(self) -> None:
        account = OutreachAccount.objects.create(name="monis")
        poster = self.row(OutreachKind.P1, "Toronto", "CA", 1)
        toronto_seeker = self.row(OutreachKind.S1B, "Toronto", "CA", 2)
        berlin_seeker = self.row(OutreachKind.S1B, "Berlin", "DE", 3)
        ordered = seeker_first([poster, toronto_seeker, berlin_seeker], account, timezone.now())
        self.assertEqual(ordered, [berlin_seeker, toronto_seeker, poster])

    def test_strict_even_after_seekers_were_sent(self) -> None:
        # Agent priority 2026-12-18: no half-and-half; posters only when no seeker is due for the account.
        account = OutreachAccount.objects.create(name="monis")
        for n in range(3):
            OutreachMessage.objects.create(kind=OutreachKind.S1, recipient_username=f"done{n}", token=f"done{n}", status=OutreachStatus.SENT, sent_at=timezone.now(), account=account, text="x")
        poster = self.row(OutreachKind.P1, "Toronto", "CA", 1)
        seeker = self.row(OutreachKind.S1B, "Berlin", "DE", 2)
        self.assertEqual(seeker_first([poster, seeker], account, timezone.now()), [seeker, poster])

    def test_poster_goes_when_no_seeker_is_queued(self) -> None:
        account = OutreachAccount.objects.create(name="monis")
        poster = self.row(OutreachKind.P1, "Toronto", "CA", 1)
        self.assertEqual(seeker_first([poster], account, timezone.now()), [poster])

    def test_a_chat_follow_up_is_not_a_seeker_first_message(self) -> None:
        account = OutreachAccount.objects.create(name="monis")
        poster = self.row(OutreachKind.P1, "Toronto", "CA", 1)
        seeker = self.row(OutreachKind.S1B, "Berlin", "DE", 2)
        seeker.conversation_id = 99
        self.assertEqual(seeker_first([poster, seeker], account, timezone.now()), [poster, seeker])


@override_settings(OUTREACH_V2="build_cap")
class BuilderCapTests(HousingOutreachTestCase):
    def test_room_is_twice_the_caps_minus_what_is_queued(self) -> None:
        OutreachAccount.objects.create(name="monis", first_daily_cap=1)
        OutreachAccount.objects.create(name="fateme", first_daily_cap=2)
        OutreachAccount.objects.create(name="sara", first_daily_cap=5, enabled=False)
        self.assertEqual(housing.build_room(timezone.now()), 6)
        OutreachMessage.objects.create(kind=OutreachKind.P1, recipient_username="q1", token="q1", status=OutreachStatus.QUEUED, text="x")
        self.assertEqual(housing.build_room(timezone.now()), 5)

    def test_old_or_switched_off_queued_rows_hold_no_room(self) -> None:
        OutreachAccount.objects.create(name="monis", first_daily_cap=1, fresh_hours=72)
        OutreachAccount.objects.create(name="sara", first_daily_cap=1)
        old = timezone.now() - timedelta(days=20)
        for number in range(5):
            OutreachMessage.objects.create(kind=OutreachKind.P1, recipient_username=f"old{number}", token=f"old{number}", status=OutreachStatus.QUEUED, text="x", source_at=old)
        OutreachMessage.objects.create(kind=OutreachKind.C1, recipient_username="c1", token="c1x", status=OutreachStatus.QUEUED, text="x", source_at=timezone.now())
        self.assertEqual(housing.build_room(timezone.now()), 4)
        OutreachMessage.objects.create(kind=OutreachKind.S1B, recipient_username="mid", token="mid1", status=OutreachStatus.QUEUED, text="x", source_at=timezone.now() - timedelta(days=5))
        self.assertEqual(housing.build_room(timezone.now()), 4)  # past the 48 h horizon: claims reach it only when nothing newer is left
        OutreachMessage.objects.create(kind=OutreachKind.S1B, recipient_username="new", token="new1", status=OutreachStatus.QUEUED, text="x", source_at=timezone.now() - timedelta(hours=20))
        self.assertEqual(housing.build_room(timezone.now()), 3)

    def test_nothing_is_built_when_the_queue_is_full(self) -> None:
        OutreachAccount.objects.create(name="monis", first_daily_cap=1)
        for number in range(2):
            OutreachMessage.objects.create(kind=OutreachKind.S1B, recipient_username=f"q{number}", token=f"q{number}", status=OutreachStatus.QUEUED, text="x")
        self.listing()
        self.assertEqual(OutreachMessage.objects.filter(recipient_username="sara_b").count(), 0)
        self.built()
        self.assertEqual(OutreachMessage.objects.filter(recipient_username="sara_b").count(), 0)
        OutreachMessage.objects.filter(recipient_username="q0").update(status=OutreachStatus.SKIPPED)
        self.built()
        self.assertEqual(OutreachMessage.objects.filter(recipient_username="sara_b").count(), 1)

    def test_rank_by_source_seekers_then_freshness(self) -> None:
        from home.models import HomeSource

        now = timezone.now()
        toronto = HomeChannel.objects.filter(country="CA", city="Toronto").first()
        berlin = HomeChannel.objects.filter(country="DE", city="Berlin").first()
        fresh = self.listing(days_ago=0.1)
        older = self.listing(days_ago=0.5)
        good = HomeSource.objects.create(username="BerlinerHilfe1", country="DE", default_city="Berlin", default_currency="EUR")
        self.source, plain = good, self.source
        hilfe = self.listing(days_ago=1)
        self.source = plain
        seeker = self.listing(days_ago=0.5, kind="wanted", price_amount=None, price_max=600, area="Berlin")
        people = {
            "fresh": housing.Person(1, "a", "", [(fresh, berlin)]),
            "older": housing.Person(2, "b", "", [(older, berlin)]),
            "hilfe": housing.Person(3, "c", "", [(hilfe, berlin)]),
            "seeker": housing.Person(4, "d", "", [(seeker, berlin)]),
            "toronto": housing.Person(5, "e", "", [(fresh, toronto)]),
        }
        order = sorted(people, key=lambda key: housing.person_rank(people[key], now), reverse=True)
        self.assertEqual(order, ["hilfe", "seeker", "fresh", "older", "toronto"])


@override_settings(OUTREACH_V2="warm")
class WarmFollowupTests(V2Case):
    def chat_with_reply(self, hours_ago: float) -> OutreachConversation:
        self.reply("بله موجوده", intent="available")
        conversation = OutreachConversation.objects.get()
        moment = timezone.now() - timedelta(hours=hours_ago)
        conversation.turns.update(created_at=moment)
        OutreachConversation.objects.filter(pk=conversation.pk).update(last_inbound_at=moment)
        conversation.refresh_from_db()
        return conversation

    def views(self, count: int) -> None:
        from home.models import HomeListingStat, StatKind

        start = HomeListingStat.objects.count()
        for number in range(count):
            HomeListingStat.objects.create(listing=self.ad, kind=StatKind.VIEW, telegram_user_id=7000 + start + number)

    @override_settings(OUTREACH_V2="replies,warm")
    def test_one_follow_up_after_24h_with_real_views(self) -> None:
        conversation = self.chat_with_reply(25)
        self.views(4)
        with self.settings_window():
            made = warm.build()
            self.assertEqual(len(made), 1)
            self.assertIn("۴ نفر آگهی‌تون رو تو چمدون دیدن", made[0].text)
            self.assertEqual(warm.build(), [])  # max one per chat
        self.assertEqual(conversation.turns.filter(action=warm.ACTION).count(), 1)

    @override_settings(OUTREACH_V2="replies,warm")
    def test_guards(self) -> None:
        conversation = self.chat_with_reply(25)
        self.views(2)
        with self.settings_window():
            self.assertEqual(warm.build(), [])  # under 3 views: nothing to tell
            self.views(3)
            OutreachMessage.objects.filter(pk=self.message.pk).update(opened_at=timezone.now())
            self.assertEqual(warm.build(), [])  # opened the link
            OutreachMessage.objects.filter(pk=self.message.pk).update(opened_at=None)
            OutreachMessage.objects.create(kind=OutreachKind.P5, conversation=conversation, recipient_username="sara_b", token="p5x", status=OutreachStatus.QUEUED, text="x")
            self.assertEqual(warm.build(), [])  # rule 18: a proactive message is waiting

    @override_settings(OUTREACH_V2="replies,warm")
    def test_not_before_24h(self) -> None:
        self.chat_with_reply(5)
        self.views(5)
        with self.settings_window():
            self.assertEqual(warm.build(), [])

    def settings_window(self):
        from unittest.mock import patch

        return patch("outreach.cities.in_send_window", return_value=True)


@override_settings(OUTREACH_V2="replies,value_card")
class ValueCardTests(V2Case):
    def test_hook_returns_one_link_with_preview_on_top(self) -> None:
        self.reply("سلام", intent="hello")
        conversation = OutreachConversation.objects.get()
        card = v2.send_second_message(conversation)
        self.assertEqual(len(URL.findall(card["text"])), 1)
        self.assertTrue(card.get("photo_url") or (card.get("preview") and card.get("invert_media")))

    def test_the_card_follows_the_first_reply_and_carries_the_link(self) -> None:
        first = self.reply("بله موجوده", intent="available")
        self.assertNotIn("http", first)
        from outreach import agent

        handed = agent.next_reply("niloofar")
        self.assertEqual(OutreachTurn.objects.get(pk=handed["turn_id"]).action, "value_card")
        self.assertTrue(handed.get("preview") or handed.get("photo_url"))
        self.assertEqual(len(URL.findall(handed["text"])), 1)

    def test_the_card_is_dropped_when_they_wrote_first(self) -> None:
        self.reply("بله موجوده", intent="available")
        self.say("یه سوال دیگه", 99)
        from outreach import agent

        handed = agent.next_reply("niloofar")
        self.assertTrue(handed is None or OutreachTurn.objects.get(pk=handed["turn_id"]).action != "value_card")


@override_settings(OUTREACH_V2="replies,value_card", OUTREACH_SERVICE_SECRET="inline-test-secret")
class InlineValueCardTests(V2Case):
    """home/inline_buttons.py through v2's hook: the inline arm queues a glass-button card and no plain card turn."""

    def switch(self, share: int) -> None:
        from outreach.models import OutreachAccount, OutreachSettings

        OutreachAccount.objects.filter(name="niloofar").update(telegram_user_id=7000001)
        OutreachSettings.objects.update_or_create(pk=1, defaults={"inline_buttons_enabled": True, "inline_buttons_share": share})

    def test_inline_arm_queues_a_card_instead_of_the_plain_one(self) -> None:
        from outreach import agent
        from outreach.models import OutreachInlineCard

        self.switch(100)
        self.reply("بله موجوده", intent="available")
        card = OutreachInlineCard.objects.get()
        self.assertEqual(card.conversation.inline_variant, "inline")
        self.assertTrue(card.listing_ids)
        self.assertFalse(OutreachTurn.objects.filter(action="value_card").exists())
        self.assertIsNone(agent.next_reply("niloofar"))

    def test_a_blocked_reply_queues_no_card(self) -> None:
        from unittest.mock import patch

        from outreach import guard
        from outreach.models import OutreachInlineCard

        self.switch(100)
        with patch("outreach.guard.check", side_effect=guard.Blocked("duplicate")), patch("outreach.agent._said_again", return_value=None):
            self.reply("بله موجوده", intent="available")
        self.assertFalse(OutreachInlineCard.objects.exists())
        self.assertFalse(OutreachTurn.objects.filter(action="value_card").exists())

    def test_plain_arm_keeps_the_plain_card(self) -> None:
        from outreach.models import OutreachInlineCard

        self.switch(0)
        self.reply("بله موجوده", intent="available")
        self.assertFalse(OutreachInlineCard.objects.exists())
        self.assertTrue(OutreachTurn.objects.filter(action="value_card").exists())
        self.assertEqual(OutreachConversation.objects.get().inline_variant, "plain")


class V2OffTests(AgentTestCase):
    def test_v1_composer_without_the_switch(self) -> None:
        self.assertFalse(conf.v2("replies"))
        self.say("بله موجوده", 1)
        with model_says(intent="available"):
            handed = self.answer()
        self.assertIsNotNone(handed)
        self.assertFalse(OutreachTurn.objects.filter(action_detail__v2=True).exists())


@override_settings(OUTREACH_V2="replies,matching")
class Audit20261201SeekerTests(V2Case):
    """Audit 2026-12-01 20:15, conv 111 mahboobehta (wanted room near Metrotown, at most 800) T678-T684, in Berlin."""

    def test_area_correction_narrows_the_chat(self) -> None:
        self.seeker_chat()
        self.offers([500, 600])
        self.reply("من دنبال اتاق اطراف نویکلن هستم نهایت ۸۰۰", intent="budget", budget=800)
        text = self.reply("برلین نمی خوام" + chr(10) + "فقط نزدیک نویکلن" + chr(10) + "چون محل کارم اونجاست", intent="field")
        self.assertTrue(text.startswith("باشه، فقط نویکلن."), text)
        self.assertNotIn("http", text)
        self.assertNotIn("تو برلین", text)
        self.message.refresh_from_db()
        self.assertEqual(self.message.extra["area"], "نویکلن")
        self.assertEqual(HomeAlert.objects.get(wanted_listing=self.message.listing).area, "نویکلن")
        later = self.reply("و فقط نویکلن شمالی", intent="budget", budget=800)
        self.assertTrue(later.startswith("باشه، فقط نویکلن شمالی."), later)
        self.assertNotIn("startapp=", later)  # no city-wide feed link; the bot start link may come with a reason

    def test_a_budget_in_the_chat_is_never_asked_again(self) -> None:
        self.seeker_chat()
        self.reply("سلام، دنبال اتاقم، نهایت ۸۰۰", intent="other")
        text = self.reply("آره هنوز دنبالشم", intent="available")
        self.assertNotIn("بودجه", text)
        self.assertIn("۸۰۰ یورو", text)

    def test_i_already_wrote_it_gets_the_fix(self) -> None:
        self.seeker_chat()
        self.say("نهایت ۸۰۰", 90)
        OutreachTurn.objects.filter(direction=TurnDirection.IN).update(status=TurnStatus.DONE)
        text = self.reply("نوشتم براتون که", intent="other")
        self.assertIn("۸۰۰ یورو", text)
        self.assertNotIn("بودجه", text)
        self.assertNotIn("ببخشید", text)

    def test_a_repeated_correction_is_confirmed_or_handed_over_never_silent(self) -> None:
        self.seeker_chat()
        self.offers([500])
        self.reply("تا ۸۰۰", intent="budget", budget=800)
        second = self.reply("گفتم تا ۸۰۰", intent="budget", budget=800)
        self.assertIn("ثبت شد؛ از این به بعد فقط آگهی‌های اتاق تو برلین زیر ۸۰۰ یورو براتون میاد.", second)
        third = self.reply("تا ۸۰۰ دیگه", intent="budget", budget=800)
        self.assertIsNone(third)
        last_in = OutreachTurn.objects.filter(direction=TurnDirection.IN).order_by("-pk").first()
        self.assertEqual(last_in.action_detail.get("blocked"), "uncovered_question")

    def test_counts_leave_out_week_prices_and_stay_totals(self) -> None:
        self.seeker_chat()
        monthly = self.offers([500, 550, 600, 650])
        weekly = self.offers([428])[0]
        HomeListing.objects.filter(pk=weekly.pk).update(price_period="week")
        text = self.reply("تا ۸۰۰", intent="budget", budget=800)
        alert = HomeAlert.objects.get(wanted_listing=self.message.listing)
        fits = provable_matches(alert, limit=50)
        self.assertNotIn(weekly, fits)
        self.assertTrue(set(monthly) <= set(fits))
        self.assertTrue(text.startswith(f"{templates.fa_number(len(fits))} تا "), text)
        self.assertNotIn("۴۲۸", text)


@override_settings(OUTREACH_V2="replies,value_card")
class Audit20261201TownTests(V2Case):
    """Audit 2026-12-01 20:27, conv 113 T694-T696: «این یونیت تو تورنتو نیست، کزویک هست» got «محله‌ی کزویک ... ثبت\n    کردم», two «ممنون» and a line ending on a colon with its link in the next message."""

    def test_wrong_town_is_owned_on_line_one_once(self) -> None:
        self.message.text = "سلام وقت بخیر\nآگهی آپارتمان‌تون تو برلین رو رایگان گذاشتیم تو چمدون.\nمن نیلوفرم از چمدون. هنوز موجوده؟"
        self.message.save()
        text = self.reply("این یونیت تو برلین نیست، پوتسدام هست", intent="field", field="area", value="پوتسدام")
        self.assertTrue(text.startswith("حق با شماست، ببخشید؛ آگهی‌تون رو به اسم پوتسدام ثبت کردم."), text)
        self.assertNotIn("محله", text)
        self.assertLessEqual(text.count("ممنون"), 1)
        self.assertFalse(text.rstrip().endswith((":", "：")), text)
        self.ad.refresh_from_db()
        self.assertTrue(self.ad.area.lower().startswith("potsdam"), self.ad.area)

    def test_one_thanks_and_no_dangling_colon(self) -> None:
        self.assertEqual(v2.one_thanks("ممنون، ثبت شد.\nممنون، آگهی‌تون الان کامل شد:"), "ممنون، ثبت شد.\nآگهی‌تون الان کامل شد:")
