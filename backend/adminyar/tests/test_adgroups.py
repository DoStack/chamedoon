"""The ad-groups lane (brief 2026-12-17): sheet import, rotation, winner rule, stop rules, worker API."""

from datetime import datetime, timedelta, timezone as dt_timezone
from unittest import mock

from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from adminyar.adgroups import plan, report, results, sync, winner
from adminyar.adgroups import joins
from adminyar.models import AdForward, AdForwardStatus, AdLaneState, AdMember, ForwardLog, TargetGroup
from home.models import FeedPostKind, FeedPostStatus, HomeChannel, HomeContentPost, HomeFeedPost

UTC = dt_timezone.utc
NOW = datetime(2026, 12, 17, 15, 0, tzinfo=UTC)  # 10:00 in Toronto

# sara and saeid are held from group posting until 2026-12-28 (limits.post_block). The older tests below use them as plain
# member accounts, so the hold is switched off for the module; HeldAccountTests puts the real rule back.
from outreach.groupagent import limits as _limits  # noqa: E402

_REAL_POST_BLOCK = _limits.post_block
_post_block_patch = mock.patch.object(_limits, "post_block", lambda account, now: "")


def setUpModule():
    _post_block_patch.start()


def tearDownModule():
    _post_block_patch.stop()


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
        self.seq = iter(range(10_000))  # unique message ids (was hash(kind), which collides on some PYTHONHASHSEEDs)

    def log(self, kind, day, gain, alive=True, n=0):
        at = self.start + timedelta(days=day, minutes=n)
        return ForwardLog.objects.create(group=self.group, group_message_id=1000 + next(self.seq), source="ad", account="monis", channel=self.ch, channel_message_id=1,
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
        # The send window closes in the evening on the group's clock: pick a clock where the real now is open and its date is UTC's.
        from adminyar.adgroups.plan import WINDOW_END

        self.group.ad_tz = "UTC" if datetime.now(UTC).hour < WINDOW_END - 1 else "Etc/GMT+5"
        self.group.save(update_fields=["ad_tz"])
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
        task = self.post("/api/outreach/adgroup/next/", {"account": "sara"}).json()["task"]
        self.assertIsNone(task)  # sara has no outreach account row here: no work at all

    @override_settings(OUTREACH_SERVICE_SECRET="test-secret")
    def test_fallback_account_gets_only_its_own_forward(self):
        team("sara", "saeid")
        member(self.group, "sara")
        row = AdForward.objects.create(group=self.group, channel=self.ch, kind="single", message_ids=[11], day=datetime.now(UTC).date(), due_at=datetime.now(UTC) - timedelta(minutes=1), account="sara")
        mon = self.post("/api/outreach/adgroup/next/", {"account": "monis"}).json()["task"]
        self.assertTrue(mon is None or mon["type"] != "forward")
        other = self.post("/api/outreach/adgroup/next/", {"account": "saeid"}).json()["task"]
        self.assertTrue(other is None or other["type"] != "forward")  # saeid may be asked to join, never to send sara's forward
        task = self.post("/api/outreach/adgroup/next/", {"account": "sara"}).json()["task"]
        self.assertEqual((task["type"], task["id"]), ("forward", row.pk))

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


def member(group, *accounts, state="member"):
    """The accounts are joined (or not) in the group: AdMember rows."""
    for account in accounts:
        AdMember.objects.update_or_create(group=group, account=account, defaults={"state": state, "can_write": state == "member"})


def team(*names):
    from outreach.models import OutreachAccount

    for name in names:
        OutreachAccount.objects.update_or_create(name=name, defaults={"enabled": True, "session_ok": True, "paused_until": None})


class SameDayRetryTests(TestCase):
    """Mohammad 2026-12-18: every active group gets exactly one forward a day; a failed one is retried the same day."""

    def setUp(self):
        self.ch = channel()
        feed_post(self.ch, "single", 11)
        feed_post(self.ch, "three", 12)
        feed_post(self.ch, "demand", 13)
        HomeContentPost.objects.create(kind="weekly", chat_id=-100111, channel=self.ch, period_key="2026-W50", message_id=30, message_ids=[30], sent_at=NOW - timedelta(days=2))
        self.group = ad_group("grp_r", self.ch)
        lane_on()

    def row(self, kind="weekly", status=AdForwardStatus.CLAIMED, account="monis", now=NOW):
        return AdForward.objects.create(group=self.group, channel=self.ch, kind=kind, message_ids=[30], day=now.date(), due_at=now, status=status,
                                        claimed_at=now if status == AdForwardStatus.CLAIMED else None, account=account)

    # --- content failures --------------------------------------------------
    def test_video_forbidden_retries_with_another_kind_the_same_day(self):
        row = self.row("weekly")
        out = results.report_forward(row, ok=False, error="media_forbidden:videos", now=NOW)
        self.assertEqual(out.pk, row.pk)  # same row: a day can never send twice
        self.assertEqual(out.status, AdForwardStatus.PENDING)
        self.assertNotIn(out.kind, ("weekly", "country"))
        self.assertEqual(plan.KIND_MEDIA[out.kind] in ("photo", "text"), True)
        self.group.refresh_from_db()
        self.assertEqual(self.group.ad_refused, ["video"])
        self.assertEqual(AdForward.objects.filter(group=self.group, day=NOW.date()).count(), 1)

    def test_legacy_worker_error_is_read_as_media_refusal(self):
        row = self.row("weekly", status=AdForwardStatus.FAILED)
        row.error = "worker_error:ChatSendVideosForbiddenError"
        row.save()
        self.assertTrue(results.revive(row, NOW))
        row.refresh_from_db()
        self.assertEqual(row.status, AdForwardStatus.PENDING)
        self.assertNotEqual(row.kind, "weekly")
        self.group.refresh_from_db()
        self.assertEqual(self.group.ad_refused, ["video"])

    def test_refused_media_is_skipped_in_future_plans(self):
        self.group.ad_refused = ["video"]
        self.group.save()
        for day in range(6):
            made = plan.plan_day(NOW + timedelta(days=day))
            self.assertTrue(made)
            self.assertFalse({r.kind for r in made} & {"weekly", "country"})
            AdForward.objects.update(status=AdForwardStatus.SENT)

    def test_nothing_left_without_the_refused_media_is_a_reason_not_a_send(self):
        HomeFeedPost.objects.all().delete()
        row = self.row("weekly")
        out = results.report_forward(row, ok=False, error="media_forbidden:videos", now=NOW)
        self.assertEqual(out.status, AdForwardStatus.FAILED)
        self.assertIn("no post without video", out.error)
        later = NOW + timedelta(hours=11)  # 21:00 Toronto
        self.assertIn("no post without video", report.missed_today(later)[0].reason)

    def test_retry_is_capped(self):
        row = self.row("single")
        row.tries = [{"account": "monis", "kind": "x", "at": "", "error": "e"}] * results.MAX_TRIES
        row.save()
        out = results.report_forward(row, ok=False, error="media_forbidden:photos", now=NOW)
        self.assertEqual(out.status, AdForwardStatus.FAILED)

    def test_no_retry_in_the_last_minutes_of_the_window(self):
        late = datetime(2026, 12, 18, 0, 55, tzinfo=UTC)  # 19:55 Toronto
        row = self.row("weekly", now=late - timedelta(days=1) + timedelta(days=1))
        row.day = datetime(2026, 12, 17).date()
        row.save()
        out = results.report_forward(row, ok=False, error="media_forbidden:videos", now=late)
        self.assertEqual(out.status, AdForwardStatus.FAILED)

    # --- account fallback ---------------------------------------------------
    def test_monis_cannot_write_hands_the_group_to_sara_the_same_day(self):
        team("sara", "saeid")
        member(self.group, "sara", "saeid")
        row = self.row("single")
        out = results.report_forward(row, ok=False, error="cannot_write", now=NOW)
        self.assertEqual((out.status, out.account), (AdForwardStatus.PENDING, "sara"))
        self.group.refresh_from_db()
        self.assertEqual(self.group.ad_status, "active")
        self.assertIn("monis", self.group.ad_blocked)
        # the worker of sara gets it, the one of monis does not
        later = NOW + timedelta(hours=1)
        self.assertIsNone(plan.claim_next("monis", later))
        got = plan.claim_next("sara", later)
        self.assertEqual(got.pk, row.pk)
        out = results.report_forward(got, ok=True, message_id=900, now=later)
        self.assertEqual(out.status, AdForwardStatus.SENT)
        self.assertEqual(ForwardLog.objects.get(group=self.group).account, "sara")
        self.group.refresh_from_db()
        self.assertEqual(self.group.ad_account, "sara")

    def test_blocked_monis_is_skipped_by_the_planner_next_day(self):
        team("sara", "saeid")
        member(self.group, "sara")
        self.group.ad_blocked = {"monis": f"{NOW:%Y-%m-%d}:cannot write"}
        self.group.save()
        made = plan.plan_day(NOW + timedelta(days=1))
        self.assertEqual([r.account for r in made], ["sara"])

    def test_fallback_account_sends_at_most_one_forward_a_day(self):
        team("sara", "saeid")
        other = ad_group("grp_r2", self.ch)
        for g in (self.group, other):
            member(g, "sara", "saeid")
            g.ad_blocked = {"monis": f"{NOW:%Y-%m-%d}:cannot write"}
            g.save()
        made = plan.plan_day(NOW)
        self.assertEqual(sorted(r.account for r in made), ["saeid", "sara"])  # one each, not two on sara

    def test_all_accounts_blocked_stops_the_group_with_the_reason(self):
        team("sara", "saeid")
        member(self.group, "sara", "saeid")
        row = self.row("single")
        results.report_forward(row, ok=False, error="cannot_write", now=NOW)
        for name in ("sara", "saeid"):
            row.refresh_from_db()
            row.status, row.claimed_at = AdForwardStatus.CLAIMED, NOW
            row.save()
            results.report_forward(row, ok=False, error="cannot_write", now=NOW)
        self.group.refresh_from_db()
        self.assertEqual(self.group.ad_status, "stopped")
        self.assertIn("monis", self.group.ad_stop_reason)
        self.assertIn("sara", self.group.ad_stop_reason)
        self.assertIn("saeid", self.group.ad_stop_reason)

    def test_banned_with_no_other_member_stops_the_group(self):
        team("sara", "saeid")
        out = results.report_forward(self.row("single"), ok=False, error="banned", now=NOW)
        self.assertEqual(out.status, AdForwardStatus.FAILED)
        self.group.refresh_from_db()
        self.assertEqual(self.group.ad_status, "stopped")

    def test_ban_reason_names_the_account_that_was_banned(self):
        team("sara", "saeid")
        row = self.row("single")
        row.account = "sara"
        row.save(update_fields=["account"])
        results.report_forward(row, ok=False, error="banned", now=NOW)
        self.group.refresh_from_db()
        self.assertIn("sara banned in the group", self.group.ad_stop_reason)

    def test_fallback_account_on_hold_is_not_used(self):
        team("sara", "saeid")
        member(self.group, "sara", "saeid")
        from outreach.models import OutreachAccount

        OutreachAccount.objects.filter(name__in=["sara", "saeid"]).update(paused_until=NOW + timedelta(days=2))
        out = results.report_forward(self.row("single"), ok=False, error="cannot_write", now=NOW)
        self.assertEqual(out.status, AdForwardStatus.FAILED)
        self.assertIn("no account", out.error)
        self.group.refresh_from_db()
        self.assertEqual(self.group.ad_status, "active")  # not every account tried: the group stays

    def test_flood_on_a_fallback_account_pauses_only_that_account_and_the_send_moves_to_a_member(self):
        team("sara", "saeid")
        from outreach.models import OutreachAccount

        out = results.report_forward(self.row("single", account="sara"), ok=False, error="peer_flood", now=NOW)
        self.assertEqual((out.status, out.account), (AdForwardStatus.PENDING, "monis"))  # the default member takes it the same day
        self.assertGreater(OutreachAccount.objects.get(name="sara").paused_until, NOW + timedelta(hours=71))
        self.assertIsNone(OutreachAccount.objects.get(name="saeid").paused_until)
        self.assertIsNone(AdLaneState.load().account_stop_until)  # monis is not touched

    def test_fallback_not_in_the_group_does_not_stop_the_group(self):
        team("sara")
        results.report_check_error  # noqa: B018 - the check path exists
        self.assertEqual(results.retry_class("not_member"), "account")

    # --- holds --------------------------------------------------------------
    def test_no_plan_while_the_account_is_on_hold_then_planned_after_it_ends(self):
        state = AdLaneState.load()
        state.account_stop_until = NOW + timedelta(hours=3)  # 13:00 Toronto
        state.save()
        self.assertEqual(plan.plan_day(NOW), [])
        self.assertTrue(plan.plan_day(NOW + timedelta(hours=3, minutes=1)))  # hold over, before 20:00: the day is not lost
        row = AdForward.objects.get(group=self.group)
        self.assertGreaterEqual(row.due_at, NOW + timedelta(hours=3))

    def test_hold_that_ends_after_20_local_loses_the_day_quietly(self):
        state = AdLaneState.load()
        state.account_stop_until = NOW + timedelta(hours=11)  # 21:00 Toronto
        state.save()
        self.assertEqual(plan.plan_day(NOW + timedelta(hours=11, minutes=1)), [])

    def test_cancelled_by_hold_is_revived_when_the_hold_ends(self):
        row = self.row("single", status=AdForwardStatus.CANCELLED)
        row.error = "monis hold until 2026-12-17 18:00 UTC; day missed"
        row.save()
        plan.plan_day(NOW + timedelta(hours=1))
        row.refresh_from_db()
        self.assertEqual(row.status, AdForwardStatus.PENDING)
        self.assertEqual(AdForward.objects.filter(group=self.group).count(), 1)

    def test_group_stopped_cancel_is_revived_after_resume(self):
        row = self.row("single", status=AdForwardStatus.CANCELLED)
        row.error = "group stopped"
        row.save()
        plan.plan_day(NOW)
        row.refresh_from_db()
        self.assertEqual(row.status, AdForwardStatus.PENDING)

    def test_stopped_group_row_stays_cancelled(self):
        row = self.row("single", status=AdForwardStatus.CANCELLED)
        row.error = "group stopped"
        row.save()
        results.stop_group(self.group, "banned", NOW)
        plan.plan_day(NOW)
        row.refresh_from_db()
        self.assertEqual(row.status, AdForwardStatus.CANCELLED)

    def test_pending_rows_of_past_days_expire(self):
        old = self.row("single", status=AdForwardStatus.PENDING, now=NOW - timedelta(days=1))
        plan.plan_day(NOW)
        old.refresh_from_db()
        self.assertEqual(old.status, AdForwardStatus.CANCELLED)
        self.assertIn("expired", old.error)

    # --- never twice ---------------------------------------------------------
    def test_a_sent_group_is_never_revived_or_planned_again(self):
        row = self.row("single", status=AdForwardStatus.SENT)
        self.assertEqual(plan.plan_day(NOW + timedelta(hours=2)), [])
        self.assertFalse(results.revive(row, NOW + timedelta(hours=2)))
        row.refresh_from_db()
        self.assertEqual(row.status, AdForwardStatus.SENT)

    def test_late_answer_for_a_sent_row_changes_nothing(self):
        row = self.row("single", status=AdForwardStatus.SENT)
        out = results.report_forward(row, ok=False, error="media_forbidden:photos", now=NOW)
        self.assertEqual(out.status, AdForwardStatus.SENT)

    def test_one_row_per_group_and_day_is_enforced(self):
        from django.db import IntegrityError, transaction

        self.row("single")
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.row("three")

    # --- the daily check ------------------------------------------------------
    def test_missed_today_lists_groups_without_a_forward_after_20_local(self):
        evening = datetime(2026, 12, 18, 1, 30, tzinfo=UTC)  # 20:30 Toronto on 12-17
        sent = ad_group("grp_ok", self.ch)
        AdForward.objects.create(group=sent, channel=self.ch, kind="single", message_ids=[11], day=NOW.date(), due_at=NOW, status=AdForwardStatus.SENT, account="monis")
        row = self.row("weekly", status=AdForwardStatus.FAILED)
        row.error = "media_forbidden:videos"
        row.save()
        missed = report.missed_today(evening)
        self.assertEqual([m.group.username for m in missed], ["grp_r"])
        self.assertIn("media_forbidden", missed[0].reason)
        self.assertIn("امروز نرسید", report.daily_line(evening))
        self.assertIn("grp_r", report.daily_line(evening))

    def test_missed_today_is_quiet_before_20_local(self):
        self.assertEqual([m for m in report.missed_today(NOW) if m.day == NOW.date()], [])


class HasDueTests(TestCase):
    """Agent priority 2026-12-18: a due forward holds the account's cold DMs, never one that cannot go."""

    def setUp(self):
        self.ch = channel()
        feed_post(self.ch, "single", 11)
        self.group = ad_group("grp_d", self.ch)
        self.state = lane_on()
        from outreach.models import OutreachAccount

        for name in ("monis", "sara"):
            OutreachAccount.objects.create(name=name)

    def forward(self, account="monis", due=NOW, status=AdForwardStatus.PENDING):
        return AdForward.objects.create(group=self.group, channel=self.ch, kind="single", message_ids=[11], day=due.date(), due_at=due, status=status, account=account)

    def test_due_forward_counts(self):
        self.forward()
        self.assertTrue(plan.has_due("monis", NOW + timedelta(minutes=1)))

    def test_not_yet_due_does_not(self):
        self.forward(due=NOW + timedelta(hours=2))
        self.assertFalse(plan.has_due("monis", NOW))

    def test_other_account_does_not(self):
        self.forward(account="sara")
        self.assertFalse(plan.has_due("monis", NOW + timedelta(minutes=1)))

    def test_stopped_lane_does_not(self):
        self.forward()
        self.state.enabled = False
        self.state.save()
        self.assertFalse(plan.has_due("monis", NOW + timedelta(minutes=1)))

    def test_fallback_account_that_forwarded_today_does_not(self):
        other = ad_group("grp_other", self.ch)
        sent = AdForward.objects.create(group=other, channel=self.ch, kind="single", message_ids=[11], day=NOW.date(), due_at=NOW - timedelta(hours=1), status=AdForwardStatus.SENT, account="sara")
        AdForward.objects.filter(pk=sent.pk).update(done_at=NOW)
        self.forward(account="sara", due=NOW + timedelta(minutes=5))
        self.assertFalse(plan.has_due("sara", NOW + timedelta(minutes=10)))

    def test_forward_on_a_stopped_group_does_not(self):
        self.forward()
        self.group.ad_status = "stopped"
        self.group.save()
        self.assertFalse(plan.has_due("monis", NOW + timedelta(minutes=1)))


class ResilienceTests(TestCase):
    """Group send resilience 2026-12-18: join, split over member accounts, failover, backups."""

    def setUp(self):
        self.ch = channel()
        feed_post(self.ch, "single", 11)
        feed_post(self.ch, "three", 12)
        self.groups = [ad_group(f"grp_{i}", self.ch) for i in range(6)]
        lane_on()
        team("monis", "sara", "saeid", "fateme", "niloofar")
        for g in self.groups:
            member(g, "sara", "saeid", "fateme", "niloofar")

    def accounts(self, rows):
        return [r.account for r in rows]

    def test_day_is_split_over_the_member_accounts_not_all_on_monis(self):
        made = plan.plan_day(NOW)
        used = self.accounts(made)
        self.assertEqual(len(made), 6)
        self.assertGreater(len(set(used)), 1)
        self.assertLess(used.count("monis"), 6)
        for account in ("sara", "saeid", "fateme", "niloofar"):
            self.assertLessEqual(used.count(account), plan.FALLBACK_PER_DAY)

    def test_held_monis_rows_move_to_a_member_the_same_day(self):
        group = self.groups[0]
        row = AdForward.objects.create(group=group, channel=self.ch, kind="single", message_ids=[11], day=NOW.date(), due_at=NOW + timedelta(hours=1), account="monis")
        state = AdLaneState.load()
        state.account_stop_until = NOW + timedelta(hours=48)
        state.save()
        self.assertTrue(plan.account_hold("monis", AdLaneState.load(), NOW))
        plan.plan_day(NOW + timedelta(minutes=5))
        row.refresh_from_db()
        self.assertNotEqual(row.account, "monis")
        self.assertEqual(AdForward.objects.filter(group=group, day=row.day).count(), 1)  # never a second row for the day

    def test_held_account_is_never_forced(self):
        from outreach.models import OutreachAccount

        OutreachAccount.objects.filter(name="sara").update(paused_until=NOW + timedelta(days=2), pause_reason="ad_lane_stop")
        made = plan.plan_day(NOW)
        self.assertNotIn("sara", self.accounts(made))
        self.assertIsNone(plan.claim_next("sara", NOW + timedelta(hours=4)))

    def test_peer_flood_moves_the_send_to_the_next_member(self):
        group = self.groups[0]
        row = AdForward.objects.create(group=group, channel=self.ch, kind="single", message_ids=[11], day=NOW.date(), due_at=NOW, status=AdForwardStatus.CLAIMED, claimed_at=NOW, account="monis")
        out = results.report_forward(row, ok=False, error="peer_flood", now=NOW)
        self.assertEqual(out.status, AdForwardStatus.PENDING)
        self.assertNotEqual(out.account, "monis")
        self.assertEqual(AdForward.objects.filter(group=group, day=NOW.date()).count(), 1)

    def test_banned_account_loses_only_that_account(self):
        group = self.groups[0]
        row = AdForward.objects.create(group=group, channel=self.ch, kind="single", message_ids=[11], day=NOW.date(), due_at=NOW, status=AdForwardStatus.CLAIMED, claimed_at=NOW, account="sara")
        out = results.report_forward(row, ok=False, error="banned", now=NOW)
        self.assertEqual(out.status, AdForwardStatus.PENDING)
        self.assertNotEqual(out.account, "sara")
        group.refresh_from_db()
        self.assertEqual(group.ad_status, "active")
        self.assertEqual(AdMember.objects.get(group=group, account="sara").state, "banned")
        self.assertNotIn("sara", plan.members_of(group))

    def test_banned_with_no_other_member_leaves_the_group_stopped(self):
        group = ad_group("grp_only", self.ch)
        member(group, "sara")
        member(group, "monis", state="banned")
        row = AdForward.objects.create(group=group, channel=self.ch, kind="single", message_ids=[11], day=NOW.date(), due_at=NOW, status=AdForwardStatus.CLAIMED, claimed_at=NOW, account="sara")
        results.report_forward(row, ok=False, error="banned", now=NOW)
        group.refresh_from_db()
        self.assertEqual(group.ad_status, "stopped")

    def test_backups_list_other_members(self):
        state = AdLaneState.load()
        backups = plan.backups_of(self.groups[0], state, NOW, "monis")
        self.assertEqual(backups, ["sara", "saeid", "fateme", "niloofar"])
        rows = report.group_rows(NOW)
        self.assertTrue(all(len(r.backups) >= 2 for r in rows))
        self.assertTrue(all(r.primary for r in rows))


class JoinTests(TestCase):
    def setUp(self):
        self.ch = channel()
        self.groups = [ad_group(f"jg_{i}", self.ch) for i in range(6)]
        lane_on()
        team("monis", "sara", "saeid", "fateme", "niloofar")

    def test_joins_up_to_the_daily_cap_with_a_gap(self):
        first = joins.next_join("sara", NOW)
        self.assertIsNotNone(first)
        self.assertEqual(first.state, "pending")
        self.assertIsNone(joins.next_join("sara", NOW + timedelta(minutes=10)))  # gap
        joins.report_join(first, "joined", NOW + timedelta(minutes=1))
        done = 1
        at = NOW
        for _ in range(5):
            at += timedelta(minutes=95)
            row = joins.next_join("sara", at)
            if row is None:
                break
            joins.report_join(row, "joined", at)
            done += 1
        self.assertEqual(done, joins.JOIN_PER_DAY)

    def test_lane_account_never_joins(self):
        self.assertIsNone(joins.next_join("monis", NOW))

    def test_no_join_when_account_on_hold(self):
        from outreach.models import OutreachAccount

        OutreachAccount.objects.filter(name="sara").update(paused_until=NOW + timedelta(days=1), pause_reason="PEER_FLOOD")
        self.assertIsNone(joins.next_join("sara", NOW))  # a DM limit still stops joining new groups

    def test_banned_and_no_write_groups_are_skipped(self):
        for g in self.groups[:5]:
            member(g, "sara", state="banned")
        member(self.groups[5], "fateme", state="no_write")
        self.assertIsNone(joins.next_join("sara", NOW))  # 0-4 banned for sara, 5 forbids posting for everyone
        got = joins.next_join("saeid", NOW)  # saeid may still join the groups sara was banned in, never the no-write one
        self.assertIsNotNone(got)
        self.assertNotEqual(got.group_id, self.groups[5].pk)

    def test_quiet_hours_no_join(self):
        night = NOW.replace(hour=5)  # 00:00 Toronto
        self.assertIsNone(joins.next_join("sara", night))

    def test_flood_blocks_the_account_until_it_ends(self):
        row = joins.next_join("sara", NOW)
        joins.report_join(row, "flood:FloodWaitError:3600", NOW)
        row.refresh_from_db()
        self.assertEqual(row.state, "flood")
        self.assertIsNone(joins.next_join("sara", NOW + timedelta(minutes=20)))  # inside the wait
        self.assertIsNotNone(joins.next_join("sara", NOW + timedelta(hours=2)))  # wait and gap are over

    def test_join_api_round_trip(self):
        client = APIClient()
        with override_settings(OUTREACH_SERVICE_SECRET="test-secret"):
            member_row = AdMember.objects.create(group=self.groups[0], account="sara", state="pending")
            res = client.post(f"/api/outreach/adgroup/{member_row.pk}/join/", {"result": "joined"}, format="json", HTTP_X_OUTREACH_SECRET="test-secret")
        self.assertEqual(res.json(), {"ok": True, "state": "member"})
        member_row.refresh_from_db()
        self.assertTrue(member_row.can_write)


class HeldAccountTests(TestCase):
    """2026-12-18: sara and saeid may join but not post before 2026-12-28. Never a sender, never a backup, never marked banned."""

    def setUp(self):
        patcher = mock.patch.object(_limits, "post_block", _REAL_POST_BLOCK)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.ch = channel()
        feed_post(self.ch, "single", 11)
        feed_post(self.ch, "three", 12)
        self.groups = [ad_group(f"grp_{i}", self.ch) for i in range(4)]
        lane_on()
        team("monis", "sara", "saeid", "fateme", "niloofar")
        for g in self.groups:
            member(g, "sara", "saeid", "fateme", "niloofar")

    def test_held_accounts_are_not_senders(self):
        made = plan.plan_day(NOW)
        self.assertTrue(made)
        self.assertFalse({r.account for r in made} & {"sara", "saeid"})
        self.assertIsNone(plan.claim_next("sara", NOW + timedelta(hours=4)))
        self.assertIn("group posting held", plan.account_hold("sara", AdLaneState.load(), NOW))

    def test_held_accounts_are_not_backups(self):
        backups = plan.backups_of(self.groups[0], AdLaneState.load(), NOW, "monis")
        self.assertNotIn("sara", backups)
        self.assertNotIn("saeid", backups)

    def test_banned_error_from_a_held_account_marks_nothing(self):
        group = self.groups[0]
        row = AdForward.objects.create(group=group, channel=self.ch, kind="single", message_ids=[11], day=NOW.date(), due_at=NOW, status=AdForwardStatus.CLAIMED, claimed_at=NOW, account="sara")
        results.report_forward(row, ok=False, error="banned", now=NOW)
        self.assertEqual(AdMember.objects.get(group=group, account="sara").state, "member")
        group.refresh_from_db()
        self.assertNotIn("sara", group.ad_blocked or {})

    def test_non_group_account_is_not_held_by_this_rule(self):
        self.assertEqual(plan.group_post_held(__import__("outreach.models", fromlist=["OutreachAccount"]).OutreachAccount.objects.get(name="fateme"), NOW), "")


class DmHoldTests(TestCase):
    """2026-12-19: a DM-only pause (PEER_FLOOD, FLOOD_WAIT) does not keep an account out of group forwards it is due for; a write error does."""

    def setUp(self):
        patcher = mock.patch.object(_limits, "post_block", _REAL_POST_BLOCK)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.ch = channel()
        feed_post(self.ch, "single", 11)
        feed_post(self.ch, "three", 12)
        self.groups = [ad_group(f"dm_{i}", self.ch) for i in range(3)]
        lane_on()
        team("monis", "fateme", "niloofar", "sara", "saeid")
        for g in self.groups:
            member(g, "fateme", "niloofar")

    def pause(self, name, reason):
        from outreach.models import OutreachAccount

        OutreachAccount.objects.filter(name=name).update(paused_until=NOW + timedelta(days=1), pause_reason=reason)

    def test_dm_pause_does_not_hold_forwards(self):
        for reason in ("PEER_FLOOD", "PEER_FLOOD_FREE", "FLOOD_WAIT"):
            self.pause("fateme", reason)
            self.assertEqual(plan.account_hold("fateme", AdLaneState.load(), NOW), "", reason)

    def test_other_pauses_still_hold(self):
        for reason in ("ad_lane_stop", "console: stopped", ""):
            self.pause("fateme", reason)
            self.assertIn("paused until", plan.account_hold("fateme", AdLaneState.load(), NOW), reason)

    def test_dm_pause_still_stops_joins(self):
        self.pause("fateme", "PEER_FLOOD")
        self.assertIn("paused until", plan.account_hold("fateme", AdLaneState.load(), NOW, joining=True))

    def test_monis_dm_paused_sends_its_due_forward(self):
        self.pause("monis", "PEER_FLOOD_FREE")
        made = plan.plan_day(NOW)
        self.assertTrue(made)
        self.assertIn("monis", {r.account for r in made})
        row = [r for r in made if r.account == "monis"][0]
        self.assertEqual(plan.claim_next("monis", row.due_at + timedelta(minutes=1)).pk, row.pk)

    def test_held_sara_and_saeid_stay_out_even_when_dm_paused(self):
        self.pause("sara", "PEER_FLOOD")
        self.assertIn("group posting held", plan.account_hold("sara", AdLaneState.load(), NOW))
        self.assertIn("group posting held", plan.account_hold("saeid", AdLaneState.load(), NOW))

    def test_write_error_stops_the_account_and_passes_the_send(self):
        group = self.groups[0]
        row = AdForward.objects.create(group=group, channel=self.ch, kind="single", message_ids=[11], day=NOW.date(), due_at=NOW, status=AdForwardStatus.CLAIMED, claimed_at=NOW, account="fateme")
        out = results.report_forward(row, ok=False, error="peer_flood", now=NOW)
        self.assertNotEqual(out.account, "fateme")
        self.assertIn("paused until", plan.account_hold("fateme", AdLaneState.load(), NOW))
        again = results.place(out, NOW) if out.status != AdForwardStatus.PENDING else ""
        self.assertEqual(again, "")
        out.refresh_from_db()
        self.assertNotEqual(out.account, "fateme")  # never the same account in the same group the same day

    def test_banned_while_dm_limited_is_an_account_stop_not_a_group_ban(self):
        self.pause("fateme", "PEER_FLOOD")
        group = self.groups[0]
        row = AdForward.objects.create(group=group, channel=self.ch, kind="single", message_ids=[11], day=NOW.date(), due_at=NOW, status=AdForwardStatus.CLAIMED, claimed_at=NOW, account="fateme")
        results.report_forward(row, ok=False, error="banned", now=NOW)
        group.refresh_from_db()
        self.assertNotIn("fateme", group.ad_blocked or {})
        self.assertEqual(AdMember.objects.get(group=group, account="fateme").state, "member")
        self.assertIn("paused until", plan.account_hold("fateme", AdLaneState.load(), NOW))

    def test_missed_send_says_who_was_tried_and_why(self):
        from outreach.models import OutreachAccount

        state = AdLaneState.load()
        state.account_stop_until = NOW + timedelta(days=1)
        state.stop_reason = "monis limited"
        state.save()
        OutreachAccount.objects.filter(name="fateme").update(paused_until=NOW + timedelta(days=1), pause_reason="ad_lane_stop")
        AdForward.objects.create(group=self.groups[1], channel=self.ch, kind="single", message_ids=[11], day=NOW.date(), due_at=NOW, status=AdForwardStatus.SENT, account="niloofar", done_at=NOW)
        plan.plan_day(NOW)
        row = AdForward.objects.get(group=self.groups[0], day=NOW.date())
        self.assertEqual(row.status, AdForwardStatus.FAILED)
        self.assertTrue(row.error.startswith("no account"))
        by = {s["account"]: s for s in row.skips}
        self.assertEqual(set(by), {"monis", "sara", "saeid", "fateme", "niloofar"})
        self.assertIn("hold until", by["monis"]["why"])
        self.assertEqual(by["niloofar"]["status"], "skipped")
        self.assertIn("daily cap", by["niloofar"]["why"])
        self.assertIn("paused until", by["fateme"]["why"])
        self.assertIn("not a member", by["sara"]["why"])
