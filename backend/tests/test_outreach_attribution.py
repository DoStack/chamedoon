"""Outreach attribution: PostHog person tags, channel joins, the bot link payload and the review funnel command."""

from __future__ import annotations

from datetime import datetime, timedelta
from datetime import timezone as dt_timezone
from io import StringIO
from unittest import mock

from django.core.management import CommandError, call_command
from django.test import TestCase
from django.utils import timezone

from adminyar.models import ChannelAdminEvent
from home import conf as home_conf
from home.entry import record_bot_start, record_open, source_of
from home.models import ContactReveal, HomeChannel, HomeEntry
from outreach import attribution, review_funnel
from outreach.agent import _bot_link
from outreach.housing import landing, note_open
from outreach.models import OutreachAccount, OutreachConversation, OutreachKind, OutreachMessage, OutreachStatus
from outreach.services import record_result
from telemetry.events import payload_kind
from tests.helpers import make_user
from tests.test_home_publish import de_listing

RECIPIENT = 7_700_001
TOKEN = "a1b2c3d4e5f60718"


def make_message(*, kind=OutreachKind.S1B, token=TOKEN, telegram_id=RECIPIENT, account=None, sent_at=None, status=OutreachStatus.SENT, **fields) -> OutreachMessage:
    return OutreachMessage.objects.create(
        kind=kind,
        recipient_username="someone",
        recipient_telegram_id=telegram_id,
        text="سلام",
        token=token,
        status=status,
        sent_at=sent_at if sent_at is not None else (timezone.now() - timedelta(days=1) if status == OutreachStatus.SENT else None),
        account=account,
        **fields,
    )


def berlin(**fields) -> HomeChannel:
    channel, _created = HomeChannel.objects.update_or_create(country="DE", city="Berlin", defaults={"username": "chamedoon_berlin", "chat_id": -100111, **fields})
    return channel


class PersonTagsTests(TestCase):
    def setUp(self) -> None:
        self.monis = OutreachAccount.objects.create(name="monis")

    def test_segments(self) -> None:
        self.assertEqual(attribution.segment_of(OutreachKind.S1), "seeker")
        self.assertEqual(attribution.segment_of(OutreachKind.G1), "seeker")
        self.assertEqual(attribution.segment_of(OutreachKind.P1Q), "poster")
        self.assertEqual(attribution.segment_of(OutreachKind.P6), "poster")
        self.assertEqual(attribution.segment_of(OutreachKind.C2), "courier")

    def test_tags_come_from_the_first_dm_and_hold_no_contact(self) -> None:
        make_message(kind=OutreachKind.P1, token="0000000000000001", account=self.monis, variant="v2", sent_at=timezone.now() - timedelta(days=3))
        make_message(kind=OutreachKind.S1B, token="0000000000000002", sent_at=timezone.now() - timedelta(days=1))
        props = attribution.props_for(RECIPIENT)
        self.assertEqual(props, {"outreach_kind": "P1", "outreach_variant": "v2", "outreach_account": "monis", "outreach_segment": "poster"})
        self.assertNotIn("someone", str(props))
        self.assertEqual(attribution.props_for(123), {})
        self.assertEqual(attribution.props_for(None), {})

    def test_queued_or_follow_up_rows_do_not_tag(self) -> None:
        make_message(status=OutreachStatus.QUEUED)
        make_message(kind=OutreachKind.P3, token="0000000000000003")
        self.assertEqual(attribution.props_for(RECIPIENT), {})

    def test_props_never_raise(self) -> None:
        with mock.patch.object(attribution, "first_sent", side_effect=RuntimeError("db down")):
            self.assertEqual(attribution.props_for(RECIPIENT), {})

    def test_a_sent_dm_sets_the_tags(self) -> None:
        message = make_message(status=OutreachStatus.SENDING, account=self.monis, variant="a")
        with mock.patch("telemetry.capture") as capture:
            record_result(message, outcome="sent", recipient_telegram_id=RECIPIENT, telegram_message_id=5)
        event, kwargs = capture.call_args.args[0], capture.call_args.kwargs
        self.assertEqual(event, "outreach_sent")
        self.assertEqual(kwargs["telegram_id"], RECIPIENT)
        self.assertTrue(kwargs["properties"]["first_contact"])
        self.assertEqual(kwargs["person"]["outreach_segment"], "seeker")
        self.assertEqual(kwargs["person"]["outreach_account"], "monis")

    def test_a_dm_with_no_telegram_id_sends_nothing(self) -> None:
        message = make_message(telegram_id=None)
        with mock.patch("telemetry.capture") as capture:
            attribution.note_sent(message)
        capture.assert_not_called()

    def test_bot_start_and_app_entry_carry_the_tags(self) -> None:
        make_message(account=self.monis)
        with mock.patch("telemetry.capture") as capture:
            record_bot_start({"id": RECIPIENT, "first_name": "A"}, f"/start o{TOKEN}")
            record_open(RECIPIENT, "", src="")
        events = {call.args[0]: call.kwargs for call in capture.call_args_list}
        for name in ("bot_start", "app_entry"):
            self.assertEqual(events[name]["person"]["outreach_kind"], "S1B")
            self.assertEqual(events[name]["person"]["outreach_account"], "monis")
        self.assertEqual(events["bot_start"]["properties"]["entry_src"], "o")

    def test_someone_else_gets_no_tags(self) -> None:
        with mock.patch("telemetry.capture") as capture:
            record_open(999, "", src="")
        self.assertNotIn("outreach_kind", capture.call_args.kwargs["person"])

    def test_opening_the_link_carries_the_tags(self) -> None:
        user = make_user(telegram_user_id=RECIPIENT)
        make_message(account=self.monis)
        with mock.patch("outreach.housing.capture_user") as capture:
            note_open(f"o-{TOKEN}", user)
        self.assertEqual(capture.call_args.kwargs["person"]["outreach_kind"], "S1B")


