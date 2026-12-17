"""The ad-groups lane (brief 2026-12-17): sheet import, rotation, winner rule, stop rules, worker API."""

from datetime import datetime, timedelta, timezone as dt_timezone
from unittest import mock

from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from adminyar.adgroups import plan, report, results, sync, winner
from adminyar.models import AdForward, AdForwardStatus, AdLaneState, ForwardLog, TargetGroup
from home.models import FeedPostKind, FeedPostStatus, HomeChannel, HomeContentPost, HomeFeedPost

UTC = dt_timezone.utc
NOW = datetime(2026, 12, 17, 15, 0, tzinfo=UTC)  # 10:00 in Toronto


def channel(username="chamedoon_toronto_khane", country="CA", city="Toronto", chat_id=-100111):
    return HomeChannel.objects.update_or_create(country=country, city=city, defaults={"username": username, "chat_id": chat_id})[0]


def feed_post(ch, kind, message_id, sent_at=NOW - timedelta(days=1)):
    return HomeFeedPost.objects.create(kind=kind, channel=ch, week_key="2026W51", status=FeedPostStatus.SENT, message_id=message_id, message_ids=[message_id], sent_at=sent_at)


def ad_group(username, ch):
    return TargetGroup.objects.create(username=username, channel=ch, ad_allowed=True, ad_source="sheet", ad_tz="America/Toronto")


def lane_on():
    state = AdLaneState.load()
    state.enabled = True
    state.save()
    return state


class SyncTests(TestCase):
    ROWS = [
        ["#", "Country", "City", "Name", "Link", "Members", "x", "Ads Connection", "Message Link"],
        ["1", "Canada", "Toronto", "A", "https://t.me/grp_one", "", "", "قابل تبلیغ", "https://t.me/chamedoon_toronto_khane/12"],
        ["2", "Canada", "Toronto", "B", "https://t.me/grp_two", "", "", "نامشخص", "https://t.me/chamedoon_toronto_khane/12"],
    ]

    def test_parse_keeps_only_marked_rows(self):
        self.assertEqual([e["username"] for e in sync.parse(self.ROWS)], ["grp_one"])

    def test_apply_adds_and_removes(self):
        ch = channel()
        out = sync.apply([{"username": "grp_one", "channel": ch.username, "tz": ""}])
        self.assertEqual(out["added"], ["grp_one"])
        self.assertTrue(TargetGroup.objects.get(username="grp_one").ad_allowed)
        out = sync.apply([])
        self.assertEqual(out["removed"], ["grp_one"])
        self.assertFalse(TargetGroup.objects.get(username="grp_one").ad_allowed)

    def test_unknown_channel_is_a_problem_not_a_group(self):
        out = sync.apply([{"username": "grp_x", "channel": "nope", "tz": ""}])
        self.assertTrue(out["problems"])
        self.assertFalse(TargetGroup.objects.filter(username="grp_x").exists())

    def test_courier_group_is_never_used(self):
        ch = channel()
        with mock.patch("home.guard.is_courier_channel", return_value=True):
            out = sync.apply([{"username": "grp_c", "channel": ch.username, "tz": ""}])
        self.assertIn("courier", out["problems"][0])
        self.assertFalse(TargetGroup.objects.filter(username="grp_c", ad_allowed=True).exists())

    def test_seed_list_has_21_groups(self):
        from adminyar.adgroups.seed import SEED

        self.assertEqual(len(SEED), 21)


