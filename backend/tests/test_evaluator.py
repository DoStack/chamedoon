"""Agent evaluator: KPI SQL runs, judge budget and parsing, the 80% agreement gate, A/B apply and rollback, stop rule, console actions, grant migration."""

import importlib
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest import mock

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase
from django.utils import timezone

from evaluator import changes, judge, kpis, run, telegram
from evaluator.models import AGENTS, Change, JudgeScore, Label, Scorecard, Spend
from outreach import console
from outreach.models import OutreachSettings

grant_migration = importlib.import_module("evaluator.migrations.0002_pulse_ro_evaluator")


class _Editor:
    connection = connection


def _result(text, ok=True, usage=(1000, 200)):
    return SimpleNamespace(ok=ok, text=text, error="" if ok else "boom", raw={"usage": {"prompt_tokens": usage[0], "completion_tokens": usage[1]}})


class KpiTests(TestCase):
    def test_every_collector_runs_on_an_empty_database(self):
        now = timezone.now()
        for agent in AGENTS:
            out = kpis.collect(agent, now - timedelta(days=7), now)
            self.assertTrue("kpis" in out or "na" in out, agent)

    def test_scorecards_one_row_per_agent_and_rerun_overwrites(self):
        run.scorecards()
        run.scorecards()
        self.assertEqual(Scorecard.objects.count(), len(AGENTS))

    def test_week_is_a_toronto_monday(self):
        self.assertEqual(run.week_key(timezone.now()).weekday(), 0)


class JudgeTests(TestCase):
    week = run.week_key(timezone.now())

    def _score(self, ref, values, agent="dm"):
        return JudgeScore.objects.create(agent=agent, week_start=self.week, ref=ref, text="t", scores={"a": values, "b": values})

    def test_budget_cap_stops_judging(self):
        with self.settings(EVALUATOR_WEEKLY_USD=1):
            self.assertTrue(judge.within_budget(self.week))
            Spend.objects.create(week_start=self.week, purpose="judge", usd=Decimal("1.0000"))
            self.assertFalse(judge.within_budget(self.week))

    def test_record_prices_tokens(self):
        usd = judge.record(self.week, "judge", _result("{}", usage=(1_000_000, 100_000)))
        self.assertEqual(usd, Decimal("4.5"))
        self.assertEqual(Spend.objects.get().tokens_in, 1_000_000)

    def test_parse_accepts_json_inside_fences_and_rejects_garbage(self):
        self.assertIsNotNone(judge._parse('```json\n{"scores": {"x": 4}, "reasons": {"x": "ok"}}\n```'))
        self.assertIsNone(judge._parse("no json here"))

    def test_agreement_gate_needs_20_labels_and_80_percent(self):
        for i in range(20):
            score = self._score(f"r{i}", 5 if i < 17 else 1)
            Label.objects.create(score=score, agent="dm", verdict="good" if i < 16 else "bad")
        # 17 judged good, 3 judged bad; labels good x16, bad x4: agree on 16 good + 3 bad = 19 of 20.
        info = judge.agreement("dm")
        self.assertEqual(info["labeled"], 20)
        self.assertTrue(info["trusted"])
        Label.objects.filter(agent="dm").update(verdict="bad")
        self.assertFalse(judge.is_trusted("dm"))

    def test_few_labels_never_trusted(self):
        Label.objects.create(score=self._score("r", 5), agent="dm", verdict="good")
        self.assertFalse(judge.is_trusted("dm"))

    def test_sample_queries_run_for_every_judged_agent(self):
        now = timezone.now()
        for agent in judge.RUBRICS:
            self.assertEqual(judge.sample_items(agent, now - timedelta(days=7), now), [])

    def test_model_failure_degrades_without_raising(self):
        with mock.patch.object(judge, "sample_items", return_value=[("1", "salam")]), mock.patch("ai.openrouter.complete", return_value=_result("", ok=False)):
            out = judge.judge_agent("dm", self.week, timezone.now(), timezone.now())
        self.assertEqual(out.get("scored", 0), 0)
        self.assertEqual(JudgeScore.objects.count(), 0)


