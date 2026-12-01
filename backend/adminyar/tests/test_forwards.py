import json
from datetime import timedelta
from types import SimpleNamespace
from unittest import mock

from django.test import TestCase
from django.utils import timezone

from adminyar import forwards, report
from adminyar import bot as ybot
from adminyar.management.commands import tg_archive
from adminyar.models import AdminUser, ChannelAdminEvent, ChannelDayStats, ForwardLog, PostViewSnapshot, TargetGroup
from home.models import HomeChannel, HomeEntry
from users.models import BotKind, BotStart, User

SARA = 8854699370
OWNER = 77830141
ENV = {"ADMINYAR_ALLOWED_IDS": f"{SARA}", "ADMINYAR_OWNER_IDS": f"{OWNER}", "ADMINYAR_BOT_TOKEN": "x"}


def msg(user_id, text):
    return {"update_id": 1, "message": {"chat": {"id": user_id, "type": "private"}, "from": {"id": user_id, "first_name": "M"}, "text": text}}


def press(user_id, data):
    return {"update_id": 2, "callback_query": {"id": "q", "from": {"id": user_id}, "data": data, "message": {"chat": {"id": user_id}}}}


def hamburg():
    channel, _ = HomeChannel.objects.update_or_create(country="DE", city="Hamburg", defaults={"username": "chamedoon_hamburg_khane", "chat_id": -100555})
    return channel


class ParseTests(TestCase):
    def test_message_links(self):
        self.assertEqual(forwards.parse_message_link("https://t.me/Deutschlandeee/46502"), forwards.MessageRef(username="Deutschlandeee", message_id=46502))
        self.assertEqual(forwards.parse_message_link("t.me/c/1234567890/77"), forwards.MessageRef(chat_id=1234567890, message_id=77))
        self.assertEqual(forwards.parse_message_link("https://t.me/c/1234567890/5/77"), forwards.MessageRef(chat_id=1234567890, message_id=77))
        self.assertIsNone(forwards.parse_message_link("hello"))

    def test_group_refs(self):
        for text in ("@iranian_hamburg", "t.me/iranian_hamburg", "https://t.me/iranian_hamburg/"):
            self.assertEqual(forwards.parse_group(text).username, "iranian_hamburg")
        self.assertIsNone(forwards.parse_group("t.me/joinchat"))
        self.assertIsNone(forwards.parse_group("سلام"))


class EstimateTests(TestCase):
    def setUp(self):
        self.channel = hamburg()
        self.sara = AdminUser.objects.create(telegram_user_id=SARA, name="سارا", team_account="sara")
        self.group = forwards.create_group(forwards.MessageRef(username="iranian_hamburg"), self.channel, self.sara)
        self.now = timezone.now()
        self.n = 0

    def join(self, at, kind="ParticipantJoin"):
        self.n += 1
        ChannelAdminEvent.objects.create(channel=self.channel, event_id=self.n, date=at, kind=kind, telegram_user_id=900 + self.n)

    def start(self, at, payload="home_de_hamburg_src-chham", source="chham"):
        self.n += 1
        user = User.objects.create(first_name="p", telegram_user_id=700 + self.n)
        BotStart.objects.create(user=user, telegram_user_id=700 + self.n, bot=BotKind.HOUSING, payload=payload, source=source, started_at=at)

    def test_same_group_is_reused(self):
        again = forwards.create_group(forwards.MessageRef(username="IRANIAN_HAMBURG"), self.channel, self.sara)
        self.assertEqual(again.pk, self.group.pk)

    def test_window_minus_baseline(self):
        posted = self.now - timedelta(hours=30)
        row, _ = forwards.record_forward(self.group, 10, self.sara, posted_at=posted)
        self.assertEqual(row.channel, self.channel)
        # in the window: 3 joins (one by an invite link, not counted), 2 channel starts, 1 start from an admin link (not counted)
        for h in (1, 2):
            self.join(posted + timedelta(hours=h))
        self.join(posted + timedelta(hours=3), kind="ParticipantJoinByInvite")
        self.start(posted + timedelta(hours=1))
        self.start(posted + timedelta(hours=2), payload="a_sara", source="a-sara")
        self.start(posted + timedelta(hours=4), payload="home_de_hamburg_l5", source="wk")
        HomeEntry.objects.create(telegram_user_id=55, source="chham", city="hamburg")
        HomeEntry.objects.filter(telegram_user_id=55).update(created_at=posted + timedelta(hours=5))
        # a normal day 5 days earlier: one join
        self.join(posted - timedelta(days=5))
        est = forwards.forward_estimate(row)
        self.assertEqual(est["raw"], {"joins": 2, "starts": 2, "opens": 1})
        self.assertAlmostEqual(est["joins"], 2 - 1 / 14, places=3)  # baseline: 1 join over 14 quiet days
        self.assertEqual((est["starts"], est["opens"], est["shared"], est["done"]), (2.0, 1.0, False, True))

    def test_overlapping_forwards_share(self):
        other = forwards.create_group(forwards.MessageRef(username="Akfon_Hamburg"), self.channel, self.sara)
        posted = self.now - timedelta(hours=30)
        a, _ = forwards.record_forward(self.group, 10, self.sara, posted_at=posted)
        forwards.record_forward(other, 11, self.sara, posted_at=posted + timedelta(hours=2))
        for h in (3, 4):
            self.join(posted + timedelta(hours=h))
        est = forwards.forward_estimate(a)
        self.assertTrue(est["shared"])
        self.assertEqual(est["joins"], 1.0)

    def test_group_stats_and_owner_card(self):
        posted = self.now - timedelta(hours=30)
        row, _ = forwards.record_forward(self.group, 10, self.sara, posted_at=posted)
        ForwardLog.objects.filter(pk=row.pk).update(views_start=40, views_24h=55, alive=True)
        self.join(posted + timedelta(hours=1))
        ChannelDayStats.objects.create(channel=self.channel, day=(self.now - timedelta(days=1)).date(), views_by_source={"Groups": 30, "Followers": 10}, new_followers_by_source={"Groups": 2})
        s = forwards.group_stats(self.now - timedelta(days=7), self.now)[0]
        self.assertEqual((s.forwards, s.alive, s.views, round(s.joins)), (1, 1, 15, 1))
        card = report.groups_card("w", self.now)
        self.assertIn("iranian_hamburg", card)
        self.assertIn("عضو ~۱", card)
        self.assertIn("ویو از گروه‌ها ۳۰ از ۴۰", card)
        row.refresh_from_db()
        self.assertIn("+۱۵", report.forward_result(row))


