"""Outreach console: every action's permission check and audit trail, plus the one write endpoint's gates."""

from datetime import timedelta
from unittest import mock

from django.contrib.admin.models import LogEntry
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import Client, TestCase, override_settings
from django.utils import timezone

from config import console_token
from home.models import FeedPostStatus, HomeChannel, HomeFeedPost, HomeSettings
from outreach import console
from outreach.models import (
    ConversationState,
    GroupState,
    OutreachAccount,
    OutreachAccountEvent,
    OutreachConversation,
    OutreachGroup,
    OutreachKind,
    OutreachMessage,
    OutreachSettings,
    OutreachState,
    OutreachStatus,
)

User = get_user_model()
SECRET = {"PULSE_PROXY_SECRET": "test-secret-1234"}


def give(user, *codenames):
    for codename in codenames:
        app, _, name = codename.partition(".")
        user.user_permissions.add(Permission.objects.get(content_type__app_label=app, codename=name))
    return User.objects.get(pk=user.pk)


class ConsoleBase(TestCase):
    def setUp(self):
        self.boss = User.objects.create_superuser("boss", "boss@example.com", "x")
        self.plain = User.objects.create_user("plain", "plain@example.com", "x", is_staff=True)
        self.outsider = User.objects.create_user("outsider", "o@example.com", "x", is_staff=False)
        self.account = OutreachAccount.objects.create(name="sara")

    def message(self, status=OutreachStatus.QUEUED):
        return OutreachMessage.objects.create(
            kind=OutreachKind.C1, recipient_username="someone", text="hi", token="aa11bb22cc33dd44", status=status
        )


class PermissionTests(ConsoleBase):
    def test_no_permission_no_action(self):
        for action in console.HANDLERS:
            target = "outreach" if action == "switch" else "1"
            with self.assertRaises(console.ConsoleError) as ctx:
                console.run(self.plain, action, target, {"value": "on", "why": "x", "field": "enabled"})
            self.assertEqual(ctx.exception.code, "denied", action)

    def test_not_staff_is_refused_even_with_permission(self):
        give(self.outsider, "outreach.change_outreachaccount")
        with self.assertRaises(console.ConsoleError):
            console.run(self.outsider, "account_set", str(self.account.pk), {"field": "enabled", "value": "off", "why": "x"})

    def test_unknown_action(self):
        with self.assertRaises(console.ConsoleError) as ctx:
            console.run(self.boss, "drop_table", "1", {})
        self.assertEqual(ctx.exception.code, "bad_action")

    def test_switch_needs_its_own_permission(self):
        user = give(self.plain, "outreach.change_outreachsettings")
        self.assertTrue(console.allowed(user, "switch", "groups"))
        self.assertFalse(console.allowed(user, "switch", "outreach"))
        self.assertFalse(console.allowed(user, "switch", "posts"))
        self.assertFalse(console.allowed(user, "switch", "ads"))


