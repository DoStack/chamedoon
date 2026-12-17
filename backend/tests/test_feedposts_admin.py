"""Autopilot PR 3: admin list and actions over the automatic home posts, and the Pulse A/B page."""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.admin.sites import site
from django.contrib.messages.storage.fallback import FallbackStorage
from django.core.exceptions import PermissionDenied
from django.test import RequestFactory, override_settings

from home import admin_feedposts
from home.feedposts import copy, plan, stats
from home.models import FeedPostKind, FeedPostStatus, HomeChannel, HomeEntry, HomeFeedPost, HomeSettings
from pulse import feedposts_page
from tests.test_content import NOW
from tests.test_feedposts import Cases, verdict
from tests.test_pulse_engagement import _templates
from tests.test_pulse_promo import PAGE, staff_get
from django.contrib.auth import get_user_model

User = get_user_model()

MODEL = patch("home.feedposts.check.llm.review_completion", side_effect=lambda *a, **k: verdict())


def admin_request(user):
    request = RequestFactory().post("/admin/home/homefeedpost/")
    request.user = user
    request.session = {}
    request._messages = FallbackStorage(request)
    return request


def messages_of(request) -> list[str]:
    return [str(m) for m in request._messages]


@MODEL
class AdminActionTests(Cases):
    def setUp(self) -> None:
        super().setUp()
        HomeChannel.objects.exclude(pk=self.channel.pk).update(enabled=False)
        self.item = self.home(1)
        self.model_admin = site._registry[HomeFeedPost]
        self.boss = User.objects.create_superuser(username="boss", password="x" * 12, email="b@example.com")

    def post(self, **extra) -> HomeFeedPost:
        base = dict(channel=self.channel, kind=FeedPostKind.SINGLE, listing_ids=[self.item.pk], texts=copy.single(self.item), link_label="x", photos=["u1", "u2"],
                    facts=copy.facts_of(self.item), version=1, hour=12, week_key="z", status=FeedPostStatus.APPROVED, send_after=NOW + timedelta(hours=1))
        base.update(extra)
        return HomeFeedPost.objects.create(**base)

    def run_action(self, name, user, *posts):
        request = admin_request(user)
        getattr(self.model_admin, name)(request, HomeFeedPost.objects.filter(pk__in=[p.pk for p in posts]))
        return request

    def test_admin_page_is_read_only_and_lists_status_and_reason(self, _llm) -> None:
        self.assertFalse(self.model_admin.has_add_permission(None))
        self.assertFalse(self.model_admin.has_change_permission(None))
        self.assertFalse(self.model_admin.has_delete_permission(None))
        post = self.post(status=FeedPostStatus.REJECTED, error="auto: listing_gone")
        self.assertEqual(self.model_admin.reason(post), "auto: listing_gone")
        self.assertEqual(self.model_admin.version_shown(post), 1)
        self.assertEqual(self.model_admin.get_queryset(admin_request(self.boss)).count(), 1)

    def test_stop_closes_open_posts_and_names_who(self, _llm) -> None:
        approved, draft, sent = self.post(), self.post(status=FeedPostStatus.DRAFT), self.post(status=FeedPostStatus.SENT)
        request = self.run_action("stop_selected", self.boss, approved, draft, sent)
        for post in (approved, draft):
            post.refresh_from_db()
            self.assertEqual((post.status, post.error), (FeedPostStatus.REJECTED, "stopped by boss"))
        sent.refresh_from_db()
        self.assertEqual(sent.status, FeedPostStatus.SENT)
        self.assertTrue(any("wrong status" in m for m in messages_of(request)))

    def test_skip_moves_an_approved_post_to_the_next_slot(self, _llm) -> None:
        approved, draft = self.post(send_after=NOW - timedelta(minutes=1)), self.post(status=FeedPostStatus.DRAFT)
        with patch("home.admin_feedposts.timezone.now", return_value=NOW):
            self.run_action("skip_selected", self.boss, approved, draft)
        approved.refresh_from_db()
        draft.refresh_from_db()
        self.assertGreater(approved.send_after, NOW)
        self.assertEqual((approved.status, approved.error), (FeedPostStatus.APPROVED, "skipped by boss"))
        self.assertEqual(draft.status, FeedPostStatus.DRAFT)

    def test_send_again_runs_the_same_checks_and_approves(self, _llm) -> None:
        for status in (FeedPostStatus.REJECTED, FeedPostStatus.FAILED, FeedPostStatus.EXPIRED):
            post = self.post(status=status, error="old", send_after=None)
            self.assertEqual(admin_feedposts.send_again(post, "boss", NOW), "")
            post.refresh_from_db()
            self.assertEqual((post.status, post.error, post.approved_by), (FeedPostStatus.APPROVED, "", None))
            self.assertGreater(post.send_after, NOW)

    def test_send_again_refused_when_a_check_fails(self, llm) -> None:
        llm.side_effect = lambda *a, **k: verdict(False, ["fee"])
        post = self.post(status=FeedPostStatus.REJECTED, error="stopped by boss")
        request = self.run_action("send_again_selected", self.boss, post)
        post.refresh_from_db()
        self.assertEqual(post.status, FeedPostStatus.REJECTED)
        self.assertIn("fee", post.error)
        self.assertTrue(any("fee" in m for m in messages_of(request)))

    def test_send_again_refused_for_gone_listing_off_switch_and_open_posts(self, _llm) -> None:
        gone = self.post(status=FeedPostStatus.EXPIRED)
        type(self.item).objects.filter(pk=self.item.pk).update(status="closed")
        self.assertEqual(admin_feedposts.send_again(gone, "boss", NOW), "listing_gone")
        self.assertEqual(admin_feedposts.send_again(self.post(), "boss", NOW), "not_closed")
        sent = self.post(status=FeedPostStatus.SENT)
        self.assertEqual(admin_feedposts.send_again(sent, "boss", NOW), "not_closed")
        HomeSettings.objects.update_or_create(pk=1, defaults={"feed_posts_on": False})
        self.assertEqual(admin_feedposts.send_again(self.post(status=FeedPostStatus.FAILED), "boss", NOW), "feed_posts_off")

    def test_actions_are_checked_on_the_server(self, _llm) -> None:
        post = self.post()
        plain = User.objects.create_user(username="plain", password="x" * 12, email="p@example.com", is_staff=True)
        inactive = User.objects.create_superuser(username="gone", password="x" * 12, email="g@example.com")
        inactive.is_active = False
        for name in ("stop_selected", "skip_selected", "send_again_selected"):
            for user in (plain, inactive):
                with self.assertRaises(PermissionDenied):
                    self.run_action(name, user, post)
        post.refresh_from_db()
        self.assertEqual((post.status, post.error), (FeedPostStatus.APPROVED, ""))


