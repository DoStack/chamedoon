"""Home posts (A/B engine): picker, check, texts, A/B balance, send path, automatic approval and stop rules, result and the digest switch."""

from __future__ import annotations

import json
from io import StringIO
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.test import TestCase
from django.utils import timezone

from adminyar import homeposts
from adminyar.models import AdminUser, ForwardLog, PostViewSnapshot, TargetGroup
from home import bot as home_bot
from home.content import schedule
from home.entry import record_open
from home.feedposts import ab, check, copy, first, gate, pick, plan, retone, send, start, stats
from home.models import (
    FeedPostKind,
    FeedPostStatus,
    HomeChannel,
    HomeEntry,
    HomeFeedPost,
    HomeListing,
    HomeMedia,
    HomeSettings,
    MediaStatus,
)
from tests.test_content import NOW, Base, listing

LOW = {"label": "low", "typical": 2200, "n": 20, "pct": -20}
WORDS = ["sunny", "quiet", "renovated", "spacious", "modern", "cozy", "new", "bright"]
GOOD = "{w} one bedroom apartment near transit and shops with laminate floors and a balcony facing the park, ${price:,} per month, bills extra, lease 12 months. Contact @owner{n}"


def photos(item: HomeListing, n: int = 3) -> None:
    for i in range(n):
        HomeMedia.objects.create(source=item.post.source, post=item.post, telegram_message_id=item.post.telegram_message_id * 10 + i,
                                 position=i, status=MediaStatus.STORED, storage_key=f"k{item.pk}-{i}")


def verdict(ok=True, problems=None):
    return SimpleNamespace(ok=True, text=json.dumps({"ok": ok, "problems": problems or [], "note": "n"}), error="")


class Cases(Base):
    """A channel with a few cheap, photographed, clean homes."""

    def home(self, n: int, *, price=None, area="North York", label="low", pics=3, **extra) -> HomeListing:
        price = price or 1700 + n * 7
        item = listing(self.source, GOOD.format(price=price, n=n, w=WORDS[n % len(WORDS)] + " " + "x" * n) + f" street {n * 37} avenue {n * 91}", type="apartment", price=price, area=area, hours_ago=10 + n, **extra)
        HomeListing.objects.filter(pk=item.pk).update(price_eval={**LOW, "label": label})
        item.refresh_from_db()
        photos(item, pics)
        return item


@patch("home.feedposts.check.llm.review_completion", side_effect=lambda *a, **k: verdict())
class CheckTests(Cases):
    def test_clean_ad_passes(self, _llm) -> None:
        self.assertTrue(check.run(self.home(1)).ok)

    def test_model_flags_are_kept(self, llm) -> None:
        llm.side_effect = lambda *a, **k: verdict(False, ["fee", "repost"])
        res = check.run(self.home(1))
        self.assertFalse(res.ok)
        self.assertEqual(res.problems, ["fee", "repost"])

    def test_ok_true_with_problems_is_not_ok(self, llm) -> None:
        llm.side_effect = lambda *a, **k: verdict(True, ["part_price"])
        self.assertFalse(check.run(self.home(1)).ok)

    def test_down_or_unreadable_model_fails_closed(self, llm) -> None:
        llm.side_effect = lambda *a, **k: SimpleNamespace(ok=False, text="", error="down")
        self.assertFalse(check.run(self.home(1)).checked)
        llm.side_effect = lambda *a, **k: SimpleNamespace(ok=True, text="not json", error="")
        res = check.run(self.home(1))
        self.assertEqual((res.ok, res.checked), (False, False))
        llm.side_effect = lambda *a, **k: verdict(True, ["made_up_code"])
        self.assertFalse(check.run(self.home(1)).ok)


@patch("home.feedposts.check.llm.review_completion", side_effect=lambda *a, **k: verdict())
class PickTests(Cases):
    def test_picker_keeps_only_cheap_photographed_clean_active_homes(self, _llm) -> None:
        good = self.home(1)
        self.home(2, label="fair")
        self.home(3, pics=1)
        review = self.home(4)
        HomeListing.objects.filter(pk=review.pk).update(needs_review=True)
        gone = self.home(5)
        HomeListing.objects.filter(pk=gone.pk).update(status="closed")
        old = self.home(6)
        HomeListing.objects.filter(pk=old.pk).update()
        found = pick.first_clean(self.channel, NOW, min_photos=2)
        self.assertEqual(found.listing.pk, good.pk)

    def test_trap_ad_never_reaches_the_model(self, llm) -> None:
        item = listing(self.source, "Dining room for rent in a 2 bedroom apartment in North York, $1,750 per month. Contact @x", type="apartment", price=1750, area="North York")
        HomeListing.objects.filter(pk=item.pk).update(price_eval=LOW)
        photos(item)
        self.assertIsNone(pick.first_clean(self.channel, NOW, min_photos=2))
        llm.assert_not_called()

    def test_model_rejection_skips_to_the_next(self, llm) -> None:
        bad, good = self.home(1, price=1600), self.home(2, price=1750)
        llm.side_effect = lambda prompt, **k: verdict(False, ["fee"]) if f"unit {bad.pk}" in prompt or "owner1" in prompt else verdict()
        self.assertEqual(pick.first_clean(self.channel, NOW, min_photos=2).listing.pk, good.pk)

    def test_shown_home_does_not_come_back_but_a_rejected_one_may(self, _llm) -> None:
        item = self.home(1)
        post = HomeFeedPost.objects.create(channel=self.channel, kind=FeedPostKind.SINGLE, listing_ids=[item.pk], texts={"1": "a", "2": "b"}, status=FeedPostStatus.SENT)
        self.assertIsNone(pick.first_clean(self.channel, NOW, min_photos=2))
        post.status = FeedPostStatus.REJECTED
        post.save()
        self.assertEqual(pick.first_clean(self.channel, NOW, min_photos=2).listing.pk, item.pk)

    def test_three_need_three_different_areas(self, _llm) -> None:
        self.home(1, area="North York")
        self.home(2, area="North York", price=1700)
        self.home(3, area="Scarborough", price=1650)
        self.assertEqual(pick.three_clean(self.channel, NOW), [])
        self.home(4, area="Etobicoke", price=1600)
        self.assertEqual(len(pick.three_clean(self.channel, NOW)), 3)

    def test_still_active_before_sending(self, _llm) -> None:
        item = self.home(1)
        self.assertTrue(pick.still_active([item.pk]))
        HomeListing.objects.filter(pk=item.pk).update(status="closed")
        self.assertFalse(pick.still_active([item.pk]))
        self.assertFalse(pick.still_active([item.pk, 999999]))

    def test_seekers_count_wanted_ads_once(self, _llm) -> None:
        for i, word in enumerate(("نزدیک مترو یونگ", "ترجیحاً بیسمنت تمیز", "فقط برای خانم دانشجو")):
            listing(self.source, f"دنبال اتاق در تورنتو هستم {word} بودجه {500 + i * 100} دلار", kind="wanted", price=500 + i * 100, hours_ago=5 + i)
        self.assertEqual(pick.seekers(self.channel, NOW), 3)


