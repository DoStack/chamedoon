"""Source scout: every hard cap, the trial decision, dead-source off, the lane handoff, the judge's failure modes,
the console's permission and audit trail, the Pulse grant migration and the Sources page."""

from __future__ import annotations

import importlib
import json
from datetime import datetime, timedelta, timezone as tz
from unittest import mock

from django.contrib.admin.models import LogEntry
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.db import connection
from django.test import RequestFactory, TestCase, override_settings

from ai.openrouter import ChatResult
from home.models import HomeListing, HomePost, HomeSource, PostStatus
from outreach import console
from outreach.models import (
    CandidateState,
    GroupActionKind,
    GroupActionStatus,
    GroupState,
    OutreachAccount,
    OutreachGroup,
    OutreachGroupAction,
    OutreachSettings,
    ScoutDaily,
    SourceCandidate,
    SourceEvent,
)
from outreach.scout import caps, find, judge, planner, report, trial
from outreach.scout import results as scout_results

User = get_user_model()
NOW = datetime(2026, 12, 30, 15, 0, tzinfo=tz.utc)

GOOD = {
    "housing_share": 0.8, "city_match": True, "persian_share": 0.9, "posts_per_day": 12, "last_post_age_days": 0,
    "realtor_spam_share": 0.1, "readable_without_join": True, "pass": True, "reason": "اجاره خانه تورنتو، فعال",
}


def settings_row(**kw) -> OutreachSettings:
    row = OutreachSettings.load()
    for key, value in {"scout_enabled": True, **kw}.items():
        setattr(row, key, value)
    row.save()
    return row


def candidate(name: str, *, state=CandidateState.FOUND, city="Toronto", read=None, **kw) -> SourceCandidate:
    return SourceCandidate.objects.create(username=name, title=name, city=city, state=state, read_data={"messages": [{"at": "x", "text": "اجاره"}]} if read is None else read, **kw)


def make_post(source, n, *, status=PostStatus.ACCEPTED, at=NOW, dup=False):
    post = HomePost.objects.create(source=source, telegram_message_id=n, posted_at=at, text=f"t{n}", status=status)
    if status == PostStatus.ACCEPTED:
        first = HomeListing.objects.create(post=post, kind="offer", country="CA", city="Toronto", first_seen=at, last_seen=at)
        if dup:
            other = HomePost.objects.create(source=source, telegram_message_id=n + 100000, posted_at=at, text=f"c{n}", status=PostStatus.ACCEPTED)
            HomeListing.objects.create(post=other, kind="offer", country="CA", city="Toronto", canonical=first, first_seen=at, last_seen=at)
    return post


