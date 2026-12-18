"""Group agent (autopilot PR 2, brief 2026-12-17): who may work in groups, every limit, the planner, search/read/join/scan,
every row of the decision table, the stop switches, the worker endpoints and the admin."""

from __future__ import annotations

import itertools
import json
from datetime import datetime, timedelta, timezone as dt_timezone
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from home.models import FeedPostKind, FeedPostStatus, HomeChannel, HomeEntry, HomeFeedPost
from outreach.groupagent import decide, limits, planner, results, rules, writer
from outreach.models import (
    GroupActionKind as K,
    GroupActionStatus as S,
    GroupState as G,
    OutreachAccount,
    OutreachAccountEvent,
    OutreachGroup,
    OutreachGroupAction,
    OutreachGroupEvent,
    OutreachHealthEvent,
    OutreachSettings,
)

NOW = datetime(2026, 12, 30, 15, 0, tzinfo=dt_timezone.utc)
SECRET = "group-test-secret"
GOOD = "سلام، ما از تیم چمدون هستیم و یک فید رایگان خانه برای ایرانی‌های تورنتو داریم؛ آگهی‌های تازه آنجا هست."
GENERAL = json.dumps({"kind": "general", "posting_ok": "yes", "reason": "گروه عمومی ایرانیان است."})
def judged(**kw) -> str:
    return json.dumps({"iranian": 90, "can_post": "open", "competitor": "no", "topic": "city-chat", "reason": "گروه گفتگوی ایرانیان شهر است.", **kw})


JUDGE_OK = judged()
READ_OK = {
    "title": "ایرانیان تورنتو",
    "rules_text": "گروه گفتگوی ایرانیان تورنتو",
    "members": 900,
    "msgs_24h": 60,
    "megagroup": True,
    "sample": ["سلام دوستان", "کسی از شما می‌داند کجا باید رفت؟"],
    "admins": [{"username": "boss", "user_id": 5, "creator": True}],
}
_counter = itertools.count(1)


def model(text: str):
    return patch("outreach.model.ask", return_value=SimpleNamespace(text=text))


def group_city(city):
    from types import SimpleNamespace

    return SimpleNamespace(city=city)


class Base(TestCase):
    def setUp(self) -> None:
        OutreachSettings.objects.update_or_create(pk=1, defaults={"groups_enabled": True, "groups_search_at": NOW})
        self.sara = OutreachAccount.objects.create(name="sara", job_groups=True)
        self.saeid = OutreachAccount.objects.create(name="saeid", job_groups=True)
        self.monis = OutreachAccount.objects.create(name="monis", job_groups=True)
        self.fateme = OutreachAccount.objects.create(name="fateme")
        self.niloofar = OutreachAccount.objects.create(name="niloofar")
        for account in (self.sara, self.saeid, self.monis):
            self.event(account, "SPAMBOT", "free of any limits", days=1)
        self.channel, _ = HomeChannel.objects.get_or_create(country="CA", city="Toronto", defaults={"username": "toronto_homes"})
        self.quiet_scout()

    def quiet_scout(self) -> None:
        """Seed imported, keywords fresh, recommendations and web research done: planner tests see only their own work."""
        OutreachSettings.objects.filter(pk=1).update(groups_keywords_at=NOW)
        self.group(state=G.DROPPED, joined_days=None, account=None, found_by="seed")
        for kind in (K.RECOMMEND, K.RESEARCH):
            item = OutreachGroupAction.objects.create(kind=kind, status="done", account=self.sara)
            OutreachGroupAction.objects.filter(pk=item.pk).update(created_at=NOW)

    def event(self, account, code, detail="", days=0.0) -> OutreachAccountEvent:
        item = OutreachAccountEvent.objects.create(account=account, code=code, detail=detail)
        OutreachAccountEvent.objects.filter(pk=item.pk).update(created_at=NOW - timedelta(days=days))
        return item

    def group(self, state=G.JOINED, account="sara", joined_days=10, **extra) -> OutreachGroup:
        number = next(_counter)
        fields = {
            "username": f"grp{number}",
            "title": f"گروه {number}",
            "city": "Toronto",
            "members": 900,
            "state": state,
            "account": self.sara if account == "sara" else account,
            "joined_at": NOW - timedelta(days=joined_days) if joined_days is not None else None,
            "score": 70,
        }
        fields.update(extra)
        return OutreachGroup.objects.create(**fields)

    def act(self, group, kind, status=S.DONE, account=None, days=0.0, **extra) -> OutreachGroupAction:
        item = OutreachGroupAction.objects.create(group=group, account=account or self.sara, kind=kind, status=status, **extra)
        when = NOW - timedelta(days=days)
        OutreachGroupAction.objects.filter(pk=item.pk).update(created_at=when, done_at=when if status == S.DONE else None)
        item.refresh_from_db()
        return item

    def claimed(self, group, kind, account=None, **extra) -> OutreachGroupAction:
        return OutreachGroupAction.objects.create(group=group, account=account or self.sara, kind=kind, status=S.CLAIMED, claimed_at=NOW, **extra)

    def sent_post(self, group, param="home_ca_toronto_src-g1p1") -> OutreachGroupAction:
        """A post that went out: its three survival checks are booked by the agent itself."""
        post = self.claimed(group, K.POST, post_kind="share", start_param=param)
        decide.post_done(group, post, 900 + post.pk, NOW)
        post.refresh_from_db()
        return post

    def check(self, post, stage, alive, opens=0, now=NOW):
        item = post.checks.get(stage=stage)
        return decide.check_done(item, alive=alive, opens=opens, now=now)