class TextTests(Cases):
    def post(self, item, **extra) -> HomeFeedPost:
        return HomeFeedPost.objects.create(channel=self.channel, kind=FeedPostKind.SINGLE, listing_ids=[item.pk], texts=copy.single(item),
                                           link_label=copy.LINK_LABEL[FeedPostKind.SINGLE], photos=["u1", "u2"], **extra)

    def test_two_versions_and_no_banned_words(self) -> None:
        item = self.home(1, bills_included="no")
        both = copy.single(item)
        self.assertEqual(set(both), {"1", "2"})
        for text in both.values():
            self.assertNotIn("شکار", text)
            self.assertFalse(any(ord(ch) > 0x1F000 for ch in text), "emoji")
            self.assertIn("قبض‌ها جداست", text)
        self.assertIn("۱٬۷۰۷", both["1"])

    def home(self, n, **kw):
        return Cases.home(self, n, **kw)

    def test_price_is_compared_only_when_fair(self) -> None:
        fair = self.home(1)
        self.assertIn("معمولاً حدود", copy.single(fair)["1"])
        small = self.home(2)
        HomeListing.objects.filter(pk=small.pk).update(price_eval={**LOW, "n": 3})
        small.refresh_from_db()
        self.assertNotIn("معمولاً حدود", copy.single(small)["1"])
        dear = self.home(3, label="fair")
        self.assertNotIn("معمولاً حدود", copy.single(dear)["1"])
        wrong_type = self.home(4)
        HomeListing.objects.filter(pk=wrong_type.pk).update(property_type="other")
        wrong_type.refresh_from_db()
        self.assertIsNone(copy.fair_typical(wrong_type))

    def test_album_has_link_and_last_line_text_only_has_no_link(self) -> None:
        item = self.home(1)
        post = self.post(item, version=1)
        out = copy.render(post)
        self.assertIn(f'<a href="{start.url("Toronto", post.pk, 1)}">', out)
        self.assertTrue(out.endswith("\n\n@chamedoon_toronto_khane\n@chamedoon_home_bot"))
        post.photos = []
        self.assertNotIn("<a href", copy.render(post))
        self.assertIn("hp_toronto_", start.param("Toronto", post.pk, 2))

    def test_override_chooses_the_text(self) -> None:
        post = self.post(self.home(1), version=1)
        self.assertEqual(post.shown_version, 1)
        post.version_override = 2
        self.assertEqual(post.shown_version, 2)
        self.assertIn(post.texts["2"].splitlines()[0], copy.render(post))

    def test_three_and_demand_texts(self) -> None:
        homes = [self.home(i, area=a, price=p) for i, a, p in ((1, "North York", 1100), (2, "Scarborough", 1100), (3, "Etobicoke", 1400))]
        both = copy.three(homes)
        self.assertEqual(copy.budget_of(homes), 1500)
        self.assertIn("۱٬۵۰۰", both["1"])
        self.assertIn("۱٬۵۰۰", both["2"])
        dem = copy.demand("Berlin", 70)
        self.assertIn("۷۰", dem["1"])
        self.assertIn("۷۰", dem["2"])


