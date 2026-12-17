"""Autopilot PR 1a (hub AUTOPILOT-BUILD-BRIEF-2026-12-17, item e): chats that waited, with the texts people sent."""

from __future__ import annotations

from datetime import timedelta

from django.utils import timezone

from home.models import HomeListing, ListingStatus
from outreach import agent
from outreach.models import ConversationState, OutreachInlineCard, OutreachTurn, TurnDirection, TurnStatus
from outreach.models import OutreachConversation
from tests.test_outreach_agent import model_says
from tests.test_outreach_v2 import V2Case
from tests.test_outreach_housing import POSTER_ID


class UnknownQuestionTests(V2Case):
    def test_unknown_question_gets_an_honest_line_not_silence(self) -> None:
        self.reply("بله موجوده", intent="available")
        text = self.reply("مرسی، میشه ویرایشش کرد؟", intent="other")
        self.assertIsNotNone(text)
        self.assertIn("دقیق نمی‌دونم", text)
        last_in = OutreachTurn.objects.filter(direction=TurnDirection.IN).order_by("-pk").first()
        self.assertEqual(last_in.action, "unknown_question")
        self.assertNotIn("blocked", last_in.action_detail)

    def test_a_second_unknown_question_gets_the_short_line(self) -> None:
        self.reply("بله موجوده", intent="available")
        self.reply("میشه ویرایشش کرد؟", intent="other")
        text = self.reply("پس چطور حذفش کنم؟", intent="other")
        self.assertIsNotNone(text)
        self.assertIn("این یکی رو هم", text)

    def test_seeker_asks_how_to_reach_the_owners(self) -> None:
        # chat 203: «چطور باید ارتباط بگیرم با صاحبانشون»
        self.seeker_chat()
        text = self.reply("چطور باید ارتباط بگیرم با صاحبانشون", intent="other")
        self.assertIsNotNone(text)
        self.assertIn("دکمه", text)

    def test_what_if_i_do_not_start_the_bot(self) -> None:
        # chat 203: «اگر استارت نکنم انجام نمیشه درسته ؟؟»
        self.seeker_chat()
        text = self.reply("اگر استارت نکنم انجام نمیشه درسته ؟؟", intent="other")
        self.assertIsNotNone(text)
        self.assertIn("لازم نیست", text)


class SeekerPhotoTests(V2Case):
    def test_a_photo_from_a_home_seeker_is_not_an_ad_photo(self) -> None:
        # chats 202 and 117 were told «به آگهی‌تون اضافه‌ش می‌کنم»
        self.seeker_chat()
        HomeListing.objects.filter(pk=self.ad.pk).update(status=ListingStatus.EXPIRED)  # a seeker has no ad of their own
        agent.record_inbound("niloofar", POSTER_ID, "sara_b", 77, "", True)
        OutreachTurn.objects.filter(direction=TurnDirection.IN).update(reply_due_at=timezone.now() - timedelta(seconds=1))
        with model_says(intent="photo"):
            handed = self.answer(with_intro=True)
        text = handed["text"] if handed else None
        self.assertIsNotNone(text)
        self.assertNotIn("اضافه‌ش می‌کنم", text)
        self.assertIn("آگهی‌ای از شما", text)


class BudgetRangeTests(V2Case):
    def test_range_parser(self) -> None:
        self.assertEqual(agent.budget_range("بودجه بین ۴۰۰ تا ۶۰۰ یورو"), (400, 600))
        self.assertEqual(agent.budget_range("400-600"), (400, 600))
        self.assertEqual(agent.budget_range("بین ۴۰۰ و ۶۰۰"), (400, 600))
        self.assertEqual(agent.budget_range("عرض کردن ۴۰۰ تا ۶۰۰"), (400, 600))
        self.assertIsNone(agent.budget_range("تا ۶۰۰ یورو"))
        self.assertIsNone(agent.budget_range("ساعت ۱۰ تا ۱۲"))

    def test_range_is_read_as_the_top(self) -> None:
        # chat 184: «بودجه بین ۴۰۰ تا ۶۰۰ یورو» was answered «زیر ۴۰۰»
        self.seeker_chat()
        self.offers([450, 550])
        text = self.reply("بودجه بین ۴۰۰ تا ۶۰۰ یورو", intent="budget", budget=400)
        self.assertIsNotNone(text)
        self.assertNotIn("زیر ۴۰۰", text)
        self.assertIn("۶۰۰", text)


