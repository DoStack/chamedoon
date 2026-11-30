"""Where people come from: housing-bot /start rows, Mini App entry rows, link source tags, team, weekly numbers."""

from __future__ import annotations

import hashlib
import hmac
import io
import json
import time
from datetime import timedelta
from unittest.mock import patch
from urllib.parse import urlencode

from django.core.cache import cache
from django.core.management import call_command
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from home import deeplink, entry
from home.botchat import outreach_hooks, parse_start_payload
from home.models import HomeChannel, HomeEntry, HomeSettings
from tests.test_telegram_auth import TEST_BOT_TOKEN
from users.models import BotKind, BotStart, User


def init_data(telegram_user_id: int, *, start_param: str = "", username: str | None = None) -> str:
    user: dict = {"id": telegram_user_id, "first_name": "Nima"}
    if username:
        user["username"] = username
    fields = {"auth_date": str(int(time.time())), "query_id": "AAEAAQ", "user": json.dumps(user, separators=(",", ":"))}
    if start_param:
        fields["start_param"] = start_param
    check = "\n".join(f"{key}={value}" for key, value in sorted(fields.items()))
    secret = hmac.new(b"WebAppData", TEST_BOT_TOKEN.encode(), hashlib.sha256).digest()
    fields["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(fields)


def start_update(telegram_user_id: int, text: str, *, username: str = "") -> dict:
    sender = {"id": telegram_user_id, "first_name": "Sara", "is_bot": False}
    if username:
        sender["username"] = username
    return {"update_id": 1, "message": {"message_id": 1, "chat": {"id": telegram_user_id, "type": "private"}, "from": sender, "text": text}}


class SourceTests(SimpleTestCase):
    def test_every_link_form_has_a_source(self) -> None:
        cases = {
            "": ("direct", ""),
            "dg_toronto_20261111": ("dg", "toronto"),
            "wk_berlin_202646_alert": ("wk", "berlin"),
            "deal_montreal_55": ("deal", "montreal"),
            "home_ca_toronto_l12_src-chtor": ("chtor", "toronto"),
            "home_ca_src-chca": ("chca", ""),
            "home_de_berlin_l9_src-a-mahtab": ("a-mahtab", "berlin"),
            "home_ca_toronto_l9_src-o-47c767d53291f161": ("o", "toronto"),
            "home_ca_toronto_l9_src-share": ("share", "toronto"),
            "home_ca_toronto_src-site": ("site", "toronto"),
            "home_ca_toronto": ("nosrc", "toronto"),
            "home_123": ("nosrc", ""),
            "home": ("nosrc", ""),
            "o_47c767d53291f161": ("o", ""),
            "a_mahtab": ("a-mahtab", ""),
            "alert_home_ca_toronto": ("alert", "toronto"),
            "alert_home_ca_toronto_src-chtor": ("chtor", "toronto"),
            "search_src-chtor": ("chtor", ""),
            "home_post_src-site": ("site", ""),
            "site": ("site", ""),
            "home_alerts": ("bot", ""),
            "home_q12": ("bot", ""),
            "home_q12_src-o-abc": ("o", ""),
            "board_ca_20261111": ("board", ""),
            "request_5": ("courier", ""),
            "whatever": ("other", ""),
        }
        for value, expected in cases.items():
            with self.subTest(value=value):
                self.assertEqual(entry.source_of(value), expected)

    def test_the_client_tag_fills_a_plain_open(self) -> None:
        self.assertEqual(entry.source_of("", "chtor"), ("chtor", ""))
        self.assertEqual(entry.source_of("home_12", "o-abcdef12"), ("o", ""))
        self.assertEqual(entry.source_of("home_ca_toronto_src-chtor", "chmon"), ("chtor", "toronto"))

    def test_alert_links_carry_the_channel_and_still_parse(self) -> None:
        start = deeplink.alert_start("CA", "Toronto", source="chtor")
        self.assertEqual(start, "alert_home_ca_toronto_src-chtor")
        self.assertEqual(deeplink.alert_start("CA", "Toronto"), "alert_home_ca_toronto")
        self.assertEqual(deeplink.strip_source("search_src-chtor"), "search")
        self.assertEqual(deeplink.strip_source("alert_home_ca_toronto_m900_src-chtor"), "alert_home_ca_toronto_m900")


class StartPayloadTests(TestCase):
    def test_a_source_tag_does_not_change_the_alert_answers(self) -> None:
        channel, _ = HomeChannel.objects.update_or_create(country="CA", city="Toronto", defaults={"username": "chamedoon_toronto"})
        plain = parse_start_payload("alert_home_ca_toronto_m900")
        tagged = parse_start_payload("alert_home_ca_toronto_m900_src-chtor")
        self.assertEqual(tagged["channel"], channel)
        self.assertEqual(tagged, plain)
        self.assertEqual(parse_start_payload("alert_home_ca_src-chca")["country"], "CA")
        self.assertIsNone(parse_start_payload("alert_home_ca_src-chca")["channel"])


class HousingBotStartTests(TestCase):
    def setUp(self) -> None:
        cache.clear()

    def test_a_start_is_written_with_its_payload_and_source(self) -> None:
        with patch("telemetry.capture") as capture:
            outreach_hooks(start_update(91001, "/start alert_home_ca_toronto_src-chtor", username="sara"))
        row = BotStart.objects.get(telegram_user_id=91001)
        self.assertEqual((row.bot, row.payload, row.source), (BotKind.HOUSING, "alert_home_ca_toronto_src-chtor", "chtor"))
        user = User.objects.get(telegram_user_id=91001)
        self.assertIsNotNone(user.first_started_at)
        self.assertEqual(user.start_count, 1)
        kwargs = capture.call_args.kwargs
        self.assertEqual(capture.call_args.args[0], "bot_start")
        self.assertEqual(kwargs["person_once"], {"initial_src": "chtor", "initial_city": "toronto", "initial_via": "bot"})
        self.assertFalse(kwargs["person"]["is_team"])
        self.assertTrue(kwargs["properties"]["new_user"])

    def test_a_plain_start_is_direct_and_a_second_one_counts(self) -> None:
        outreach_hooks(start_update(91002, "/start"))
        outreach_hooks(start_update(91002, "/start@chamedoon_home_bot o_abcdef1234"))
        rows = list(BotStart.objects.filter(telegram_user_id=91002).order_by("started_at").values_list("source", "payload"))
        self.assertEqual(rows, [("direct", ""), ("o", "o_abcdef1234")])
        self.assertEqual(User.objects.get(telegram_user_id=91002).start_count, 2)

    def test_group_messages_and_blocked_people_write_nothing(self) -> None:
        update = start_update(91003, "/start")
        update["message"]["chat"]["type"] = "group"
        with patch("outreach.agent.group_command", return_value=None):
            outreach_hooks(update)
        User.objects.create(telegram_user_id=91004, first_name="X", is_active=False)
        outreach_hooks(start_update(91004, "/start"))
        outreach_hooks(start_update(91005, "hello /start"))
        self.assertFalse(BotStart.objects.exists())

    def test_the_webhook_records_it(self) -> None:
        HomeSettings.objects.update_or_create(pk=1, defaults={})
        with patch("home.conf.webhook_secret", return_value="s3cret"), patch("home.conf.home_enabled", return_value=True), patch("home.botchat.send"), patch(
            "home.botv2.send"
        ):
            response = self.client.post(
                "/api/home/bot/webhook/", json.dumps(start_update(91006, "/start home_ca_toronto_src-chtor")), content_type="application/json",
                HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN="s3cret",
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(BotStart.objects.get(telegram_user_id=91006).source, "chtor")


@override_settings(TELEGRAM_BOT_TOKEN=TEST_BOT_TOKEN, DEBUG=False, SECRET_KEY="test-secret-key-that-is-long-enough-for-hs256-ok")
class MiniAppEntryTests(TestCase):
    def setUp(self) -> None:
        cache.clear()
        row = HomeSettings.load()
        row.miniapp_v2 = True
        row.save()

    def exchange(self, telegram_user_id: int, **kwargs):
        src = kwargs.pop("src", None)
        body = {"init_data": init_data(telegram_user_id, **kwargs)}
        if src:
            body["src"] = src
        return self.client.post("/api/v1/auth/exchange/", body, content_type="application/json")

    def test_every_open_is_logged_with_its_source(self) -> None:
        with patch("telemetry.capture") as capture:
            self.assertEqual(self.exchange(92001, start_param="home_ca_toronto_l7_src-chtor").status_code, 200)
        row = HomeEntry.objects.get(telegram_user_id=92001)
        self.assertEqual((row.start_param, row.source, row.city, row.first_open), ("home_ca_toronto_l7_src-chtor", "chtor", "toronto", True))
        events = [call for call in capture.call_args_list if call.args[0] == "app_entry"]
        self.assertEqual(events[0].kwargs["person_once"]["initial_src"], "chtor")
        self.assertEqual(self.exchange(92002).status_code, 200)
        self.assertEqual(HomeEntry.objects.get(telegram_user_id=92002).source, "direct")

    def test_a_retry_is_one_open_and_a_known_person_is_not_first(self) -> None:
        User.objects.create(telegram_user_id=92003, first_name="Old")
        self.exchange(92003, start_param="dg_toronto_20261111")
        self.exchange(92003, start_param="dg_toronto_20261111")
        row = HomeEntry.objects.get(telegram_user_id=92003)
        self.assertEqual((row.source, row.action, row.first_open), ("dg", "all", False))

    def test_a_bad_entry_never_blocks_sign_in(self) -> None:
        with patch("home.models.HomeEntry.objects.create", side_effect=RuntimeError("db")):
            self.assertEqual(self.exchange(92004, start_param="home_ca_src-chca").status_code, 200)


class TeamTests(TestCase):
    def setUp(self) -> None:
        cache.clear()

    def test_team_accounts_flag_and_usernames(self) -> None:
        from users.team import is_team

        User.objects.create(telegram_user_id=93001, first_name="T", is_team=True)
        self.assertTrue(is_team(93001))
        self.assertTrue(is_team(8854699370))  # adminyar.conf.TEAM_ACCOUNTS
        self.assertTrue(is_team(None, "Mbigdeli"))  # PULSE_TEAM_USERNAMES default
        self.assertFalse(is_team(93002, "someone"))


class GrowthWeekTests(TestCase):
    def setUp(self) -> None:
        cache.clear()

    def test_new_returning_and_sources(self) -> None:
        now = timezone.now()
        old = User.objects.create(telegram_user_id=94001, first_name="Old")
        User.objects.filter(pk=old.pk).update(created_at=now - timedelta(days=60))
        HomeEntry.objects.create(telegram_user_id=94001, start_param="", source="direct")
        outreach_hooks(start_update(94002, "/start alert_home_ca_toronto_src-chtor"))
        outreach_hooks(start_update(94003, "/start a_mahtab"))
        User.objects.create(telegram_user_id=94004, first_name="Team", is_team=True)
        HomeEntry.objects.create(telegram_user_id=94004, start_param="", source="direct")
        from home.management.commands.growth_week import weeks

        cache.clear()  # the team list is cached for five minutes; the /starts above filled it before 94004 joined
        this_week = weeks(1, team=False)[0]
        self.assertEqual((this_week["people"], this_week["new"], this_week["returning"]), (3, 2, 1))
        self.assertEqual((this_week["bot"], this_week["bot_new"], this_week["app"], this_week["app_new"]), (2, 2, 1, 0))
        self.assertEqual(this_week["new_by_source"], {"chtor": 1, "a-mahtab": 1})
        self.assertEqual(weeks(1, team=True)[0]["people"], 4)
        out = io.StringIO()
        call_command("growth_week", "--weeks", "2", stdout=out)
        self.assertIn("new by source: ", out.getvalue())