class NewsToneTests(Cases):
    BANNED = ("برخوردیم", "پیدا کردیم", "دیدیم", "پیدا می‌شه")

    def post(self, item, **extra) -> HomeFeedPost:
        return HomeFeedPost.objects.create(channel=self.channel, kind=FeedPostKind.SINGLE, listing_ids=[item.pk], texts=copy.single(item), facts=copy.facts_of(item),
                                           link_label=copy.LINK_LABEL[FeedPostKind.SINGLE], photos=["u1", "u2"], **extra)

    def home(self, n, **kw):
        return Cases.home(self, n, **kw)

    def texts(self) -> list[str]:
        homes = [self.home(i, area=a) for i, a in ((1, "North York"), (2, "Scarborough"), (3, "Etobicoke"))]
        out = [*copy.single(homes[0]).values(), *copy.three(homes).values(), *copy.demand("Berlin", 58).values()]
        return out

    def test_no_discovery_wording_and_brand_has_kasra(self) -> None:
        for text in self.texts():
            for word in self.BANNED:
                self.assertNotIn(word, text)
            self.assertNotIn("چمدون خانه", text)
        for text in self.texts()[:-2]:
            self.assertIn("چمدونِ خانه", text)

    def test_single_is_headline_details_when_cta(self) -> None:
        item = self.home(1)
        one, two = copy.single(item)["1"].splitlines(), copy.single(item)["2"].splitlines()
        self.assertEqual(one[0], "واحد خوش‌قیمت نورث یورک")
        self.assertTrue(two[0].startswith("واحد خوش‌قیمت نورث یورک، ماهی "))
        for lines in (one, two):
            self.assertEqual(lines[-2], "{when} در چمدونِ خانه ثبت شده.")
            self.assertEqual(lines[-1], "برای دیدن این آگهی و بهترین آگهی‌های خونه در تورنتو از چمدونِ خانه استفاده کنید.")

    def test_three_and_demand_state_the_fact(self) -> None:
        homes = [self.home(i, area=a) for i, a in ((1, "North York"), (2, "Scarborough"), (3, "Etobicoke"))]
        one = copy.three(homes)["1"].splitlines()
        self.assertTrue(one[0].startswith("سه واحد خوش‌قیمت تورنتو"))
        self.assertEqual(one[-2], "{when} در چمدونِ خانه ثبت شده‌ان.")
        self.assertIn("بهترین آگهی‌های خونه در تورنتو از چمدونِ خانه", one[-1])
        self.assertTrue(copy.demand("Berlin", 58)["1"].startswith("این هفته ۵۸ نفر تو برلین دنبال خونه‌ان."))
        self.assertTrue(copy.demand("Berlin", 58)["2"].startswith("این هفته ۵۸ نفر تو برلین دنبال خونه‌ان."))

    def test_cta_names_the_channel_city_not_the_suburb(self) -> None:
        item = self.home(1, area="Thornhill")
        HomeListing.objects.filter(pk=item.pk).update(city="Richmond Hill")
        item.refresh_from_db()
        self.assertIn("خونه در تورنتو از", copy.single(item, "Toronto")["1"])
        self.assertIn("خونه در تورنتو از", copy.three([item, item, item], "Toronto")["2"])

    def test_when_word_follows_the_real_posting_time(self) -> None:
        tz = schedule.tz_of(self.channel)
        now = timezone.now()
        self.assertEqual(copy.when_text([now - timedelta(minutes=5)], now, tz), "امروز")
        self.assertEqual(copy.when_text([now - timedelta(days=2)], now, tz), "این هفته")
        self.assertEqual(copy.when_text([now - timedelta(days=10)], now, tz), "هفته‌ی گذشته")
        self.assertEqual(copy.when_text([now, now - timedelta(days=3)], now, tz), "این هفته")
        self.assertEqual(copy.when_text([], now, tz), "اخیراً")

    def test_render_fills_the_when_word_and_old_posts_are_untouched(self) -> None:
        item = self.home(1)
        post = self.post(item, version=1)
        out = copy.render(post)
        self.assertNotIn("{when}", out)
        self.assertRegex(out, r"(امروز|این هفته|هفته‌ی گذشته) در چمدونِ خانه ثبت شده\.")
        post.facts = {}  # an older draft without a posting time
        self.assertIn("اخیراً در چمدونِ خانه ثبت شده.", copy.render(post))
        post.texts = {"1": "متن قدیمی", "2": "x"}
        self.assertIn("متن قدیمی", copy.render(post))


class RetoneTests(Cases):
    OLD = {"1": "به این آگهی برخوردیم", "2": "پیدا کردیم"}

    def test_waiting_posts_are_rewritten_and_sent_ones_are_not(self) -> None:
        item = self.home(1)
        base = dict(channel=self.channel, kind=FeedPostKind.SINGLE, listing_ids=[item.pk], texts=self.OLD, facts={"place": "x", "price": "y"}, photos=["a", "b"])
        draft = HomeFeedPost.objects.create(**base, status=FeedPostStatus.DRAFT)
        ok = HomeFeedPost.objects.create(**base, status=FeedPostStatus.APPROVED, version=2)
        sent = HomeFeedPost.objects.create(**base, status=FeedPostStatus.SENT)
        gone = HomeFeedPost.objects.create(**{**base, "listing_ids": [999999]}, status=FeedPostStatus.DRAFT)
        demand = HomeFeedPost.objects.create(channel=self.channel, kind=FeedPostKind.DEMAND, texts=self.OLD, facts={"seekers": 58, "days": 7}, status=FeedPostStatus.DRAFT)
        done, skipped = retone.retone_waiting()
        self.assertEqual((done, skipped), ([draft.pk, ok.pk, demand.pk], [gone.pk]))
        for post in (draft, ok, demand, gone, sent):
            post.refresh_from_db()
        self.assertNotIn("برخوردیم", draft.texts["1"])
        self.assertIn("{when}", draft.texts["1"])
        self.assertEqual((ok.version, ok.status, ok.photos), (2, FeedPostStatus.APPROVED, ["a", "b"]))
        self.assertIn("posted_at", ok.facts)
        self.assertEqual(draft.facts["place"], copy.facts_of(item)["place"])
        self.assertTrue(demand.texts["1"].startswith("این هفته ۵۸ نفر"))
        self.assertEqual(gone.texts, self.OLD)
        self.assertEqual(sent.texts, self.OLD)
        self.assertEqual(retone.retone_waiting()[0], [draft.pk, ok.pk, demand.pk])  # idempotent

    def test_three_is_rewritten_with_each_posting_time(self) -> None:
        homes = [self.home(i, area=a) for i, a in ((1, "North York"), (2, "Scarborough"), (3, "Etobicoke"))]
        post = HomeFeedPost.objects.create(channel=self.channel, kind=FeedPostKind.THREE, listing_ids=[h.pk for h in homes], texts=self.OLD, facts={}, status=FeedPostStatus.DRAFT)
        self.assertTrue(retone.retone(post))
        post.refresh_from_db()
        self.assertEqual(len(post.facts["listings"]), 3)
        self.assertTrue(all("posted_at" in f for f in post.facts["listings"]))
        self.assertNotIn("{when}", copy.render(post))

    def test_command_dry_run_rolls_back(self) -> None:
        item = self.home(1)
        post = HomeFeedPost.objects.create(channel=self.channel, kind=FeedPostKind.SINGLE, listing_ids=[item.pk], texts=self.OLD, facts={}, status=FeedPostStatus.DRAFT)
        out = StringIO()
        from django.core.management import call_command
        call_command("feedpost_retone", "--dry-run", stdout=out)
        post.refresh_from_db()
        self.assertEqual(post.texts, self.OLD)
        self.assertIn(str(post.pk), out.getvalue())


