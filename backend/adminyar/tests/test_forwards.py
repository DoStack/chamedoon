import json
from datetime import timedelta
from types import SimpleNamespace
from unittest import mock

from django.test import TestCase
from django.utils import timezone

from adminyar import attribution, forwards, report
from adminyar import bot as ybot
from adminyar.management.commands import tg_archive
from adminyar.models import AdminTouch, AdminUser, ChannelDayStats, ForwardLog, LinkClick, PostViewSnapshot, TargetGroup, TouchVia
from home.models import HomeChannel
from users.models import BotKind, BotStart, User

SARA = 8854699370
OWNER = 77830141
PERSON = 4242
ENV = {"ADMINYAR_ALLOWED_IDS": f"{SARA}", "ADMINYAR_OWNER_IDS": f"{OWNER}", "ADMINYAR_BOT_TOKEN": "x"}


def msg(user_id, text):
    return {"update_id": 1, "message": {"chat": {"id": user_id, "type": "private"}, "from": {"id": user_id, "first_name": "M"}, "text": text}}


def press(user_id, data):
    return {"update_id": 2, "callback_query": {"id": "q", "from": {"id": user_id}, "data": data, "message": {"chat": {"id": user_id}}}}


def joined(name, user_id=PERSON, chat_id=-100555):
    return {
        "chat": {"id": chat_id},
        "invite_link": {"invite_link": "https://t.me/+g", "name": name},
        "old_chat_member": {"status": "left"},
        "new_chat_member": {"status": "member", "user": {"id": user_id, "is_bot": False}},
    }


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


class GroupTests(TestCase):
    def setUp(self):
        self.channel, _ = HomeChannel.objects.update_or_create(country="DE", city="Hamburg", defaults={"username": "chamedoon_hamburg_khane", "chat_id": -100555})
        self.sara = AdminUser.objects.create(telegram_user_id=SARA, name="سارا", team_account="sara")

    def test_codes_are_city_and_number_and_invite_is_named(self):
        calls = []

        def api(method, payload):
            calls.append((method, payload))
            return {"invite_link": f"https://t.me/+x{len(calls)}"}

        one = forwards.create_group(forwards.MessageRef(username="iranian_hamburg"), self.channel, self.sara, api=api)
        two = forwards.create_group(forwards.MessageRef(username="Akfon_Hamburg"), self.channel, self.sara, api=api)
        again = forwards.create_group(forwards.MessageRef(username="IRANIAN_HAMBURG"), self.channel, self.sara, api=api)
        self.assertEqual((one.code, two.code, again.pk), ("hamburg1", "hamburg2", one.pk))
        self.assertEqual(calls[0], ("createChatInviteLink", {"chat_id": -100555, "name": "g:hamburg1"}))
        self.assertEqual(one.invite_link, "https://t.me/+x1")
        self.assertEqual(forwards.short_link(one), "chamedoon.info/hamburg1")
        self.assertIn("chamedoon.info/hamburg1", forwards.line(one))

    def test_without_invite_rights_the_link_opens_the_public_channel(self):
        def api(method, payload):
            raise RuntimeError("no rights")

        group = forwards.create_group(forwards.MessageRef(username="iranian_hamburg"), self.channel, self.sara, api=api)
        self.assertEqual(forwards.target_url(group), "https://t.me/chamedoon_hamburg_khane")

    def test_short_link_counts_click_and_redirects(self):
        group = TargetGroup.objects.create(code="hamburg1", username="g", channel=self.channel, invite_link="https://t.me/+abc")
        response = self.client.get("/hamburg1", HTTP_USER_AGENT="Mozilla/5.0 (iPhone)")
        self.assertEqual((response.status_code, response["Location"]), (302, "https://t.me/+abc"))
        self.client.get("/hamburg1/", HTTP_USER_AGENT="TelegramBot (like TwitterBot)")
        self.assertEqual(list(LinkClick.objects.order_by("id").values_list("preview", flat=True)), [False, True])
        self.assertEqual(self.client.get("/hamburg9").status_code, 404)
        self.assertEqual(group.clicks.count(), 2)

    def test_join_through_group_link_counts_for_the_last_forwarder(self):
        group = TargetGroup.objects.create(code="hamburg1", username="g", channel=self.channel, created_by=None)
        forwards.record_forward(group, 10, self.sara)
        self.assertTrue(attribution.note_join(joined("g:hamburg1")))
        touch = AdminTouch.objects.get()
        self.assertEqual((touch.admin_user, touch.via, touch.group, touch.channel), (self.sara, TouchVia.JOIN, group, self.channel))
        self.assertFalse(attribution.note_join(joined("g:hamburg1")))  # once per person
        self.assertFalse(attribution.note_join(joined("g:nowhere1", user_id=PERSON + 1)))

    def test_group_stats_and_owner_card(self):
        group = TargetGroup.objects.create(code="hamburg1", username="iranian_hamburg", channel=self.channel)
        now = timezone.now()
        row, _ = forwards.record_forward(group, 10, self.sara, posted_at=now - timedelta(hours=30))
        ForwardLog.objects.filter(pk=row.pk).update(views_start=40, views_24h=55, alive=True)
        LinkClick.objects.create(group=group)
        LinkClick.objects.create(group=group, preview=True)
        attribution.note_join(joined("g:hamburg1"))
        user = User.objects.create(first_name="p", telegram_user_id=PERSON)
        BotStart.objects.create(user=user, telegram_user_id=PERSON, bot=BotKind.HOUSING, started_at=timezone.now() + timedelta(minutes=1))
        ChannelDayStats.objects.create(channel=self.channel, day=(now - timedelta(days=1)).date(), views_by_source={"Groups": 30, "Followers": 10}, new_followers_by_source={"Groups": 2})
        s = forwards.group_stats(now - timedelta(days=7), now + timedelta(minutes=5))[0]
        self.assertEqual((s.forwards, s.alive, s.views, s.clicks, s.joins, s.starts), (1, 1, 15, 1, 1, 1))
        card = report.groups_card("w", now + timedelta(minutes=5))
        self.assertIn("iranian_hamburg", card)
        self.assertIn("ویو از گروه‌ها ۳۰ از ۴۰", card)