class EligibilityTests(Base):
    def test_sara_and_saeid_may_post_after_dec_28_when_clean(self) -> None:
        self.assertEqual(limits.post_block(self.sara, NOW), "")
        self.assertEqual(limits.post_block(self.saeid, NOW), "")

    def test_monis_never_and_fateme_niloofar_never(self) -> None:
        self.assertTrue(limits.post_block(self.monis, NOW))
        self.assertFalse(limits.can_read(self.monis))
        self.fateme.job_groups = self.niloofar.job_groups = True
        self.assertTrue(limits.post_block(self.fateme, NOW))
        self.assertTrue(limits.post_block(self.niloofar, NOW))

    def test_before_dec_28_reading_is_allowed_posting_is_not(self) -> None:
        early = datetime(2026, 12, 20, 12, 0, tzinfo=dt_timezone.utc)
        self.assertTrue(limits.can_read(self.sara))
        self.assertTrue(limits.post_block(self.sara, early))

    def test_a_limit_event_within_14_days_blocks_15_days_frees(self) -> None:
        item = self.event(self.sara, "PEER_FLOOD", "x", days=13)
        self.assertTrue(limits.post_block(self.sara, NOW))
        OutreachAccountEvent.objects.filter(pk=item.pk).update(created_at=NOW - timedelta(days=15))
        self.assertEqual(limits.post_block(self.sara, NOW), "")

    def test_spambot_must_be_clean_and_fresh(self) -> None:
        OutreachAccountEvent.objects.filter(account=self.sara, code="SPAMBOT").update(detail="limited until January")
        self.assertTrue(limits.post_block(self.sara, NOW))
        OutreachAccountEvent.objects.filter(account=self.sara, code="SPAMBOT").update(detail="free of any limits", created_at=NOW - timedelta(days=5))
        self.assertTrue(limits.post_block(self.sara, NOW))

    def test_logged_out_or_paused_or_job_off(self) -> None:
        self.sara.session_ok = False
        self.assertFalse(limits.can_read(self.sara))
        self.sara.session_ok = True
        self.sara.paused_until = NOW + timedelta(hours=1)
        self.assertTrue(limits.post_block(self.sara, NOW))
        self.sara.paused_until = None
        self.sara.job_groups = False
        self.assertTrue(limits.post_block(self.sara, NOW))


class LimitTests(Base):
    def test_first_post_only_after_7_days(self) -> None:
        self.assertTrue(limits.group_block(self.group(joined_days=6), NOW))
        self.assertEqual(limits.group_block(self.group(joined_days=8), NOW), "")

    def test_one_post_per_group_per_week(self) -> None:
        group = self.group(state=G.ACTIVE)
        self.act(group, K.POST, days=3)
        self.assertEqual(limits.group_block(group, NOW), "one_per_week")
        OutreachGroupAction.objects.filter(group=group).update(created_at=NOW - timedelta(days=8))
        self.assertEqual(limits.group_block(group, NOW), "")

    def test_stopped_group_and_wrong_state_get_nothing(self) -> None:
        self.assertTrue(limits.group_block(self.group(stopped=True), NOW))
        for state in (G.FOUND, G.CHECKING, G.ASKED_ADMIN, G.DROPPED):
            self.assertTrue(limits.group_block(self.group(state=state), NOW), state)

    def test_two_posts_a_day_and_two_hours_apart(self) -> None:
        self.act(self.group(), K.POST, days=0.2)  # 4.8 h ago
        self.assertEqual(limits.action_block(self.sara, K.POST, NOW), "")
        self.act(self.group(), K.POST, days=0.05)  # 1.2 h ago
        self.assertEqual(limits.action_block(self.sara, K.POST, NOW), "post_gap_2h")
        OutreachGroupAction.objects.filter(account=self.sara).update(created_at=NOW - timedelta(hours=5))
        self.assertEqual(limits.action_block(self.sara, K.POST, NOW), "posts_per_day")

    def test_five_replies_a_day(self) -> None:
        for _ in range(4):
            self.act(self.group(), K.REPLY, days=0.5)
        self.assertEqual(limits.action_block(self.sara, K.REPLY, NOW), "")
        self.act(self.group(), K.REPLY, days=0.5)
        self.assertEqual(limits.action_block(self.sara, K.REPLY, NOW), "replies_per_day")

    def test_adaptive_join_limit(self) -> None:
        from outreach.groupagent import joins

        day = datetime(2026, 12, 30, 16, 0, tzinfo=dt_timezone.utc)  # Toronto 11:00
        self.assertEqual(joins.join_block(self.sara, None, day), "")
        self.assertEqual(self.sara.join_cap, 5)
        for _ in range(5):
            self.act(self.group(), K.JOIN, days=0.1)
        self.assertEqual(joins.join_block(self.sara, None, day), "joins_per_day")
        self.assertEqual(joins.join_block(self.fateme, None, day), "not_a_group_account")

    def test_join_gap_and_night(self) -> None:
        from outreach.groupagent import joins

        day = datetime(2026, 12, 30, 16, 0, tzinfo=dt_timezone.utc)
        joins.joined(self.sara, day)
        self.assertEqual(joins.join_block(self.sara, None, day), "join_gap")
        self.assertEqual(joins.join_block(self.sara, None, day + timedelta(minutes=91)), "")
        self.assertEqual(joins.join_block(self.saeid, group_city("Toronto"), datetime(2026, 12, 30, 8, 0, tzinfo=dt_timezone.utc)), "night")

    def test_flood_pauses_only_this_account_then_resumes(self) -> None:
        from outreach.groupagent import joins

        day = datetime(2026, 12, 30, 16, 0, tzinfo=dt_timezone.utc)
        joins.flood(self.sara, 600, "JOIN", day)
        self.sara.refresh_from_db()
        self.assertEqual(joins.join_block(self.sara, None, day + timedelta(seconds=300)), "join_paused")
        self.assertEqual(joins.join_block(self.saeid, None, day + timedelta(seconds=300)), "")
        self.assertGreaterEqual(self.sara.join_paused_until, day + timedelta(seconds=660))
        self.assertLessEqual(self.sara.join_paused_until, day + timedelta(seconds=1200))
        self.assertEqual(self.sara.join_cap, 3)
        self.assertEqual(joins.join_block(self.sara, None, day + timedelta(seconds=1300)), "")

    def test_clean_days_raise_the_cap(self) -> None:
        from outreach.groupagent import joins

        for i in range(1, 4):
            self.act(self.group(), K.JOIN, days=i - 0.5)
            self.sara.refresh_from_db()
            joins.roll_day(self.sara, NOW - timedelta(days=i - 1) + timedelta(days=0))
        joins.roll_day(self.sara, NOW)
        self.sara.refresh_from_db()
        self.assertGreaterEqual(self.sara.join_cap, 5)

    def test_master_switch(self) -> None:
        self.assertEqual(limits.settings_block(NOW), "")
        OutreachSettings.objects.filter(pk=1).update(groups_enabled=False)
        self.assertEqual(limits.settings_block(NOW), "switch_off")