class StartTests(Cases):
    def test_param_parse_and_one_tap_one_row(self) -> None:
        item = self.home(1)
        post = HomeFeedPost.objects.create(channel=self.channel, kind=FeedPostKind.SINGLE, listing_ids=[item.pk], texts={"1": "a", "2": "b"}, version=2)
        param = start.param("Toronto", post.pk, 2)
        self.assertTrue(record_open(4242, param))
        self.assertFalse(record_open(4242, param))  # a retry is not a second open
        row = HomeEntry.objects.get(start_param=param)
        self.assertEqual((row.source, row.city, row.action), ("hp", "toronto", "all"))
        self.assertEqual(stats.post_numbers(post)["opens"], 1)

    def test_single_opens_its_listing_other_kinds_open_the_feed(self) -> None:
        item = self.home(1)
        one = HomeFeedPost.objects.create(channel=self.channel, kind=FeedPostKind.SINGLE, listing_ids=[item.pk], texts={})
        three = HomeFeedPost.objects.create(channel=self.channel, kind=FeedPostKind.THREE, listing_ids=[item.pk], texts={})
        self.assertEqual(start.single_listing_of(start.param("Toronto", one.pk, 1)), item.pk)
        self.assertIsNone(start.single_listing_of(start.param("Toronto", three.pk, 1)))
        self.assertIsNone(start.single_listing_of(start.param("Toronto", one.pk, 1, demand=True)))
        self.assertIsNone(start.single_listing_of("hp_toronto_999_1"))
        self.assertIsNone(start.single_listing_of("junk"))

    def test_resolve_start(self) -> None:
        from home_api.views import resolve_start

        item = self.home(1)
        post = HomeFeedPost.objects.create(channel=self.channel, kind=FeedPostKind.SINGLE, listing_ids=[item.pk], texts={})
        out = resolve_start(start.param("Toronto", post.pk, 1))
        self.assertEqual((out["kind"], out["listing_id"]), ("listing", item.pk))
        self.assertEqual(out["src"], "hp-toronto")
        city = resolve_start("hp_toronto_9999_1")
        self.assertEqual(city["kind"], "city")

    def home(self, n, **kw):
        return Cases.home(self, n, **kw)


class AbTests(Cases):
    def test_cells_stay_level_in_a_channel_and_kind(self) -> None:
        seen = []
        for _ in range(8):
            version, hour = ab.assign(self.channel, FeedPostKind.SINGLE)
            seen.append((version, hour))
            HomeFeedPost.objects.create(channel=self.channel, kind=FeedPostKind.SINGLE, texts={}, version=version, hour=hour, status=FeedPostStatus.SENT)
        self.assertEqual(sum(1 for v, _ in seen if v == 1), 4)
        self.assertEqual(sum(1 for _, h in seen if h == 12), 4)
        for cell in ab.CELLS:
            self.assertEqual(seen.count(cell), 2)

    def test_other_kinds_count_apart(self) -> None:
        HomeFeedPost.objects.create(channel=self.channel, kind=FeedPostKind.SINGLE, texts={}, version=1, hour=12, status=FeedPostStatus.SENT)
        self.assertEqual(ab.assign(self.channel, FeedPostKind.THREE), (1, 12))