class AccountTests(ConsoleBase):
    def test_set_toggle_writes_event_with_actor_and_why(self):
        result = console.run(self.boss, "account_set", str(self.account.pk), {"field": "job_groups", "value": "on", "why": "start groups"})
        self.assertEqual(result.changed, 1)
        self.account.refresh_from_db()
        self.assertTrue(self.account.job_groups)
        event = OutreachAccountEvent.objects.get(account=self.account)
        self.assertIn("boss", event.actor)
        self.assertIn("start groups", event.detail)

    def test_same_value_is_a_noop(self):
        result = console.run(self.boss, "account_set", str(self.account.pk), {"field": "enabled", "value": "on", "why": "x"})
        self.assertEqual((result.changed, result.note), (0, "same"))
        self.assertFalse(OutreachAccountEvent.objects.exists())

    def test_why_is_required_and_bad_values_refused(self):
        pk = str(self.account.pk)
        for params, code in [
            ({"field": "enabled", "value": "off", "why": ""}, "why_required"),
            ({"field": "secret", "value": "1", "why": "x"}, "bad_field"),
            ({"field": "enabled", "value": "maybe", "why": "x"}, "bad_value"),
            ({"field": "daily_limit", "value": "-1", "why": "x"}, "bad_value"),
            ({"field": "daily_limit", "value": "99999", "why": "x"}, "bad_value"),
        ]:
            with self.assertRaises(console.ConsoleError) as ctx:
                console.run(self.boss, "account_set", pk, params)
            self.assertEqual(ctx.exception.code, code)
        self.account.refresh_from_db()
        self.assertTrue(self.account.enabled)

    def test_account_target_by_name(self):
        """The Pulse pages send the account name, not the id."""
        console.run(self.boss, "account_set", self.account.name, {"field": "daily_limit", "value": "9", "why": "by name"})
        self.account.refresh_from_db()
        self.assertEqual(self.account.daily_limit, 9)
        console.run(self.boss, "account_pause", self.account.name, {"hours": "1", "why": "by name"})
        console.run(self.boss, "account_resume", self.account.name, {"why": "by name"})
        with self.assertRaises(console.ConsoleError) as ctx:
            console.run(self.boss, "account_set", "nobody", {"field": "daily_limit", "value": "9", "why": "x"})
        self.assertEqual(ctx.exception.code, "bad_target")

    def test_cap_can_be_set(self):
        console.run(self.boss, "account_set", str(self.account.pk), {"field": "daily_limit", "value": "7", "why": "slow down"})
        self.account.refresh_from_db()
        self.assertEqual(self.account.daily_limit, 7)

    def test_pause_and_resume(self):
        pk = str(self.account.pk)
        console.run(self.boss, "account_pause", pk, {"hours": "6", "why": "check"})
        self.account.refresh_from_db()
        self.assertGreater(self.account.paused_until, timezone.now() + timedelta(hours=5))
        self.assertEqual(OutreachAccountEvent.objects.filter(account=self.account).count(), 1)
        with self.assertRaises(console.ConsoleError):
            console.run(self.boss, "account_pause", pk, {"hours": "0", "why": "x"})
        with self.assertRaises(console.ConsoleError):
            console.run(self.boss, "account_pause", pk, {"hours": "5000", "why": "x"})
        console.run(self.boss, "account_resume", pk, {"why": "done"})
        self.account.refresh_from_db()
        self.assertIsNone(self.account.paused_until)
        self.assertEqual(console.run(self.boss, "account_resume", pk, {"why": "again"}).note, "same")

    def test_unknown_target(self):
        with self.assertRaises(console.ConsoleError) as ctx:
            console.run(self.boss, "account_resume", "99999", {"why": "x"})
        self.assertEqual(ctx.exception.code, "not_found")
        with self.assertRaises(console.ConsoleError) as ctx:
            console.run(self.boss, "account_resume", "1; drop", {"why": "x"})
        self.assertEqual(ctx.exception.code, "bad_target")


class MessageTests(ConsoleBase):
    def test_hold_send_now_skip_each_leave_a_log_entry(self):
        row = self.message()
        console.run(self.boss, "message_hold", str(row.pk), {})
        row.refresh_from_db()
        self.assertEqual(row.status, OutreachStatus.HELD)
        console.run(self.boss, "message_send_now", str(row.pk), {})
        row.refresh_from_db()
        self.assertEqual(row.status, OutreachStatus.QUEUED)
        console.run(self.boss, "message_skip", str(row.pk), {})
        row.refresh_from_db()
        self.assertEqual(row.status, OutreachStatus.SKIPPED)
        entries = list(LogEntry.objects.filter(object_id=str(row.pk), user=self.boss))
        self.assertEqual(len(entries), 3)
        self.assertTrue(all(e.change_message.startswith("Outreach console:") for e in entries))

    def test_a_sent_message_is_untouched(self):
        row = self.message(OutreachStatus.SENT)
        for action in ("message_hold", "message_skip", "message_send_now"):
            self.assertEqual(console.run(self.boss, action, str(row.pk), {}).changed, 0)
        row.refresh_from_db()
        self.assertEqual(row.status, OutreachStatus.SENT)
        self.assertFalse(LogEntry.objects.exists())

    def test_permission_is_the_message_permission(self):
        row = self.message()
        user = give(self.plain, "outreach.change_outreachmessage")
        self.assertEqual(console.run(user, "message_hold", str(row.pk), {}).changed, 1)

    def test_take_and_give_back_chat(self):
        chat = OutreachConversation.objects.create(telegram_user_id=5, username="x", account=self.account)
        console.run(self.boss, "chat_take", str(chat.pk), {})
        chat.refresh_from_db()
        self.assertEqual(chat.state, ConversationState.HUMAN)
        self.assertEqual(console.run(self.boss, "chat_take", str(chat.pk), {}).note, "same")
        console.run(self.boss, "chat_give_back", str(chat.pk), {})
        chat.refresh_from_db()
        self.assertEqual(chat.state, ConversationState.OPEN)
        self.assertEqual(LogEntry.objects.filter(user=self.boss).count(), 2)