class CapsTests(TestCase):
    def test_trials_per_day_hard_cap_even_if_setting_is_higher(self):
        row = settings_row(scout_trials_per_day=50)
        for i in range(5):
            candidate(f"cand{i}aa", state=CandidateState.PASSED)
        self.assertEqual(trial.start_due(row, NOW), 3)
        self.assertEqual(caps.trial_room(row, NOW), 0)
        self.assertEqual(trial.start_due(row, NOW + timedelta(hours=1)), 0)
        self.assertEqual(SourceCandidate.objects.filter(state=CandidateState.TRIAL).count(), 3)

    def test_fifteen_trials_at_once(self):
        row = settings_row(scout_trials_per_day=3, scout_max_trials=99)
        for i in range(15):
            SourceCandidate.objects.create(username=f"old{i}aaa", state=CandidateState.TRIAL, city="Berlin", trial_started_at=NOW - timedelta(days=2))
        candidate("newonea", state=CandidateState.PASSED)
        self.assertEqual(caps.trial_room(row, NOW), 0)
        self.assertEqual(trial.start_due(row, NOW), 0)

    def test_trial_review_share_never_above_twenty_percent(self):
        from home import job

        settings_row(scout_trial_review_pct=90)
        self.assertEqual(job.trial_review_room(100), 20)
        settings_row(scout_trial_review_pct=5)
        self.assertEqual(job.trial_review_room(100), 5)

    def test_private_joins_only_niloofar_and_sara_one_a_day(self):
        row = settings_row()
        niloofar = OutreachAccount.objects.create(name="niloofar")
        sara = OutreachAccount.objects.create(name="sara")
        monis = OutreachAccount.objects.create(name="monis")
        mb = OutreachAccount.objects.create(name="Mbigdeli")
        self.assertEqual(caps.reader_block(monis, NOW), "not_a_scout_reader")
        self.assertEqual(caps.reader_block(mb, NOW), "not_a_scout_reader")
        self.assertEqual(caps.reader_block(niloofar, NOW), "")
        self.assertEqual(caps.join_block(niloofar, row, NOW), "")
        OutreachGroupAction.objects.create(account=niloofar, kind=GroupActionKind.SCOUT_JOIN, status=GroupActionStatus.DONE)
        row.scout_joins_per_day = 9
        from django.utils import timezone

        self.assertEqual(caps.join_block(niloofar, row, timezone.now() + timedelta(seconds=1)), "joins_per_day")
        self.assertEqual(caps.join_block(sara, row, timezone.now()), "")
        for acct in (monis, mb):
            self.assertIsNone(planner.next_task(acct, NOW))

    def test_planner_hands_nothing_when_off_or_paused(self):
        sara = OutreachAccount.objects.create(name="sara")
        row = settings_row(scout_enabled=False)
        self.assertIsNone(planner.next_task(sara, NOW))
        row = settings_row(scout_enabled=True)
        self.assertEqual(planner.next_task(sara, NOW).kind, GroupActionKind.SCOUT_SEARCH)
        caps.pause(row, "x", at=NOW)
        self.assertIsNone(planner.next_task(OutreachAccount.objects.create(name="niloofar"), NOW))

    def test_one_search_a_day_shared_with_promo_lane(self):
        sara = OutreachAccount.objects.create(name="sara")
        settings_row()
        OutreachGroupAction.objects.create(account=sara, kind=GroupActionKind.SEARCH, status=GroupActionStatus.DONE)
        from django.utils import timezone

        task = planner.next_task(sara, timezone.now() + timedelta(seconds=5))
        self.assertTrue(task is None or task.kind != GroupActionKind.SCOUT_SEARCH)