class ChannelJoinTests(TestCase):
    def setUp(self) -> None:
        self.channel = berlin(group_chat_id=-100222)

    def update(self, chat_id=-100111, user_id=RECIPIENT, old="left", new="member") -> dict:
        return {
            "chat": {"id": chat_id, "type": "channel"},
            "from": {"id": user_id},
            "old_chat_member": {"status": old, "user": {"id": user_id}},
            "new_chat_member": {"status": new, "user": {"id": user_id, "is_bot": False}},
        }

    def test_a_recipient_joining_is_captured(self) -> None:
        make_message()
        with mock.patch("telemetry.capture") as capture:
            self.assertTrue(attribution.note_channel_join(self.update()))
        self.assertEqual(capture.call_args.args[0], "outreach_channel_join")
        self.assertEqual(capture.call_args.kwargs["properties"]["chat"], "channel")
        self.assertEqual(capture.call_args.kwargs["properties"]["channel_city"], "Berlin")
        self.assertEqual(capture.call_args.kwargs["person"]["outreach_segment"], "seeker")

    def test_the_city_group_counts_too(self) -> None:
        make_message()
        with mock.patch("telemetry.capture") as capture:
            self.assertTrue(attribution.note_channel_join(self.update(chat_id=-100222)))
        self.assertEqual(capture.call_args.kwargs["properties"]["chat"], "group")

    def test_not_counted(self) -> None:
        make_message()
        with mock.patch("telemetry.capture") as capture:
            self.assertFalse(attribution.note_channel_join(self.update(user_id=42)))  # not a recipient
            self.assertFalse(attribution.note_channel_join(self.update(old="member", new="left")))  # a leave
            self.assertFalse(attribution.note_channel_join(self.update(chat_id=-999)))  # not our chat
            self.assertFalse(attribution.note_channel_join("junk"))
        capture.assert_not_called()

    def test_the_bot_hands_chat_member_updates_over(self) -> None:
        from home.botchat import handle_update

        make_message()
        with mock.patch("telemetry.capture") as capture:
            handle_update({"update_id": 1, "chat_member": self.update()})
        self.assertIn("outreach_channel_join", [call.args[0] for call in capture.call_args_list])


class BotLinkTests(TestCase):
    def setUp(self) -> None:
        self.account = OutreachAccount.objects.create(name="sara")

    def test_no_empty_start(self) -> None:
        self.assertFalse(home_conf.bot_start_link("").endswith("?start="))
        self.assertNotIn("start=", home_conf.bot_start_link(""))

    def test_chat_link_uses_the_first_dm(self) -> None:
        first = make_message(account=self.account)
        conversation = OutreachConversation.objects.create(telegram_user_id=RECIPIENT, account=self.account, first_message=first)
        self.assertTrue(_bot_link(conversation).endswith(f"?start=o{TOKEN}"))

    def test_chat_without_a_first_dm_still_carries_a_token(self) -> None:
        make_message(account=self.account)
        conversation = OutreachConversation.objects.create(telegram_user_id=RECIPIENT, account=self.account)
        self.assertTrue(_bot_link(conversation).endswith(f"?start=o{TOKEN}"))
        lone = OutreachConversation.objects.create(telegram_user_id=1234, account=self.account)
        self.assertTrue(_bot_link(lone).endswith("?start=o"))

    def test_bot_payloads_read_as_outreach(self) -> None:
        self.assertEqual(source_of(f"o{TOKEN}"), ("o", ""))
        self.assertEqual(source_of("o"), ("o", ""))
        self.assertEqual(source_of(f"o_{TOKEN}"), ("o", ""))
        self.assertEqual(payload_kind(f"o{TOKEN}"), "outreach")
        self.assertEqual(payload_kind("o"), "outreach")
        self.assertEqual(payload_kind("other_thing"), "other")

    def test_a_forwarded_link_still_points_at_the_bot_with_the_token(self) -> None:
        make_message(account=self.account)
        stranger = make_user(telegram_user_id=4242)
        self.assertTrue(landing(f"o-{TOKEN}", stranger)["bot_url"].endswith(f"?start=o{TOKEN}"))
        self.assertNotIn("start=", landing("o-ffffffffffffffff", stranger)["bot_url"])