class PlannerTests(Base):
    def test_switch_off_hands_out_nothing(self) -> None:
        OutreachSettings.objects.filter(pk=1).update(groups_enabled=False, groups_search_at=None)
        self.assertIsNone(planner.next_task(self.sara, NOW))

    def test_daily_search_once_per_24_hours(self) -> None:
        OutreachSettings.objects.filter(pk=1).update(groups_search_at=NOW - timedelta(hours=25))
        task = planner.next_task(self.sara, NOW)
        self.assertEqual(task.kind, K.SEARCH)
        self.assertIn("Toronto", task.text)
        self.assertIsNone(planner.next_task(self.saeid, NOW))  # nothing else to do, and search is not repeated
        self.assertEqual(OutreachGroupAction.objects.filter(kind=K.SEARCH).count(), 1)

    def test_scout_tasks_are_planned_once_a_week(self) -> None:
        OutreachGroupAction.objects.filter(kind__in=(K.RECOMMEND, K.RESEARCH)).update(created_at=NOW - timedelta(days=8))
        first = planner.next_task(self.sara, NOW)
        self.assertEqual(first.kind, K.RECOMMEND)
        self.assertIn("chamedoon_toronto_khane" if "chamedoon_toronto_khane" in first.text else "toronto_homes", first.text)
        second = planner.next_task(self.sara, NOW)
        self.assertEqual(second.kind, K.RESEARCH)

    def test_a_found_group_is_read_first(self) -> None:
        found = self.group(state=G.FOUND, joined_days=None, account=None)
        task = planner.next_task(self.sara, NOW)
        self.assertEqual((task.kind, task.group_id), (K.READ, found.pk))

    def test_join_goes_to_one_account_and_is_not_repeated(self) -> None:
        wanted = self.group(state=G.CHECKING, joined_days=None, account=None)
        task = planner.next_task(self.sara, NOW)
        self.assertEqual((task.kind, task.group_id), (K.JOIN, wanted.pk))
        wanted.refresh_from_db()
        self.assertEqual(wanted.account, self.sara)
        self.assertIsNone(planner.next_task(self.saeid, NOW))

    def test_low_score_group_is_not_joined(self) -> None:
        self.group(state=G.CHECKING, joined_days=None, account=None, score=30)
        self.assertIsNone(planner.next_task(self.sara, NOW))

    def test_before_dec_28_the_agent_reads_and_joins_but_does_not_post(self) -> None:
        early = datetime(2026, 12, 20, 16, 0, tzinfo=dt_timezone.utc)  # 11:00 in Toronto
        OutreachSettings.objects.filter(pk=1).update(groups_search_at=early)
        wanted = self.group(state=G.CHECKING, joined_days=None, account=None)
        found = self.group(state=G.FOUND, joined_days=None, account=None)
        task = planner.next_task(self.sara, early)  # the join does not wait for the read backlog
        self.assertEqual((task.kind, task.group_id), (K.JOIN, wanted.pk))
        again = planner.next_task(self.sara, early)
        self.assertEqual((again.kind, again.group_id), (K.READ, found.pk))
        self.assertTrue(limits.post_block(self.sara, early))  # posting stays held
        self.assertEqual(planner._gate(self.sara, self.act(wanted, K.POST), early), "blocked")
        self.assertEqual(planner._gate(self.sara, task, early), "")  # the join itself passes

    def test_joins_wait_for_city_daytime_before_dec_28(self) -> None:
        night = datetime(2026, 12, 20, 12, 0, tzinfo=dt_timezone.utc)  # 07:00 in Toronto
        self.group(state=G.CHECKING, joined_days=None, account=None)
        self.assertIsNone(planner.next_task(self.sara, night))

    def test_scan_once_per_12_hours_and_only_own_groups(self) -> None:
        mine = self.group(account=self.sara)
        self.group(account=self.saeid)
        task = planner.next_task(self.sara, NOW)
        self.assertEqual((task.kind, task.group_id), (K.SCAN, mine.pk))
        OutreachGroupAction.objects.filter(pk=task.pk).update(status=S.DONE, created_at=NOW)
        with patch("outreach.groupagent.planner._plan_react", return_value=None):  # no filler visit here
            self.assertIsNone(planner.next_task(self.sara, NOW))

    def test_stale_claimed_task_is_handed_out_again(self) -> None:
        group = self.group(state=G.FOUND, joined_days=None, account=None)
        item = self.act(group, K.READ, status=S.CLAIMED)
        OutreachGroupAction.objects.filter(pk=item.pk).update(claimed_at=NOW - timedelta(minutes=30))
        task = planner.next_task(self.sara, NOW)
        self.assertEqual(task.pk, item.pk)

    def test_survival_checks_run_even_when_posting_is_blocked(self) -> None:
        group = self.group()
        post = self.sent_post(group)
        self.event(self.sara, "PEER_FLOOD", "x", days=0)  # the account is limited now: no new posts
        OutreachGroupAction.objects.filter(parent=post).update(due_at=NOW - timedelta(minutes=1))
        task = planner.next_task(self.sara, NOW)
        self.assertEqual(task.kind, K.CHECK)

    def test_posting_is_held_back_when_the_account_is_not_clean(self) -> None:
        group = self.group()
        reply = OutreachGroupAction.objects.create(group=group, account=self.sara, kind=K.REPLY, due_at=NOW - timedelta(minutes=1), text="x")
        self.event(self.sara, "PEER_FLOOD", "x", days=1)
        with patch("outreach.groupagent.planner._plan_react", return_value=None):
            self.assertIsNone(planner.next_task(self.sara, NOW))
        reply.refresh_from_db()
        self.assertEqual(reply.status, S.PENDING)