class SendTests(Cases):
    def make(self, **extra) -> HomeFeedPost:
        item = self.home(1)
        base = dict(channel=self.channel, kind=FeedPostKind.SINGLE, listing_ids=[item.pk], texts=copy.single(item), link_label=copy.LINK_LABEL[FeedPostKind.SINGLE],
                    photos=["u1", "u2", "u3"], status=FeedPostStatus.APPROVED, send_after=NOW - timedelta(minutes=5), facts=copy.facts_of(item))
        base.update(extra)
        return HomeFeedPost.objects.create(**base)

    def test_album_photo_and_text_paths(self) -> None:
        post = self.make()
        with patch("home.feedposts.send.bot.send_album", return_value=[11, 12, 13]) as album:
            self.assertTrue(send.deliver(post, NOW))
        album.assert_called_once()
        post.refresh_from_db()
        self.assertEqual((post.status, post.message_id, post.message_ids), (FeedPostStatus.SENT, 11, [11, 12, 13]))
        one = self.make(photos=["u1"])
        with patch("home.feedposts.send.bot.send_photo", return_value=[21]) as photo, patch("home.feedposts.gate.check_post", return_value=gate.Verdict()):
            send.deliver(one, NOW)
        self.assertIn("url", photo.call_args.kwargs["buttons"])
        text = self.make(photos=[], kind=FeedPostKind.DEMAND, listing_ids=[], button_label="گذاشتن آگهی")
        with patch("home.feedposts.send.bot.send_message", return_value=[31]) as msg, patch("home.feedposts.gate.pick.seekers", return_value=40):
            send.deliver(text, NOW)
        self.assertTrue(msg.call_args.kwargs["buttons"]["url"].endswith("_post"))

    def test_not_due_not_approved_and_gone_listing_do_not_send(self) -> None:
        later = self.make(send_after=NOW + timedelta(hours=2))
        with patch("home.feedposts.send.bot.send_album") as album:
            self.assertFalse(send.deliver(later, NOW))
            draft = self.make(status=FeedPostStatus.DRAFT)
            self.assertFalse(send.deliver(draft, NOW))
            gone = self.make()
            HomeListing.objects.filter(pk__in=gone.listing_ids).update(status="closed")
            self.assertFalse(send.deliver(gone, NOW))
        album.assert_not_called()
        gone.refresh_from_db()
        self.assertEqual((gone.status, gone.error), (FeedPostStatus.EXPIRED, "auto: listing_gone"))

    def test_courier_and_disabled_channels_never_get_it(self) -> None:
        post = self.make()
        with patch("home.guard.is_courier_channel", return_value=True), patch("home.feedposts.send.bot.send_album") as album:
            self.assertFalse(send.deliver(post, NOW))
        album.assert_not_called()
        post.refresh_from_db()
        self.assertEqual(post.status, FeedPostStatus.EXPIRED)

    def test_telegram_errors_retry_or_fail(self) -> None:
        post = self.make()
        with patch("home.feedposts.send.bot.send_album", side_effect=home_bot.BotError("slow", 429, 5)):
            self.assertFalse(send.deliver(post, NOW))
        post.refresh_from_db()
        self.assertEqual(post.status, FeedPostStatus.APPROVED)
        with patch("home.feedposts.send.bot.send_album", side_effect=home_bot.BotError("bad photo", 400, None)):
            self.assertFalse(send.deliver(post, NOW))
        post.refresh_from_db()
        self.assertEqual(post.status, FeedPostStatus.FAILED)
        self.assertIn("400", post.error)
        self.channel.refresh_from_db()
        self.assertIsNotNone(self.channel.feed_stopped_at)  # a refusing channel stops at once

    def test_send_to_a_private_chat(self) -> None:
        post = self.make()
        with patch("home.feedposts.send.bot.send_album", return_value=[1]) as album:
            send.send_to(post, 777)
        self.assertEqual(album.call_args.args[0], 777)


class ResultTests(Cases):
    def sent(self, channel_msg: int, version: int, views: int, opens: int) -> HomeFeedPost:
        post = HomeFeedPost.objects.create(channel=self.channel, kind=FeedPostKind.SINGLE, listing_ids=[], texts={"1": "a", "2": "b"}, version=version,
                                           status=FeedPostStatus.SENT, message_id=channel_msg, views=views)
        for i in range(opens):
            HomeEntry.objects.create(telegram_user_id=1000 + i, start_param=start.param("Toronto", post.pk, version), source="hp", city="toronto", action="all")
        return post

    def test_views_come_from_the_newest_snapshot(self) -> None:
        post = HomeFeedPost.objects.create(channel=self.channel, kind=FeedPostKind.SINGLE, texts={}, status=FeedPostStatus.SENT, message_id=50)
        PostViewSnapshot.objects.create(channel=self.channel, message_id=50, views=80, forwards=2, at=NOW - timedelta(hours=5))
        PostViewSnapshot.objects.create(channel=self.channel, message_id=50, views=120, forwards=3, at=NOW)
        self.assertEqual(stats.fill_views(), 1)
        post.refresh_from_db()
        self.assertEqual(post.views, 120)
        self.assertEqual(stats.fill_views(), 0)

    def test_verdict_needs_600_views_each_and_a_real_difference(self) -> None:
        self.sent(1, 1, 500, 80)
        self.sent(2, 2, 700, 20)
        self.assertEqual(stats.verdict(stats.by_version()), stats.UNKNOWN)  # 500 < 600
        self.sent(3, 1, 200, 30)
        out = stats.by_version()
        self.assertEqual((out[1].views, out[1].opens, out[2].views, out[2].opens), (700, 110, 700, 20))
        self.assertEqual(stats.verdict(out), "متن ۱")

    def test_no_clear_winner_is_unknown(self) -> None:
        self.sent(1, 1, 1000, 100)
        self.sent(2, 2, 1000, 105)
        self.assertEqual(stats.verdict(stats.by_version()), stats.UNKNOWN)
        self.assertEqual(stats.verdict({1: stats.VersionStats(1), 2: stats.VersionStats(2)}), stats.UNKNOWN)

    def test_p_value_edges(self) -> None:
        self.assertEqual(stats.p_value(0, 0, 1, 10), 1.0)
        self.assertEqual(stats.p_value(0, 100, 0, 100), 1.0)
        self.assertLess(stats.p_value(50, 100, 10, 100), 0.001)

    def test_forwards_and_contacts_are_counted(self) -> None:
        post = self.sent(60, 1, 100, 2)
        group = TargetGroup.objects.create(username="g1", channel=self.channel)
        ForwardLog.objects.create(group=group, group_message_id=1, channel=self.channel, channel_message_id=60, source="agent", posted_at=NOW)
        self.assertEqual(stats.post_numbers(post)["forwards"], 1)