class TrialTests(TestCase):
    def started(self, name="trialaa", days=8):
        row = settings_row()
        cand = candidate(name, state=CandidateState.PASSED)
        start = NOW - timedelta(days=days)
        source = trial.start(cand, row, start)
        cand.refresh_from_db()
        return row, cand, source, start

    def test_start_enables_with_trial_flag(self):
        _, cand, source, _ = self.started()
        self.assertTrue(source.enabled and source.trial)
        self.assertEqual(cand.state, CandidateState.TRIAL)

    def test_keep_when_enough_unique_and_low_reject(self):
        row, cand, source, start = self.started()
        for i in range(8):
            make_post(source, i, at=start + timedelta(hours=i + 1))
        self.assertEqual(trial.decide_due(row, NOW), {"keep": 1, "off": 0})
        cand.refresh_from_db()
        source.refresh_from_db()
        self.assertEqual(cand.state, CandidateState.ACTIVE)
        self.assertFalse(source.trial)
        self.assertTrue(source.enabled)
        self.assertIn("kept", cand.reason)

    def test_off_when_too_few_unique_listings_and_reason_stored(self):
        row, cand, source, start = self.started()
        for i in range(2):
            make_post(source, i, at=start + timedelta(hours=i + 1))
        self.assertEqual(trial.decide_due(row, NOW), {"keep": 0, "off": 1})
        cand.refresh_from_db()
        source.refresh_from_db()
        self.assertEqual(cand.state, CandidateState.OFF)
        self.assertFalse(source.enabled)
        self.assertIn("trial failed", source.off_reason)
        self.assertIsNotNone(cand.recheck_at)

    def test_off_when_reject_share_too_high(self):
        row, cand, source, start = self.started()
        for i in range(8):
            make_post(source, i, at=start + timedelta(hours=i + 1))
        for i in range(40):
            make_post(source, 1000 + i, status=PostStatus.REJECTED, at=start + timedelta(hours=1))
        self.assertEqual(trial.decide_due(row, NOW)["off"], 1)

    def test_duplicates_do_not_count_as_unique(self):
        row, cand, source, start = self.started()
        for i in range(4):
            make_post(source, i, at=start + timedelta(hours=i + 1), dup=True)  # 4 unique, 4 known duplicates
        stats = trial.week_stats(source, start, NOW)
        self.assertEqual((stats["unique"], stats["known"], stats["coverage_pct"]), (4, 4, 50))

    def test_trial_not_decided_before_trial_days(self):
        row, cand, source, start = self.started(days=3)
        self.assertEqual(trial.decide_due(row, NOW), {"keep": 0, "off": 0})

    def test_dead_active_source_goes_off_after_14_days(self):
        row = settings_row()
        source = HomeSource.objects.create(username="deadsrc", title="d", kind="group", country="CA", default_city="Toronto", default_currency="CAD", enabled=True)
        cand = SourceCandidate.objects.create(username="deadsrc", state=CandidateState.ACTIVE, city="Toronto", source=source)
        make_post(source, 1, at=NOW - timedelta(days=20))
        self.assertEqual(trial.retire_dead(row, NOW), 1)
        cand.refresh_from_db()
        source.refresh_from_db()
        self.assertEqual(cand.state, CandidateState.OFF)
        self.assertFalse(source.enabled)

    def test_live_active_source_stays(self):
        row = settings_row()
        source = HomeSource.objects.create(username="livesrc", title="d", kind="group", country="CA", default_city="Toronto", default_currency="CAD", enabled=True)
        SourceCandidate.objects.create(username="livesrc", state=CandidateState.ACTIVE, city="Toronto", source=source)
        make_post(source, 1, at=NOW - timedelta(days=2))
        self.assertEqual(trial.retire_dead(row, NOW), 0)

    def test_recheck_after_sixty_days_but_not_forced_off(self):
        row, cand, source, _ = self.started()
        trial.switch_off(cand, "test", at=NOW - timedelta(days=61), row=row)
        forced = candidate("forcedaa", state=CandidateState.PASSED)
        trial.switch_off(forced, "by admin", at=NOW - timedelta(days=61), row=row, forced=True)
        self.assertEqual(trial.recheck_due(NOW), 1)
        cand.refresh_from_db()
        forced.refresh_from_db()
        self.assertEqual(cand.state, CandidateState.FOUND)
        self.assertEqual(forced.state, CandidateState.OFF)


class LaneHandoffTests(TestCase):
    def test_housing_group_dropped_by_group_agent_becomes_candidate(self):
        from outreach.groupagent import results as group_results

        group = OutreachGroup.objects.create(username="rentto_group", title="اجاره خانه تورنتو", about="اجاره", city="Toronto", state=GroupState.FOUND)
        group_results._to_source_lane(group, housing=True)
        found = SourceCandidate.objects.get(username="rentto_group")
        self.assertEqual(found.found_by, "handoff")
        self.assertEqual(found.state, CandidateState.FOUND)

    def test_non_housing_group_is_not_handed_over(self):
        from outreach.groupagent import results as group_results

        group = OutreachGroup.objects.create(username="jobs_group", title="jobs", state=GroupState.FOUND)
        group_results._to_source_lane(group, housing=False)
        self.assertFalse(SourceCandidate.objects.filter(username="jobs_group").exists())

    def test_handoff_is_deduplicated(self):
        find.handoff(username="same_group", title="t", about="", members=1, city="Berlin", reason="r")
        find.handoff(username="same_group", title="t", about="", members=1, city="Berlin", reason="r")
        self.assertEqual(SourceCandidate.objects.filter(username="same_group").count(), 1)

    def test_scout_kinds_reach_scout_handlers_through_group_results(self):
        from outreach.groupagent import results as group_results

        sara = OutreachAccount.objects.create(name="sara")
        action = OutreachGroupAction.objects.create(account=sara, kind=GroupActionKind.SCOUT_SEARCH, status=GroupActionStatus.CLAIMED, claimed_at=NOW)
        group_results.apply(action, True, {"found": [{"username": "newfoundgrp", "title": "t", "city": "Toronto"}]})
        self.assertTrue(SourceCandidate.objects.filter(username="newfoundgrp", found_by="search").exists())
        self.assertTrue(scout_results.HANDLERS)