class SearchAndReadTests(Base):
    def search(self, found) -> str:
        action = self.claimed(None, K.SEARCH)
        return results.apply(action, True, {"found": found}, NOW)

    def test_skip_reasons_are_stored_in_words(self) -> None:
        base = {"members": 900, "msgs_24h": 40, "megagroup": True, "about": "گروه گفتگو"}
        outcome = self.search(
            [
                {**base, "username": "housing1", "title": "اجاره خانه تورنتو"},
                {**base, "username": "courier1", "title": "باربری و ارسال بسته"},
                {**base, "username": "forced1", "title": "ایرانیان", "about": "برای ماندن باید ۵ نفر اد کن"},
                {**base, "username": "dead1", "title": "ایرانیان تورنتو", "msgs_24h": 1},
                {**base, "username": "ads1", "title": "ایرانیان", "about": "تبلیغات ممنوع"},
                {**base, "username": "chan1", "title": "ایرانیان", "megagroup": False},
                {**base, "username": "ok1", "title": "ایرانیان تورنتو"},
            ]
        )
        self.assertEqual(outcome, "found_7")
        for name in ("forced1", "chan1"):
            item = OutreachGroup.objects.get(username=name)
            self.assertEqual(item.state, G.DROPPED, name)
            self.assertTrue(item.reason, name)
            self.assertTrue(item.events.filter(to_state=G.DROPPED, reason=item.reason).exists(), name)
        for name in ("housing1", "courier1", "dead1", "ads1", "ok1"):  # the judge decides these after the read, not a keyword
            self.assertEqual(OutreachGroup.objects.get(username=name).state, G.FOUND, name)

    def test_known_groups_are_not_stored_twice(self) -> None:
        self.search([{"username": "Same1", "title": "ایرانیان", "members": 500}])
        self.search([{"username": "same1", "title": "ایرانیان", "members": 500}])
        self.assertEqual(OutreachGroup.objects.filter(username="same1").count(), 1)

    def test_failed_search_is_recorded(self) -> None:
        action = self.claimed(None, K.SEARCH)
        self.assertEqual(results.apply(action, False, {"error": "boom"}, NOW), "failed")
        action.refresh_from_db()
        self.assertEqual((action.status, action.error), (S.FAILED, "boom"))

    def read(self, group, data=None, ok=True, text="", account=None, **extra):
        action = self.claimed(group, K.READ, account=account, text=text)
        return results.apply(action, ok, {**READ_OK, **(data or {}), **extra} if ok else {"error": extra.get("error", "")}, NOW)

    def test_read_scores_and_moves_to_checking(self) -> None:
        group = self.group(state=G.FOUND, joined_days=None, account=None, members=0, score=0)
        with model(JUDGE_OK):
            self.assertEqual(self.read(group), "checking")
        group.refresh_from_db()
        self.assertEqual(group.state, G.CHECKING)
        self.assertGreaterEqual(group.score, limits.MIN_SCORE_TO_JOIN)
        self.assertEqual((group.admin_username, group.admin_user_id), ("boss", 5))
        self.assertTrue(group.verdict)

    def test_already_a_member_goes_straight_to_joined_with_that_account(self) -> None:
        group = self.group(state=G.FOUND, joined_days=None, account=None, members=0, score=0)
        with model(JUDGE_OK):
            self.assertEqual(self.read(group, member=True, joined_at="2026-12-01T10:00:00+00:00", account=self.saeid), "joined")
        group.refresh_from_db()
        self.assertEqual((group.state, group.account), (G.JOINED, self.saeid))
        self.assertEqual(group.joined_at, datetime(2026, 12, 1, 10, 0, tzinfo=dt_timezone.utc))

    def test_judge_gates_drop_with_a_reason(self) -> None:
        cases = {
            "competitor": judged(competitor="yes", topic="buy-sell"),
            "low_iranian": judged(iranian=40),
            "closed": judged(can_post="closed"),
        }
        for name, answer in cases.items():
            group = self.group(state=G.FOUND, joined_days=None, account=None)
            with model(answer):
                self.assertEqual(self.read(group), "dropped", name)
            group.refresh_from_db()
            self.assertEqual(group.state, G.DROPPED, name)
            self.assertTrue(group.reason, name)
            self.assertIsNotNone(group.recheck_at, name)

    def test_judge_dead_group_is_dropped(self) -> None:
        group = self.group(state=G.FOUND, joined_days=None, account=None)
        with model(JUDGE_OK):
            self.assertEqual(self.read(group, data={"last_msg_days": 40, "msgs_24h": 0}), "dropped")

    def test_judge_fields_are_stored(self) -> None:
        group = self.group(state=G.FOUND, joined_days=None, account=None)
        with model(judged(iranian=82, can_post="reply_only", topic="students")):
            self.read(group)
        group.refresh_from_db()
        self.assertEqual((group.iranian_score, group.can_post, group.competitor, group.topic, group.alive), (82, "reply_only", False, "students", True))
        self.assertTrue(group.judge_reason)
        self.assertIsNotNone(group.judged_at)

    def test_model_down_never_joins_an_unread_group(self) -> None:
        group = self.group(state=G.FOUND, joined_days=None, account=None)
        with patch("outreach.model.ask", side_effect=RuntimeError("down")):
            self.assertEqual(self.read(group), "waiting")
        group.refresh_from_db()
        self.assertEqual(group.state, G.FOUND)

    def test_private_group_and_three_failed_reads_are_dropped(self) -> None:
        group = self.group(state=G.FOUND, joined_days=None, account=None)
        self.assertEqual(self.read(group, ok=False, error="private"), "dropped")
        again = self.group(state=G.FOUND, joined_days=None, account=None)
        self.assertEqual(self.read(again, ok=False, error="timeout"), "failed")
        self.assertEqual(self.read(again, ok=False, error="timeout"), "failed")
        self.assertEqual(self.read(again, ok=False, error="timeout"), "dropped")
        again.refresh_from_db()
        self.assertEqual(again.state, G.DROPPED)

    def test_links_seen_in_a_group_become_new_found_groups(self) -> None:
        group = self.group(state=G.FOUND, joined_days=None, account=None)
        with model(GENERAL):
            self.read(group, links=["newlink_group"])
        self.assertTrue(OutreachGroup.objects.filter(username="newlink_group", state=G.FOUND).exists())


class JoinTests(Base):
    def join(self, group, ok=True, error=""):
        action = self.claimed(group, K.JOIN)
        return results.apply(action, ok, {"error": error}, NOW)

    def test_join_ok_starts_the_seven_day_wait(self) -> None:
        group = self.group(state=G.CHECKING, joined_days=None, account=self.sara)
        self.assertEqual(self.join(group), "joined")
        group.refresh_from_db()
        self.assertEqual((group.state, group.joined_at), (G.JOINED, NOW))
        self.assertTrue(limits.group_block(group, NOW))
        self.assertEqual(limits.group_block(group, NOW + timedelta(days=7, minutes=1)), "")

    def test_cannot_join_reasons_drop_the_group(self) -> None:
        for error in ("request_sent", "banned", "private"):
            group = self.group(state=G.CHECKING, joined_days=None, account=self.sara)
            self.assertEqual(self.join(group, ok=False, error=error), "dropped")
            group.refresh_from_db()
            self.assertEqual(group.state, G.DROPPED)
            self.assertTrue(group.reason)

    def test_two_failures_drop(self) -> None:
        group = self.group(state=G.CHECKING, joined_days=None, account=self.sara)
        self.assertEqual(self.join(group, ok=False, error="timeout"), "failed")
        self.assertEqual(self.join(group, ok=False, error="timeout"), "dropped")

    def test_second_answer_for_one_task_is_ignored(self) -> None:
        group = self.group(state=G.CHECKING, joined_days=None, account=self.sara)
        action = self.claimed(group, K.JOIN)
        self.assertEqual(results.apply(action, True, {}, NOW), "joined")
        action.refresh_from_db()
        self.assertEqual(results.apply(action, True, {}, NOW), "ignored")