@patch("home.feedposts.check.llm.review_completion", side_effect=lambda *a, **k: verdict())
class AutoApproveTests(Cases):
    def setUp(self) -> None:
        super().setUp()
        HomeChannel.objects.exclude(pk=self.channel.pk).update(enabled=False)
        self.item = self.home(1)

    def draft(self, **extra) -> HomeFeedPost:
        base = dict(channel=self.channel, kind=FeedPostKind.SINGLE, listing_ids=[self.item.pk], texts=copy.single(self.item), link_label="x", photos=["u1", "u2"],
                    facts=copy.facts_of(self.item), version=1, hour=12, send_after=NOW + timedelta(hours=3), week_key="z")
        base.update(extra)
        return HomeFeedPost.objects.create(**base)

    def test_clean_draft_is_approved_without_anyone(self, _llm) -> None:
        post = self.draft()
        self.assertEqual(gate.approve_pending(NOW)["approved"], [post.pk])
        post.refresh_from_db()
        self.assertEqual((post.status, post.approved_by, post.error), (FeedPostStatus.APPROVED, None, ""))
        self.assertIsNotNone(post.approved_at)

    def test_old_asked_drafts_go_through_the_same_checks(self, _llm) -> None:
        post = self.draft(status=FeedPostStatus.ASKED)
        gate.approve_pending(NOW)
        post.refresh_from_db()
        self.assertEqual(post.status, FeedPostStatus.APPROVED)

    def test_a_tick_makes_approves_and_the_digest_waits_for_the_first_send(self, _llm) -> None:
        for i in range(2, 6):
            self.home(i, area=["North York", "Scarborough", "Etobicoke", "Markham", "Brampton"][i - 1], price=1500 + i * 10)
        with patch("home.feedposts.plan.pick_photos", return_value=["u1", "u2"]):
            out = plan.tick(NOW)
        self.assertEqual(len(out["drafts"]), 1)
        self.assertEqual(out["approved"], out["drafts"])
        self.assertFalse(plan.live())

    def test_model_flag_closes_the_post_with_the_reason(self, llm) -> None:
        llm.side_effect = lambda *a, **k: verdict(False, ["fee"])
        post = self.draft()
        self.assertEqual(gate.approve_pending(NOW)["rejected"], [post.pk])
        post.refresh_from_db()
        self.assertEqual(post.status, FeedPostStatus.REJECTED)
        self.assertIn("fee", post.error)

    def test_model_down_means_not_sent_for_now_and_tried_again(self, llm) -> None:
        llm.side_effect = lambda *a, **k: SimpleNamespace(ok=False, text="", error="down")
        post = self.draft()
        self.assertEqual(gate.approve_pending(NOW)["waiting"], [post.pk])
        post.refresh_from_db()
        self.assertEqual(post.status, FeedPostStatus.DRAFT)
        self.assertIn("model_unavailable", post.error)
        llm.side_effect = lambda *a, **k: verdict()
        gate.approve_pending(NOW)
        post.refresh_from_db()
        self.assertEqual((post.status, post.error), (FeedPostStatus.APPROVED, ""))

    def test_rules_facts_photos_and_listing_each_close_the_post(self, _llm) -> None:
        few = self.draft(photos=["u1"])
        gone = self.draft()
        HomeListing.objects.filter(pk=self.item.pk).update(status="closed")
        self.assertEqual(sorted(gate.approve_pending(NOW)["rejected"]), sorted([few.pk, gone.pk]))
        few.refresh_from_db()
        self.assertEqual(few.error, "auto: listing_gone")
        HomeListing.objects.filter(pk=self.item.pk).update(status="active")
        photo = self.draft(photos=["u1"])
        self.assertEqual(gate.check_post(photo, now=NOW).reasons, ["photos_missing"])
        changed = self.draft()  # facts stored now
        HomeListing.objects.filter(pk=self.item.pk).update(area="Elsewhere", price_amount=2500)
        reasons = gate.check_post(changed, now=NOW).reasons
        self.assertIn("facts_differ_from_ad", reasons)

    def test_switch_off_plans_approves_and_sends_nothing(self, _llm) -> None:
        post = self.draft()
        HomeSettings.objects.update_or_create(pk=1, defaults={"feed_posts_on": False})
        self.assertEqual(gate.approve_pending(NOW), {"approved": [], "rejected": [], "waiting": []})
        self.assertEqual(plan.plan(NOW), [])
        post.status = FeedPostStatus.APPROVED
        post.save()
        with patch("home.feedposts.send.bot.send_album") as album:
            self.assertFalse(send.deliver(post, NOW + timedelta(hours=4)))
        album.assert_not_called()

    def test_two_failures_in_a_row_stop_the_channel_and_the_owner_hears_once(self, _llm) -> None:
        first_post = self.draft(status=FeedPostStatus.APPROVED, send_after=NOW - timedelta(minutes=5))
        with patch("home.feedposts.send.bot.send_album", side_effect=home_bot.BotError("oops", 500)):
            send.deliver(first_post, NOW)
            self.channel.refresh_from_db()
            self.assertIsNone(self.channel.feed_stopped_at)
            self.assertEqual(self.channel.feed_fail_streak, 1)
            send.deliver(first_post, NOW)
        self.channel.refresh_from_db()
        self.assertIsNotNone(self.channel.feed_stopped_at)
        self.assertIn("twice", self.channel.feed_stop_reason)
        bot = MagicMock()
        with patch("adminyar.homeposts.conf.owner_ids", return_value={1}):
            self.assertEqual(homeposts.tell_stops(bot), 1)
            self.assertEqual(homeposts.tell_stops(bot), 0)
        bot.send.assert_called_once()
        self.assertIn(self.channel.username, bot.send.call_args.args[1])
        self.assertEqual(plan.plan(NOW), [])  # a stopped channel gets no new draft
        waiting = self.draft(status=FeedPostStatus.APPROVED, send_after=NOW - timedelta(minutes=1))
        with patch("home.feedposts.send.bot.send_album") as album:
            self.assertFalse(send.deliver(waiting, NOW))
        album.assert_not_called()
        waiting.refresh_from_db()
        self.assertEqual((waiting.status, waiting.error), (FeedPostStatus.EXPIRED, "channel_stopped"))

    def test_a_success_resets_the_count_and_a_rate_limit_is_not_a_failure(self, _llm) -> None:
        post = self.draft(status=FeedPostStatus.APPROVED, send_after=NOW - timedelta(minutes=5))
        with patch("home.feedposts.send.bot.send_album", side_effect=home_bot.BotError("busy", 500)):
            send.deliver(post, NOW)
        with patch("home.feedposts.send.bot.send_album", side_effect=home_bot.BotError("slow", 429, 7)):
            send.deliver(post, NOW)
        self.channel.refresh_from_db()
        self.assertEqual((self.channel.feed_fail_streak, self.channel.feed_stopped_at), (1, None))
        with patch("home.feedposts.send.bot.send_album", return_value=[1, 2]):
            self.assertTrue(send.deliver(post, NOW))
        self.channel.refresh_from_db()
        self.assertEqual(self.channel.feed_fail_streak, 0)

    def test_no_owner_buttons_or_previews_remain(self, _llm) -> None:
        self.assertFalse(hasattr(homeposts, "on_callback") or hasattr(homeposts, "ask") or hasattr(homeposts, "preview"))