class ChangeTests(TestCase):
    def setUp(self):
        self.week = run.week_key(timezone.now())
        self.row = OutreachSettings.load()
        self.row.groups_keywords = {"Montreal": ["اجاره مونترال"]}
        self.row.save()
        self.user = get_user_model().objects.create_superuser("root", "r@x.test", "pw")

    def _change(self):
        return Change.objects.create(
            agent="group_scout", week_start=self.week, kind="scout_keywords", title="more queries", main_kpi="found_to_active_pct",
            payload={"city": "Montreal", "add": ["خوابگاه مونترال"], "remove": []},
        )

    def test_apply_then_rollback_restores_the_matrix(self):
        change = self._change()
        changes.apply_change(change)
        self.row.refresh_from_db()
        self.assertIn("خوابگاه مونترال", self.row.groups_keywords["Montreal"])
        change.refresh_from_db()
        self.assertEqual(change.status, Change.RUNNING)
        changes.rollback(change, "test")
        self.row.refresh_from_db()
        self.assertEqual(self.row.groups_keywords["Montreal"], ["اجاره مونترال"])
        change.refresh_from_db()
        self.assertEqual(change.status, Change.ROLLED_BACK)

    def test_small_sample_rolls_back(self):
        change = self._change()
        changes.apply_change(change)
        change.refresh_from_db()
        self.assertEqual(changes.conclude(change), "rolled_back")
        self.row.refresh_from_db()
        self.assertEqual(self.row.groups_keywords["Montreal"], ["اجاره مونترال"])

    def test_peer_flood_stop_rule_rolls_back(self):
        from outreach.models import OutreachAccount, OutreachAccountEvent

        change = self._change()
        changes.apply_change(change)
        account = OutreachAccount.objects.create(name="a1")
        OutreachAccountEvent.objects.create(account=account, code="PEER_FLOOD", detail="x")
        self.assertEqual(changes.tick()["stopped"], 1)
        change.refresh_from_db()
        self.assertEqual(change.status, Change.ROLLED_BACK)

    def test_stop_all(self):
        changes.apply_change(self._change())
        self.assertEqual(changes.stop_all(), 1)
        self.assertEqual(Change.objects.filter(status=Change.RUNNING).count(), 0)

    def test_never_list_and_bad_payload_become_proposals_only(self):
        Scorecard.objects.create(agent="dm", week_start=self.week, kpis={"reply_rate": 1}, main_kpi="reply_rate")
        Scorecard.objects.create(agent="group_scout", week_start=self.week, kpis={"found_to_active_pct": 1}, main_kpi="found_to_active_pct")
        reply = (
            '[{"agent": "dm", "kind": "proposal", "title": "raise the daily cap", "why": "w", "expected": "e", "payload": {}},'
            ' {"agent": "group_scout", "kind": "scout_keywords", "title": "x", "why": "w", "expected": "e", "payload": {"city": "Montreal", "add": [], "remove": []}}]'
        )
        with mock.patch("ai.openrouter.complete", return_value=_result(reply)):
            made = changes.propose(self.week)
        self.assertEqual(made["proposed"], 2)
        self.assertEqual(Change.objects.filter(status=Change.PROPOSAL_ONLY).count(), 2)
        self.assertEqual(changes.apply_pending(self.week), [])

    def test_valid_scout_change_is_proposed_and_started(self):
        Scorecard.objects.create(agent="group_scout", week_start=self.week, kpis={"found_to_active_pct": 1}, main_kpi="found_to_active_pct")
        reply = '[{"agent": "group_scout", "kind": "scout_keywords", "title": "add a query", "why": "few active", "expected": "found to active up", "payload": {"city": "Montreal", "add": ["اتاق مونترال"], "remove": []}}]'
        with mock.patch("ai.openrouter.complete", return_value=_result(reply)):
            changes.propose(self.week)
        started = changes.apply_pending(self.week)
        self.assertEqual(len(started), 1)
        self.assertEqual(Change.objects.get().status, Change.RUNNING)

    def test_one_change_per_agent_per_week(self):
        Scorecard.objects.create(agent="group_scout", week_start=self.week, kpis={}, main_kpi="found_to_active_pct")
        self._change()
        reply = '[{"agent": "group_scout", "kind": "proposal", "title": "another", "why": "", "expected": "", "payload": {}}]'
        with mock.patch("ai.openrouter.complete", return_value=_result(reply)):
            changes.propose(self.week)
        self.assertEqual(Change.objects.filter(agent="group_scout").count(), 1)

    def test_budget_hit_means_report_only(self):
        with self.settings(EVALUATOR_WEEKLY_USD=1):
            Spend.objects.create(week_start=self.week, purpose="judge", usd=Decimal("2"))
            with mock.patch("ai.openrouter.complete") as call:
                out = changes.propose(self.week)
        call.assert_not_called()
        self.assertIn("budget", out["skipped"])


