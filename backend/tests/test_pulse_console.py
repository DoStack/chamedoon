"""Pulse Outreach console pages: each renders with data, escapes text, shows buttons only to an admin who may use them."""

from __future__ import annotations

from datetime import timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.http import Http404
from django.test import RequestFactory, TestCase, override_settings
from django.utils import timezone

from home.models import FeedPostStatus, HomeChannel, HomeFeedPost
from outreach.models import GroupState, OutreachAccount, OutreachConversation, OutreachGroup, OutreachKind, OutreachMessage, OutreachStatus
from pulse import console_pages
from tests.test_pulse_engagement import _templates as _humanize_templates
from tests.test_pulse_promo import PAGE

User = get_user_model()


def _templates():
    """Pulse templates load `humanize` and `console`, which only the Pulse process installs: give the test engine both."""
    engines = _humanize_templates()
    engines[0]["OPTIONS"]["libraries"]["console"] = "pulse.templatetags.console"
    return engines


EVIL = "<script>x</script>"


def get(user, path):
    request = RequestFactory().get(path)
    request.user = user
    return request


@override_settings(**PAGE)
class PulseConsoleTests(TestCase):
    def setUp(self) -> None:
        cache.clear()
        patcher = mock.patch.dict("os.environ", {"PULSE_PROXY_SECRET": "test-secret-1234"})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.boss = User.objects.create_superuser("boss", "b@example.com", "x")
        self.reader = User.objects.create_user("reader", "r@example.com", "x", is_staff=True)
        self.sara = OutreachAccount.objects.create(name="sara")
        self.msg = OutreachMessage.objects.create(
            kind=OutreachKind.C1, recipient_username="someone", text=EVIL, token="aa11bb22cc33dd44", account=self.sara,
            status=OutreachStatus.HELD, error_code="cap_reached",
        )
        self.chat = OutreachConversation.objects.create(telegram_user_id=9, username="someone", account=self.sara)
        self.group = OutreachGroup.objects.create(username="grp", title=EVIL, state=GroupState.ACTIVE, account=self.sara)
        channel, _ = HomeChannel.objects.update_or_create(country="CA", city="Toronto", defaults={"username": "c_to", "chat_id": -100999})
        HomeFeedPost.objects.create(channel=channel, kind="single", week_key="2026W51", texts={"1": "a", "2": "b"}, status=FeedPostStatus.APPROVED, send_after=timezone.now() + timedelta(hours=1))

    def page(self, view, path, user=None):
        with override_settings(TEMPLATES=_templates()):
            return view(get(user or self.boss, path))

    def test_every_page_renders_with_forms_for_an_admin(self) -> None:
        pages = [
            (console_pages.overview, "/admin/pulse/console/"),
            (console_pages.agents, "/admin/pulse/console/agents/"),
            (console_pages.messages, "/admin/pulse/console/messages/"),
            (console_pages.sources, "/admin/pulse/console/sources/"),
            (console_pages.evaluator, "/admin/pulse/console/evaluator/"),
            (console_pages.groups, "/admin/pulse/console/groups/"),
            (console_pages.groups, "/admin/pulse/console/groups/?type=ad"),
            (console_pages.groups, f"/admin/pulse/console/groups/?type=outside&history={self.group.id}"),
            (console_pages.posts, "/admin/pulse/console/posts/"),
        ]
        for view, path in pages:
            response = self.page(view, path)
            self.assertEqual(response.status_code, 200, path)
            body = response.content.decode()
            self.assertNotIn(EVIL, body, path)
            self.assertNotIn("data-refresh=\"1\"", body, path)

    def test_evaluator_page_shows_labels_buttons_and_escapes_text(self) -> None:
        from evaluator.models import Change, JudgeScore, Scorecard
        from evaluator.run import week_key

        week = week_key(timezone.now())
        Scorecard.objects.create(agent="dm", week_start=week, kpis={"reply_rate": 12.5}, prior={"reply_rate": 10.0}, main_kpi="reply_rate")
        Scorecard.objects.create(agent="instagram", week_start=week, na="No data yet")
        JudgeScore.objects.create(agent="dm", week_start=week, ref="1", text=EVIL, scores={"natural": 4})
        change = Change.objects.create(agent="group_scout", week_start=week, kind="scout_keywords", title=EVIL, status=Change.RUNNING)
        body = self.page(console_pages.evaluator, "/admin/pulse/console/evaluator/").content.decode()
        self.assertNotIn(EVIL, body)
        self.assertIn('name="action" value="eval_label"', body)
        self.assertIn(f'name="target" value="{change.pk}"', body)
        self.assertIn("reply rate", body)
        body = self.page(console_pages.evaluator, "/admin/pulse/console/evaluator/", self.reader).content.decode()
        self.assertNotIn('name="action"', body)

    def test_messages_page_has_working_buttons(self) -> None:
        body = self.page(console_pages.messages, "/admin/pulse/console/messages/").content.decode()
        self.assertIn('name="action" value="message_send_now"', body)
        self.assertIn('name="pass"', body)
        self.assertIn("https://admin.example/admin/outreach-console/act/", body)
        self.assertIn("cap_reached", body)

    def test_a_staff_user_without_permissions_sees_no_buttons(self) -> None:
        body = self.page(console_pages.messages, "/admin/pulse/console/messages/", self.reader).content.decode()
        self.assertNotIn('name="action"', body)
        self.assertIn("cap_reached", body)

    def test_result_banner_comes_from_a_fixed_list(self) -> None:
        body = self.page(console_pages.messages, "/admin/pulse/console/messages/?said=err&what=message_hold&code=denied").content.decode()
        self.assertIn(console_pages.CODES["denied"], body)
        body = self.page(console_pages.messages, f"/admin/pulse/console/messages/?said=err&what={EVIL}&code={EVIL}").content.decode()
        self.assertNotIn(EVIL, body)

    def test_overview_shows_the_five_switches(self) -> None:
        body = self.page(console_pages.overview, "/admin/pulse/console/").content.decode()
        for key in ("outreach", "dms", "groups", "posts", "ads"):
            self.assertIn(f'name="target" value="{key}"', body)

    def test_agent_page_has_toggles_and_forms(self) -> None:
        with override_settings(TEMPLATES=_templates()):
            response = console_pages.agent_detail(get(self.boss, "/admin/pulse/console/agents/sara/"), "sara")
        self.assertEqual(response.status_code, 200)
        body = response.content.decode()
        self.assertIn('value="account_set"', body)
        self.assertIn('value="account_pause"', body)
        with self.assertRaises(Http404):
            console_pages.agent_detail(get(self.boss, "/admin/pulse/console/agents/nobody/"), "nobody")

    def test_tag_hides_buttons_without_permission_and_renders_pass(self) -> None:
        from django.template import engines

        with override_settings(TEMPLATES=_templates()):
            engines._engines = {}
            template = engines["django"].from_string("{% load console %}{% act 'message_hold' 5 'Hold' 'warn' %}")
            context = {"console_user": self.boss, "console_next": "/admin/pulse/console/messages/", "act_url": "https://chamedoon.info/admin/outreach-console/act/"}
            html = template.render(context)
            self.assertIn('action="https://chamedoon.info/admin/outreach-console/act/"', html)
            self.assertIn('name="pass"', html)
            self.assertIn(">Hold</button>", html)
            self.assertEqual(template.render({**context, "console_user": self.reader}), "")
            self.assertEqual(template.render({**context, "console_user": None}), "")
        engines._engines = {}