class ScanAndWriterTests(Base):
    def setUp(self) -> None:
        super().setUp()
        self.group_ = self.group()

    def scan(self, messages, group=None):
        action = self.claimed(group or self.group_, K.SCAN)
        return results.apply(action, True, {"messages": messages}, NOW)

    def question(self, user_id=11, msg_id=100, text="سلام، کسی می‌دونه تو تورنتو کجا میشه خونه اجاره کرد؟", age=2):
        return {"id": msg_id, "user_id": user_id, "text": text, "age_hours": age, "ours": False}

    def test_a_real_question_gets_a_reply_with_its_own_start_param(self) -> None:
        with model(GOOD):
            self.assertEqual(self.scan([self.question()]), "reply")
        reply = OutreachGroupAction.objects.get(kind=K.REPLY)
        self.assertEqual((reply.target_user_id, reply.reply_to_id, reply.post_kind), (11, 100, "reply"))
        self.assertIn(f"src-g{self.group_.id}p{reply.id}", reply.start_param)
        self.assertTrue(reply.text.startswith(GOOD))
        self.assertIn(reply.start_param, reply.text)

    def test_small_talk_and_old_questions_get_nothing(self) -> None:
        with model(GOOD):
            self.assertEqual(self.scan([self.question(text="سلام دوستان، شب بخیر و روز خوبی داشته باشید همه")]), "nothing_to_say")
            self.assertEqual(self.scan([self.question(age=100)]), "nothing_to_say")
        self.assertFalse(OutreachGroupAction.objects.filter(kind__in=(K.REPLY, K.POST)).exists())

    def test_one_reply_per_person(self) -> None:
        self.act(self.group(), K.REPLY, target_user_id=11, days=3)
        with model(GOOD):
            self.assertEqual(self.scan([self.question(user_id=11)]), "nothing_to_say")

    def test_without_a_question_one_sent_home_post_is_shared(self) -> None:
        HomeFeedPost.objects.create(
            channel=self.channel, kind=FeedPostKind.SINGLE, listing_ids=[7], texts={"1": "اتاق ۴۵۰ دلار نزدیک مترو", "2": "b"}, status=FeedPostStatus.SENT, sent_at=NOW
        )
        shared = "سلام، ما از تیم چمدون هستیم؛ یک اتاق ۴۵۰ دلار نزدیک مترو پیدا کردیم و لینک آن اینجاست برای دیدن."
        with model(shared):
            self.assertEqual(self.scan([]), "share")
        post = OutreachGroupAction.objects.get(kind=K.POST)
        self.assertEqual(post.post_kind, "share")
        self.assertIn("l7", post.start_param)

    def test_model_down_or_a_number_not_in_the_material_sends_nothing(self) -> None:
        with patch("outreach.model.ask", side_effect=RuntimeError("down")):
            self.assertEqual(self.scan([self.question()]), "nothing_to_say")
        bad = "سلام، ما از تیم چمدون هستیم و اتاق ۹۹۹ دلار داریم برای شما که می‌خواهید زود پیدا کنید."
        with model(bad):
            self.assertEqual(self.scan([self.question()]), "nothing_to_say")
        self.assertFalse(OutreachGroupAction.objects.filter(kind=K.REPLY).exists())

    def test_blocked_group_gets_no_task_even_with_questions(self) -> None:
        stopped = self.group(stopped=True)
        with model(GOOD):
            self.assertEqual(self.scan([self.question()], group=stopped), "blocked")

    def test_writer_rules(self) -> None:
        self.assertTrue(writer.valid(GOOD, ""))
        self.assertFalse(writer.valid(GOOD + " https://t.me/x", ""))
        self.assertFalse(writer.valid("سلام این پیام کوتاه نیست ولی اسم ما در آن نیامده است و همین کافی نیست برای ما", ""))
        self.assertFalse(writer.valid(GOOD + " فرصت محدود", ""))
        self.assertFalse(writer.valid("x" * 500, ""))
        self.assertTrue(writer.valid(GOOD.replace("تازه", "۴۵۰ تازه"), "price 450"))  # same number in other digits


class PostResultTests(Base):
    def setUp(self) -> None:
        super().setUp()
        self.group_ = self.group()

    def posting(self, kind=K.POST):
        return self.claimed(self.group_, kind, text="hello", start_param="home_ca_toronto_src-g1p1", post_kind="share")

    def test_sent_books_four_checks_and_starts_the_trial(self) -> None:
        action = self.posting()
        self.assertEqual(results.apply(action, True, {"message_id": 55}, NOW), "sent")
        action.refresh_from_db()
        self.group_.refresh_from_db()
        self.assertEqual((action.status, action.tg_message_id), (S.DONE, 55))
        self.assertEqual(self.group_.state, G.TRIAL)
        self.assertEqual(
            {item.stage: item.due_at - NOW for item in action.checks.all()},
            {1: timedelta(minutes=10), 2: timedelta(hours=1), 3: timedelta(hours=24), 4: timedelta(hours=48)},
        )

    def test_slow_mode_waits_the_full_time_then_sends_the_same_text(self) -> None:
        action = self.posting()
        self.assertEqual(results.apply(action, False, {"error": "slow_mode:300"}, NOW), "waiting")
        action.refresh_from_db()
        self.assertEqual((action.status, action.text), (S.PENDING, "hello"))
        self.assertGreaterEqual(action.due_at - NOW, timedelta(seconds=300))

    def test_cannot_write_muted_banned_drop_and_no_other_account_takes_it(self) -> None:
        for error in ("cannot_write", "muted", "banned"):
            group = self.group()
            action = self.claimed(group, K.POST)
            self.assertEqual(results.apply(action, False, {"error": error}, NOW), "dropped")
            group.refresh_from_db()
            self.assertEqual((group.state, group.account), (G.DROPPED, self.sara))
            self.assertIn(error, group.reason)
            self.assertTrue(limits.group_block(group, NOW))
            self.assertNotEqual(planner.next_task(self.saeid, NOW) and planner.next_task(self.saeid, NOW).group_id, group.pk)

    def test_three_failed_posts_drop(self) -> None:
        for expected in ("failed", "failed", "dropped"):
            self.assertEqual(results.apply(self.posting(), False, {"error": "x"}, NOW), expected)

    def test_flood_limits_the_account_for_14_days_and_cancels_its_queue(self) -> None:
        later = OutreachGroupAction.objects.create(group=self.group_, account=self.sara, kind=K.REPLY, text="x")
        self.assertEqual(results.apply(self.posting(), False, {"error": "flood_wait_900"}, NOW), "account_limited")
        later.refresh_from_db()
        self.assertEqual(later.status, S.CANCELLED)
        event = self.sara.events.get(code=limits.GROUP_LIMIT)
        OutreachAccountEvent.objects.filter(pk=event.pk).update(created_at=NOW)
        self.assertEqual(limits.post_block(self.sara, NOW + timedelta(days=13)), "limited_within_14_days")
        self.assertTrue(OutreachHealthEvent.objects.filter(key="group_account_limited").exists())


