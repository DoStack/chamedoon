"""Agent history (2026-12-18): AgentEvent + agent_activity view, the internal events endpoint, crawl run log, Group Scout judge
record, ad forward "now" views and stay checks, and the Pulse Activity / Forwards / agent pages."""

from __future__ import annotations

import json
from datetime import timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import connection
from django.test import Client, TestCase, override_settings
from django.utils import timezone

from activity import crawl, view
from activity.models import AgentEvent
from activity.views import clean
from adminyar.adgroups import results, yieldviews
from adminyar.models import AdForward, AdForwardView, ForwardLog, TargetGroup
from home.models import FeedPostStatus, HomeChannel, HomeFeedPost
from outreach.groupagent import decide, judge, rules
from outreach.models import GroupState, OutreachAccount, OutreachGroup, OutreachGroupEvent, OutreachKind, OutreachMessage, OutreachStatus
from pulse import activity_pages, console_pages
from tests.test_pulse_console import _templates, get
from tests.test_pulse_promo import PAGE

User = get_user_model()
URL = "/api/internal/agent-events/"
SECRET = "events-secret-for-tests-0123456789"


def _event(**kw) -> dict:
    base = {"agent": "instagram", "action": "story", "outcome": "published", "ts": timezone.now().isoformat(), "ext_id": "s-1",
            "actor": "vm101", "metrics": {"buffer": "sent"}, "link": "https://www.instagram.com/p/x/"}
    base.update(kw)
    return base


@override_settings(AGENT_EVENTS_SECRET=SECRET)
class EventsEndpointTests(TestCase):
    def post(self, events, secret=SECRET):
        headers = {"HTTP_X_AGENT_EVENTS_SECRET": secret} if secret else {}
        return Client().post(URL, json.dumps({"events": events}), content_type="application/json", **headers)

    def test_refuses_without_or_with_wrong_secret(self):
        self.assertEqual(self.post([_event()], secret="").status_code, 403)
        self.assertEqual(self.post([_event()], secret="nope").status_code, 403)
        self.assertEqual(AgentEvent.objects.count(), 0)

    @override_settings(AGENT_EVENTS_SECRET="")
    def test_no_secret_configured_refuses_everything(self):
        self.assertEqual(self.post([_event()], secret="anything").status_code, 403)

    def test_stores_once_and_refuses_bad_events(self):
        events = [_event(), _event(), _event(agent="dm", ext_id="x"), _event(ext_id=""), _event(ext_id="l", link="javascript:alert(1)"),
                  _event(ext_id="h", agent="host_health", action="alert", outcome="alert", metrics={"disk": 93})]
        body = self.post(events).json()
        self.assertEqual(body["stored"], 2)
        self.assertEqual(len(body["refused"]), 3)
        self.assertEqual(AgentEvent.objects.filter(agent="instagram").count(), 1)
        self.assertEqual(AgentEvent.objects.get(agent="host_health").metrics, {"disk": 93})

    def test_only_post(self):
        self.assertEqual(Client().get(URL, HTTP_X_AGENT_EVENTS_SECRET=SECRET).status_code, 405)

    def test_clean_rejects_old_and_naive_times(self):
        now = timezone.now()
        self.assertIsNone(clean(_event(ts=(now - timedelta(days=500)).isoformat()), now)[0])
        self.assertIsNone(clean(_event(ts="2026-12-18T10:00:00"), now)[0])
        self.assertIsNone(clean(_event(metrics={"x": "y" * 5000}), now)[0])


class CrawlLogTests(TestCase):
    def test_every_run_keeps_its_own_row(self):
        crawl.source_run("housing", "toronto_rent", {"created": 4, "pages": 2, "error": "", "backfill_complete": True})
        crawl.source_run("housing", "toronto_rent", {"created": 0, "pages": 1, "error": "FloodWait"})
        crawl.source_run("courier", "kolbar", {"ok": True, "deferred": True, "created": 0})
        crawl.convert_run({"ok": True, "days": 7, "migrate": {"ok": True, "imported": 6, "skipped": 3}})
        rows = list(AgentEvent.objects.filter(agent="crawl").order_by("id").values_list("action", "outcome", "reason"))
        self.assertEqual(rows, [("read_source", "ok", ""), ("read_source", "failed", "FloodWait"), ("read_source", "skipped", "time budget"), ("convert", "ok", "")])
        self.assertEqual(AgentEvent.objects.filter(action="convert").get().metrics, {"imported": 6, "skipped": 3})

    def test_a_broken_write_never_raises(self):
        with mock.patch("activity.models.AgentEvent.objects.create", side_effect=RuntimeError("db down")):
            crawl.source_run("housing", "x", {"created": 1})


