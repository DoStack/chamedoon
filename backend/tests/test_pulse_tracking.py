"""Pulse v2 tracking (2026-12-10): bot membership from my_chat_member, courier Mini App opens, courier contact reveals,
the website's `site_<page>` start links, and the one Pulse team filter."""

from __future__ import annotations

import json
from datetime import timedelta
from importlib import import_module
from unittest.mock import patch

from django.apps import apps as django_apps
from django.core.cache import cache
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from courier.entry import record_open, record_reveal
from courier.models import CourierContactReveal, CourierEntry, CourierSettings
from home import entry
from home.models import HomeAlertSent, HomeSettings
from tests.helpers import TEST_SECRET, make_user
from tests.test_courier_api import ApiCase
from tests.test_entry import start_update
from tests.test_telegram_auth import TEST_BOT_TOKEN, build_init_data
from users.membership import record, record_update
from users.models import BotKind, BotMembership, BotStart

HOOK_SECRET = "test-hook-secret"


def member_update(telegram_user_id: int, new: str, *, old: str = "member", chat_type: str = "private", date: int | None = None) -> dict:
    sender = {"id": telegram_user_id, "first_name": "Sara", "is_bot": False}
    return {
        "update_id": 5,
        "my_chat_member": {
            "chat": {"id": telegram_user_id if chat_type == "private" else -100123, "type": chat_type},
            "from": sender,
            "date": date or int(timezone.now().timestamp()),
            "old_chat_member": {"status": old, "user": {"id": 1, "is_bot": True, "first_name": "Bot"}},
            "new_chat_member": {"status": new, "user": {"id": 1, "is_bot": True, "first_name": "Bot"}},
        },
    }


class MembershipTests(TestCase):
    def test_block_then_unblock_is_one_row_per_bot(self) -> None:
        user = make_user(telegram_user_id=81001)
        record_update(member_update(81001, "kicked"), BotKind.HOUSING)
        row = BotMembership.objects.get(telegram_user_id=81001, bot=BotKind.HOUSING)
        self.assertEqual((row.status, row.user_id, row.via), ("blocked", user.pk, "update"))
        record_update(member_update(81001, "member", old="kicked"), BotKind.HOUSING)
        record_update(member_update(81001, "kicked"), BotKind.COURIER)
        self.assertEqual(BotMembership.objects.get(telegram_user_id=81001, bot=BotKind.HOUSING).status, "member")
        self.assertEqual(BotMembership.objects.get(telegram_user_id=81001, bot=BotKind.COURIER).status, "blocked")
        self.assertEqual(BotMembership.objects.count(), 2)

    def test_an_older_update_never_wins(self) -> None:
        now = timezone.now()
        record(81002, BotKind.COURIER, "member", now)
        record(81002, BotKind.COURIER, "blocked", now - timedelta(hours=1))
        self.assertEqual(BotMembership.objects.get(telegram_user_id=81002).status, "member")

    def test_groups_and_unknown_statuses_are_ignored(self) -> None:
        record_update(member_update(81003, "kicked", chat_type="supergroup"), BotKind.HOUSING)
        record_update(member_update(81003, "administrator"), BotKind.HOUSING)
        record_update({"update_id": 1, "message": {"text": "hi"}}, BotKind.HOUSING)
        self.assertFalse(BotMembership.objects.exists())

    def test_a_bad_update_never_raises(self) -> None:
        record_update({"my_chat_member": "garbage"}, BotKind.HOUSING)
        self.assertFalse(BotMembership.objects.exists())

    def test_the_housing_webhook_records_it_and_replies_nothing(self) -> None:
        HomeSettings.objects.update_or_create(pk=1, defaults={})
        with patch("home.conf.webhook_secret", return_value="s3cret"), patch("home.conf.home_enabled", return_value=True), patch(
            "home.botchat.send"
        ) as sent, patch("home.botv2.send") as sent2:
            response = self.client.post(
                "/api/home/bot/webhook/", json.dumps(member_update(81004, "kicked")), content_type="application/json",
                HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN="s3cret",
            )
        self.assertEqual(response.status_code, 200)
        sent.assert_not_called()
        sent2.assert_not_called()
        self.assertEqual(BotMembership.objects.get(telegram_user_id=81004).bot, BotKind.HOUSING)

    def test_the_housing_webhook_still_checks_the_secret(self) -> None:
        HomeSettings.objects.update_or_create(pk=1, defaults={})
        with patch("home.conf.webhook_secret", return_value="s3cret"), patch("home.conf.home_enabled", return_value=True):
            response = self.client.post(
                "/api/home/bot/webhook/", json.dumps(member_update(81005, "kicked")), content_type="application/json",
                HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN="wrong",
            )
        self.assertNotEqual(response.status_code, 200)
        self.assertFalse(BotMembership.objects.exists())

    @override_settings(TELEGRAM_WEBHOOK_SECRET=HOOK_SECRET, TELEGRAM_BOT_TOKEN="123:courier")
    def test_the_courier_webhook_records_it(self) -> None:
        with patch("notifications.telegram.call_telegram_api") as mocked:
            response = self.client.post(
                "/api/telegram/webhook/", json.dumps(member_update(81006, "kicked")), content_type="application/json",
                HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN=HOOK_SECRET,
            )
            refused = self.client.post(
                "/api/telegram/webhook/", json.dumps(member_update(81007, "kicked")), content_type="application/json",
                HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN="wrong",
            )
        self.assertEqual(response.status_code, 200)
        self.assertNotEqual(refused.status_code, 200)
        mocked.assert_not_called()
        self.assertEqual(BotMembership.objects.get(telegram_user_id=81006).bot, BotKind.COURIER)
        self.assertFalse(BotMembership.objects.filter(telegram_user_id=81007).exists())

    @override_settings(TELEGRAM_WEBHOOK_SECRET=HOOK_SECRET, TELEGRAM_BOT_TOKEN="123:courier")
    def test_the_courier_start_keeps_the_site_page(self) -> None:
        with patch("notifications.telegram.call_telegram_api"):
            self.client.post(
                "/api/telegram/webhook/", json.dumps(start_update(81008, "/start site_courier")), content_type="application/json",
                HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN=HOOK_SECRET,
            )
        row = BotStart.objects.get(telegram_user_id=81008)
        self.assertEqual((row.bot, row.source), (BotKind.COURIER, "site-courier"))