@patch("home.feedposts.check.llm.review_completion", side_effect=lambda *a, **k: verdict())
class PlanTests(Cases):
    def setUp(self) -> None:
        super().setUp()
        HomeChannel.objects.exclude(pk=self.channel.pk).update(enabled=False)

    def test_one_draft_per_channel_then_quota_and_open_post_stop_more(self, _llm) -> None:
        for i in range(1, 6):
            self.home(i, area=["North York", "Scarborough", "Etobicoke", "Markham", "Brampton"][i - 1], price=1500 + i * 10)
        with patch("home.feedposts.plan.pick_photos", return_value=["u1", "u2"]):
            made = plan.plan(NOW)
            self.assertEqual(len(made), 1)
            self.assertEqual(made[0].kind, FeedPostKind.THREE)
            self.assertEqual(plan.plan(NOW), [])  # one is still waiting
            made[0].status = FeedPostStatus.SENT
            made[0].save()
            second = plan.plan(NOW)
            self.assertEqual([p.kind for p in second], [FeedPostKind.SINGLE])
            second[0].status = FeedPostStatus.SENT
            second[0].save()
            third = plan.plan(NOW)
            self.assertEqual(len(third), 1)
            third[0].status = FeedPostStatus.SENT
            third[0].save()
            self.assertEqual(plan.plan(NOW), [])  # Toronto quota is 3

    def test_no_good_home_no_post(self, _llm) -> None:
        self.assertEqual(plan.plan(NOW), [])

    def test_demand_needs_enough_seekers(self, _llm) -> None:
        de, _ = HomeChannel.objects.update_or_create(country="DE", city="Berlin", defaults={"username": "chamedoon_berlin_khane", "chat_id": -1002, "enabled": True})
        self.assertIsNone(plan.create_draft(de, NOW, FeedPostKind.DEMAND, 0, "k", [de]))
        with patch("home.feedposts.plan.pick.seekers", return_value=30):
            draft = plan.create_draft(de, NOW, FeedPostKind.DEMAND, 0, "k", [de])
        self.assertEqual((draft.kind, draft.button_label, draft.facts["seekers"]), (FeedPostKind.DEMAND, copy.DEMAND_BUTTON, 30))
        self.assertEqual(plan.kind_for(de, 0), [FeedPostKind.DEMAND, FeedPostKind.SINGLE])

    def test_slots_are_local_hours_in_the_future(self, _llm) -> None:
        slot = plan.slot_for(self.channel, NOW, 0, 20)
        self.assertEqual(slot.astimezone(schedule.tz_of(self.channel)).hour, 20)
        self.assertGreaterEqual(slot, NOW + timedelta(hours=1))
        self.assertGreater(plan.next_hour(self.channel, NOW, 12), NOW)

    def test_tidy_moves_late_approved_and_closes_old_unapproved(self, _llm) -> None:
        late = HomeFeedPost.objects.create(channel=self.channel, kind=FeedPostKind.SINGLE, texts={}, status=FeedPostStatus.APPROVED, hour=12, send_after=NOW - timedelta(hours=5))
        old = HomeFeedPost.objects.create(channel=self.channel, kind=FeedPostKind.SINGLE, texts={}, status=FeedPostStatus.ASKED, send_after=NOW - timedelta(hours=40))
        fresh = HomeFeedPost.objects.create(channel=self.channel, kind=FeedPostKind.SINGLE, texts={}, status=FeedPostStatus.ASKED, send_after=NOW + timedelta(hours=2))
        self.assertEqual(plan.tidy(NOW), 1)
        for p in (late, old, fresh):
            p.refresh_from_db()
        self.assertGreater(late.send_after, NOW)
        self.assertEqual(old.status, FeedPostStatus.EXPIRED)
        self.assertEqual(fresh.status, FeedPostStatus.ASKED)

    def test_tick_sends_due_approved_posts(self, _llm) -> None:
        item = self.home(1)
        due = HomeFeedPost.objects.create(channel=self.channel, kind=FeedPostKind.SINGLE, listing_ids=[item.pk], texts=copy.single(item), photos=["a", "b"], facts=copy.facts_of(item),
                                          link_label="x", status=FeedPostStatus.APPROVED, send_after=NOW - timedelta(minutes=1), week_key="z")
        with patch("home.feedposts.send.bot.send_album", return_value=[7, 8]):
            out = plan.tick(NOW)
        self.assertEqual(out["sent"], [due.pk])
        self.assertTrue(plan.live())