@override_settings(**PAGE)
class PulseHomePostsTests(Cases):
    def setUp(self) -> None:
        super().setUp()
        HomeChannel.objects.exclude(pk=self.channel.pk).update(enabled=False)

    def sent(self, mid: int, version: int, views: int, opens: int) -> HomeFeedPost:
        from home.feedposts import start

        post = HomeFeedPost.objects.create(channel=self.channel, kind=FeedPostKind.SINGLE, texts={"1": "a", "2": "b"}, version=version, status=FeedPostStatus.SENT, message_id=mid, views=views)
        for i in range(opens):
            HomeEntry.objects.create(telegram_user_id=5000 + mid * 100 + i, start_param=start.param(self.channel.city, post.pk, version), source="hp", city="toronto", action="all")
        return post

    def page(self, path="/admin/pulse/home-posts/"):
        with override_settings(TEMPLATES=_templates()):
            return feedposts_page.home_posts(staff_get(path))

    def test_not_enough_data_until_600_views_each(self) -> None:
        self.sent(1, 1, 500, 80)
        self.sent(2, 2, 700, 20)
        numbers = feedposts_page.ab_numbers()
        self.assertEqual(numbers["verdict"], stats.UNKNOWN)
        self.assertFalse(numbers["known"])
        self.assertEqual(numbers["items"][0]["missing_views"], 100)
        response = self.page()
        self.assertEqual(response.status_code, 200)
        body = response.content.decode()
        self.assertIn("not enough data", body)
        self.assertIn(stats.UNKNOWN, body)
        self.assertIn("100 more views", body)

    def test_numbers_equal_the_engine_and_name_a_winner(self) -> None:
        self.sent(1, 1, 700, 110)
        self.sent(2, 2, 700, 20)
        engine = stats.by_version()
        numbers = feedposts_page.ab_numbers()
        for item in numbers["items"]:
            self.assertEqual((item["views"], item["opens"], item["posts"]), (engine[item["version"]].views, engine[item["version"]].opens, engine[item["version"]].posts))
        self.assertEqual((numbers["verdict"], numbers["known"]), ("متن ۱", True))
        body = self.page().content.decode()
        self.assertIn("متن ۱", body)
        self.assertNotIn("not enough data", body)

    def test_list_shows_status_reason_and_filters(self) -> None:
        HomeFeedPost.objects.create(channel=self.channel, kind=FeedPostKind.THREE, texts={}, status=FeedPostStatus.REJECTED, error="stopped by boss")
        self.sent(3, 1, 10, 0)
        body = self.page().content.decode()
        self.assertIn("stopped by boss", body)
        self.assertIn("chamedoon_toronto_khane", body)
        only = self.page("/admin/pulse/home-posts/?status=rejected").content.decode()
        self.assertIn("stopped by boss", only)
        self.assertEqual(only.count("<td class=\"muted\">") > 0, True)
        self.assertEqual(self.page("/admin/pulse/home-posts/?status=bogus").status_code, 200)

    def test_page_needs_staff(self) -> None:
        request = staff_get("/admin/pulse/home-posts/")
        request.user = SimpleNamespace(is_authenticated=False)
        request.META["HTTP_X_FORWARDED_USER"] = ""
        self.assertEqual(feedposts_page.home_posts(request).status_code, 302)