class JudgeRecordTests(TestCase):
    def test_parts_add_up_to_the_rules_score(self):
        group = OutreachGroup(title="ایرانیان تورنتو", about="Toronto", city="Toronto", members=3000)
        parts = rules.score_parts(group, msgs_24h=20, sample=["سلام دوستان"])
        self.assertEqual(sum(parts.values()), rules.score(group, msgs_24h=20, sample=["سلام دوستان"]))
        self.assertEqual(set(parts), {"size", "activity", "persian", "city"})

    def test_decision_keeps_the_judge_record(self):
        group = OutreachGroup.objects.create(username="g1", state=GroupState.FOUND)
        result = {"score": 52, "iranian": 60, "rules_score": 44, "parts": {"size": 20, "activity": 4, "persian": 0, "city": 20},
                  "can_post": "open", "competitor": False, "alive": True, "topic": "city-chat", "reason": "x"}
        why = judge.gate(result)
        decide.drop(group, why, judge=judge.record_of(result, why))
        event = OutreachGroupEvent.objects.get(group=group)
        self.assertEqual(event.judge["gate"], "fail")
        self.assertEqual(event.judge["parts"]["city"], 20)
        self.assertEqual(event.judge["min_iranian"], judge.MIN_IRANIAN)


def _forward(channel, group, *, done_ago: timedelta, account="monis", status="sent", msg=777) -> AdForward:
    done = timezone.now() - done_ago
    log = ForwardLog.objects.create(group=group, group_message_id=msg, account=account, source="ad", channel=channel, channel_message_id=55, posted_at=done)
    return AdForward.objects.create(group=group, channel=channel, kind="single", message_ids=[55], day=done.date(), due_at=done, status=status,
                                    account=account, done_at=done, group_message_id=msg, forward=log)


class ForwardDataTests(TestCase):
    def setUp(self):
        self.channel, _ = HomeChannel.objects.update_or_create(country="CA", city="Toronto", defaults={"username": "c_to", "chat_id": -100999})
        self.group = TargetGroup.objects.create(username="adg", channel=self.channel, ad_allowed=True)

    def test_now_stage_is_due_daily_then_weekly_and_overwritten(self):
        row = _forward(self.channel, self.group, done_ago=timedelta(days=2))
        task = yieldviews.next_task("monis")
        self.assertEqual(task["stage"], "now")
        yieldviews.record(row, "now", views=500)
        self.assertIsNone(yieldviews.next_task("monis"))
        AdForwardView.objects.filter(ad_forward=row, stage="now").update(taken_at=timezone.now() - timedelta(hours=25))
        self.assertEqual(yieldviews.next_task("monis")["stage"], "now")
        yieldviews.record(row, "now", views=None, error="timeout")
        yieldviews.record(row, "now", views=640)
        self.assertEqual(AdForwardView.objects.get(ad_forward=row, stage="now").views, 640)
        old = _forward(self.channel, self.group, done_ago=timedelta(days=10), msg=778)
        AdForwardView.objects.create(ad_forward=old, stage="now", views=1)
        AdForwardView.objects.filter(ad_forward=old, stage="now").update(taken_at=timezone.now() - timedelta(days=2))
        self.assertFalse(yieldviews.now_due(old, timezone.now()))

    def test_72h_check_and_gone_time(self):
        row = _forward(self.channel, self.group, done_ago=timedelta(hours=73))
        log = row.forward
        ForwardLog.objects.filter(pk=log.pk).update(stay_1h=True, views_24h=10, stay_24h=True)
        checks = results.due_checks(timezone.now(), "monis")
        self.assertEqual([when for _, when in checks], ["72h"])
        with mock.patch.object(results, "stop_group"):
            results.report_check(ForwardLog.objects.get(pk=log.pk), "72h", alive=False)
        log.refresh_from_db()
        self.assertFalse(log.stay_72h)
        self.assertIsNotNone(log.gone_at)
        self.assertEqual(results.due_checks(timezone.now(), "monis"), [])