class BackfillTests(TestCase):
    def test_blocked_alert_sends_become_blocked_rows(self) -> None:
        from tests.test_content import listing as make_listing
        from tests.test_home import make_source

        migration = import_module("users.migrations.0006_botmembership")
        listing = make_listing(make_source(username="bf_src", country="CA", default_city="Toronto", default_currency="CAD"), "اتاق")
        old = timezone.now() - timedelta(days=3)
        for tg, status in ((82001, "blocked"), (82002, "sent"), (82003, "blocked")):
            HomeAlertSent.objects.create(telegram_user_id=tg, listing=listing, status=status)
        HomeAlertSent.objects.filter(telegram_user_id=82003).update(sent_at=old)
        came_back = make_user(telegram_user_id=82003)
        BotStart.objects.create(user=came_back, telegram_user_id=82003, bot=BotKind.HOUSING, started_at=old + timedelta(days=1))
        migration.backfill_blocked(django_apps, None)
        migration.backfill_blocked(django_apps, None)  # safe to run twice
        self.assertEqual(list(BotMembership.objects.values_list("telegram_user_id", "status", "via")), [(82001, "blocked", "backfill")])


@override_settings(SECRET_KEY=TEST_SECRET, TELEGRAM_BOT_TOKEN=TEST_BOT_TOKEN, DEBUG=False)
class CourierEntryTests(TestCase):
    def setUp(self) -> None:
        cache.clear()
        CourierSettings.objects.filter(pk=1).delete()
        CourierSettings.objects.create(pk=1, courier_v2=True)

    def exchange(self, telegram_user_id: int):
        init = build_init_data(telegram_user_id=telegram_user_id, first_name="Sara")
        return self.client.post("/api/v1/courier/auth/exchange/", data=json.dumps({"init_data": init}), content_type="application/json")

    def test_an_open_is_one_row_with_its_source(self) -> None:
        self.assertEqual(self.exchange(83001).status_code, 200)
        self.assertEqual(self.exchange(83001).status_code, 200)  # the retry within 30 minutes
        row = CourierEntry.objects.get(telegram_user_id=83001)
        self.assertEqual((row.source, row.first_open, row.bot, row.surface), ("direct", True, "courier", "app"))

    def test_a_known_person_is_not_a_first_open(self) -> None:
        make_user(telegram_user_id=83002)
        record_open(83002, start_param="site_courier")
        row = CourierEntry.objects.get(telegram_user_id=83002)
        self.assertEqual((row.source, row.first_open), ("site-courier", False))

    def test_an_old_open_does_not_hide_a_new_one(self) -> None:
        record_open(83003, start_param="")
        CourierEntry.objects.update(created_at=timezone.now() - timedelta(hours=1))
        record_open(83003, start_param="")
        self.assertEqual(CourierEntry.objects.filter(telegram_user_id=83003).count(), 2)

    def test_a_bad_entry_never_blocks_sign_in(self) -> None:
        with patch("courier.models.CourierEntry.objects.create", side_effect=RuntimeError("db")):
            self.assertEqual(self.exchange(83004).status_code, 200)