class DecisionTableTests(Base):
    def setUp(self) -> None:
        super().setUp()
        self.group_ = self.group()

    def state(self) -> str:
        self.group_.refresh_from_db()
        return self.group_.state

    def test_still_there_and_opened_keeps_the_group(self) -> None:
        post = self.sent_post(self.group_)
        self.assertEqual(self.check(post, 1, True), "waiting")
        self.assertEqual(self.check(post, 2, True), "waiting")
        self.assertEqual(self.state(), G.TRIAL)
        self.assertEqual(self.check(post, 4, True, opens=3), "kept")
        self.assertEqual(self.state(), G.ACTIVE)
        self.assertIn("3", self.group_.events.filter(to_state=G.ACTIVE).first().seen)

    def test_one_quiet_post_rests_the_group(self) -> None:
        post = self.sent_post(self.group_)
        self.assertEqual(self.check(post, 4, True, opens=0), "resting")
        self.assertEqual(self.state(), G.RESTING)

    def test_two_quiet_posts_change_the_version_once_then_two_more_drop(self) -> None:
        for _ in range(2):
            post = self.sent_post(self.group_)
            outcome = self.check(post, 4, True)
        self.assertEqual(outcome, "changed")
        self.group_.refresh_from_db()
        self.assertEqual((self.group_.variant, self.group_.variant_changed, self.group_.state), (2, True, G.RESTING))
        for _ in range(2):
            post = self.sent_post(self.group_)
            outcome = self.check(post, 4, True)
        self.assertEqual(outcome, "dropped")
        self.assertEqual(self.state(), G.DROPPED)
        self.group_.refresh_from_db()
        self.assertEqual(self.group_.variant, 2)  # the version is changed only once

    def test_a_post_with_opens_is_not_counted_as_quiet(self) -> None:
        first = self.sent_post(self.group_)
        self.check(first, 4, True, opens=2)
        second = self.sent_post(self.group_)
        self.assertEqual(self.check(second, 4, True, opens=0), "resting")

    def test_opens_are_counted_from_the_posts_own_link(self) -> None:
        post = self.sent_post(self.group_, param="home_ca_toronto_src-g9p9")
        HomeEntry.objects.create(telegram_user_id=1, start_param="home_ca_toronto_src-g9p9", source="src-g9p9", city="toronto")
        HomeEntry.objects.create(telegram_user_id=2, start_param="home_ca_toronto_src-g1p1", source="src-g1p1", city="toronto")
        item = post.checks.get(stage=4)
        item.status, item.claimed_at = S.CLAIMED, NOW
        item.save()
        self.assertEqual(results.apply(item, True, {"alive": True}, NOW), "kept")
        item.refresh_from_db()
        self.assertEqual(item.opens, 1)

    def test_deleted_stops_here_keeps_the_account_and_rereads_the_rules(self) -> None:
        post = self.sent_post(self.group_)
        self.assertEqual(self.check(post, 1, False), "deleted")
        self.assertEqual(self.state(), G.CHECKING)
        self.assertEqual(post.checks.filter(status=S.CANCELLED).count(), 3)
        reread = OutreachGroupAction.objects.get(group=self.group_, kind=K.READ)
        self.assertEqual((reread.text, reread.account, reread.status), (decide.REREAD, self.sara, S.PENDING))
        self.assertTrue(limits.group_block(self.group_, NOW + timedelta(days=30)))  # never posts in a CHECKING group
        far = NOW + timedelta(days=30)
        OutreachSettings.objects.filter(pk=1).update(groups_search_at=far)
        far = far  # a month on, weekly source work is due again, but never a post
        self.assertNotEqual(getattr(planner.next_task(self.saeid, far), "kind", None), K.POST)  # and never by another account

    def test_after_the_reread_rules_forbid_means_drop(self) -> None:
        self.assertEqual(decide.reread_done(self.group_, rules_forbid=True, admin_known=True, reason="no ads", now=NOW), "dropped")
        self.assertEqual(self.state(), G.DROPPED)

    def test_after_the_reread_no_admin_to_ask_means_drop(self) -> None:
        self.assertEqual(decide.reread_done(self.group_, rules_forbid=False, admin_known=False, reason="", now=NOW), "dropped")

    def test_after_the_reread_the_admin_is_asked_once_openly_as_chamedoon(self) -> None:
        post = self.sent_post(self.group_)
        self.check(post, 1, False)
        reread = OutreachGroupAction.objects.get(group=self.group_, kind=K.READ)
        reread.status, reread.claimed_at = S.CLAIMED, NOW
        reread.save()
        with model(GENERAL):
            self.assertEqual(results.apply(reread, True, READ_OK, NOW), "ask_admin")
        ask = OutreachGroupAction.objects.get(group=self.group_, kind=K.ASK_ADMIN)
        self.assertIn("چمدونِ خانه", ask.text)
        self.assertNotIn("چمدون خانه", ask.text)
        ask.status, ask.claimed_at = S.CLAIMED, NOW
        ask.save()
        self.assertEqual(results.apply(ask, True, {}, NOW), "asked")
        self.assertEqual(self.state(), G.ASKED_ADMIN)
        self.group_.refresh_from_db()
        self.assertEqual(self.group_.asked_admin_at, NOW)

    def test_the_reread_finding_the_rules_forbid_drops_without_asking(self) -> None:
        post = self.sent_post(self.group_)
        self.check(post, 1, False)
        reread = OutreachGroupAction.objects.get(group=self.group_, kind=K.READ)
        reread.status, reread.claimed_at = S.CLAIMED, NOW
        reread.save()
        with model(json.dumps({"kind": "general", "posting_ok": "no", "reason": "تبلیغ ممنوع است"})):
            self.assertEqual(results.apply(reread, True, READ_OK, NOW), "dropped")
        self.assertFalse(OutreachGroupAction.objects.filter(kind=K.ASK_ADMIN).exists())

    def test_a_second_deletion_after_asking_drops(self) -> None:
        self.act(self.group_, K.ASK_ADMIN, days=3)
        self.assertEqual(decide.reread_done(self.group_, rules_forbid=False, admin_known=True, reason="", now=NOW), "dropped")

    def test_the_admin_cannot_be_reached_drops(self) -> None:
        ask = self.claimed(self.group_, K.ASK_ADMIN, text="x")
        self.assertEqual(results.apply(ask, False, {"error": "privacy"}, NOW), "dropped")
        self.assertEqual(self.state(), G.DROPPED)

    def admin_reply(self, answer, decision, conditions=""):
        self.group_.state = G.ASKED_ADMIN
        self.group_.asked_admin_at = NOW - timedelta(days=1)
        self.group_.save()
        self.act(self.group_, K.ASK_ADMIN, text="please", days=1)
        check = self.claimed(self.group_, K.ADMIN_CHECK)
        with model(json.dumps({"decision": decision, "conditions": conditions})):
            return results.apply(check, True, {"answer": answer}, NOW)

    def test_admin_yes_makes_it_active_with_the_conditions_and_who(self) -> None:
        self.assertEqual(self.admin_reply("بله، هفته‌ای یکی", "yes", "هفته‌ای یک پیام"), "active")
        self.group_.refresh_from_db()
        self.assertEqual((self.group_.state, self.group_.conditions), (G.ACTIVE, "هفته‌ای یک پیام"))
        self.assertEqual(self.group_.events.first().actor, "admin-answer")

    def test_admin_no_drops(self) -> None:
        self.assertEqual(self.admin_reply("نه", "no"), "dropped")
        self.assertEqual(self.state(), G.DROPPED)

    def test_admin_unclear_keeps_waiting_and_never_counts_as_yes(self) -> None:
        self.assertEqual(self.admin_reply("چی؟ کی هستید؟", "unclear"), "waiting")
        self.assertEqual(self.state(), G.ASKED_ADMIN)

    def test_no_answer_at_all_keeps_waiting_then_7_days_drop_it(self) -> None:
        self.group_.state, self.group_.asked_admin_at = G.ASKED_ADMIN, NOW - timedelta(days=2)
        self.group_.save()
        check = self.claimed(self.group_, K.ADMIN_CHECK)
        self.assertEqual(results.apply(check, True, {"answer": ""}, NOW), "waiting")
        self.group_.asked_admin_at = NOW - timedelta(days=7, minutes=1)
        self.group_.save()
        self.assertEqual(decide.stale_admin_waits(NOW), 1)
        self.group_.refresh_from_db()
        self.assertEqual(self.group_.state, G.DROPPED)
        self.assertIn("7 days", self.group_.reason)

    def test_a_check_that_cannot_read_is_retried_in_an_hour_and_a_banned_one_drops(self) -> None:
        post = self.sent_post(self.group_)
        item = post.checks.get(stage=1)
        item.status, item.claimed_at = S.CLAIMED, NOW
        item.save()
        self.assertEqual(results.apply(item, False, {"error": "timeout"}, NOW), "retry")
        item.refresh_from_db()
        self.assertEqual((item.status, item.due_at), (S.PENDING, NOW + timedelta(hours=1)))
        item.status = S.CLAIMED
        item.save()
        self.assertEqual(results.apply(item, False, {"error": "banned"}, NOW), "dropped")
        self.assertEqual(self.state(), G.DROPPED)

    def test_every_state_change_stores_reason_actor_and_what_it_saw(self) -> None:
        post = self.sent_post(self.group_)
        self.check(post, 4, True, opens=4)
        events = list(OutreachGroupEvent.objects.filter(group=self.group_).order_by("id"))
        self.assertEqual([event.to_state for event in events], [G.TRIAL, G.ACTIVE])
        for event in events:
            self.assertTrue(event.reason and event.actor)
        self.assertTrue(events[-1].seen)