class GroupTests(ConsoleBase):
    def test_stop_allow_drop(self):
        group = OutreachGroup.objects.create(username="g1", title="G", state=GroupState.ACTIVE, account=self.account)
        pk = str(group.pk)
        self.assertEqual(console.run(self.boss, "group_stop", pk, {}).changed, 1)
        group.refresh_from_db()
        self.assertTrue(group.stopped)
        self.assertEqual(console.run(self.boss, "group_stop", pk, {}).note, "same")
        console.run(self.boss, "group_allow", pk, {})
        group.refresh_from_db()
        self.assertFalse(group.stopped)
        console.run(self.boss, "group_drop", pk, {})
        group.refresh_from_db()
        self.assertEqual(group.state, GroupState.DROPPED)
        self.assertEqual(console.run(self.boss, "group_drop", pk, {}).note, "same")
        events = list(group.events.all())
        self.assertTrue(events)
        self.assertTrue(all("boss" in (e.actor or e.reason) for e in events))

    def test_ad_group_flags(self):
        from adminyar.models import AdForward, AdForwardStatus, TargetGroup

        channel, _ = HomeChannel.objects.update_or_create(country="DE", city="Hamburg", defaults={"username": "c_hh", "chat_id": -100777})
        group = TargetGroup.objects.create(username="adg", channel=channel, ad_allowed=True)
        due = timezone.now() + timedelta(hours=2)
        forward = AdForward.objects.create(group=group, channel=channel, kind="single", day=due.date(), due_at=due)
        pk = str(group.pk)
        console.run(self.boss, "adgroup_stop", pk, {})
        group.refresh_from_db()
        self.assertEqual(group.ad_status, "stopped")
        console.run(self.boss, "adgroup_resume", pk, {})
        group.refresh_from_db()
        self.assertEqual(group.ad_status, "active")
        console.run(self.boss, "adgroup_allowed", pk, {"value": "off"})
        forward.refresh_from_db()
        self.assertEqual(forward.status, AdForwardStatus.CANCELLED)
        group.refresh_from_db()
        self.assertFalse(group.ad_allowed)
        with self.assertRaises(console.ConsoleError):
            console.run(self.boss, "adgroup_allowed", pk, {"value": "perhaps"})
        console.run(self.boss, "adgroup_allowed", pk, {"value": "on"})
        group.refresh_from_db()
        self.assertTrue(group.ad_allowed)
        self.assertGreaterEqual(LogEntry.objects.filter(user=self.boss).count(), 4)

    def test_forward_stop_only_when_pending(self):
        from adminyar.models import AdForward, AdForwardStatus, TargetGroup

        channel, _ = HomeChannel.objects.update_or_create(country="DE", city="Hamburg", defaults={"username": "c_hh", "chat_id": -100777})
        group = TargetGroup.objects.create(username="adg", channel=channel, ad_allowed=True)
        due = timezone.now() + timedelta(hours=2)
        forward = AdForward.objects.create(group=group, channel=channel, kind="single", day=due.date(), due_at=due)
        self.assertEqual(console.run(self.boss, "forward_stop", str(forward.pk), {}).changed, 1)
        forward.refresh_from_db()
        self.assertEqual(forward.status, AdForwardStatus.CANCELLED)
        self.assertEqual(console.run(self.boss, "forward_stop", str(forward.pk), {}).note, "same")