class PlanTests(TestCase):
    def setUp(self):
        self.ch = channel()
        for i, kind in enumerate(("single", "three", "weekly"), start=1):
            if kind == "weekly":
                HomeContentPost.objects.create(kind="weekly", chat_id=-100111, channel=self.ch, period_key="2026-W50", message_id=30, message_ids=[30], sent_at=NOW - timedelta(days=2))
            else:
                feed_post(self.ch, kind, 10 + i)
        self.groups = [ad_group(f"grp_{i}", self.ch) for i in range(3)]
        lane_on()

    def test_off_lane_plans_nothing(self):
        AdLaneState.objects.update(enabled=False)
        self.assertEqual(plan.plan_day(NOW), [])

    def test_one_forward_per_group_per_day_and_gaps(self):
        made = plan.plan_day(NOW)
        self.assertEqual(len(made), 3)
        self.assertEqual(plan.plan_day(NOW), [])  # idempotent
        times = sorted(r.due_at for r in made)
        self.assertTrue(all(b - a >= plan.GAP_CHANNEL for a, b in zip(times, times[1:])))
        for r in made:  # quiet hours: 10:00-20:00 Toronto
            hour = r.due_at.astimezone(plan.group_tz(r.group)).hour
            self.assertTrue(10 <= hour < 20)
        self.assertEqual({r.account for r in made}, {"monis"})

    def test_kinds_rotate_day_to_day_and_balance_across_groups(self):
        first = plan.plan_day(NOW)
        self.assertEqual(len({r.kind for r in first}), 3)  # balanced: every kind used once on the first day
        by_group = {r.group_id: r.kind for r in first}
        AdForward.objects.update(status=AdForwardStatus.SENT)
        second = plan.plan_day(NOW + timedelta(days=1))
        for r in second:
            self.assertNotEqual(r.kind, by_group[r.group_id])  # never the same kind two days in a row

    def test_newest_post_of_the_kind(self):
        newer = feed_post(self.ch, FeedPostKind.SINGLE, 99, NOW - timedelta(hours=3))
        ids, _ = plan.available(self.ch, NOW)["single"]
        self.assertEqual(ids, [newer.message_id])

    def test_stale_posts_are_not_used(self):
        HomeFeedPost.objects.all().delete()
        HomeContentPost.objects.all().delete()
        feed_post(self.ch, "single", 5, NOW - timedelta(days=40))
        self.assertEqual(plan.plan_day(NOW), [])

    def test_claim_respects_gap_and_one_at_a_time(self):
        plan.plan_day(NOW)
        later = NOW + timedelta(hours=4)
        first = plan.claim_next("monis", later)
        self.assertIsNotNone(first)
        self.assertIsNone(plan.claim_next("monis", later))  # one at a time
        results.report_forward(first, ok=True, message_id=500, now=later)
        self.assertIsNone(plan.claim_next("monis", later + timedelta(minutes=2)))  # 10 min gap
        self.assertIsNotNone(plan.claim_next("monis", later + timedelta(minutes=12)))

    def test_other_account_gets_nothing(self):
        plan.plan_day(NOW)
        self.assertIsNone(plan.claim_next("sara", NOW + timedelta(hours=4)))