class StopSwitchTests(Base):
    def delete_one(self, now=NOW):
        group = self.group()
        post = self.sent_post(group)
        decide.check_done(post.checks.get(stage=1), alive=False, opens=0, now=now)
        return group, post

    def test_two_deletions_do_not_stop_everything_three_do(self) -> None:
        self.delete_one()
        self.delete_one()
        self.assertEqual(OutreachSettings.load().groups_paused_until, None)
        self.assertEqual(limits.settings_block(NOW), "")
        pending = OutreachGroupAction.objects.create(group=self.group(), account=self.sara, kind=K.REPLY, text="x")
        self.delete_one()
        row = OutreachSettings.load()
        self.assertEqual(row.groups_paused_until, NOW + timedelta(days=7))
        self.assertEqual(limits.settings_block(NOW), "stopped_3_deleted")
        pending.refresh_from_db()
        self.assertEqual(pending.status, S.CANCELLED)
        self.assertTrue(OutreachHealthEvent.objects.filter(key="groups_stopped").exists())

    def test_deletions_older_than_7_days_do_not_count(self) -> None:
        old = NOW - timedelta(days=9)
        self.delete_one(now=old)
        self.delete_one(now=old)
        self.delete_one()
        self.assertIsNone(OutreachSettings.load().groups_paused_until)

    def test_after_the_stop_one_trial_post_goes_first_and_must_survive_24_hours(self) -> None:
        for _ in range(3):
            self.delete_one()
        later = NOW + timedelta(days=8)
        self.assertEqual(limits.settings_block(later), "")
        self.event(self.sara, "SPAMBOT", "free of any limits", days=-7.5)  # clean check on the restart day
        self.assertEqual(limits.restart_block(later), "")  # the trial post may go
        group = self.group(state=G.ACTIVE)
        trial = self.act(group, K.POST, status=S.CLAIMED, days=-8)  # sent at `later`
        OutreachGroupAction.objects.filter(pk=trial.pk).update(created_at=later)
        self.assertEqual(limits.restart_block(later + timedelta(hours=3)), "restart_trial_waits")
        other = self.group(state=G.ACTIVE)
        self.assertEqual(planner._gate(self.sara, OutreachGroupAction(group=other, account=self.sara, kind=K.POST), later + timedelta(hours=3)), "restart")
        OutreachGroupAction.objects.create(group=group, account=self.sara, kind=K.CHECK, parent=trial, stage=3, status=S.DONE, alive=True)
        self.assertEqual(limits.restart_block(later + timedelta(days=2)), "")

    def test_a_deleted_trial_post_stops_everything_again(self) -> None:
        for _ in range(3):
            self.delete_one()
        later = NOW + timedelta(days=8)
        group = self.group(state=G.ACTIVE)
        trial = self.claimed(group, K.POST, start_param="p")
        decide.post_done(group, trial, 77, later)
        OutreachGroupAction.objects.filter(pk=trial.pk).update(created_at=later)
        decide.check_done(trial.checks.get(stage=1), alive=False, opens=0, now=later + timedelta(minutes=11))
        self.assertEqual(OutreachSettings.load().groups_paused_until, later + timedelta(minutes=11) + timedelta(days=7))

    def test_master_switch_off_stops_everything(self) -> None:
        group = self.group()
        OutreachGroupAction.objects.create(group=group, account=self.sara, kind=K.REPLY, text="x", due_at=NOW - timedelta(minutes=1))
        OutreachSettings.objects.filter(pk=1).update(groups_enabled=False)
        self.assertIsNone(planner.next_task(self.sara, NOW))

    def test_a_stopped_group_gets_nothing(self) -> None:
        group = self.group(stopped=True)
        OutreachGroupAction.objects.create(group=group, account=self.sara, kind=K.REPLY, text="x", due_at=NOW - timedelta(minutes=1))
        task = planner.next_task(self.sara, NOW)
        self.assertTrue(task is None or task.kind != K.REPLY)


