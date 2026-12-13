"""Outreach fix 2026-12-13 (hub OUTREACH-FIX-2026-12-10, items a-f), tested with the texts people really sent."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from django.test import override_settings
from django.utils import timezone

from home import inline_buttons
from home.models import HomeListingStat, StatKind
from outreach import agent, v2
from outreach.models import OutreachAccount, OutreachKind, OutreachMessage, OutreachStatus, OutreachTurn
from outreach.services import toronto_share_wait
from tests.test_outreach_agent import model_says
from tests.test_outreach_inline import InlineTestCase
from tests.test_outreach_v2 import URL, V2Case, agent_sent
from users.models import BotKind, BotStart, User


def held() -> bool:
    return OutreachTurn.objects.filter(action_detail__blocked="uncovered_question").exists()


class ThanksAreNotQuestionsTests(V2Case):
    def test_thanks_after_answers_gets_a_warm_line(self) -> None:
        self.reply("بله موجوده", intent="available")
        text = self.reply("ممنونم عزیزم", intent="thanks")
        self.assertIn("خواهش می‌کنم", text)
        self.assertFalse(held())

    def test_how_are_you_with_thanks_is_not_held(self) -> None:
        # #c160
        self.seeker_chat()
        text = self.reply("سلام عزیزم خوبید؟\nنه من دنبال خونه نیستم\nمن دنبال همخونه هستم، و یک اتاق دارم واسه اجاره\nممنونم عزیزم", intent="wrong_kind")
        self.assertIsNotNone(text)
        self.assertFalse(held())

    def test_how_are_you_is_not_a_question(self) -> None:
        self.assertFalse(agent.asks("سلام عزیزم خوبید؟"))
        self.assertFalse(agent.asks("سلام، حالتون چطوره؟"))
        self.assertTrue(agent.asks("سلام خوبید؟ میشه ویرایشش کرد؟"))

    def test_thanks_i_will_send_it(self) -> None:
        # #c167
        self.reply("بله موجوده", intent="available")
        self.assertIsNotNone(self.reply("مرسی عزیزم حتما می فرستم", intent="other"))
        self.assertFalse(held())


class CannotFindTests(V2Case):
    def assert_own_link(self, text: str | None) -> None:
        self.assertIsNotNone(text)
        self.assertEqual(len(URL.findall(text)), 1, text)
        self.assertIn("startapp=", text)
        self.assertFalse(held())

    def test_i_do_not_see_it_sends_the_ad_link_again(self) -> None:
        # #c170 and #c126: the link was already sent once, it goes again.
        self.reply("بله موجوده", intent="available")
        first = self.reply("نمیبینم چمدون را ؟ 🧐🧐", intent="field")
        self.assert_own_link(first)
        self.assert_own_link(self.reply("من خودم چرا نمی بینم", intent="hello"))
        self.assert_own_link(self.reply("آگهی من توش نیست", intent="other"))

    def test_no_problem_seen_is_not_cannot_see(self) -> None:
        self.assertIsNone(v2.CANT_SEE.search("مشکلی نمی‌بینم"))

    def test_where_to_download(self) -> None:
        # #c158, typed with Arabic ي and ك.
        text = self.reply("از كجا ميتونم اپ و دانلود كنم؟\nالبته عكس بهتري هم داشت آگهيم", intent="other")
        self.assertIn(v2.NO_DOWNLOAD, text)
        self.assertIn("startapp=", text)
        self.assertFalse(held())


class IntroAndVoiceTests(V2Case):
    def test_introduce_the_app(self) -> None:
        # #c119
        for said in ("میشه لطفا این اپ رو‌بمن معرفی کنین", "معرفی کن اپ رو"):
            self.assertIsNotNone(v2.INTRO_ASK.search(said), said)
        text = self.reply("میشه لطفا این اپ رو‌بمن معرفی کنین", intent="other")
        self.assertIn("چمدون یه اپ رایگان توی تلگرامه", text)
        self.assertEqual(len(URL.findall(text)), 1, text)

    def test_voice_note_gets_the_link(self) -> None:
        agent.record_inbound("niloofar", self.message.recipient_telegram_id, "sara_b", 500, "", False, media="voice")
        OutreachTurn.objects.filter(direction="in").update(reply_due_at=timezone.now() - timedelta(seconds=1))
        with model_says(intent="other"):
            handed = self.answer(with_intro=True)
        agent_sent(handed)
        self.assertIn(v2.VOICE_ANSWER, handed["text"])
        self.assertEqual(len(URL.findall(handed["text"])), 1, handed["text"])


@override_settings(OUTREACH_V2="replies,matching")
class AlertNeedsTheBotTests(V2Case):
    def test_matches_give_the_bot_start_link_until_the_bot_is_started(self) -> None:
        self.seeker_chat()
        self.offers([400, 450, 500])
        text = self.reply("تا ۷۰۰ یورو", intent="budget", budget=700)
        self.assertIn("?start=", text)
        self.assertIn("ربات رو استارت کنید", text)
        self.assertEqual(len(URL.findall(text)), 1, text)

    def test_matches_keep_the_app_link_when_the_bot_is_started(self) -> None:
        self.seeker_chat()
        self.offers([400, 450, 500])
        user = User.objects.create(telegram_user_id=self.message.recipient_telegram_id, first_name="s")
        BotStart.objects.create(user=user, telegram_user_id=self.message.recipient_telegram_id, bot=BotKind.HOUSING)
        text = self.reply("تا ۷۰۰ یورو", intent="budget", budget=700)
        self.assertIn("startapp=", text)
        self.assertNotIn("?start=", text)


class PosterCardReasonTests(InlineTestCase):
    def test_views_are_on_the_card_and_the_button(self) -> None:
        for user_id in (501, 502, 503):
            HomeListingStat.objects.create(listing=self.ad, telegram_user_id=user_id, kind=StatKind.VIEW)
        card = self.card()
        self.assertIn("۳ بار دیده شده", inline_buttons.caption_for(card, [self.ad]))
        self.assertEqual(inline_buttons.keyboard_for(card)["inline_keyboard"][0][0]["text"], inline_buttons.OPEN_POSTER_VIEWS)

    def test_a_number_under_three_is_never_written(self) -> None:
        HomeListingStat.objects.create(listing=self.ad, telegram_user_id=501, kind=StatKind.VIEW)
        card = self.card()
        self.assertNotIn("دیده شده", inline_buttons.caption_for(card, [self.ad]))
        self.assertEqual(inline_buttons.keyboard_for(card)["inline_keyboard"][0][0]["text"], inline_buttons.OPEN_POSTER)


class TorontoShareTests(InlineTestCase):
    def message(self, account=None, *, sent: bool = False) -> OutreachMessage:
        count = OutreachMessage.objects.count()
        return OutreachMessage.objects.create(
            kind=OutreachKind.P1, recipient_username=f"toronto_{count}", city="Toronto", country="CA", token=f"tor{count:013d}",
            text="سلام", account=account, source_at=timezone.now(),
            status=OutreachStatus.SENT if sent else OutreachStatus.QUEUED, sent_at=timezone.now() if sent else None,
        )

    def test_the_busiest_account_leaves_a_toronto_poster_to_a_free_one(self) -> None:
        fateme = OutreachAccount.objects.create(name="fateme")
        self.message(fateme, sent=True)
        queued = self.message()
        now = timezone.now()
        self.assertTrue(toronto_share_wait(queued, fateme, now, lambda other: True))
        self.assertFalse(toronto_share_wait(queued, fateme, now, lambda other: False))
        self.assertFalse(toronto_share_wait(queued, self.sara, now, lambda other: True))