class FunnelCommandTests(TestCase):
    def setUp(self) -> None:
        self.now = timezone.now()
        self.monis = OutreachAccount.objects.create(name="monis")
        self.channel = berlin()
        sent = self.now - timedelta(days=5)
        listing = de_listing()
        self.seeker = make_message(account=self.monis, sent_at=sent, replied_at=sent + timedelta(minutes=30), opened_at=sent + timedelta(hours=1), member_at=sent + timedelta(hours=1), listing=listing)
        self.poster = make_message(kind=OutreachKind.P1, token="0000000000000009", telegram_id=RECIPIENT + 1, sent_at=sent, bot_started_at=sent + timedelta(hours=2), member_at=sent + timedelta(hours=2))
        make_message(kind=OutreachKind.P1, token="000000000000000a", telegram_id=RECIPIENT + 2, sent_at=self.now - timedelta(days=60))  # before --since
        user = make_user(telegram_user_id=RECIPIENT)
        reveal = ContactReveal.objects.create(user=user, listing=listing, day=(sent + timedelta(days=2)).date())
        ContactReveal.objects.filter(pk=reveal.pk).update(created_at=sent + timedelta(days=2))
        entry = HomeEntry.objects.create(telegram_user_id=RECIPIENT, start_param="", source="direct")
        HomeEntry.objects.filter(pk=entry.pk).update(created_at=sent + timedelta(days=3))
        ChannelAdminEvent.objects.create(channel=self.channel, event_id=1, date=sent + timedelta(hours=3), kind="ParticipantJoin", telegram_user_id=RECIPIENT + 1)
        ChannelAdminEvent.objects.create(channel=self.channel, event_id=2, date=sent - timedelta(days=1), kind="ParticipantJoin", telegram_user_id=RECIPIENT)  # before the DM

    def since(self) -> datetime:
        return (self.now - timedelta(days=30)).astimezone(dt_timezone.utc)

    def test_rows_by_segment(self) -> None:
        data = {row["segment"]: row for row in review_funnel.rows(since=self.since(), by="segment")}
        seeker, poster, total = data["seeker"], data["poster"], data["total"]
        self.assertEqual((seeker["sent"], seeker["replied"], seeker["opened"], seeker["bot"], seeker["member"]), (1, 1, 1, 0, 1))
        self.assertEqual((seeker["joined"], seeker["active"], seeker["returned"]), (0, 1, 1))
        self.assertEqual((poster["sent"], poster["bot"], poster["joined"], poster["active"], poster["returned"]), (1, 1, 1, 0, 0))
        self.assertEqual(total["sent"], 2)

    def test_rows_by_account_and_source(self) -> None:
        by_account = {row["account"]: row["sent"] for row in review_funnel.rows(since=self.since(), by="account")}
        self.assertEqual(by_account, {"monis": 1, "-": 1, "total": 2})
        by_source = {row["source"] for row in review_funnel.rows(since=self.since(), by="source")}
        self.assertIn(self.seeker.listing.post.source.username, by_source)
        with self.assertRaises(ValueError):
            review_funnel.rows(since=self.since(), by="phone")

    def test_command_prints_the_table(self) -> None:
        out = StringIO()
        call_command("outreach_funnel", "--since", self.since().date().isoformat(), "--by", "kind", stdout=out)
        text = out.getvalue()
        self.assertIn("returned", text)
        self.assertIn("S1B", text)
        self.assertIn("total", text)
        self.assertIn("1 (50%)", text)

    def test_command_with_nothing_sent(self) -> None:
        out = StringIO()
        call_command("outreach_funnel", "--since", "2099-01-01", stdout=out)
        self.assertIn("No first DMs", out.getvalue())

    def test_bad_date(self) -> None:
        with self.assertRaises(CommandError):
            call_command("outreach_funnel", "--since", "yesterday")