@override_settings(OUTREACH_SERVICE_SECRET=SECRET)
class EndpointTests(Base):
    def post(self, name, body, args=(), secret=SECRET):
        headers = {"HTTP_X_OUTREACH_SECRET": secret} if secret else {}
        return self.client.post(reverse(name, args=args), body, content_type="application/json", **headers)

    def test_the_secret_is_required(self) -> None:
        self.assertEqual(self.post("outreach-group-next", {"account": "sara"}, secret="").status_code, 403)
        self.assertEqual(self.post("outreach-group-next", {"account": "sara"}, secret="wrong").status_code, 403)

    def test_next_hands_out_the_search_then_the_result_is_applied_once(self) -> None:
        OutreachSettings.objects.filter(pk=1).update(groups_search_at=None)
        task = self.post("outreach-group-next", {"account": "sara"}).json()["task"]
        self.assertEqual(task["kind"], "search")
        self.assertIn("Toronto", task["text"])
        found = {"found": [{"username": "tor_irani", "title": "ایرانیان تورنتو", "members": 800, "msgs_24h": 40}]}
        first = self.post("outreach-group-result", {"ok": True, "data": found}, args=(task["id"],)).json()
        self.assertEqual(first["outcome"], "found_1")
        second = self.post("outreach-group-result", {"ok": True, "data": found}, args=(task["id"],)).json()
        self.assertEqual(second["outcome"], "ignored")
        self.assertEqual(OutreachGroup.objects.filter(username="tor_irani").count(), 1)

    def test_unknown_account_gets_nothing_and_unknown_task_is_404(self) -> None:
        self.assertEqual(self.post("outreach-group-next", {"account": "nobody"}).json(), {"task": None})
        self.assertEqual(self.post("outreach-group-result", {"ok": True}, args=(99999,)).status_code, 404)

    def test_error_text_is_passed_to_the_decision(self) -> None:
        group = self.group(state=G.CHECKING, joined_days=None, account=self.sara)
        action = self.claimed(group, K.JOIN)
        body = self.post("outreach-group-result", {"ok": False, "error": "request_sent"}, args=(action.pk,)).json()
        self.assertEqual(body["outcome"], "dropped")

    def test_monis_gets_nothing(self) -> None:
        OutreachSettings.objects.filter(pk=1).update(groups_search_at=None)
        self.assertEqual(self.post("outreach-group-next", {"account": "monis"}).json(), {"task": None})


class AdminTests(Base):
    def setUp(self) -> None:
        super().setUp()
        self.user = get_user_model().objects.create_superuser("ops", "ops@example.com", "pw")
        self.client.force_login(self.user)
        self.group_ = self.group(state=G.ACTIVE)

    def run_action(self, name):
        return self.client.post(
            reverse("admin:outreach_outreachgroup_changelist"), {"action": name, "_selected_action": [self.group_.pk]}, follow=True
        )

    def test_list_and_detail_open_and_there_is_no_add_or_delete(self) -> None:
        self.assertEqual(self.client.get(reverse("admin:outreach_outreachgroup_changelist")).status_code, 200)
        self.assertEqual(self.client.get(reverse("admin:outreach_outreachgroup_change", args=[self.group_.pk])).status_code, 200)
        self.assertEqual(self.client.get(reverse("admin:outreach_outreachgroup_add")).status_code, 403)
        self.assertEqual(self.client.get(reverse("admin:outreach_outreachgroup_delete", args=[self.group_.pk])).status_code, 403)

    def test_stop_allow_drop_write_who_and_why(self) -> None:
        self.run_action("stop_groups")
        self.group_.refresh_from_db()
        self.assertTrue(self.group_.stopped)
        self.assertEqual(self.group_.events.latest("id").actor, "ops")
        self.run_action("allow_groups")
        self.group_.refresh_from_db()
        self.assertFalse(self.group_.stopped)
        self.run_action("drop_groups")
        self.group_.refresh_from_db()
        self.assertEqual(self.group_.state, G.DROPPED)
        event = self.group_.events.latest("id")
        self.assertEqual((event.actor, event.to_state), ("ops", G.DROPPED))
        self.assertIn("ops", event.reason)

    def test_stopping_cancels_waiting_work(self) -> None:
        waiting = OutreachGroupAction.objects.create(group=self.group_, account=self.sara, kind=K.REPLY, text="x")
        self.run_action("stop_groups")
        waiting.refresh_from_db()
        self.assertEqual(waiting.status, S.CANCELLED)

    def test_settings_page_has_the_global_switch(self) -> None:
        page = self.client.get(reverse("admin:outreach_outreachsettings_change", args=[1]))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "groups_enabled")