class PostTests(ConsoleBase):
    def post(self, status):
        channel, _ = HomeChannel.objects.get_or_create(country="CA", city="Toronto", defaults={"username": "c_to", "chat_id": -100888})
        return HomeFeedPost.objects.create(channel=channel, kind="single", week_key="2026W51", texts={"1": "a", "2": "b"}, status=status)

    def test_stop_then_noop(self):
        post = self.post(FeedPostStatus.APPROVED)
        self.assertEqual(console.run(self.boss, "post_stop", str(post.pk), {}).changed, 1)
        post.refresh_from_db()
        self.assertEqual(post.status, FeedPostStatus.REJECTED)
        self.assertIn("boss", post.error)
        self.assertEqual(console.run(self.boss, "post_stop", str(post.pk), {}).note, "same")
        self.assertEqual(LogEntry.objects.filter(user=self.boss).count(), 1)

    def test_skip_needs_an_approved_post(self):
        post = self.post(FeedPostStatus.DRAFT)
        self.assertEqual(console.run(self.boss, "post_skip", str(post.pk), {}).note, "same")

    def test_send_again_runs_the_gate(self):
        post = self.post(FeedPostStatus.REJECTED)
        with mock.patch("home.admin_feedposts.send_again", return_value="photos too old"):
            with self.assertRaises(console.ConsoleError) as ctx:
                console.run(self.boss, "post_again", str(post.pk), {})
        self.assertEqual(ctx.exception.code, "checks_refused")
        self.assertTrue(LogEntry.objects.filter(user=self.boss, change_message__contains="photos too old").exists())
        with mock.patch("home.admin_feedposts.send_again", return_value=""):
            self.assertEqual(console.run(self.boss, "post_again", str(post.pk), {}).changed, 1)
        with mock.patch("home.admin_feedposts.send_again", return_value="not_closed"):
            self.assertEqual(console.run(self.boss, "post_again", str(post.pk), {}).note, "same")


class SwitchTests(ConsoleBase):
    def test_each_switch_flips_and_is_logged(self):
        console.run(self.boss, "switch", "groups", {"value": "off"})
        self.assertFalse(OutreachSettings.load().groups_enabled)
        console.run(self.boss, "switch", "groups", {"value": "on"})
        self.assertTrue(OutreachSettings.load().groups_enabled)
        console.run(self.boss, "switch", "dms", {"value": "off"})
        self.assertIs(OutreachSettings.load().sending_enabled, False)
        console.run(self.boss, "switch", "outreach", {"value": "off"})
        self.assertTrue(OutreachState.load().stopped)
        console.run(self.boss, "switch", "outreach", {"value": "on"})
        self.assertFalse(OutreachState.load().stopped)
        console.run(self.boss, "switch", "posts", {"value": "on"})
        self.assertTrue(HomeSettings.load().feed_posts_on)
        console.run(self.boss, "switch", "ads", {"value": "on"})
        self.assertGreaterEqual(LogEntry.objects.filter(user=self.boss).count(), 6)

    def test_bad_switch_or_value(self):
        with self.assertRaises(console.ConsoleError):
            console.run(self.boss, "switch", "everything", {"value": "on"})
        with self.assertRaises(console.ConsoleError):
            console.run(self.boss, "switch", "groups", {"value": "x"})