class InlineCardIsNotAPersonTests(V2Case):
    def setUp(self) -> None:
        super().setUp()
        self.say("سلام", 1)
        self.conversation = OutreachConversation.objects.get()

    def test_inline_card_does_not_hand_the_chat_to_a_human(self) -> None:
        # chat 203: our own card was stored as a hand-written line and flipped the chat to `human`
        turn = agent.record_outbound(self.account.name, self.conversation.telegram_user_id, 7001, "۳ آگهی تازه", via_bot=True)
        self.assertEqual(turn.action, agent.INLINE_CARD_ACTION)
        self.assertFalse(agent.human_last(self.conversation))

    def test_card_known_by_id_is_not_a_person_either(self) -> None:
        card = OutreachInlineCard.objects.create(conversation=self.conversation, account=self.account, kind="matches", token="t1", telegram_message_id=7002)
        turn = agent.record_outbound(self.account.name, self.conversation.telegram_user_id, card.telegram_message_id, "۳ آگهی تازه")
        self.assertEqual(turn.action, agent.INLINE_CARD_ACTION)

    def test_card_stored_as_by_person_before_the_id_was_known_is_ignored(self) -> None:
        turn = agent.record_outbound(self.account.name, self.conversation.telegram_user_id, 7003, "۳ آگهی تازه")
        self.assertEqual(turn.action, "by_person")
        OutreachInlineCard.objects.create(conversation=self.conversation, account=self.account, kind="matches", token="t2", telegram_message_id=7003)
        self.assertFalse(agent.human_last(self.conversation))
        self.assertFalse(agent.hand_written(self.conversation, timezone.now() + timedelta(minutes=10)))

    def test_a_real_hand_written_line_still_counts(self) -> None:
        agent.record_outbound(self.account.name, self.conversation.telegram_user_id, 7004, "سلام، خودم هستم")
        self.assertTrue(agent.human_last(self.conversation))


class TakeBackTests(V2Case):
    def setUp(self) -> None:
        super().setUp()
        self.say("سلام", 1)
        self.conversation = OutreachConversation.objects.get()
        OutreachTurn.objects.all().delete()

    def waiting(self, text: str, **fields) -> OutreachTurn:
        self.say(text, 5)
        turn = OutreachTurn.objects.filter(direction=TurnDirection.IN).order_by("-pk").first()
        OutreachTurn.objects.filter(pk=turn.pk).update(created_at=timezone.now() - timedelta(hours=3), **fields)
        turn.refresh_from_db()
        return turn

    def test_human_chat_with_no_person_for_two_hours_goes_back_to_the_agent(self) -> None:
        turn = self.waiting("چطور ارتباط بگیرم؟")
        self.conversation.state = ConversationState.HUMAN
        self.conversation.save()
        self.assertEqual(agent.reopen_waiting(self.account.name, timezone.now()), 1)
        self.conversation.refresh_from_db()
        turn.refresh_from_db()
        self.assertEqual(self.conversation.state, ConversationState.OPEN)
        self.assertEqual(turn.status, TurnStatus.PENDING)
        self.assertLessEqual(turn.reply_due_at, timezone.now())

    def test_a_person_who_wrote_after_it_keeps_the_chat(self) -> None:
        self.waiting("چطور ارتباط بگیرم؟")
        self.conversation.state = ConversationState.HUMAN
        self.conversation.save()
        agent.record_outbound(self.account.name, self.conversation.telegram_user_id, 7005, "الان جواب می‌دم", now=timezone.now() - timedelta(hours=1))
        self.assertEqual(agent.reopen_waiting(self.account.name, timezone.now()), 0)
        self.conversation.refresh_from_db()
        self.assertEqual(self.conversation.state, ConversationState.HUMAN)

    def test_a_question_held_in_silence_is_answered_once_more(self) -> None:
        # chat 199: the old guard held the question for good
        turn = self.waiting("قیمتش نسبت به فیسبوک گرون نیست؟", status=TurnStatus.DONE, action="uncovered", action_detail={"blocked": "uncovered_question", "question": "x"})
        self.assertEqual(agent.reopen_waiting(self.account.name, timezone.now()), 1)
        turn.refresh_from_db()
        self.assertEqual(turn.status, TurnStatus.PENDING)
        self.assertTrue(turn.action_detail.get("retried"))
        # only once: if it is held again nothing puts it back a second time
        OutreachTurn.objects.filter(pk=turn.pk).update(status=TurnStatus.DONE, action_detail={**turn.action_detail, "blocked": "uncovered_question"})
        self.assertEqual(agent.reopen_waiting(self.account.name, timezone.now()), 0)