class DigestSwitchTests(Cases):
    def test_digest_off_once_a_post_is_sent_and_weekly_still_runs(self) -> None:
        self.assertFalse(schedule.feed_posts_live())
        with patch("home.feedposts.plan.tick", return_value={}) as feed:
            schedule.tick(NOW, kinds=None)
        feed.assert_called_once()
        HomeFeedPost.objects.create(channel=self.channel, kind=FeedPostKind.SINGLE, texts={}, status=FeedPostStatus.APPROVED)
        self.assertFalse(schedule.feed_posts_live())  # approved is not enough: the first one has to go out
        HomeFeedPost.objects.create(channel=self.channel, kind=FeedPostKind.SINGLE, texts={}, status=FeedPostStatus.SENT)
        self.assertTrue(schedule.feed_posts_live())
        with patch("home.content.schedule._attempt") as attempt, patch("home.feedposts.plan.tick", return_value={}):
            schedule.tick(NOW, kinds=None)
        kinds = [str(c.args[1]) if len(c.args) > 1 else "" for c in attempt.call_args_list]
        self.assertFalse(any("daily" in k for k in kinds))

    def test_a_tick_failure_never_stops_the_runner(self) -> None:
        with patch("home.feedposts.plan.tick", side_effect=RuntimeError("x")):
            report = schedule.tick(NOW, kinds=None)
        self.assertIn("feed_posts", report)


@patch("home.feedposts.check.llm.review_completion", side_effect=lambda *a, **k: verdict())
class FirstPostTests(Cases):
    def test_seed_is_idempotent_and_replaces_a_gone_home(self, _llm) -> None:
        with patch("home.publish.photo_urls", return_value=["a", "b", "c", "d"]):
            self.home(1)
            made = first.seed(NOW)
            made_again = first.seed(NOW)
        self.assertEqual(made_again, [])
        self.assertTrue(all(p.status == FeedPostStatus.DRAFT for p in made))
        for p in made:
            self.assertEqual(p.send_after > NOW, True)


class SeedCommandTests(Cases):
    def test_without_the_homes_a_replacement_draft_is_made_and_nothing_twice(self) -> None:
        from django.core.management import call_command

        with patch("home.feedposts.check.llm.review_completion", side_effect=lambda *a, **k: verdict()), patch("home.feedposts.plan.pick_photos", return_value=["a", "b"]):
            self.home(1)
            made = first.seed(NOW)  # none of the ids of the first posts exist here
            self.assertTrue(all(p.status == FeedPostStatus.DRAFT for p in made))
            self.assertFalse({12012, 11014, 11876}.intersection(i for p in made for i in p.listing_ids))
            out = StringIO()
            call_command("feedpost_seed", "--dry-run", stdout=out)
            self.assertIn("nothing to make", out.getvalue()) if not made else None
            self.assertEqual(HomeFeedPost.objects.count(), len(made))  # the dry run rolled back

    def test_posts_with_their_homes_use_the_approved_texts_word_for_word(self) -> None:
        one = self.home(1)
        three = [self.home(i, area=a) for i, a in ((2, "North York"), (3, "Scarborough"), (4, "Etobicoke"))]
        table = [
            {"city": "toronto", "kind": FeedPostKind.SINGLE, "ids": [one.pk], "link": "L1", "photos": 2, "texts": {"1": "t1", "2": "t2"}},
            {"city": "toronto", "kind": FeedPostKind.THREE, "ids": [h.pk for h in three], "link": "L3", "photos": 1, "texts": {"1": "x1", "2": "x2"}},
            {"city": "toronto", "kind": FeedPostKind.DEMAND, "ids": [], "texts": None},
            {"city": "nowhere", "kind": FeedPostKind.SINGLE, "ids": [1], "link": "x", "photos": 1, "texts": {}},
        ]
        with patch.object(first, "FIRST", table), patch("home.publish.photo_urls", return_value=["a", "b", "c"]):
            made = first.seed(NOW)
            self.assertEqual([p.kind for p in made], [FeedPostKind.SINGLE, FeedPostKind.THREE])  # demand: too few seekers here
            self.assertEqual((made[0].texts, made[0].photos, made[0].link_label), ({"1": "t1", "2": "t2"}, ["a", "b"], "L1"))
            self.assertEqual(made[1].photos, ["a", "a", "a"])
            self.assertEqual(first.seed(NOW), [])
            with patch("home.feedposts.first.pick.seekers", return_value=40):
                demand = first.seed(NOW)
            self.assertEqual([p.kind for p in demand], [FeedPostKind.DEMAND])


class CheckPromptTests(TestCase):
    def test_running_costs_are_not_a_problem_but_one_off_payments_are(self):
        assert "Monthly running costs are never a problem" in check.SYSTEM
        assert "share of utilities" in check.SYSTEM
        assert "key money" in check.SYSTEM
        assert "only when the ad text clearly shows" in check.SYSTEM
        assert "count it as broken" not in check.SYSTEM