class ConsoleAndReportTests(TestCase):
    def setUp(self):
        self.admin = get_user_model().objects.create_superuser("root", "r@x.test", "pw")
        self.week = run.week_key(timezone.now())

    def test_label_action_and_change_of_mind(self):
        score = JudgeScore.objects.create(agent="dm", week_start=self.week, ref="1", text="t", scores={"a": 5})
        self.assertEqual(console.run(self.admin, "eval_label", str(score.pk), {"value": "good"}).changed, 1)
        self.assertEqual(console.run(self.admin, "eval_label", str(score.pk), {"value": "good"}).changed, 0)
        self.assertEqual(console.run(self.admin, "eval_label", str(score.pk), {"value": "bad"}).changed, 1)
        self.assertEqual(Label.objects.get().verdict, "bad")
        with self.assertRaises(console.ConsoleError):
            console.run(self.admin, "eval_label", str(score.pk), {"value": "meh"})

    def test_label_needs_permission(self):
        plain = get_user_model().objects.create_user("p", "p@x.test", "pw", is_staff=True)
        with self.assertRaises(console.ConsoleError):
            console.run(plain, "eval_label", "1", {"value": "good"})

    def test_stop_action(self):
        change = Change.objects.create(agent="source_scout", week_start=self.week, kind="source_off", title="t", status=Change.PROPOSED)
        self.assertEqual(console.run(self.admin, "eval_stop", str(change.pk), {}).changed, 0)
        self.assertEqual(console.run(self.admin, "eval_stop", "all", {}).changed, 0)

    def test_telegram_text_is_persian_and_short(self):
        run.scorecards()
        body = telegram.text(self.week)
        self.assertIn("گزارش هفتگی", body)
        self.assertLess(len(body.splitlines()), 20)

    def test_grant_migration_is_a_noop_without_the_role(self):
        grant_migration.grant(None, _Editor())
        grant_migration.revoke(None, _Editor())

    def test_run_week_without_model_still_saves_scorecards(self):
        with mock.patch("ai.openrouter.complete", return_value=_result("", ok=False)):
            out = run.run_week()
        self.assertEqual(out["cards"], len(AGENTS))
        self.assertEqual(Scorecard.objects.count(), len(AGENTS))


class ActivityKpiTests(TestCase):
    def test_instagram_and_host_health_read_agent_events(self):
        from activity.models import AgentEvent

        now = timezone.now()
        s, e = now - timedelta(days=1), now + timedelta(days=1)
        self.assertIn("na", kpis.instagram(s, e))
        self.assertIn("na", kpis.host_health(s, e))
        AgentEvent.objects.create(ts=now, agent="instagram", action="reel", outcome="published", ext_id="a")
        AgentEvent.objects.create(ts=now, agent="instagram", action="plan", outcome="ok", ext_id="b")
        AgentEvent.objects.create(ts=now, agent="host_health", action="alert", outcome="alert", metrics={"disk": 91}, ext_id="c")
        AgentEvent.objects.create(ts=now, agent="host_health", action="recovered", outcome="recovered", metrics={"disk": 70}, ext_id="d")
        ig = kpis.instagram(s, e)
        self.assertEqual((ig["main"], ig["kpis"]["posts_published"], ig["kpis"]["plans"]), ("posts_published", 1, 1))
        hh = kpis.host_health(s, e)
        self.assertEqual((hh["kpis"]["alerts"], hh["kpis"]["max_disk_pct"]), (1, 91))
        self.assertLess(hh["kpis"]["calm_pct"], 100)