@mock.patch.dict("os.environ", ENV)
class BotFlowTests(TestCase):
    def setUp(self):
        self.sent = []
        self.bot = ybot.Bot("x", api=self.api)
        self.channel, _ = HomeChannel.objects.update_or_create(country="DE", city="Hamburg", defaults={"username": "chamedoon_hamburg_khane", "chat_id": -100555})

    def api(self, method, payload):
        self.sent.append((method, payload))
        return {}

    def last(self):
        return [p for m, p in self.sent if m == "sendMessage"][-1]

    @mock.patch("adminyar.forwards.make_invite", return_value="https://t.me/+g1")
    def test_new_group_card_then_message_link(self, _invite):
        self.bot.handle(msg(SARA, ybot.FORWARD))
        self.bot.handle(msg(SARA, "@iranian_hamburg"))
        city_buttons = self.last()["reply_markup"]["inline_keyboard"]
        data = next(b["callback_data"] for row in city_buttons for b in row if b["callback_data"] == f"fc:{self.channel.pk}")
        self.bot.handle(press(SARA, data))
        card = self.last()
        self.assertEqual(card["parse_mode"], "HTML")
        self.assertIn("<code>", card["text"])
        self.assertIn("chamedoon.info/hamburg1", card["text"])
        group = TargetGroup.objects.get()
        self.assertEqual((group.username, group.invite_link), ("iranian_hamburg", "https://t.me/+g1"))

        self.bot.handle(msg(SARA, "https://t.me/otherGroup/5"))
        self.assertIn("گروه دیگری", self.last()["text"])
        self.assertFalse(ForwardLog.objects.exists())

        self.bot.handle(msg(SARA, "https://t.me/iranian_hamburg/396181"))
        row = ForwardLog.objects.get()
        self.assertEqual((row.group, row.group_message_id, row.admin_user.telegram_user_id, row.source), (group, 396181, SARA, "human"))
        self.assertIn("ثبت شد", self.last()["text"])

    def test_known_group_from_button_and_owner_report(self):
        group = TargetGroup.objects.create(code="hamburg1", username="iranian_hamburg", channel=self.channel)
        self.bot.handle(msg(SARA, ybot.FORWARD))
        buttons = self.last()["reply_markup"]["inline_keyboard"]
        self.assertEqual(buttons[0][0]["callback_data"], f"fg:{group.pk}")
        self.bot.handle(press(SARA, f"fg:{group.pk}"))
        self.assertIn("chamedoon.info/hamburg1", self.last()["text"])
        self.bot.handle(msg(SARA, "/groups"))  # not an owner: no report
        self.assertNotIn("گروه‌ها ·", self.last()["text"])
        self.bot.handle(msg(OWNER, "/groups"))
        self.assertIn("گروه‌ها ·", self.last()["text"])


class ArchiveTests(TestCase):
    def setUp(self):
        self.channel, _ = HomeChannel.objects.update_or_create(country="DE", city="Hamburg", defaults={"username": "chamedoon_hamburg_khane", "chat_id": -100555})
        self.group = TargetGroup.objects.create(code="hamburg1", username="g", channel=self.channel)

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

    def test_result_text(self):
        now = timezone.now()
        row, _ = forwards.record_forward(self.group, 9, None, posted_at=now - timedelta(hours=25))
        row.views_start, row.views_24h, row.alive = 30, 46, True
        text = report.forward_result(row)
        self.assertIn("+۱۶", text)
        self.assertIn("chamedoon.info/hamburg1", text)