@mock.patch.dict("os.environ", ENV)
class BotFlowTests(TestCase):
    def setUp(self):
        self.sent = []
        self.bot = ybot.Bot("x", api=self.api)
        self.channel = hamburg()

    def api(self, method, payload):
        self.sent.append((method, payload))
        return {}

    def last(self):
        return [p for m, p in self.sent if m == "sendMessage"][-1]

    def test_new_group_card_then_message_link(self):
        self.bot.handle(msg(SARA, ybot.FORWARD))
        self.bot.handle(msg(SARA, "@iranian_hamburg"))
        city_buttons = self.last()["reply_markup"]["inline_keyboard"]
        data = next(b["callback_data"] for row in city_buttons for b in row if b["callback_data"] == f"fc:{self.channel.pk}")
        self.bot.handle(press(SARA, data))
        card = self.last()["text"]
        self.assertIn("فقط فوروارد", card)
        self.assertNotIn("chamedoon.info", card)
        group = TargetGroup.objects.get()

        self.bot.handle(msg(SARA, "https://t.me/otherGroup/5"))
        self.assertIn("گروه دیگری", self.last()["text"])
        self.assertFalse(ForwardLog.objects.exists())

        self.bot.handle(msg(SARA, "https://t.me/iranian_hamburg/396181"))
        row = ForwardLog.objects.get()
        self.assertEqual((row.group, row.group_message_id, row.admin_user.telegram_user_id, row.channel), (group, 396181, SARA, self.channel))
        self.assertIn("ثبت شد", self.last()["text"])

    def test_card_warns_when_the_channel_was_just_forwarded_elsewhere(self):
        first = TargetGroup.objects.create(username="Akfon_Hamburg", channel=self.channel)
        second = TargetGroup.objects.create(username="iranian_hamburg", channel=self.channel)
        forwards.record_forward(first, 1, None, posted_at=timezone.now() - timedelta(hours=2))
        self.bot.handle(msg(SARA, ybot.FORWARD))
        self.bot.handle(press(SARA, f"fg:{second.pk}"))
        self.assertIn("⏳", self.last()["text"])
        self.assertIn("Akfon_Hamburg", self.last()["text"])

    def test_owner_report_only_for_owner(self):
        self.bot.handle(msg(SARA, "/groups"))
        self.assertNotIn("گروه‌ها ·", self.last()["text"])
        self.bot.handle(msg(OWNER, "/groups"))
        self.assertIn("گروه‌ها ·", self.last()["text"])


class ArchiveTests(TestCase):
    def setUp(self):
        self.channel = hamburg()
        self.group = TargetGroup.objects.create(username="g", channel=self.channel)

    def test_graph_days(self):
        data = {"columns": [["x", 1764460800000, 1764547200000], ["y0", 3, 4], ["y1", 1, None]], "names": {"y0": "Groups", "y1": "Followers"}}
        graph = SimpleNamespace(json=SimpleNamespace(data=json.dumps(data)))
        days = tg_archive.graph_days(graph)
        self.assertEqual([days[d] for d in sorted(days)], [{"Groups": 3, "Followers": 1}, {"Groups": 4}])

    def test_views_start_from_snapshot_before_the_forward_then_24h(self):
        now = timezone.now()
        PostViewSnapshot.objects.create(channel=self.channel, message_id=203, views=30, at=now - timedelta(hours=27))
        row, _ = forwards.record_forward(self.group, 9, None, posted_at=now - timedelta(hours=25), channel=self.channel, channel_message_id=203)
        update = {}
        tg_archive.Command.fill_views(row, update, 46, now)
        self.assertEqual((update["views_start"], update["views_24h"]), (30, 46))
        self.assertNotIn("views_48h", update)
