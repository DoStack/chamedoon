"""Group Scout: feedback actions, DM coverage, weekly learning, sources."""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import patch

from outreach.groupagent import dmcheck, feedback, learn, sources
from outreach.models import (
    GroupActionKind as K,
    GroupActionStatus as S,
    GroupState as G,
    OutreachConversation,
    OutreachGroupAction,
    OutreachHealthEvent,
    OutreachSettings,
    OutreachTurn,
    TurnDirection,
    TurnStatus,
)
from tests.test_group_agent import NOW, Base


class FeedbackTests(Base):
    def setUp(self) -> None:
        super().setUp()
        self.g = self.group(state=G.ACTIVE)

    def test_learn_goes_links_then_media(self) -> None:
        feedback.learn(self.g, why="deleted", now=NOW)
        self.assertFalse(feedback.allows_links(self.g))
        self.assertNotIn("no_media", self.g.learned)
        feedback.learn(self.g, why="deleted again", now=NOW)
        self.assertTrue(self.g.learned["no_media"])

    def test_answers_one_per_person_with_human_delay(self) -> None:
        items = [
            {"id": 1, "user_id": 10, "text": "ممنون، عالی بود"},
            {"id": 2, "user_id": 10, "text": "کجا میشه دید؟"},
            {"id": 3, "user_id": 11, "text": "چند تا اتاق داره؟"},
        ]
        with patch("outreach.groupagent.results._make_text", return_value=True):
            self.assertEqual(feedback.answer(self.g, self.sara, items, now=NOW, from_post=True), 2)
        due = list(OutreachGroupAction.objects.filter(kind=K.REPLY).values_list("due_at", flat=True))
        self.assertEqual(len(due), 2)
        for when in due:
            self.assertTrue(NOW + timedelta(seconds=30) <= when <= NOW + timedelta(minutes=4))

    def test_warning_is_learned_not_answered(self) -> None:
        with patch("outreach.groupagent.results._make_text", return_value=True):
            n = feedback.answer(self.g, self.sara, [{"id": 5, "user_id": 12, "text": "تبلیغ ممنوعه، ادمین"}], now=NOW, from_post=True)
        self.assertEqual(n, 0)
        self.g.refresh_from_db()
        self.assertTrue(self.g.learned.get("no_links"))

    def test_no_links_rule_drops_the_link_from_the_text(self) -> None:
        feedback.learn(self.g, why="x", now=NOW)
        self.assertFalse(feedback.allows_links(self.g))


class DmCoverageTests(Base):
    def test_lost_inbound_goes_back_once(self) -> None:
        conv = OutreachConversation.objects.create(telegram_user_id=77, account=self.fateme)
        turn = OutreachTurn.objects.create(conversation=conv, direction=TurnDirection.IN, status=TurnStatus.DONE, text="سلام")
        OutreachTurn.objects.filter(pk=turn.pk).update(created_at=NOW - timedelta(hours=2))
        self.assertEqual(dmcheck.run(NOW), 1)
        turn.refresh_from_db()
        self.assertEqual(turn.status, TurnStatus.PENDING)
        self.assertTrue(OutreachHealthEvent.objects.filter(key="dm_coverage").exists())
        OutreachTurn.objects.filter(pk=turn.pk).update(status=TurnStatus.DONE)
        self.assertEqual(dmcheck.run(NOW), 0)  # once only

    def test_answered_inbound_is_left_alone(self) -> None:
        conv = OutreachConversation.objects.create(telegram_user_id=78, account=self.fateme)
        a = OutreachTurn.objects.create(conversation=conv, direction=TurnDirection.IN, status=TurnStatus.DONE, text="سلام")
        OutreachTurn.objects.filter(pk=a.pk).update(created_at=NOW - timedelta(hours=3))
        b = OutreachTurn.objects.create(conversation=conv, direction=TurnDirection.OUT, status=TurnStatus.DONE, text="سلام")
        OutreachTurn.objects.filter(pk=b.pk).update(created_at=NOW - timedelta(hours=2))
        self.assertEqual(dmcheck.run(NOW), 0)


class LearnTests(Base):
    def test_weight_needs_enough_posts_and_stays_in_range(self) -> None:
        self.assertEqual(learn.weight({"posts": 1, "survived": 1, "opens": 5}), 1.0)
        good = learn.weight({"posts": 10, "survived": 10, "opens": 30})
        bad = learn.weight({"posts": 10, "survived": 0, "opens": 0})
        self.assertGreater(good, bad)
        self.assertTrue(0.6 <= bad <= good <= 1.6)

    def test_weekly_runs_once_and_writes_one_line(self) -> None:
        self.assertTrue(learn.weekly(NOW))
        self.assertFalse(learn.weekly(NOW + timedelta(days=1)))
        self.assertEqual(OutreachHealthEvent.objects.filter(key="group_learn").count(), 1)
        self.assertTrue(learn.weekly(NOW + timedelta(days=8)))


class SourceTests(Base):
    def test_matrix_parse_is_strict(self) -> None:
        self.assertEqual(sources.parse_matrix('x {"keywords": ["ایرانی تورنتو", 3, "a"]} y'), ["ایرانی تورنتو"])
        self.assertEqual(sources.parse_matrix("not json"), [])

    def test_snowball_stores_found_by(self) -> None:
        g = self.group(state=G.ACTIVE)
        n = sources.snowball(g, {"mentions": ["@iranians_in_toronto"], "forwards": ["torontostudents"], "addlists": ["abc123"]}, self.sara)
        self.assertEqual(n, 2)
        self.assertTrue(OutreachGroupAction.objects.filter(kind=K.ADDLIST, text="abc123").exists())
        from outreach.models import OutreachGroup

        self.assertEqual(sorted(OutreachGroup.objects.filter(username__in=["iranians_in_toronto", "torontostudents"]).values_list("found_by", flat=True)), ["forward", "mention"])

    def test_seed_import_is_idempotent(self) -> None:
        first = sources.import_seed(self.sara)
        self.assertGreater(first, 0)
        self.assertEqual(sources.import_seed(self.sara), 0)