@override_settings(ALLOWED_HOSTS=["testserver", "chamedoon.info"])
class EndpointTests(ConsoleBase):
    URL = "/admin/outreach-console/act/"

    def setUp(self):
        super().setUp()
        patcher = mock.patch.dict("os.environ", SECRET)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client = Client(enforce_csrf_checks=True)
        self.client.force_login(self.boss)
        self.row = self.message()

    def data(self, action="message_hold", target=None, user=None, **extra):
        target = str(self.row.pk) if target is None else target
        return {
            "action": action,
            "target": target,
            "next": "/admin/pulse/console/messages/?status=QUEUED",
            "pass": console_token.make((user or self.boss).pk, action, target),
            **extra,
        }

    def post(self, data, **headers):
        headers.setdefault("HTTP_ORIGIN", "http://testserver")
        return self.client.post(self.URL, data, **headers)

    def test_ok_flow_redirects_back_with_result(self):
        response = self.post(self.data())
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], "/admin/pulse/console/messages/?status=QUEUED&said=ok&what=message_hold&code=")
        self.row.refresh_from_db()
        self.assertEqual(self.row.status, OutreachStatus.HELD)

    def test_get_is_not_allowed(self):
        self.assertEqual(self.client.get(self.URL).status_code, 405)

    def test_signed_out_is_403(self):
        client = Client(enforce_csrf_checks=True)
        response = client.post(self.URL, self.data(), HTTP_ORIGIN="http://testserver")
        self.assertEqual(response.status_code, 403)
        self.row.refresh_from_db()
        self.assertEqual(self.row.status, OutreachStatus.QUEUED)

    def test_wrong_or_missing_origin_is_403(self):
        self.assertEqual(self.post(self.data(), HTTP_ORIGIN="https://evil.example").status_code, 403)
        self.assertEqual(self.client.post(self.URL, self.data()).status_code, 403)
        self.row.refresh_from_db()
        self.assertEqual(self.row.status, OutreachStatus.QUEUED)

    def test_referer_is_accepted_when_origin_is_missing(self):
        response = self.client.post(self.URL, self.data(), HTTP_REFERER="http://testserver/admin/pulse/console/")
        self.assertEqual(response.status_code, 302)
        self.assertIn("said=ok", response["Location"])

    def test_bad_pass_changes_nothing(self):
        for bad in ("", "123.abc", "x"):
            data = {**self.data(), "pass": bad}
            response = self.post(data)
            self.assertIn("code=expired", response["Location"])
        # a pass made for another action, target or admin
        for data in (
            {**self.data(), "pass": console_token.make(self.boss.pk, "message_skip", str(self.row.pk))},
            {**self.data(), "pass": console_token.make(self.boss.pk, "message_hold", "999")},
            {**self.data(), "pass": console_token.make(self.plain.pk, "message_hold", str(self.row.pk))},
        ):
            self.assertIn("code=expired", self.post(data)["Location"])
        self.row.refresh_from_db()
        self.assertEqual(self.row.status, OutreachStatus.QUEUED)

    def test_expired_pass(self):
        old = console_token.make(self.boss.pk, "message_hold", str(self.row.pk), now=1_000)
        self.assertIn("code=expired", self.post({**self.data(), "pass": old})["Location"])

    def test_no_secret_means_no_pass(self):
        with mock.patch.dict("os.environ", {"PULSE_PROXY_SECRET": ""}):
            self.assertEqual(console_token.make(1, "a"), "")
            self.assertIn("code=expired", self.post({**self.data(), "pass": ""})["Location"])

    def test_denied_without_permission(self):
        self.client.force_login(self.plain)
        response = self.post(self.data(user=self.plain))
        self.assertIn("said=err", response["Location"])
        self.assertIn("code=denied", response["Location"])
        self.row.refresh_from_db()
        self.assertEqual(self.row.status, OutreachStatus.QUEUED)

    def test_next_is_only_a_console_page(self):
        for evil in ("https://evil.example/", "//evil.example/x", "/admin/", "/admin/pulse/console/..\\x", "/admin/pulse/console//evil"):
            response = self.post({**self.data(), "next": evil})
            self.assertTrue(response["Location"].startswith("/admin/pulse/console?") or response["Location"].startswith("/admin/pulse/console/?"), evil)
            self.assertNotIn("evil", response["Location"])

    def test_old_result_params_are_replaced(self):
        response = self.post({**self.data(), "next": "/admin/pulse/console/messages/?said=err&what=x&code=denied&r=7"})
        self.assertEqual(response["Location"].count("said="), 1)
        self.assertIn("r=7", response["Location"])
        self.assertIn("said=ok", response["Location"])

    def test_noop_and_error_codes(self):
        self.post(self.data())
        response = self.post(self.data())
        self.assertIn("said=noop", response["Location"])
        response = self.post(self.data(action="account_set", target=str(self.account.pk), field="enabled", value="off", why=""))
        self.assertIn("code=why_required", response["Location"])

    def test_account_change_through_the_endpoint_is_audited(self):
        response = self.post(self.data(action="account_set", target=str(self.account.pk), field="job_groups", value="on", why="start"))
        self.assertIn("said=ok", response["Location"])
        event = OutreachAccountEvent.objects.get(account=self.account)
        self.assertIn("boss", event.actor)