class JudgeTests(TestCase):
    def setUp(self):
        self.row = settings_row()

    def reply(self, text, ok=True, error=""):
        return mock.patch("outreach.scout.judge.openrouter.complete", return_value=ChatResult(ok=ok, text=text, error=error, raw={"usage": {"total_tokens": 1234}}))

    def test_pass_stores_verdict_and_moves_to_passed(self):
        cand = candidate("goodgrp")
        with self.reply(json.dumps(GOOD)) as call:
            self.assertEqual(judge.judge(cand, self.row, NOW), "passed")
        self.assertEqual(call.call_args.kwargs["model"], "chamedoon-agent")
        self.assertGreaterEqual(call.call_args.kwargs["max_tokens"], 1000)
        cand.refresh_from_db()
        self.assertEqual(cand.state, CandidateState.PASSED)
        self.assertEqual(cand.judge["reason"], GOOD["reason"])
        self.assertEqual(ScoutDaily.objects.get(day=NOW.date()).tokens, 1234)

    def test_fail_verdict(self):
        cand = candidate("badgrp")
        with self.reply(json.dumps({**GOOD, "pass": False, "reason": "mostly spam"})):
            self.assertEqual(judge.judge(cand, self.row, NOW), "failed")
        cand.refresh_from_db()
        self.assertEqual((cand.state, cand.reason), (CandidateState.FAILED, "mostly spam"))

    def test_json_parse_failure_fails_candidate_and_logs_without_pausing(self):
        cand = candidate("garbled")
        with self.reply("sure! here is some prose, no json"):
            self.assertEqual(judge.judge(cand, self.row, NOW), "parse_failed")
        cand.refresh_from_db()
        self.assertEqual(cand.state, CandidateState.FAILED)
        self.assertTrue(SourceEvent.objects.filter(candidate=cand, kind="parse_failed").exists())
        self.row.refresh_from_db()
        self.assertEqual(caps.paused(self.row, NOW), "")

    def test_incomplete_json_is_a_parse_failure(self):
        cand = candidate("partial")
        with self.reply(json.dumps({"pass": True})):
            self.assertEqual(judge.judge(cand, self.row, NOW), "parse_failed")

    def test_endpoint_down_pauses_scout_and_keeps_candidate(self):
        cand = candidate("waiting")
        with self.reply("", ok=False, error="502 bad gateway"):
            self.assertEqual(judge.judge(cand, self.row, NOW), "paused")
        cand.refresh_from_db()
        self.row.refresh_from_db()
        self.assertEqual(cand.state, CandidateState.FOUND)
        self.assertTrue(caps.paused(self.row, NOW).startswith("paused:"))
        self.assertTrue(SourceEvent.objects.filter(kind="paused").exists())

    def test_no_fallback_to_another_model(self):
        cand = candidate("nofallback")
        with self.reply("", ok=False, error="down") as call:
            judge.judge(cand, self.row, NOW)
        self.assertEqual(call.call_count, 1)
        self.assertEqual({c.kwargs["model"] for c in call.call_args_list}, {"chamedoon-agent"})

    def test_pending_respects_daily_token_cap(self):
        candidate("capped")
        self.assertEqual(len(judge.pending(self.row)), 1)
        self.row.scout_judge_tokens_per_day = 100
        caps.bump("tokens", 100)
        self.assertEqual(judge.pending(self.row), [])

    def test_pending_skips_unread_and_awaiting_read(self):
        candidate("unreadaa", read={})
        SourceCandidate.objects.create(username="nullread", state=CandidateState.FOUND)  # what find.add() creates: read_data NULL
        candidate("awaitaaa", read={"joined": True, "awaiting_read": True})
        self.assertEqual(judge.pending(self.row), [])

    def test_prompt_carries_the_worker_message_date(self):
        cand = candidate("datedaaa", read={"messages": [{"text": "اجاره", "date": "2026-12-18T10:00:00+00:00"}]})
        self.assertIn("[2026-12-18T10:00:00+00:00]", judge.prompt(cand, NOW))

    def test_planner_reads_candidates_with_null_read_data(self):
        from outreach.scout import planner

        cand = SourceCandidate.objects.create(username="nullread", state=CandidateState.FOUND)
        self.assertEqual([c.pk for c in planner._unread(NOW)], [cand.pk])

    def test_private_preview_pass_needs_join_not_trial(self):
        cand = candidate("privateg", read={"preview_only": True, "messages": []})
        with self.reply(json.dumps(GOOD)):
            judge.judge(cand, self.row, NOW)
        cand.refresh_from_db()
        self.assertTrue(cand.read_data["need_join"])
        self.assertEqual(trial.start_due(self.row, NOW), 0)

    def test_pass_without_known_city_is_failed(self):
        cand = candidate("nocityaa", city="")
        with self.reply(json.dumps(GOOD)):
            self.assertEqual(judge.judge(cand, self.row, NOW), "failed")