class StopRuleTests(TestCase):
    def setUp(self):
        self.ch = channel()
        feed_post(self.ch, "single", 11)
        self.groups = [ad_group(f"grp_{i}", self.ch) for i in range(4)]
        lane_on()

    def claimed(self, group, now=NOW):
        return AdForward.objects.create(group=group, channel=self.ch, kind="single", message_ids=[11], day=now.date(), due_at=now, status=AdForwardStatus.CLAIMED, claimed_at=now)

    def test_success_logs_forward_with_kind(self):
        row = results.report_forward(self.claimed(self.groups[0]), ok=True, message_id=700, now=NOW)
        log = ForwardLog.objects.get(group=self.groups[0])
        self.assertEqual((row.status, log.source, log.kind, log.account, log.channel_message_id), ("sent", "ad", "single", "monis", 11))

    def test_banned_stops_that_group_only(self):
        results.report_forward(self.claimed(self.groups[0]), ok=False, error="banned", now=NOW)
        self.groups[0].refresh_from_db()
        self.assertEqual(self.groups[0].ad_status, "stopped")
        self.assertIn("banned", self.groups[0].ad_stop_reason)
        self.assertEqual(TargetGroup.objects.filter(ad_status="active").count(), 3)
        self.assertEqual(plan.lane_open(AdLaneState.load(), NOW), "")

    def test_deleted_forward_stops_group(self):
        results.report_forward(self.claimed(self.groups[0]), ok=True, message_id=701, now=NOW)
        log = ForwardLog.objects.get()
        results.report_check(log, "1h", alive=False, now=NOW + timedelta(hours=1))
        self.groups[0].refresh_from_db()
        self.assertEqual(self.groups[0].ad_status, "stopped")
        log.refresh_from_db()
        self.assertFalse(log.alive)
        self.assertFalse(log.stay_1h)

    def test_flood_stops_all_forwards_for_72h(self):
        for code in ("flood:FloodWaitError:300", "peer_flood", "spambot"):
            AdLaneState.objects.update(account_stop_until=None)
            results.report_forward(self.claimed(self.groups[1]), ok=False, error=code, now=NOW)
            state = AdLaneState.load()
            self.assertEqual(state.account_stop_until, NOW + timedelta(hours=72))
            self.assertTrue(plan.lane_open(state, NOW + timedelta(hours=71)))
            self.assertEqual(plan.lane_open(state, NOW + timedelta(hours=73)), "")
            AdForward.objects.all().delete()
        self.groups[1].refresh_from_db()
        self.assertEqual(self.groups[1].ad_status, "active")  # an account problem is not the group's fault

    def test_no_forward_claimed_while_account_stopped(self):
        plan.plan_day(NOW)
        results.report_forward(self.claimed(self.groups[0], NOW - timedelta(days=1)), ok=False, error="peer_flood", now=NOW)
        self.assertIsNone(plan.claim_next("monis", NOW + timedelta(hours=4)))

    def test_three_groups_stopped_in_7_days_pause_lane_7_days(self):
        for g in self.groups[:3]:
            results.stop_group(g, "banned", NOW)
        state = AdLaneState.load()
        self.assertEqual(state.paused_until, NOW + timedelta(days=7))
        self.assertTrue(plan.lane_open(state, NOW + timedelta(days=6)))
        self.assertEqual(plan.lane_open(state, NOW + timedelta(days=8)), "")

    def test_two_groups_do_not_pause(self):
        for g in self.groups[:2]:
            results.stop_group(g, "banned", NOW)
        self.assertIsNone(AdLaneState.load().paused_until)

    def test_stopped_group_cancels_its_pending_forward(self):
        row = AdForward.objects.create(group=self.groups[0], channel=self.ch, kind="single", message_ids=[11], day=NOW.date(), due_at=NOW)
        results.stop_group(self.groups[0], "x", NOW)
        row.refresh_from_db()
        self.assertEqual(row.status, "cancelled")

    def test_protected_source_pauses_lane(self):
        results.report_forward(self.claimed(self.groups[0]), ok=False, error="protected_source", now=NOW)
        self.assertTrue(plan.lane_open(AdLaneState.load(), NOW + timedelta(days=1)))

    def test_logged_out_stops_account_and_tells(self):
        with mock.patch("outreach.notify.tell_mohammad") as tell:
            results.report_forward(self.claimed(self.groups[0]), ok=False, error="session_invalid", now=NOW)
        tell.assert_called_once()
        self.assertTrue(plan.lane_open(AdLaneState.load(), NOW + timedelta(days=1)))

    def test_slow_mode_retried_once_then_failed(self):
        row = self.claimed(self.groups[0])
        row = results.report_forward(row, ok=False, error="slow_mode:30", now=NOW)
        self.assertEqual(row.status, "pending")
        row.status = AdForwardStatus.CLAIMED
        row.save()
        row = results.report_forward(row, ok=False, error="slow_mode:30", now=NOW + timedelta(minutes=5))
        self.assertEqual(row.status, "failed")
        self.groups[0].refresh_from_db()
        self.assertEqual(self.groups[0].ad_status, "active")

    def test_mohammad_told_only_after_24h_stopped(self):
        results.stop_account("monis hit peer_flood", NOW)
        with mock.patch("outreach.notify.tell_mohammad") as tell:
            results.watch(NOW + timedelta(hours=5))
            tell.assert_not_called()
            results.watch(NOW + timedelta(hours=25))
            tell.assert_called_once()
            results.watch(NOW + timedelta(hours=26))
            tell.assert_called_once()  # once a day

    def test_resume_group(self):
        results.stop_group(self.groups[0], "x", NOW)
        results.resume_group(self.groups[0])
        self.groups[0].refresh_from_db()
        self.assertEqual(self.groups[0].ad_status, "active")