@override_settings(**PAGE)
class AgentHistoryViewTests(TestCase):
    def setUp(self):
        cache.clear()
        patcher = mock.patch.dict("os.environ", {"PULSE_PROXY_SECRET": "test-secret-1234"})
        patcher.start()
        self.addCleanup(patcher.stop)
        view.rebuild(connection)
        self.boss = User.objects.create_superuser("boss", "b@example.com", "x")
        self.monis = OutreachAccount.objects.create(name="monis")
        self.channel, _ = HomeChannel.objects.update_or_create(country="CA", city="Toronto", defaults={"username": "c_to", "chat_id": -100999})
        self.group = TargetGroup.objects.create(username="adg", channel=self.channel, ad_allowed=True)
        self.fw = _forward(self.channel, self.group, done_ago=timedelta(hours=30))
        AdForwardView.objects.create(ad_forward=self.fw, stage="before", views=100)
        AdForwardView.objects.create(ad_forward=self.fw, stage="24h", views=160)
        HomeFeedPost.objects.create(channel=self.channel, kind="single", week_key="2026W51", texts={"1": "اتاق در تورنتو\nخط دوم"}, status=FeedPostStatus.SENT,
                                    message_id=55, sent_at=timezone.now() - timedelta(days=1))
        OutreachMessage.objects.create(kind=OutreachKind.C1, recipient_username="someone", text="<b>hi</b>", token="aa11bb22cc33dd44", account=self.monis,
                                       status=OutreachStatus.SENT, sent_at=timezone.now() - timedelta(hours=2))
        g = OutreachGroup.objects.create(username="scouted", state=GroupState.FOUND)
        decide.move(g, GroupState.CHECKING, "judged", judge={"score": 81, "iranian": 90, "parts": {"size": 30, "activity": 18, "persian": 15, "city": 0}, "gate": "pass"})
        from outreach.models import SourceCandidate, SourceEvent

        cand = SourceCandidate.objects.create(username="toronto_rent_new", city="Toronto", found_by="search")
        SourceEvent.objects.create(candidate=cand, kind="trial", from_state="found", to_state="trial", reason="unique 40%")
        view.rebuild(connection)
        AgentEvent.objects.create(ts=timezone.now() - timedelta(hours=1), agent="host_health", actor="bigde-vps", action="alert", outcome="alert", reason="<script>x</script>")

    def page(self, fn, path, *args):
        with override_settings(TEMPLATES=_templates()):
            return fn(get(self.boss, path), *args)

    def test_view_has_every_kind(self):
        with connection.cursor() as c:
            c.execute("select agent, action, outcome, link from agent_activity order by agent, action")
            found = c.fetchall()
        agents = {r[0] for r in found}
        self.assertTrue({"adlane", "dm", "group_scout", "source_scout", "home_posts", "host_health"} <= agents)
        fw = next(r for r in found if r[0] == "adlane" and r[1] == "forward")
        self.assertEqual(fw[3], "https://t.me/adg/777")
        self.assertEqual(next(r for r in found if r[0] == "home_posts")[3], "https://t.me/c_to/55")

    def test_activity_page(self):
        response = self.page(activity_pages.activity, "/admin/pulse/console/activity/?r=7")
        html = response.content.decode()
        self.assertEqual(response.status_code, 200)
        self.assertIn("score 81", html)
        self.assertIn("https://t.me/adg/777", html)
        self.assertNotIn("<script>x</script>", html)
        filtered = self.page(activity_pages.activity, "/admin/pulse/console/activity/?r=7&agent=host_health").content.decode()
        self.assertNotIn("https://t.me/adg/777", filtered)

    def test_forwards_pages(self):
        html = self.page(activity_pages.forwards, "/admin/pulse/console/forwards/?r=7").content.decode()
        self.assertIn("https://t.me/adg/777", html)
        self.assertIn("اتاق در تورنتو", html)
        self.assertIn("+60", html)
        other = self.page(activity_pages.forwards, "/admin/pulse/console/forwards/?r=7&account=monis&show=deleted").content.decode()
        self.assertNotIn("https://t.me/adg/777", other)
        detail = self.page(activity_pages.forward_detail, f"/admin/pulse/console/forwards/{self.fw.pk}/", self.fw.pk).content.decode()
        self.assertIn("Open in group", detail)
        self.assertIn("https://t.me/c_to/55", detail)

    def test_agent_page_follows_the_range(self):
        html = self.page(console_pages.agent_detail, "/admin/pulse/console/agents/monis/?r=7", "monis").content.decode()
        self.assertIn("Day by day", html)
        self.assertIn("https://t.me/adg/777", html)
        old = self.page(console_pages.agent_detail, "/admin/pulse/console/agents/monis/?from=2026-01-01&to=2026-01-02", "monis").content.decode()
        self.assertNotIn("https://t.me/adg/777", old)

    def test_source_scout_part_waits_for_its_tables(self):
        sql = view.build_sql({"activity_agentevent"})
        self.assertNotIn("outreach_sourceevent", sql)
        self.assertIn("outreach_sourceevent", view.build_sql({"activity_agentevent", "outreach_sourceevent", "outreach_sourcecandidate"}))