class ConsoleTests(TestCase):
    def setUp(self):
        self.boss = User.objects.create_superuser("boss", "b@example.com", "x")
        self.plain = User.objects.create_user("plain", "p@example.com", "x", is_staff=True)
        self.cand = candidate("consolegrp", state=CandidateState.TRIAL)
        settings_row(scout_enabled=False)

    def give(self, *codenames):
        for name in codenames:
            self.plain.user_permissions.add(Permission.objects.get(codename=name))
        self.plain = User.objects.get(pk=self.plain.pk)

    def test_every_scout_control_needs_permission(self):
        for action, target in (("source_stop", self.cand.pk), ("source_allow", self.cand.pk), ("source_off", self.cand.pk), ("scout_set", "scout_trial_days"), ("switch", "scout")):
            with self.assertRaises(console.ConsoleError) as ctx:
                console.run(self.plain, action, str(target), {"value": "on"})
            self.assertEqual(ctx.exception.code, "denied", action)

    def test_stop_off_allow_each_write_audit_log_and_event(self):
        for action in ("source_stop", "source_off", "source_allow"):
            before = LogEntry.objects.count()
            console.run(self.boss, action, str(self.cand.pk), {"why": "test"})
            self.assertGreater(LogEntry.objects.count(), before, action)
        kinds = set(SourceEvent.objects.filter(candidate=self.cand).values_list("kind", flat=True))
        self.assertTrue({"off", "force_off", "allow"} <= kinds)

    def test_force_off_blocks_recheck_and_trial_start(self):
        console.run(self.boss, "source_off", str(self.cand.pk), {})
        self.cand.refresh_from_db()
        self.assertTrue(self.cand.forced_off)
        self.assertEqual(self.cand.state, CandidateState.OFF)
        self.assertIsNone(self.cand.recheck_at)

    def test_allow_puts_it_back_in_the_queue(self):
        console.run(self.boss, "source_off", str(self.cand.pk), {})
        console.run(self.boss, "source_allow", str(self.cand.pk), {})
        self.cand.refresh_from_db()
        self.assertEqual((self.cand.state, self.cand.forced_off), (CandidateState.FOUND, False))

    def test_switch_on_clears_pause_and_logs(self):
        row = settings_row(scout_enabled=False)
        caps.pause(row, "endpoint", at=NOW)
        before = LogEntry.objects.count()
        console.run(self.boss, "switch", "scout", {"value": "on"})
        row.refresh_from_db()
        self.assertTrue(row.scout_enabled)
        self.assertIsNone(row.scout_paused_until)
        self.assertGreater(LogEntry.objects.count(), before)
        self.assertTrue(SourceEvent.objects.filter(kind="switch").exists())

    def test_switch_scout_permission_is_settings_change(self):
        self.give("change_outreachsettings")
        self.assertTrue(console.allowed(self.plain, "switch", "scout"))
        self.assertTrue(console.allowed(self.plain, "scout_set", "scout_trial_days"))
        self.assertFalse(console.allowed(self.plain, "source_stop", str(self.cand.pk)))

    def test_setting_edit_is_logged_and_hard_caps_hold(self):
        before = LogEntry.objects.count()
        console.run(self.boss, "scout_set", "scout_trial_days", {"value": "10"})
        self.assertEqual(OutreachSettings.load().scout_trial_days, 10)
        self.assertGreater(LogEntry.objects.count(), before)
        self.assertTrue(SourceEvent.objects.filter(kind="setting").exists())
        for name, value in (("scout_trials_per_day", "4"), ("scout_max_trials", "16"), ("scout_trial_review_pct", "21"), ("scout_joins_per_day", "2")):
            with self.assertRaises(console.ConsoleError, msg=name):
                console.run(self.boss, "scout_set", name, {"value": value})
        with self.assertRaises(console.ConsoleError):
            console.run(self.boss, "scout_set", "scout_judge_model", {"value": "x"})
        with self.assertRaises(console.ConsoleError):
            console.run(self.boss, "scout_set", "scout_trial_days", {"value": "abc"})