class WinnerTests(TestCase):
    def setUp(self):
        self.ch = channel()
        self.group = ad_group("grp_w", self.ch)
        lane_on()
        self.start = NOW - timedelta(days=10)

    def log(self, kind, day, gain, alive=True, n=0):
        at = self.start + timedelta(days=day, minutes=n)
        return ForwardLog.objects.create(group=self.group, group_message_id=1000 + day * 10 + n + hash(kind) % 7, source="ad", account="monis", channel=self.ch, channel_message_id=1,
                                         kind=kind, posted_at=at, views_start=100, views_24h=100 + gain if alive else None, alive=alive)

    def fill(self, per_kind: dict):
        i = 0
        for kind, gains in per_kind.items():
            for gain in gains:
                i += 1
                self.log(kind, i % 8, gain, n=i)

    def test_unknown_until_every_kind_has_three_forwards(self):
        self.fill({"single": [50, 50, 50], "three": [10, 10]})
        self.assertEqual(winner.decide(NOW), winner.UNKNOWN)
        self.assertEqual(AdLaneState.load().winner, {})

    def test_unknown_before_seven_days(self):
        ForwardLog.objects.all().delete()
        self.start = NOW - timedelta(days=5)
        self.fill({"single": [50, 50, 50], "three": [10, 10, 10]})
        self.assertEqual(winner.decide(NOW), winner.UNKNOWN)

    def test_best_kind_wins_once_enough(self):
        self.fill({"single": [50, 60, 55], "three": [10, 12, 8], "weekly": [20, 25, 22]})
        winner.decide(NOW)
        self.assertEqual(AdLaneState.load().winner, {"ALL": "single"})

    def test_deleted_forwards_count_against(self):
        self.fill({"single": [60, 60, 60], "three": [50, 50, 50]})
        for i in range(2):  # single also lost two copies: 5 forwards, 3 stayed
            self.log("single", i, 0, alive=False, n=40 + i)
        winner.decide(NOW)
        self.assertEqual(AdLaneState.load().winner, {"ALL": "three"})

    def test_only_the_winner_is_planned_afterwards(self):
        feed_post(self.ch, "single", 11)
        feed_post(self.ch, "three", 12)
        state = AdLaneState.load()
        state.winner = {"ALL": "three"}
        state.save()
        made = plan.plan_day(NOW)
        self.assertEqual([r.kind for r in made], ["three"])

    def test_winner_drop_30_percent_starts_retest(self):
        state = AdLaneState.load()
        state.winner, state.winner_yield, state.decided_at = {"ALL": "single"}, {"ALL": 100.0}, NOW - timedelta(days=20)
        state.save()
        for i in range(4):  # recent yield 40 per forward: 60 % drop
            ForwardLog.objects.create(group=self.group, group_message_id=2000 + i, source="ad", account="monis", channel=self.ch, channel_message_id=1, kind="single",
                                      posted_at=NOW - timedelta(days=3, minutes=i * 20), views_start=100, views_24h=140, alive=True)
        winner.decide(NOW)
        state = AdLaneState.load()
        self.assertEqual(state.winner, {})
        self.assertGreater(state.retest_until, NOW + timedelta(days=6))

    def test_winner_holds_when_yield_is_steady(self):
        state = AdLaneState.load()
        state.winner, state.winner_yield, state.decided_at = {"ALL": "single"}, {"ALL": 40.0}, NOW - timedelta(days=20)
        state.save()
        for i in range(4):
            ForwardLog.objects.create(group=self.group, group_message_id=3000 + i, source="ad", account="monis", channel=self.ch, channel_message_id=1, kind="single",
                                      posted_at=NOW - timedelta(days=3, minutes=i * 20), views_start=100, views_24h=140, alive=True)
        winner.decide(NOW)
        self.assertEqual(AdLaneState.load().winner, {"ALL": "single"})

    def test_retest_rotates_all_kinds_again(self):
        feed_post(self.ch, "single", 11)
        feed_post(self.ch, "three", 12)
        state = AdLaneState.load()
        state.winner, state.retest_until = {"ALL": "single"}, NOW + timedelta(days=3)
        state.save()
        self.assertEqual(plan.winner_for(self.ch, state, NOW), "")


class ApiTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.ch = channel()
        feed_post(self.ch, "single", 11)
        self.group = ad_group("grp_api", self.ch)
        lane_on()

    def post(self, path, data=None):
        return self.client.post(path, data or {}, format="json", HTTP_X_OUTREACH_SECRET="test-secret")

    @override_settings(OUTREACH_SERVICE_SECRET="test-secret")
    def test_needs_secret(self):
        self.assertIn(self.client.post("/api/outreach/adgroup/next/", {"account": "monis"}, format="json").status_code, (401, 403))

    @override_settings(OUTREACH_SERVICE_SECRET="test-secret")
    def test_forward_task_and_result(self):
        AdForward.objects.create(group=self.group, channel=self.ch, kind="single", message_ids=[11], day=datetime.now(UTC).date(), due_at=datetime.now(UTC) - timedelta(minutes=1))
        task = self.post("/api/outreach/adgroup/next/", {"account": "monis"}).json()["task"]
        self.assertEqual((task["type"], task["group"]["username"], task["channel"]["username"], task["message_ids"]), ("forward", "grp_api", self.ch.username, [11]))
        self.assertEqual(self.post(f"/api/outreach/adgroup/{task['id']}/forward/", {"ok": True, "message_id": 900}).json()["status"], "sent")
        self.assertEqual(ForwardLog.objects.get().group_message_id, 900)

    @override_settings(OUTREACH_SERVICE_SECRET="test-secret")
    def test_other_account_gets_no_task(self):
        self.assertIsNone(self.post("/api/outreach/adgroup/next/", {"account": "sara"}).json()["task"])

    @override_settings(OUTREACH_SERVICE_SECRET="test-secret")
    def test_check_task_after_an_hour(self):
        log = ForwardLog.objects.create(group=self.group, group_message_id=5, source="ad", account="monis", channel=self.ch, channel_message_id=11, kind="single", posted_at=datetime.now(UTC) - timedelta(hours=2))
        AdForward.objects.create(group=self.group, channel=self.ch, kind="single", message_ids=[11], day=datetime.now(UTC).date(), due_at=datetime.now(UTC) + timedelta(days=2), status="sent", done_at=datetime.now(UTC))
        task = self.post("/api/outreach/adgroup/next/", {"account": "monis"}).json()["task"]
        self.assertEqual((task["type"], task["when"], task["id"]), ("check", "1h", log.pk))
        self.post(f"/api/outreach/adgroup/{log.pk}/check/", {"when": "1h", "alive": True, "views": 120, "reactions": 2, "replies": 1})
        log.refresh_from_db()
        self.assertEqual((log.stay_1h, log.alive, log.reactions, log.replies), (True, True, 2, 1))


class ReportTests(TestCase):
    def test_daily_line_empty_when_off_and_set_when_on(self):
        self.assertEqual(report.daily_line(NOW), "")
        lane_on()
        self.assertIn("گروه‌های تبلیغ", report.daily_line(NOW))
        self.assertIn(winner.UNKNOWN, report.daily_line(NOW))

    def test_group_rows_and_pulse_page(self):
        ch = channel()
        ad_group("grp_p", ch)
        rows = report.group_rows(NOW)
        self.assertEqual([r.group.username for r in rows], ["grp_p"])


@override_settings(**__import__("tests.test_pulse_promo", fromlist=["PAGE"]).PAGE)
class PulsePageTests(TestCase):
    def test_page_renders_with_numbers_and_escapes(self):
        from tests.test_pulse_engagement import _templates
        from tests.test_pulse_promo import staff_get
        from pulse import adgroups_page

        ch = channel()
        feed_post(ch, "single", 11)
        g = ad_group("grp_page", ch)
        stopped = ad_group("grp_gone", ch)
        lane_on()
        results.report_forward(AdForward.objects.create(group=g, channel=ch, kind="single", message_ids=[11], day=NOW.date(), due_at=NOW, status="claimed", claimed_at=NOW), ok=True, message_id=5, now=NOW)
        results.stop_group(stopped, "<script>x</script> banned", NOW)
        with override_settings(TEMPLATES=_templates()):
            response = adgroups_page.ad_groups(staff_get("/admin/pulse/ad-groups/"))
        self.assertEqual(response.status_code, 200)
        body = response.content.decode()
        self.assertIn("grp_page", body)
        self.assertIn(winner.UNKNOWN, body)
        self.assertNotIn("<script>x</script>", body)
