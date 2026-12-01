"""Pulse promo page: forwards per group, per admin, channel post views, feed."""

import re
from datetime import timedelta
from datetime import timezone as dt_timezone
from types import SimpleNamespace

from django.core.cache import cache
from django.test import RequestFactory, TestCase, override_settings
from django.utils import timezone

from adminyar import forwards
from adminyar.models import AdminUser, AuditLog, ChannelDayStats, ForwardLog, PostViewSnapshot
from home.models import HomeChannel
from pulse import promo, views


def _templates():
    from copy import deepcopy
    from pathlib import Path

    from django.conf import settings

    engines = deepcopy(settings.TEMPLATES)
    engines[0]["DIRS"] = [*engines[0].get("DIRS", []), Path(__file__).resolve().parent.parent / "pulse" / "templates"]
    return engines


PAGE = {"PULSE_ADMIN_ORIGIN": "https://admin.example"}


def staff_get(path):
    request = RequestFactory().get(path)
    request.user = SimpleNamespace(is_authenticated=True, is_active=True, is_staff=True, get_username=lambda: "m")
    return request


class PromoTests(TestCase):
    def setUp(self):
        cache.clear()
        self.channel, _ = HomeChannel.objects.update_or_create(country="DE", city="Hamburg", defaults={"username": "chamedoon_hamburg_khane", "chat_id": -100555})
        self.sara = AdminUser.objects.create(telegram_user_id=1, name="سارا", team_account="sara")
        self.monis = AdminUser.objects.create(telegram_user_id=2, name="مونس", team_account="monis")
        self.group = forwards.create_group(forwards.MessageRef(username="iranian_hamburg"), self.channel, self.sara)
        self.now = timezone.now()
        self.at = self.now - timedelta(hours=30)
        self.fw = ForwardLog.objects.create(
            group=self.group, group_message_id=10, admin_user=self.sara, account="sara", channel=self.channel, channel_message_id=55,
            posted_at=self.at, views_start=100, views_24h=160, alive=True,
        )
        ForwardLog.objects.create(group=self.group, group_message_id=11, source="agent", account="monis", channel=self.channel, posted_at=self.at - timedelta(hours=8), alive=False)
        PostViewSnapshot.objects.create(channel=self.channel, message_id=55, views=100, at=self.at - timedelta(minutes=5))
        PostViewSnapshot.objects.create(channel=self.channel, message_id=55, views=120, at=self.at + timedelta(minutes=60))
        PostViewSnapshot.objects.create(channel=self.channel, message_id=55, views=160, at=self.at + timedelta(hours=24))
        ChannelDayStats.objects.create(channel=self.channel, day=(self.now - timedelta(days=1)).date(), views_by_source={"Groups": 40, "Followers": 25}, new_followers_by_source={"Groups": 3}, joined=5)
        AuditLog.objects.create(telegram_user_id=1, admin_user=self.sara, action="photo_attach", result="ok")
        AuditLog.objects.create(telegram_user_id=1, admin_user=self.sara, action="photo_attach", result="too_big")

    def span(self):
        return self.now - timedelta(days=7), self.now + timedelta(minutes=1)

    def test_group_table_reuses_group_stats_and_counts_exact_numbers(self):
        rows = promo.group_table(*self.span())
        self.assertEqual(len(rows), 1)
        g = rows[0]
        self.assertEqual((g["forwards"], g["alive"], g["gone"], g["views"]), (2, 1, 1, 60))
        self.assertEqual(g["last"], self.at)
        self.assertEqual(g["label"], "@iranian_hamburg")

    def test_admin_filter_narrows_groups_and_feed(self):
        rows = promo.group_table(*self.span(), admin_id=self.sara.pk)
        self.assertEqual(rows[0]["forwards"], 1)
        self.assertEqual([f["source"] for f in promo.feed(*self.span(), admin_id=self.sara.pk)], ["human"])

    def test_admin_table_tells_human_and_agent_apart(self):
        by = {a["name"]: a for a in promo.admin_table(*self.span())}
        self.assertEqual(by["سارا"]["group_forwards"], 1)
        self.assertEqual(by["سارا"]["groups_used"], 1)
        self.assertEqual(by["سارا"]["photos"], 1)
        self.assertEqual(by["مونس"]["group_forwards"], 0)
        self.assertEqual(by["مونس"]["agent_forwards"], 1)

    def test_feed_reads_views_about_one_hour_after(self):
        f = promo.feed(*self.span())[0]
        self.assertEqual((f["v0"], f["v1h"], f["g1h"], f["v24"], f["g24"]), (100, 120, 20, 160, 60))
        self.assertEqual(f["link"], "https://t.me/iranian_hamburg/10")

    def test_post_views_carry_the_last_value_of_each_day(self):
        since, until = self.span()
        days = [(since.date() + timedelta(days=i)).isoformat() for i in range(8)]
        chart, table = promo.post_views(days, since, until, views.TZ, self.channel.pk)
        self.assertEqual(table[0]["gain"], 60)
        data = chart["series"][0]["data"]
        self.assertEqual(data[-1], 160)
        self.assertIsNone(data[0])

    def test_sources_by_day(self):
        since, until = self.span()
        days = [(since.date() + timedelta(days=i)).isoformat() for i in range(8)]
        v, f, totals = promo.channel_sources(days, since, until)
        self.assertEqual(totals["views"]["Groups"], 40)
        self.assertEqual(totals["follows"]["Groups"], 3)
        self.assertEqual(v["series"][0]["name"], "Groups")

    @override_settings(**PAGE)
    def test_page_renders_in_english(self):
        with override_settings(TEMPLATES=_templates()):
            self._english()

    def _english(self):
        response = views.promo(staff_get(f"/admin/pulse/promo/?r=7&city={self.channel.pk}"))
        self.assertEqual(response.status_code, 200)
        body = response.content.decode()
        self.assertNotIn('dir="rtl"', body)
        self.assertIn("Per group", body)
        self.assertIn("@iranian_hamburg", body)
        self.assertIn("estimate", body)
        self.assertIsNone(re.search("[؀-ۿ]", body.split("<select name=\"admin\"")[0].split("<section")[1]))

    @override_settings(**PAGE)
    def test_page_renders_empty(self):
        ForwardLog.objects.all().delete()
        with override_settings(TEMPLATES=_templates()):
            response = views.promo(staff_get("/admin/pulse/promo/?from=2026-11-01&to=2026-11-02"))
        self.assertEqual(response.status_code, 200)
        self.assertIn("No forwards into groups in this range", response.content.decode())

    def test_dates_are_gregorian_with_year(self):
        self.assertEqual(views._fmt_year(timezone.datetime(2026, 12, 1, 19, 5, tzinfo=dt_timezone.utc)), "Dec 1, 2026 14:05")
        self.assertEqual(promo.channel_name(self.channel), "Hamburg")