class GrantMigrationTests(TestCase):
    def test_grant_and_revoke_are_safe_without_the_pulse_role(self):
        migration = importlib.import_module("outreach.migrations.0019_pulse_ro_source_scout")

        class _Editor:
            connection = connection

        migration.grant(None, _Editor())
        migration.revoke(None, _Editor())


class ReportTests(TestCase):
    def test_daily_line_empty_until_switched_on_then_has_numbers(self):
        self.assertEqual(report.daily_line(NOW), "")
        settings_row()
        caps.bump("found", 4, at=NOW)
        self.assertIn("پیدا شد 4", report.daily_line(NOW))

    def test_weekly_table_lists_the_six_cities(self):
        settings_row()
        text = report.weekly_table(NOW)
        for city in ("Toronto", "Montreal", "Vancouver", "Berlin", "Hamburg", "Cologne"):
            self.assertIn(city, text)


class SourcesPageTests(TestCase):
    def render(self, path, user):
        from pulse import console_pages
        from tests.test_pulse_console import _templates
        from tests.test_pulse_promo import PAGE

        request = RequestFactory().get(path)
        request.user = user
        with override_settings(**PAGE, TEMPLATES=_templates()), mock.patch.dict("os.environ", {"PULSE_PROXY_SECRET": "test-secret-1234"}):
            return console_pages.sources(request)

    def test_page_renders_with_data_and_escapes(self):
        boss = User.objects.create_superuser("boss", "b@example.com", "x")
        evil = "<script>x</script>"
        cand = candidate("pagegrp", state=CandidateState.OFF, reason=evil)
        SourceEvent.objects.create(candidate=cand, kind="off", reason=evil, to_state="off")
        for path in ("/admin/pulse/console/sources/", "/admin/pulse/console/sources/?city=Toronto&state=off", f"/admin/pulse/console/sources/?history={cand.pk}"):
            response = self.render(path, boss)
            self.assertEqual(response.status_code, 200, path)
            body = response.content.decode()
            self.assertNotIn(evil, body, path)
            self.assertIn("pagegrp", body) if "history" not in path else self.assertIn("off", body)
        self.assertIn('value="source_allow"', self.render("/admin/pulse/console/sources/", boss).content.decode())

    def test_staff_without_permission_sees_no_buttons(self):
        plain = User.objects.create_user("plain", "p@example.com", "x", is_staff=True)
        candidate("nobuttons", state=CandidateState.TRIAL)
        body = self.render("/admin/pulse/console/sources/", plain).content.decode()
        self.assertIn("nobuttons", body)
        self.assertNotIn('name="action"', body)