class CourierRevealTests(ApiCase):
    def test_opening_a_request_with_a_contact_is_one_reveal_a_day(self) -> None:
        item = self.trip()
        self.assertEqual(self.get(f"/requests/{item.pk}/").status_code, 200)
        self.assertEqual(self.get(f"/requests/{item.pk}/").status_code, 200)
        reveal = CourierContactReveal.objects.get()
        self.assertEqual((reveal.user_id, reveal.request_id, reveal.via), (self.sara.pk, item.pk, "app"))

    def test_the_owner_is_never_a_reveal(self) -> None:
        own = self.trip(user=self.sara)
        self.assertFalse(record_reveal(self.sara, own, "app"))
        self.get(f"/requests/{own.pk}/")
        self.assertFalse(CourierContactReveal.objects.exists())

    def test_the_bot_direct_reply_is_a_reveal(self) -> None:
        from courier import intros

        item = self.trip()
        reply = intros.request_intro(self.sara, item)
        self.assertEqual(reply.code, "direct")
        self.assertEqual(CourierContactReveal.objects.get().via, "direct")


class SiteSourceTests(SimpleTestCase):
    def test_site_page_links(self) -> None:
        self.assertEqual(entry.source_of("site"), ("site", ""))
        self.assertEqual(entry.source_of("site_courier")[0], "site-courier")
        self.assertEqual(entry.source_of("site_fa_guide")[0], "site-fa-guide")
        self.assertEqual(entry.source_of("home_ca_toronto_src-site-cities")[0], "site-cities")


class TeamFilterTests(TestCase):
    def test_one_filter_drops_team_names_flags_and_shadows(self) -> None:
        from django.db import connection

        from pulse import people

        make_user(telegram_user_id=84001, telegram_username="Mbigdeli")
        make_user(telegram_user_id=84002, is_team=True)
        make_user(telegram_user_id=9_000_000_000_777)
        kept = make_user(telegram_user_id=84003, telegram_username="someone")
        sql, params = people.team_sql("u")
        with connection.cursor() as cursor:
            cursor.execute(f"select u.id from users_user u where true {sql}", params)
            found = [r[0] for r in cursor.fetchall()]
        self.assertEqual(found, [kept.pk])
        self.assertTrue(people.is_excluded({"username": "mbigdeli", "tg": 1}))
        self.assertTrue(people.is_excluded({"is_team": True, "tg": 1}))
        self.assertTrue(people.is_excluded({"tg": 9_000_000_000_001}))
        self.assertFalse(people.is_excluded({"username": "x", "tg": 5}))

    def test_posthog_filter_always_drops_shadow_ids(self) -> None:
        from pulse import posthog

        self.assertIn("tg_9", posthog.team_filter([]))
        self.assertIn("'tg_5'", posthog.team_filter([5]))
        self.assertIn("courier_request_open", posthog.ACTIVE_EVENTS)
